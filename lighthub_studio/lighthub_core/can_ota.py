"""Addressed LightSpot service via an authenticated LightHub master."""

import asyncio
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic

import httpx

from . import StudioError, lhfw
from .can import integer, supports
from .controller import LoginRejected, Unreachable, connection, decode

ERRORS = {
    "unmapped": "Нет привязки MAC в активном can.conf.",
    "address_conflict": "Конфликт адреса CAN.",
    "busy": "Мастер или узел занят.",
    "unsupported": "Узел несовместим с CAN OTA v1. Проверьте первичную установку через UART.",
    "no_reply": "Узел не ответил. Наличие загрузчика неизвестно.",
    "unavailable": "Узел недоступен или сменил режим.",
    "session": "Сеанс истёк или изменилась привязка узла.",
    "denied": "Узел отклонил подпись. Проверьте ключи выпуска и оператора.",
    "page_crc": "Ошибка CRC страницы.",
    "flash": "Ошибка записи Flash.",
    "image": "Загрузчик отклонил образ приложения.",
    "manifest": "Загрузчик отклонил манифест.",
    "timeout": "Нет продвижения передачи по CAN.",
    "unconfirmed": "Пробный запуск не подтверждён.",
}


class MasterError(StudioError):
    pass


class InvalidReply(StudioError):
    pass


class UploadBody:
    """Keep write timeout as a stall timeout rather than a total upload limit."""

    def __init__(self, blob, chunk=1024):
        self.blob = blob
        self.chunk = chunk

    async def __aiter__(self):
        for offset in range(0, len(self.blob), self.chunk):
            yield self.blob[offset : offset + self.chunk]


@dataclass
class Job:
    device: str
    mac: str
    addr: int
    bus: str
    image: dict
    job: str = field(default_factory=lambda: secrets.token_hex(8))
    stage: str = "checking"
    message: str = ""
    verified: int = 0
    updated: float | None = None
    cancelling: bool = False
    reported: str = ""

    @property
    def running(self):
        return self.stage not in ("done", "failed", "unknown", "recovery", "cancelled")

    def progress(self, msg):
        # A terminal MQTT event is still only telemetry, never an installation receipt.
        stages = ("entering", "manifest", "writing", "verifying", "trial", "done", "failed")
        n = msg["verified_bytes"]
        stage = msg["stage"]
        if (
            self.stage not in ("entering", "manifest")
            or msg["ota"] != self.job
            or msg["id"] != self.addr
            or (self.stage == "entering" and stage != "entering")
            or stages.index(stage) < stages.index(self.reported or self.stage)
            or not self.verified <= n <= self.image["length"]
            or (n != self.image["length"] and n % lhfw.PAGE)
            or (stage in ("entering", "manifest") and n)
            or (stage in ("verifying", "trial", "done") and n != self.image["length"])
        ):
            return
        self.verified, self.updated = n, monotonic()
        if stage not in ("done", "failed"):
            self.reported = stage

    def view(self):
        return {
            **self.image,
            "job": self.job,
            "running": self.running,
            "stage": self.reported if self.stage == "manifest" and self.reported else self.stage,
            "message": self.message,
            "verified_bytes": self.verified,
            "cancelling": self.cancelling,
            "fresh": self.updated is not None and monotonic() - self.updated < 15,
        }

    def finish(self, stage, message):
        self.stage, self.message = stage, message
        if stage == "done":
            self.verified = self.image["length"]


class Gateway:
    def __init__(self, access, mac, addr, etag, validate):
        self.access = access
        self.mac = mac.replace(":", "")
        self.addr = addr
        self.etag = etag
        self.validate = validate

    @asynccontextmanager
    async def verified(self, *, ota=False, command=False):
        access = self.access
        info = (await access.read(info_only=True)).info
        own = self.validate()
        if (
            not supports(info, "api")
            or not supports(info, "active")
            or not integer(info.get("can_addr"))
            or info["can_addr"] != own
            or info.get("etag") != self.etag
        ):
            raise StudioError("Изменился адрес или активная ревизия мастера. Обновите снимок.", 409)
        if command:
            if not supports(info, "can"):
                raise StudioError("Мастер не поддерживает CAN.", 409)
        elif not supports(info, "can_node") or (ota and not supports(info, "can_ota")):
            raise StudioError("Мастер не объявил нужную версию can_node или can_ota.", 409)
        row = access.row
        async with connection(
            access.network, row["ip"], row["port"], row["mac"], timeout=900 if ota else 150
        ) as (client, _):
            yield client

    async def request(self, client, path, body=None, *, upload=False):
        kwargs = {"auth": self.access.auth}
        if body is not None:
            kwargs.update(content=body, headers={"Content-Type": "application/octet-stream"})
        if upload:
            kwargs.update(
                content=UploadBody(body),
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(body)),
                },
                timeout=httpx.Timeout(8, write=60, read=900),
            )
        method = "GET" if body is None else "POST"
        async with self.access.network.request(client, method, path, **kwargs) as response:
            status = response.status_code
            if status == 401:
                raise LoginRejected("Мастер отклонил логин или пароль.", 403)
            if path == "/command/can":
                if status != 200:
                    raise MasterError(f"Мастер не принял can get (HTTP {status}).", 409)
                return
            raw = bytearray()
            async for chunk in response.aiter_raw():
                if len(raw) + len(chunk) > 8192:
                    raise InvalidReply("Превышен размер ответа мастера.", 502)
                raw.extend(chunk)
            try:
                data = decode(raw.decode("utf-8"))
            except (UnicodeError, StudioError):
                if status == 200:
                    raise InvalidReply("Повреждён ответ мастера.", 502) from None
                data = {}
            if status != 200:
                code = data.get("error")
                detail = ERRORS.get(code, "") if isinstance(code, str) else ""
                raise MasterError(f"CAN HTTP {status}. {detail}", status if status >= 400 else 502)
            return data

    async def refresh_config(self):
        async with self.verified(command=True) as client:
            await self.request(client, "/command/can", f"get {self.addr}\n".encode())

    async def node(self, client):
        node = await self.request(client, "/api/v1/can/node/" + self.mac)
        expected = {
            "id": self.addr,
            "target": 1,
            "layout": 1,
            "base": lhfw.BASE,
            "page_size": lhfw.PAGE,
        }
        capacity = node.get("max")
        image, fw = node.get("image_id"), node.get("fw")
        if (
            node.get("mac") != self.mac
            or node.get("mode") not in ("app", "boot", "recovery")
            or any(not integer(node.get(k), v, v) for k, v in expected.items())
            or not integer(capacity, lhfw.CAPACITY, lhfw.MAX_CAPACITY)
            or capacity % lhfw.PAGE
            or not integer(node.get("boot"), 1, 65535)
            or type(node.get("confirmed")) is not bool
            or (node.get("reason") is not None and not isinstance(node["reason"], str))
            or "fw" not in node
            or "image_id" not in node
            or not (
                (image is None and fw is None and not node["confirmed"])
                or (
                    isinstance(image, str)
                    and re.fullmatch("[0-9a-f]{64}", image)
                    and isinstance(fw, str)
                    and re.fullmatch("[ -~]{1,35}", fw)
                )
            )
        ):
            raise StudioError("Не совпадают MAC, CAN ID, профиль или разметка LightSpot.", 409)
        return {
            key: node.get(key)
            for key in (*expected, "mac", "mode", "boot", "fw", "image_id", "confirmed", "reason")
        } | {"max": capacity}

    async def inspect(self):
        async with self.verified() as client:
            return await self.node(client)

    async def authorize(self, client, job, operator, session, manifest=None):
        self.validate()
        suffix = f"{self.mac}/{job.job}"
        challenge = await self.request(client, "/api/v1/can/begin/" + suffix, session)
        nonce = challenge.get("nonce")
        if (
            challenge.get("job") != job.job
            or not integer(challenge.get("id"), self.addr, self.addr)
            or challenge.get("action") != ("install" if manifest else "enter")
            or not isinstance(nonce, str)
            or not re.fullmatch("[a-fA-F0-9]{16}", nonce)
        ):
            raise StudioError("Мастер не подтвердил задание, адрес или действие.", 409)
        signature = lhfw.proof(operator, self.mac, session, nonce, manifest or b"reboot ota")
        if not manifest:
            job.stage = "entering"
        try:
            reply = await self.request(client, "/api/v1/can/proof/" + suffix, signature)
        except MasterError as exc:
            if manifest or exc.status not in (503, 504):
                raise
            return  # A reboot may have lost its ACK. Inspect instead of replaying.
        if reply.get("stage") != ("pending_manifest" if manifest else "entering"):
            raise InvalidReply("Мастер не подтвердил авторизацию.", 502)

    async def install(self, job, blob, operator, current):
        sid = secrets.randbelow(65535) + 1
        try:
            async with self.verified(ota=True) as client:
                node = await self.node(client)
                if node["image_id"] != current:
                    raise StudioError("Образ узла изменился. Повторите проверку.", 409)
                if node["mode"] != "app":
                    if job.image["length"] > node["max"]:
                        raise StudioError("Образ больше слота приложения этого узла.", 409)
                    return await self.upload(client, job, blob, operator, sid)
                # An older application may report the old fixed capacity even
                # though the installed bootloader has a larger slot. Enter
                # boot first and check the slot reported by the bootloader.
                await self.authorize(client, job, operator, sid.to_bytes(2, "little"))
        except Unreachable:
            if job.stage != "entering":
                raise
        # Re-identify after reboot, including when the proof response was lost.
        async with self.verified(ota=True) as client:
            deadline = monotonic() + 25
            while monotonic() < deadline:
                await asyncio.sleep(0.5)
                try:
                    node = await self.node(client)
                except MasterError as exc:
                    if exc.status not in (409, 503, 504):
                        raise
                    continue
                if node["mode"] != "app":
                    if job.image["length"] > node["max"]:
                        raise StudioError("Образ больше слота приложения этого узла.", 409)
                    next_sid = (sid + secrets.randbelow(65534)) % 65535 + 1
                    return await self.upload(client, job, blob, operator, next_sid)
            raise StudioError("Переход в загрузчик не подтверждён.", 504)

    async def upload(self, client, job, blob, operator, sid):
        job.stage, job.reported, job.updated = "manifest", "", None
        await self.authorize(client, job, operator, sid.to_bytes(2, "little"), blob[:160])
        path = f"/api/v1/can/ota/{self.mac}/{job.job}"
        result = await self.request(client, path, blob, upload=True)
        if (
            result.get("job") != job.job
            or result.get("stage") != "done"
            or result.get("mac") != self.mac
            or not integer(result.get("id"), self.addr, self.addr)
            or result.get("image_id") != job.image["image_id"]
            or not integer(result.get("verified_bytes"), job.image["length"], job.image["length"])
        ):
            raise InvalidReply("Итоговый ответ не подтверждает установку.", 502)

    async def run(self, job, blob, operator, current):
        try:
            await self.install(job, blob, operator, current)
        except asyncio.CancelledError:
            reason = "Передача остановлена."
        except StudioError as exc:
            if job.stage == "checking" or not isinstance(
                exc, (Unreachable, InvalidReply, MasterError)
            ):
                job.finish("failed", exc.message)
                return
            if isinstance(exc, MasterError) and exc.status < 500:
                job.finish("failed", exc.message)
                return
            reason = exc.message
        else:
            job.finish("done", "Установка подтверждена мастером.")
            return
        job.stage = "rechecking"
        deadline = monotonic() + 35
        node = None
        while monotonic() < deadline:
            try:
                async with asyncio.timeout(max(1, deadline - monotonic())):
                    node = await self.inspect()
                break
            except MasterError as exc:
                if exc.status not in (409, 503, 504):
                    break
            except (Unreachable, TimeoutError):
                pass
            except StudioError:
                break
            await asyncio.sleep(0.5)
        if node is None:
            job.finish("unknown", reason + " Исход неизвестен. Проверьте узел перед повтором.")
            return
        if (
            node["mode"] == "app"
            and node["confirmed"]
            and node["image_id"] == job.image["image_id"]
        ):
            job.finish("done", "Запуск выбранного образа подтверждён по MAC и SHA-256.")
        elif node["mode"] in ("boot", "recovery"):
            job.finish(
                "recovery", reason + " Узел в загрузчике. Повторите установку с начала файла."
            )
        else:
            job.finish(
                "cancelled" if job.cancelling else "unknown",
                reason + " Запуск выбранного образа не подтверждён.",
            )
