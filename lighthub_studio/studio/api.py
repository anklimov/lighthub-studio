import asyncio
import base64
import sqlite3
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Literal

from cryptography.exceptions import InvalidTag
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from lighthub_core import StudioError
from lighthub_core.broker import Broker
from lighthub_core.channels import TEMPLATES, render
from lighthub_core.controller import (
    FACTORY_AUTH,
    capture,
    channels,
    connection,
    decode,
    reconnect,
)
from lighthub_core.maintenance import maintain, portal
from lighthub_core.network import Network
from lighthub_core.projects import BOARDS, Projects
from lighthub_core.store import Store
from lighthub_core.transfer import Point, export_history, import_history, pack, unpack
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

    def credentials(self, store, row):
        if self.saved and row:
            return store.credentials(row)
        if not self.username:
            raise StudioError("Введите логин контроллера.")
        return (self.username, self.password.get_secret_value())


class Import(Address, Access):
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


class Publish(Access, Selection):
    name: Name
    allow_manual: bool = False


class Operation(Access):
    snapshot: str
    action: Literal[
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
    new_password: SecretStr = SecretStr("")
    serial: int = Field(default=7, ge=0, le=9)
    udp: int = Field(default=0, ge=0, le=9)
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
    base: int | None = Field(default=None, ge=1)
    revision: int = Field(ge=1)
    text: str = Field(max_length=524288)
    layout: dict[str, Point] = Field(max_length=4096)
    board: str | None = None
    approve: bool = False


def error(message, status):
    return JSONResponse({"detail": message}, status_code=status)


def create_app(path, options, dev=False):
    store = Store(path)
    projects = Projects(store)
    network = Network(options.get("interface_ip"))
    ha = HomeAssistant(options)
    broker = Broker(store, options, ha)
    logs = Logs()
    portal_url = options.get("portal_url", "").rstrip("/")
    if portal_url in ("", "http://lighub.com/cnf"):
        portal_url = "http://lazyhome.ru/cnf"
    operations = asyncio.Lock()
    transfers = asyncio.Lock()
    scan_task = None

    @asynccontextmanager
    async def lifespan(app):
        await logs.start(options)
        task = asyncio.create_task(broker.run())
        try:
            yield
        finally:
            if logs.transport:
                logs.transport.close()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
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
        return {
            "dev": dev,
            "interfaces": [str(i) for i in network.interfaces],
            "mqtt": broker.status,
            "publications": broker.view(),
            "sync_failed": broker.sync_failed,
            "portal": portal_url,
            "templates": TEMPLATES,
        }

    @app.get("/api/v1/devices")
    async def devices():
        return store.devices()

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
        return projects.read(pid, revision)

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
        async with connection(network, target.ip, target.port, target.mac) as (
            _,
            identity,
        ):
            return identity

    @app.post("/api/v1/devices/{mac}/adopt")
    async def adopt(mac: str, data: Import):
        if not data.mac or data.mac != mac:
            raise StudioError("Сверьте MAC контроллера.", 409)
        async with operations:
            existing = next((d for d in store.devices() if d["mac"] == mac), None)
            row = store.get(existing["id"]) if existing else None
            pending = store.pending(row["id"]) if row else None
            auth = pending if pending and data.saved else data.credentials(store, row)
            ip = await network.manual(data.ip)
            if existing and (data.saved or auth == FACTORY_AUTH):
                snap, auth = await reconnect(network, ip, data.port, mac, auth)
            else:
                snap = await capture(network, ip, data.port, mac, auth)
            if existing and existing["snapshot"]["mpu"] != snap.info["mpu"]:
                raise StudioError("Устройство с этим MAC имеет другой MPU.", 409)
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
            if pending and (auth == pending or auth == FACTORY_AUTH):
                store.set_credentials(device, auth if data.remember or auth == pending else None)
            result = {
                "id": device,
                "default": auth == FACTORY_AUTH,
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
    async def readopt(device: str):
        async with operations:
            row = store.get(device)
            prev = store.snapshot(device)
            auth = store.pending(device) or (
                store.credentials(row) if row["auth"] else FACTORY_AUTH
            )
            snap, auth = await reconnect(network, row["ip"], row["port"], row["mac"], auth)
            if snap.info["mpu"] != prev.info["mpu"]:
                raise StudioError("MPU не совпадает. Проверьте устройство.", 409)
            store.save(snap, row["name"], row["ip"], row["port"], auth)
            store.set_credentials(device, auth)
            return {
                "default": auth == FACTORY_AUTH,
                "mqtt": bool(ha.mqtt_password(snap)),
            }

    @app.delete("/api/v1/devices/{device}")
    async def delete(device: str):
        async with operations, broker.lock:
            store.forget_device(device)

    @app.get("/api/v1/devices/{device}/logs")
    async def log_view(device: str):
        return logs.view(store.get(device), broker)

    @app.post("/api/v1/devices/{device}/operate")
    async def operate(device: str, data: Operation):
        async with operations:
            row = store.get(device)
            auth = data.credentials(store, row)
            try:
                image = base64.b64decode(data.image, validate=True)
            except ValueError:
                raise StudioError("Неверный формат образа.") from None
            message = await maintain(store, projects, network, ha, row, auth, data, image)
            result = {"message": message}
            if data.action == "firmware":
                updated = store.get(device)
                result.update(
                    default=bool(updated["auth"]) and store.credentials(updated) == FACTORY_AUTH,
                    mqtt=bool(ha.mqtt_password(store.snapshot(device))),
                )
            return result

    @app.get("/api/v1/devices/{device}/snapshots")
    async def history(device: str):
        return store.history(device)

    @app.delete("/api/v1/devices/{device}/access/http")
    async def forget(device: str):
        async with operations:
            with store.db:
                store.db.execute("UPDATE device SET auth=NULL WHERE id=?", (device,))
                store.db.execute("DELETE FROM pending_access WHERE device=?", (device,))

    def selected(device, data):
        snap = store.snapshot(device)
        channel = (
            next(
                (c for c in channels(decode(snap.ram), snap.info) if c["key"] == data.key),
                None,
            )
            if snap.ram
            else None
        )
        if not channel or store.get(device)["latest"] != data.snapshot:
            raise StudioError("Канал или снимок изменился. Обновите страницу.", 409)
        return channel

    @app.post("/api/v1/devices/{device}/preview")
    async def preview(device: str, data: Selection):
        channel = selected(device, data)
        domain, fields = render(channel, data.template, data.subpath)
        await asyncio.to_thread(ha.refresh)
        return {
            "domain": domain,
            "fields": fields,
            "matches": ha.matches(fields, channel["broadcast"]),
            "status": ha.status,
            "skip": ha.skip,
        }

    @app.post("/api/v1/devices/{device}/publish")
    async def publish(device: str, data: Publish):
        async with operations:
            row = store.get(device)
            last = store.history(device, 1)[0]
            relay = selected(device, data)
            auth = data.credentials(store, row)
            snap = await capture(network, row["ip"], row["port"], row["mac"], auth)
            now = snap.summary()
            if (
                not snap.ram
                or relay not in channels(decode(snap.ram), snap.info)
                or any(now[k] != last[k] for k in ("etag", "mpu", "fw"))
            ):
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
            )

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
