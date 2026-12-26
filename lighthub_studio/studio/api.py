import asyncio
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
from lighthub_core.controller import capture, connection
from lighthub_core.network import Network
from lighthub_core.projects import BOARDS, Projects
from lighthub_core.store import Store
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$"
    ),
]


class Address(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ip: str = Field(max_length=15)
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


class Publish(Access):
    key: Name
    name: Name
    snapshot: str


class NewProject(BaseModel):
    name: Name
    source: Literal["empty", "example", "flash", "ram", "file"]
    device: str | None = None
    snapshot: str | None = None
    text: str | None = Field(default=None, max_length=262144)


class Point(BaseModel):
    x: float = Field(ge=-1000000, le=1000000)
    y: float = Field(ge=-1000000, le=1000000)


class Draft(BaseModel):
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
    broker = Broker(store, options)
    operations = asyncio.Lock()
    scan_task = None

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(broker.run())
        try:
            yield
        finally:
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
        return projects.create(**data.model_dump())

    @app.get("/api/v1/projects/{pid}")
    async def read_project(pid: str, revision: int | None = None):
        return projects.read(pid, revision)

    @app.put("/api/v1/projects/{pid}")
    async def save_project(pid: str, data: Draft):
        return projects.save(
            pid, data.revision, data.text, data.model_dump()["layout"], data.board, data.approve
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
        async with connection(network, target.ip, target.port, target.mac) as (_, identity):
            return identity

    @app.post("/api/v1/devices/{mac}/adopt")
    async def adopt(mac: str, data: Import):
        if not data.mac or data.mac != mac:
            raise StudioError("Сверьте MAC контроллера.", 409)
        async with operations:
            existing = next((d for d in store.devices() if d["mac"] == mac), None)
            row = store.get(existing["id"]) if existing else None
            auth = data.credentials(store, row)
            snap = await capture(network, data.ip, data.port, mac, auth)
            if existing and existing["snapshot"]["mpu"] != snap.info["mpu"]:
                raise StudioError("Устройство с этим MAC имеет другой MPU.", 409)
            return {
                "id": store.save(
                    snap, data.name, data.ip, data.port, auth if data.remember else None
                )
            }

    @app.get("/api/v1/devices/{device}/snapshots")
    async def history(device: str):
        return store.history(device)

    @app.delete("/api/v1/devices/{device}/access/http")
    async def forget(device: str):
        async with operations:
            with store.db:
                store.db.execute("UPDATE device SET auth=NULL WHERE id=?", (device,))

    @app.post("/api/v1/devices/{device}/publish")
    async def publish(device: str, data: Publish):
        async with operations:
            row = store.get(device)
            last = store.history(device, 1)[0]
            relay = next((r for r in last["relays"] if r["key"] == data.key), None)
            if not relay or data.snapshot != last["id"]:
                raise StudioError("Канал или снимок изменился. Обновите страницу.", 409)
            auth = data.credentials(store, row)
            snap = await capture(network, row["ip"], row["port"], row["mac"], auth)
            now = snap.summary()
            if relay not in now["relays"] or any(now[k] != last[k] for k in ("etag", "mpu", "fw")):
                raise StudioError(
                    "Ревизия или параметры реле изменились. Сделайте новый снимок.", 409
                )
            await broker.publish(row, now, relay, data.name)

    @app.delete("/api/v1/devices/{device}/publications/{key}")
    async def remove(device: str, key: str):
        await broker.remove(device, key)

    app.mount(
        "/",
        StaticFiles(
            directory=Path(__file__).parents[1] / "frontend/dist", html=True, check_dir=False
        ),
    )
    return app
