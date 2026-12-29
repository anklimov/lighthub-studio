import asyncio
import base64
import sqlite3
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal

from cryptography.exceptions import InvalidTag
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from lighthub_core import StudioError, lhfw
from lighthub_core.broker import Broker
from lighthub_core.can_ota import Gateway, Job
from lighthub_core.channels import TEMPLATES, render
from lighthub_core.controller import (
    CAN_FIELDS,
    ControllerAccess,
    LoginRejected,
    Unreachable,
    all_channels,
    connection,
    decode,
    log_levels,
)
from lighthub_core.maintenance import maintain, portal
from lighthub_core.network import Network
from lighthub_core.projects import BOARDS, MissingItems, Projects
from lighthub_core.store import Store
from lighthub_core.transfer import (
    Annotations,
    Point,
    export_history,
    import_history,
    pack,
    unpack,
)
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from .homeassistant import HomeAssistant
from .logs import Logs

Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$"
    ),
]


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ip: str = Field(max_length=253)
    port: int = Field(default=80, ge=1, le=65535)
    mac: str | None = Field(default=None, pattern=r"^[A-F0-9]{12}$")


class Access(BaseModel):
    username: str = Field(default="", max_length=64, pattern=r"^[^:\r\n]*$")
    password: SecretStr = Field(default=SecretStr(""), max_length=128)
    saved: bool = False
    automatic: bool = False

    def credentials(self, store, row):
        if self.automatic:
            return None
        if self.saved and row:
            return store.credentials(row)
        if not self.username:
            raise StudioError("Введите логин контроллера.")
        return (self.username, self.password.get_secret_value())


class Import(Address, Access):
    include_ram: bool = False
    name: Name
    remember: bool = False
    source: Literal["file", "portal", "flash", "ram"] | None = None
    text: str | None = Field(default=None, max_length=262144)
    expected: int | None = Field(default=None, ge=1)


class Selection(BaseModel):
    key: Name
    snapshot: str
    template: str | None = None
    subpath: str = Field(default="", max_length=50)
    state_topic: str = Field(default="", max_length=63)
    publication_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class Publish(Access, Selection):
    name: Name
    allow_manual: bool = False


Action = Literal[
    "clear",
    "reboot",
    "load",
    "get",
    "log",
    "pwd",
    "otapwd",
    "push",
    "deploy",
    "restore",
    "firmware",
]


class Preference(BaseModel):
    action: Action | Literal["readopt"]
    backup: bool


class Readopt(BaseModel):
    include_ram: bool = False
    backup: bool | None = None


class Bus(BaseModel):
    bus: str = Field(max_length=48, pattern=r"^[\w .-]*$")


class CanPlan(Bus):
    device: str
    mac: str = Field(pattern=r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
    id: int = Field(ge=1, le=255, strict=True)
    etag: str


class CanTarget(Bus, Access):
    mac: str = Field(pattern=r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")
    id: int = Field(ge=1, le=255, strict=True)
    etag: str = Field(min_length=1, max_length=128)


class CanFile(BaseModel):
    image: str = Field(max_length=656764)


class CanKeys(BaseModel):
    firmware: str | None = Field(default=None, max_length=8192)
    operator: SecretStr | None = Field(default=None, max_length=8192)


class CanInstall(CanTarget, CanFile):
    current: str | None = Field(pattern=r"^[a-f0-9]{64}$")


class Operation(Access):
    can_plan: CanPlan | None = None
    confirm_clear: bool = False
    include_ram: bool = False
    confirmed: list[str] = Field(default_factory=list)
    snapshot: str
    action: Action
    new_password: SecretStr = SecretStr("")
    use_site: bool = False
    apply: bool = True
    backup: bool | None = None
    serial: int | None = Field(default=None, ge=0, le=9)
    udp: int | None = Field(default=None, ge=0, le=9)
    server: str = Field(default="", max_length=31)
    project: str = ""
    revision: int | None = None
    origin: str = ""
    mpu: str = ""
    image: str = Field(default="", max_length=4194304)


class NewProject(BaseModel):
    name: Name
    source: Literal["empty", "example", "flash", "ram", "file", "portal"]
    expected: int | None = Field(default=None, ge=1)
    device: str | None = None
    snapshot: str | None = None
    text: str | None = Field(default=None, max_length=262144)


class Transfer(BaseModel):
    password: SecretStr = Field(min_length=12, max_length=256)
    expected: int | None = Field(default=None, ge=1)


class Restore(Transfer):
    name: Name
    device: str | None = None
    archive: str = Field(max_length=11184900)


class Draft(BaseModel):
    can_plan: CanPlan | None = None
    can_boards: dict[str, str] | None = Field(default=None, max_length=4096)
    confirmed: list[str] = Field(default_factory=list)
    base: int | None = Field(default=None, ge=1)
    revision: int = Field(ge=1)
    text: str = Field(max_length=524288)
    layout: dict[str, Point] = Field(max_length=4096)
    annotations: Annotations | None = None
    board: str | None = None
    approve: bool = False


def error(message, status):
    return JSONResponse({"detail": message}, status_code=status)


def create_app(path, options, dev=False, *, key_dir=None):
    store = Store(path)
    projects = Projects(store)
    network = Network(options.get("interface_ip"), request_gap_ms=options.get("http_gap_ms", 250))
    ha = HomeAssistant(options)
    logs = Logs(store, options)
    broker = Broker(store, options, ha, on_event=logs.mqtt, on_change=logs.subscriptions)
    portal_url = options.get("portal_url", "").rstrip("/")
    if portal_url in ("", "http://lighub.com/cnf"):
        portal_url = "http://lazyhome.ru/cnf"
    operations = asyncio.Lock()
    transfers = asyncio.Lock()
    scan_task = None
    locks = defaultdict(asyncio.Lock)
    health = {}
    probes = asyncio.Semaphore(4)
    key_dir = key_dir or path / "can-ota"
    jobs = {}
    tasks = {}
    servicing = {}

    def progress(device, msg):
        if device in tasks:
            tasks[device][0].progress(msg)

    broker.can.on_progress = progress

    def free_bus(bus):
        if bus and bus in servicing.values():
            raise StudioError("Шина CAN занята обслуживанием узла.", 409)

    def mac_lock(mac):
        if any(store.get(d)["mac"] == mac for d in servicing):
            raise StudioError("Мастер занят обслуживанием узла CAN.", 409)
        return locks[mac]

    def device_lock(device):
        return mac_lock(store.get(device)["mac"])

    def session(row, data=None):
        saved = store.credentials(row) if row["auth"] else None
        pending = store.pending(row["id"])
        auth = data.credentials(store, row) if data and not data.saved else pending or saved
        return ControllerAccess(
            network,
            row,
            options,
            auth,
            mpu=store.snapshot(row["id"]).info["mpu"],
            previous=saved if auth == pending else None,
        )

    def record(access):
        row = access.row
        device = row["id"]
        if not access.verified:
            return
        pending = store.pending(device)
        # A board can still accept the old (including factory) password until
        # reboot. Passive checks must not discard the pending replacement.
        if access.auth == pending or (
            not pending and row["auth"] and store.credentials(row) != access.auth
        ):
            store.set_credentials(device, access.auth)
        health[device] = {
            "state": "factory" if access.default else "online",
            "detail": "Заводской доступ. Рекомендуется сменить пароль."
            if access.default
            else "Доступ проверен",
            "site": access.auth == access.site,
        }

    @asynccontextmanager
    async def connected(row, data):
        access = session(row, data)
        try:
            yield access
        except StudioError as exc:
            if isinstance(exc, (Unreachable, LoginRejected)):
                access.verified = False
                health[row["id"]] = {
                    "state": "offline" if isinstance(exc, Unreachable) else "error",
                    "detail": exc.message,
                }
            if access.default and not isinstance(exc, MissingItems):
                raise StudioError("Вход с заводским паролем. " + exc.message, exc.status) from None
            raise
        finally:
            record(access)

    def backup_enabled(action, backup):
        if backup is not None:
            store.prefer(action, backup)
            return backup
        return store.preferences().get(action, action not in ("log", "reboot", "pwd", "otapwd"))

    @asynccontextmanager
    async def lifespan(app):
        await logs.start(options)
        task = asyncio.create_task(broker.run())
        writer = asyncio.create_task(logs.writer())
        try:
            yield
        finally:
            pending = [worker for _, worker in tasks.values()]
            for worker in pending:
                worker.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if logs.transport:
                logs.transport.close()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            logs.stop.set()
            logs.wake.set()
            await writer
            store.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def ingress(request: Request, call_next):
        if not request.client or request.client.host != ("127.0.0.1" if dev else "172.30.32.2"):
            return error("Только через Ingress.", 403)
        if dev and request.url.hostname not in ("localhost", "127.0.0.1"):
            return error("Недопустимый Host.", 403)
        if request.method not in ("GET", "HEAD") and (
            request.headers.get("x-lighthub-studio") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            return error("Недопустимый источник запроса.", 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; form-action 'none'"
        )
        return response

    @app.exception_handler(StudioError)
    async def known(request, exc):
        if isinstance(exc, MissingItems):
            return JSONResponse(
                {"detail": exc.message, "missing": exc.keys}, status_code=exc.status
            )
        return error(exc.message, exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error("Проверьте заполнение полей.", 422)

    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(InvalidTag)
    async def storage(request, exc):
        return error("Ошибка хранилища. Проверьте свободное место и ключ Studio.", 500)

    @app.get("/api/v1/context")
    async def context():
        if store.publications():
            await asyncio.to_thread(ha.refresh_entities)
        broker.refresh_profiles()
        can = broker.can.view(health)
        for node in can["nodes"]:
            job = jobs.get((node["owner"], node["mac"]))
            if job and job.addr == node["id"] and job.bus == node["bus"]:
                node["job"] = job.view()
        return {
            "can": can,
            "dev": dev,
            "interfaces": [str(i) for i in network.interfaces],
            "mqtt": broker.status,
            "publications": broker.view(),
            "sync_failed": broker.sync_failed,
            "portal": portal_url,
            "templates": TEMPLATES,
            "site_configured": bool(options.get("site_password")),
            "backups": store.preferences(),
        }

    @app.get("/api/v1/devices")
    async def devices():
        return [
            dict(d, health=health.get(d["id"]), telemetry=broker.telemetry(d))
            for d in store.devices()
        ]

    @app.put("/api/v1/preferences/backup")
    async def preference(data: Preference):
        store.prefer(data.action, data.backup)

    @app.put("/api/v1/devices/{device}/can")
    async def set_can_bus(device: str, data: Bus):
        async with operations, device_lock(device):
            broker.refresh_profiles()
            free_bus(data.bus.strip())
            free_bus(broker.can.masters.get(device, {}).get("bus"))
            broker.can.set_bus(device, data.bus.strip())

    @app.post("/api/v1/can/package")
    async def preview_can_file(data: CanFile):
        return lhfw.package(data.image, key_dir)[1]

    @app.get("/api/v1/can/keys")
    async def can_keys():
        return lhfw.keys_status(key_dir)

    @app.post("/api/v1/can/keys")
    async def upload_can_keys(data: CanKeys):
        async with operations:
            if tasks:
                raise StudioError("Дождитесь завершения задания CAN перед заменой ключей.", 409)
            return lhfw.save_keys(
                key_dir,
                data.firmware,
                data.operator.get_secret_value() if data.operator is not None else None,
            )

    def gateway(device, data, access, *, ota=False):
        def validate():
            broker.refresh_profiles()
            return broker.can.service_target(
                device, data.mac, data.id, data.bus, data.etag, ota=ota
            )

        validate()
        return Gateway(access, data.mac, data.id, data.etag, validate)

    async def reserve(device, data, *, ota=False):
        # Reserve atomically with respect to Push, re-adoption and bus changes.
        # Only the per-board lock survives the handoff to the transfer task.
        async with operations:
            free_bus(data.bus)
            lock = device_lock(device)
            if lock.locked():
                raise StudioError("Мастер занят. Повторите после завершения операции.", 409)
            access = session(store.get(device), data)
            master = gateway(device, data, access, ota=ota)
            await lock.acquire()
            servicing[device] = data.bus

        def release():
            servicing.pop(device, None)
            lock.release()
            record(access)

        return master, release

    @app.post("/api/v1/devices/{device}/can/node")
    async def inspect_node(device: str, data: CanTarget):
        master, release = await reserve(device, data)
        try:
            return await master.inspect()
        finally:
            release()

    @app.post("/api/v1/devices/{device}/can/get")
    async def refresh_node(device: str, data: CanTarget):
        master, release = await reserve(device, data)
        try:
            await master.refresh_config()
            return {
                "message": "Мастер отправил get. Ожидайте новый lookup узла. Применение конфигурации не подтверждено."
            }
        finally:
            release()

    @app.post("/api/v1/devices/{device}/can/ota", status_code=202)
    async def install_node(device: str, data: CanInstall):
        blob, image, firmware = lhfw.package(data.image, key_dir)
        operator = lhfw.load_key(key_dir, operator=True)
        if operator.public_key().public_numbers() == firmware.public_numbers():
            raise StudioError("Для выпуска и авторизации нужны разные ключи.", 409)
        job = Job(device, data.mac, data.id, data.bus, image)
        master, release = await reserve(device, data, ota=True)

        def complete(worker):
            tasks.pop(device, None)
            if worker.cancelled():
                job.finish("cancelled", "Задание остановлено.")
            elif worker.exception():
                job.finish("unknown", "Операция прервана. Проверьте состояние узла.")
            release()

        worker = asyncio.create_task(master.run(job, blob, operator, data.current))
        jobs[device, data.mac] = job
        tasks[device] = job, worker
        worker.add_done_callback(complete)
        return job.view()

    @app.post("/api/v1/devices/{device}/can/ota/{job_id}/cancel")
    async def cancel_node(device: str, job_id: str):
        if device not in tasks or tasks[device][0].job != job_id:
            raise StudioError("Нет такого активного задания.", 409)
        job, worker = tasks[device]
        if job.running and not job.cancelling and job.stage != "rechecking":
            job.cancelling = True
            worker.cancel()
        return job.view()

    @app.post("/api/v1/devices/{device}/check")
    async def check(device: str):
        async with device_lock(device), probes:
            row = store.get(device)
            try:
                access = session(row)
                async with asyncio.timeout(23):
                    now = await access.read(info_only=True, attempts=2)
                    last = store.snapshot(device)
                    changed = any(
                        now.info.get(k) != last.info.get(k)
                        for k in (
                            "fw",
                            "etag",
                            "saved_etag",
                            "active",
                            "stored",
                        )
                    )
                    if changed or any(
                        now.info.get(k) != last.info.get(k)
                        for k in ("log", "network", "get", "save", "server", "uri", *CAN_FIELDS)
                    ):
                        if changed:
                            snap = await access.read(attempts=3)
                        else:
                            snap = last
                            snap.info = now.info
                        store.save(
                            snap,
                            row["name"],
                            row["ip"],
                            row["port"],
                            access.auth if row["auth"] else None,
                            archive=False,
                        )
                    record(access)
            except TimeoutError:
                health[device] = {"state": "offline", "detail": "Нет ответа от платы."}
            except StudioError as exc:
                health[device] = {
                    "state": "offline" if isinstance(exc, Unreachable) else "error",
                    "detail": exc.message,
                }
            return dict(store.devices(device)[0], health=health[device])

    @app.post("/api/v1/devices/{device}/levels")
    async def levels(device: str, data: Access | None = None):
        async with device_lock(device):
            row = store.get(device)
            async with connected(row, data) as access:
                info = (await access.read(info_only=True, levels=True)).info
                levels = log_levels(info)
                return {
                    "log": levels,
                    "legacy": bool(levels and info["log"].get("legacy")),
                    "default": access.default,
                }

    @app.get("/api/v1/projects")
    async def listing():
        return projects.listing()

    @app.get("/api/v1/boards")
    async def boards():
        return BOARDS

    @app.post("/api/v1/projects")
    async def create(data: NewProject):
        if data.source == "portal":
            data.text = await portal(portal_url, store.get(data.device)["mac"])
        return projects.create(**data.model_dump())

    @app.get("/api/v1/projects/{pid}")
    async def read_project(pid: str, revision: int | None = None):
        project = projects.read(pid, revision)
        if plan := project.get("can_plan"):
            broker.refresh_profiles()
            active = broker.can.masters.get(project["device"], {}).get("nodes", {})
            if plan["mac"] in active or project["device"] != plan["device"]:
                project.pop("can_plan")
        return project

    @app.delete("/api/v1/projects/{pid}")
    async def delete_project(pid: str, revision: int):
        async with operations:
            projects.delete(pid, revision)

    @app.post("/api/v1/projects/{pid}/backup")
    async def backup(pid: str, data: Transfer):
        async with transfers:
            raw = export_history(projects, pid, data.expected)
            blob = await asyncio.to_thread(pack, raw, data.password.get_secret_value())
            return {"archive": base64.b64encode(blob).decode()}

    @app.post("/api/v1/restore")
    async def restore(data: Restore):
        async with transfers:
            try:
                blob = base64.b64decode(data.archive, validate=True)
            except ValueError:
                raise StudioError("Неверный файл .lhbak.") from None
            archive = await asyncio.to_thread(unpack, blob, data.password.get_secret_value())
            return import_history(projects, archive, data.name, data.device, data.expected)

    @app.put("/api/v1/projects/{pid}")
    async def save_project(pid: str, data: Draft):
        return projects.save(
            pid,
            data.revision,
            data.text,
            data.model_dump()["layout"],
            data.board,
            data.approve,
            data.base,
            data.annotations,
            data.confirmed,
            data.can_boards,
            data.can_plan.model_dump() if data.can_plan else None,
        )

    @app.get("/api/v1/discovery")
    async def scan():
        nonlocal scan_task
        if scan_task is None or scan_task.done():
            scan_task = asyncio.create_task(network.scan())
        try:
            return await asyncio.shield(scan_task)
        except OSError:
            raise StudioError("mDNS недоступен. Укажите адрес вручную.", 503) from None

    @app.post("/api/v1/probes")
    async def probe(target: Address):
        if servicing:
            target.ip = await network.manual(target.ip)
            if any(store.get(d)["ip"] == target.ip for d in servicing):
                raise StudioError("Мастер занят обслуживанием узла CAN.", 409)
        async with connection(network, target.ip, target.port, target.mac) as (
            _,
            identity,
        ):
            return identity

    @app.post("/api/v1/devices/{mac}/adopt")
    async def adopt(mac: str, data: Import):
        if not data.mac or data.mac != mac:
            raise StudioError("Сверьте MAC контроллера.", 409)
        async with operations, mac_lock(mac):
            existing = next((d for d in store.devices() if d["mac"] == mac), None)
            row = store.get(existing["id"]) if existing else None
            pending = store.pending(row["id"]) if row else None
            auth = pending if pending and data.saved else data.credentials(store, row)
            ip = await network.manual(data.ip)
            access = ControllerAccess(
                network,
                {"ip": ip, "port": data.port, "mac": mac},
                options,
                auth,
                mpu=existing["snapshot"]["mpu"] if existing else None,
                previous=store.credentials(row) if pending and row["auth"] and data.saved else None,
            )
            snap = await access.read(
                attempts=12 if existing else 1, include_ram=data.include_ram or data.source == "ram"
            )
            auth = access.auth
            if data.source == "portal":
                data.text = await portal(portal_url, mac)
            if data.source == "file":
                decode(data.text or "")
            device = store.save(
                snap,
                data.name,
                ip,
                data.port,
                auth if data.remember or auth == pending else None,
            )
            if pending and (auth == pending or access.default):
                store.set_credentials(device, auth if data.remember or auth == pending else None)
            access.row = store.get(device)
            logs.reindex()
            record(access)
            result = {
                "id": device,
                "default": access.default,
                "mqtt": bool(ha.mqtt_password(snap)),
            }
            if data.source:
                try:
                    p = projects.create(
                        data.name,
                        device,
                        data.source,
                        store.get(device)["latest"],
                        data.text,
                        data.expected,
                    )
                    result["project"] = p["id"]
                except StudioError as exc:
                    result["warning"] = "Снимок сохранён, проект не импортирован: " + exc.message
            return result

    @app.post("/api/v1/devices/{device}/readopt")
    async def readopt(device: str, data: Readopt | None = None):
        async with operations, device_lock(device):
            row = store.get(device)
            access = session(row)
            snap = await access.read(attempts=12, include_ram=bool(data and data.include_ram))
            store.save(
                snap,
                row["name"],
                row["ip"],
                row["port"],
                access.auth,
                archive=backup_enabled("readopt", data.backup if data else None),
            )
            store.set_credentials(device, access.auth)
            record(access)
            return {
                "default": access.default,
                "mqtt": bool(ha.mqtt_password(snap)),
            }

    @app.delete("/api/v1/devices/{device}")
    async def delete(device: str):
        async with operations, device_lock(device), broker.lock:
            store.forget_device(device)
            for key in list(jobs):
                if key[0] == device:
                    del jobs[key]
            logs.reindex()
            health.pop(device, None)

    @app.get("/api/v1/devices/{device}/logs")
    @app.get("/api/v1/logs")
    async def log_view(
        device: str | None = None,
        q: Annotated[str, StringConstraints(max_length=128)] = "",
        source: Literal["UDP", "MQTT", ""] = "",
        until: int | None = Query(None, ge=0, le=2**63 - 1),
        before: int | None = Query(None, ge=0, le=2**63 - 1),
        start: int = Query(0, ge=0, le=2**63 - 1),
        levels: str = Query("", pattern=r"^[0-7x]{0,9}$"),
        archive: bool = False,
    ):
        if device:
            store.get(device)
        if archive:
            async with logs.archive_lock:
                return await asyncio.to_thread(
                    logs.view, device, q, source, until, before, levels, True, start
                )
        return logs.view(device, q, source, until, before, levels)

    @app.post("/api/v1/devices/{device}/operate")
    async def operate(device: str, data: Operation):
        async with operations, device_lock(device):
            free_bus(store.can_settings(device).get("bus"))
            if data.action == "clear" and not data.confirm_clear:
                raise StudioError("Подтвердите очистку Flash и системных настроек.", 409)
            if data.can_plan and (data.action != "deploy" or not data.apply or not data.backup):
                raise StudioError("Для назначения CAN обязательны снимок, Push и load.", 409)
            row = store.get(device)
            try:
                image = base64.b64decode(data.image, validate=True)
            except ValueError:
                raise StudioError("Неверный формат образа.") from None
            data.backup = backup_enabled(data.action, data.backup)
            changes = {}
            started = None

            async def before_push(info, doc):
                nonlocal changes
                broker.refresh_profiles()
                can = broker.can
                if not data.can_plan and not can.changes(device, doc):
                    return
                version = projects.read(data.project, data.revision)
                saved = version.get("can_plan")
                if (
                    saved
                    and saved["mac"] not in can.masters.get(device, {}).get("nodes", {})
                    and (not data.can_plan or saved != data.can_plan.model_dump())
                ):
                    raise StudioError(
                        "Откройте черновик с привязкой CAN и проверьте назначение.", 409
                    )
                if data.can_plan:
                    if version["device"] != device:
                        raise StudioError("Проект не привязан к выбранному мастеру.", 409)
                    etag = info.get("etag")
                    deployed = store.can_settings(device).get("deployed")
                    if version.get("source_etag") != etag and deployed != [data.project, etag]:
                        raise StudioError(
                            "Проект не основан на активной ревизии. Сверьте его со снимком мастера и импортируйте актуальную конфигурацию.",
                            409,
                        )
                if device in can.masters:
                    peers = can.peers(device)
                    for peer in peers:
                        if peer == device:
                            continue
                        master = can.masters[peer]
                        try:
                            async with device_lock(peer):
                                fresh = await session(store.get(peer)).read(info_only=True)
                        except StudioError as exc:
                            raise StudioError(
                                f"Мастер {master['name']}: {exc.message}", 409
                            ) from None
                        if (
                            master["problems"]
                            or can.stale(peer)
                            or any(
                                fresh.info.get(k) != master["info"].get(k)
                                for k in ("active", "etag", "saved_etag", "fw", "can_addr")
                            )
                        ):
                            raise StudioError(f"Обновите снимок мастера {master['name']}.", 409)
                    if len(peers) > 1:
                        current = await access.read(info_only=True)
                        if current.info != info:
                            raise StudioError("Мастер изменился во время проверки шины CAN.", 409)
                broker.refresh_profiles()
                changes = can.validate(device, doc, info, data.can_plan)

            def before_load():
                nonlocal started
                started = monotonic()

            async with connected(row, data) as access:
                message = await maintain(
                    store, projects, access, ha, data, image, before_push, before_load
                )
                if (
                    data.apply
                    and data.action in ("push", "deploy")
                    and device in broker.can.masters
                ):
                    etag = store.snapshot(device).info["etag"]
                    broker.can.applied(device, data.project, changes, etag, started)
                    broker.refresh_profiles()
                    if changes:
                        message += " Привязка применена на мастере. Подтверждение узла — по новому lookup в панели CAN."
                if access.default:
                    message += " Вход с заводским паролем. Смените его на карточке контроллера."
                return {
                    "message": message,
                    "default": access.default,
                    "mqtt": data.action == "firmware"
                    and bool(ha.mqtt_password(store.snapshot(device))),
                }

    @app.get("/api/v1/devices/{device}/snapshots")
    async def history(device: str):
        return store.history(device)

    @app.delete("/api/v1/devices/{device}/access/http")
    async def forget(device: str):
        async with operations, device_lock(device):
            health.pop(device, None)
            with store.db:
                store.db.execute("UPDATE device SET auth=NULL WHERE id=?", (device,))
                store.db.execute("DELETE FROM pending_access WHERE device=?", (device,))

    def selected(device, data):
        snap = store.snapshot(device)
        config = snap.active_config()
        channel = next((c for c in all_channels(config, snap.info) if c["key"] == data.key), None)
        if not channel or store.get(device)["latest"] != data.snapshot:
            raise StudioError("Канал или снимок изменился. Обновите страницу.", 409)
        return channel, config

    @app.post("/api/v1/devices/{device}/preview")
    async def preview(device: str, data: Selection):
        channel, config = selected(device, data)
        domain, fields = render(channel, data.template, data.subpath, data.state_topic)
        await asyncio.to_thread(ha.refresh)
        matches, groups = ha.conflicts(fields, config, data.key)
        conflict = None
        try:
            broker.check_destination(device, data.key, data.publication_id, domain, fields)
        except StudioError as exc:
            conflict = exc.message
        return {
            "conflict": conflict,
            "domain": domain,
            "fields": fields,
            "matches": matches,
            "groups": groups,
            "status": ha.status,
            "skip": ha.skip,
        }

    @app.post("/api/v1/devices/{device}/publish")
    async def publish(device: str, data: Publish):
        async with operations, device_lock(device):
            row = store.get(device)
            last = store.snapshot(device).info
            relay, config = selected(device, data)
            async with connected(row, data) as access:
                snap = await access.read(verify_channel=(config, relay))
            now = snap.info
            if not now.get("etag") or any(now.get(k) != last.get(k) for k in ("etag", "mpu", "fw")):
                raise StudioError(
                    "Ревизия или параметры канала изменились. Сделайте новый снимок.",
                    409,
                )
            await broker.publish(
                row,
                now,
                relay,
                data.name,
                data.template,
                data.subpath,
                data.allow_manual,
                data.state_topic,
                data.publication_id,
            )
            return {"default": access.default}

    @app.delete("/api/v1/devices/{device}/publications/{key}")
    async def remove(device: str, key: str):
        await broker.remove(device, key)

    app.mount(
        "/",
        StaticFiles(
            directory=Path(__file__).parents[1] / "frontend/dist",
            html=True,
            check_dir=False,
        ),
    )
    return app
