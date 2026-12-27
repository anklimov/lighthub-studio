import asyncio
import json
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import httpx

from . import StudioError
from .channels import DEFAULTS, driver
from .network import valid_mac

FACTORY_AUTH = ("arduino", "password")


class ReadingChanged(StudioError):
    """Provisioning or boot was still in progress at the time of capture."""


class LoginRejected(StudioError):
    """The identified controller explicitly returned HTTP 401."""


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise StudioError("В JSON повторяются ключи. Импорт остановлен.")
    return result


def decode(raw):
    try:
        value = json.loads(raw, object_pairs_hook=unique)
        if isinstance(value, dict):
            json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
            return value
    except (ValueError, RecursionError):
        pass
    raise StudioError("Контроллер вернул повреждённый или неподдерживаемый JSON.")


def channels(config, info):
    brokers = config.get("mqtt")
    topics = config.get("topics", {})
    if not isinstance(brokers, list) or not brokers or not isinstance(topics, dict):
        return []
    primary = brokers[0] if isinstance(brokers[0], list) else brokers
    if len(primary) < 2:
        return []
    device = primary[0]
    root = topics.get("root", "myhome")
    out = topics.get("out", "s_out")
    broadcast = topics.get("bcst", "in")

    def segment(value):
        return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", value)

    if not all(map(segment, (device, root, out, broadcast))) or len({device, out, broadcast}) != 3:
        return []
    prefix = f"{root}/{device}"
    if len(prefix + "/$state") >= 32:
        return []
    result = []
    build = info.get("build", {})
    if not isinstance(build, dict) or not isinstance(build.get("protected", []), list):
        return []
    protected = build.get("protected", [])
    for key, item in config.get("items", {}).items():
        if not segment(key) or not isinstance(item, list) or not item:
            continue
        typ = driver(item)
        if type(typ) is not int:
            continue
        pin = item[1] if typ in (3, 6) and len(item) > 1 and type(item[1]) is int else None
        if typ == 6 and (
            not pin
            or abs(pin) in protected
            or abs(pin) == info.get("cs")
            or abs(pin) > (78 if info["mpu"] == "due" else 255)
        ):
            continue
        command = f"{prefix}/{key}"
        state = f"{root}/{out}/{key}"
        if max(len(command), len(state + "/cmd")) >= 64:
            continue
        result.append(
            {
                "key": key,
                "pin": pin,
                "type": typ,
                "template": DEFAULTS[typ] if 0 <= typ < len(DEFAULTS) else "sensor",
                "broadcast": broadcast,
                "command": command,
                "state": state,
                "availability": prefix + "/$state",
                "identity": prefix + "/$info",
            }
        )
    return result


def relays(config, info):
    return [
        c for c in channels(config, info) if c["type"] == 6 and config["items"][c["key"]][0] == 6
    ]


@dataclass
class Snapshot:
    info: dict
    flash: bytes | None
    ram: bytes | None

    def summary(self):
        flash = decode(self.flash) if self.flash is not None else {}
        ram = decode(self.ram) if self.ram is not None else {}
        for config in (flash, ram):
            if not isinstance(config.get("items", {}), dict) or not isinstance(
                config.get("in", {}), (dict, list)
            ):
                raise StudioError("Неизвестный формат items или in.")
        info = self.info
        active = ram.get("items", {})
        saved = flash.get("items", {})
        channels = relays(ram, info) if "items" in ram else []
        return {
            **{
                k: info.get(k)
                for k in ("mac", "mpu", "fw", "etag", "saved_etag", "stored", "active")
            },
            "flash_size": len(self.flash or b""),
            "ram_size": len(self.ram or b""),
            "items": len(active),
            "inputs": len(ram.get("in", {})),
            "relays": channels,
            "different": sum(
                active.get(k) != saved.get(k) or (k in saved) != (k in active)
                for k in active.keys() | saved.keys()
            )
            if self.flash and self.ram
            else None,
        }


@asynccontextmanager
async def connection(network, ip, port, mac):
    ip = await network.manual(ip)
    try:
        local = network.route(ip)
    except StudioError:
        local = None
    transport = httpx.AsyncHTTPTransport(local_address=local, trust_env=False)
    try:
        async with (
            asyncio.timeout(150),
            httpx.AsyncClient(
                base_url=f"http://{ip}:{port}",
                transport=transport,
                timeout=8,
                headers={"Accept-Encoding": "identity", "Connection": "close"},
                trust_env=False,
            ) as client,
        ):
            # Never follow the public PWA redirect or send credentials to it.
            async with client.stream("GET", "/") as response:
                try:
                    query = parse_qs(urlsplit(response.headers.get("location", "")).query)
                except ValueError:
                    query = {}
                actual = query.get("mac", [""])[0].upper()
                # Some Due builds return a bare 301 after loading a large file.
                # Require a fresh identity on the same endpoint before Basic Auth.
                if (
                    mac
                    and response.status_code == 301
                    and not response.headers.get("location")
                    and local
                ):
                    try:
                        matches = [
                            d for d in await network.scan() if d["ip"] == ip and d["port"] == port
                        ]
                    except OSError:
                        matches = []
                    if len(matches) == 1:
                        actual = matches[0]["mac"]
                if response.status_code != 301 or not valid_mac(actual):
                    raise ReadingChanged("Не найден ответ LightHub. Проверьте адрес и порт.")
                if mac and actual != mac:
                    raise StudioError("По этому адресу другой MAC. Сверьте устройство.", 409)
                name = query.get("name", ["LightHub"])[0][:63]
            yield client, {"mac": actual, "ip": ip, "port": port, "name": name}
    except (TimeoutError, httpx.HTTPError, OSError):
        raise StudioError(
            "Нет ответа от платы. Проверьте питание, адрес и интерфейс.", 502
        ) from None


async def capture(network, ip, port, mac, auth):
    async with connection(network, ip, port, mac) as (client, _):

        async def read(path, limit=262144):
            async with client.stream("GET", path, auth=auth) as response:
                if response.status_code == 401:
                    raise LoginRejected("Плата отклонила логин или пароль.", 403)
                if response.status_code != 200:
                    raise StudioError(
                        f"Контроллер: {path} → HTTP {response.status_code}. Нужна прошивка API v1.",
                        502,
                    )
                data = bytearray()
                async for chunk in response.aiter_raw():
                    if len(data) + len(chunk) > limit:
                        raise StudioError("Превышен размер ответа контроллера.")
                    data.extend(chunk)
                return bytes(data)

        async def info():
            v = decode(await read("/api/v1/info", 16384))
            if (
                v.get("api") != 1
                or v.get("mac") != mac
                or not isinstance(v.get("mpu"), str)
                or not isinstance(v.get("fw"), str)
                or any(
                    v.get(k) is not None and not isinstance(v[k], str)
                    for k in ("etag", "saved_etag")
                )
                or v.get("active") not in (0, 1)
                or v.get("stored") not in ("absent", "present", "invalid", "unknown")
            ):
                raise StudioError("Не удалось подтвердить MAC и версию API.", 409)
            if v.get("busy") != 0:
                raise ReadingChanged("Контроллер занят. Повторите чтение позже.", 409)
            return v

        before = await info()
        flash = await read("/config.json") if before["stored"] == "present" else None
        ram = await read("/ram/") if before["active"] else None
        if before != await info():
            raise ReadingChanged("Во время чтения изменилась конфигурация. Повторите импорт.", 409)
        return Snapshot(before, flash, ram)


async def reconnect(network, ip, port, mac, auth, *, attempts=12):
    """Only during re-adoption: retry a busy boot, or use factory login after a 401."""
    deadline = asyncio.get_running_loop().time() + 40
    for attempt in range(attempts):
        try:
            return await capture(network, ip, port, mac, auth), auth
        except LoginRejected:
            if auth == FACTORY_AUTH or attempt == attempts - 1:
                raise
            auth = FACTORY_AUTH
        except StudioError as exc:
            if (
                (not isinstance(exc, ReadingChanged) and exc.status != 502)
                or attempt == attempts - 1
                or asyncio.get_running_loop().time() >= deadline
            ):
                raise
            await asyncio.sleep(2)
