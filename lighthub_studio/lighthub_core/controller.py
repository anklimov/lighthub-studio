import asyncio
import json
import re
import zlib
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import httpx

from . import StudioError
from .channels import DEFAULTS, TYPES, driver
from .network import valid_mac

FACTORY_AUTH = ("arduino", "password")


class ReadingChanged(StudioError):
    """Provisioning or boot was still in progress at the time of capture."""


class LoginRejected(StudioError):
    """The identified controller explicitly returned HTTP 401."""


class Unreachable(StudioError):
    """Transport did not respond."""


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


def segment(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", value)


def mqtt_profile(config):
    brokers = config.get("mqtt")
    topics = config.get("topics", {})
    if not isinstance(brokers, list) or not brokers or not isinstance(topics, dict):
        return None
    primary = brokers[0] if isinstance(brokers[0], list) else brokers
    if len(primary) < 2:
        return None
    device = primary[0]
    root = topics.get("root", "myhome")
    out = topics.get("out", "s_out")
    broadcast = topics.get("bcst", "in")

    if not all(map(segment, (device, root, out, broadcast))) or len({device, out, broadcast}) != 3:
        return None
    prefix = f"{root}/{device}"
    if len(prefix + "/$state") >= 32:
        return None
    return prefix, f"{root}/{out}", broadcast


MONITOR_TOPICS = ("info", "state", "can", "stats/uptime", "stats/freeheap", "stats/interval")
CAN_FIELDS = ("can", "can_addr", "can_events", "can_node", "can_ota")


def monitor_profiles(config):
    """Include fallback broker names; keep credentials out of the routing table."""
    mqtt = config.get("mqtt")
    if not isinstance(mqtt, list) or not mqtt:
        return ()
    profiles = mqtt if isinstance(mqtt[0], list) else [mqtt]
    return tuple(
        (profile[0], entry[1], entry[2] if len(entry) > 2 else 1883)
        for entry in profiles
        if isinstance(entry, list)
        and len(entry) >= 2
        and isinstance(entry[1], str)
        and (profile := mqtt_profile({"mqtt": entry, "topics": config.get("topics", {})}))
    )


def emit_topics(value, topics, out):
    if isinstance(value, list):
        for child in value:
            yield from emit_topics(child, topics, out)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k == "emit" and isinstance(v, str) and v:
                # LightHub executeCommand: only a bare emit is relative to T_OUT.
                def expand(m):
                    alias = topics.get(m[1])
                    return alias if isinstance(alias, str) else m[0]

                full = re.sub(r"\$\{([^}]+)\}", expand, v)
                if "${" not in full and not re.search(r"[+#\x00-\x1f]", full):
                    yield full if "/" in full else f"{out}/{v}"
            elif not k.startswith("@"):
                yield from emit_topics(v, topics, out)


def _channel_list(
    config, info, command_prefix, out, broadcast, availability, identity, *, protect=True, topics=None
):
    build = info.get("build", {})
    if not isinstance(build, dict) or not isinstance(build.get("protected", []), list):
        return []
    protected = build.get("protected", []) if protect else []
    topics = topics if isinstance(topics, dict) else config.get("topics", {})
    items = config.get("items", {})
    if not isinstance(items, dict):
        return []
    result = []
    for key, item in items.items():
        if not segment(key) or not isinstance(item, list) or not item:
            continue
        typ = driver(item)
        if type(typ) is not int:
            continue
        pin = item[1] if typ in (3, 6) and len(item) > 1 and type(item[1]) is int else None
        if typ == 6 and (
            not pin
            or abs(pin) in protected
            or (protect and abs(pin) == info.get("cs"))
            or abs(pin) > (78 if protect and info.get("mpu") == "due" else 255)
        ):
            continue
        command = f"{command_prefix}/{key}"
        state = f"{out}/{key}"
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
                "emits": list(dict.fromkeys(emit_topics(item[1], topics, out)))
                if len(item) > 1
                else [],
                "availability": availability,
                "identity": identity,
            }
        )
    return result


def channels(config, info):
    profile = mqtt_profile(config)
    if not profile:
        return []
    prefix, out, broadcast = profile
    return _channel_list(
        config,
        info,
        prefix,
        out,
        broadcast,
        prefix + "/$state",
        prefix + "/$info",
    )


def _can_key(value):
    if not isinstance(value, str):
        return None
    raw = value.replace(":", "").replace("-", "").upper()
    if not re.fullmatch(r"[0-9A-F]{12}", raw):
        return None
    return ":".join(raw[i : i + 2] for i in range(0, 12, 2))


def _can_item_ids(items):
    """Only [[driver, item_id], ...] supplies a remote address to Item::remoteCtrl."""
    if not isinstance(items, dict):
        return {}
    addresses = {}
    for key, spec in items.items():
        if not isinstance(spec, list) or not spec or not isinstance(spec[0], list):
            continue
        header = spec[0]
        if len(header) >= 2 and type(header[1]) is int and 1 <= header[1] <= 1023:
            addresses[key] = header[1]
    counts = Counter(addresses.values())
    return {k: v for k, v in addresses.items() if counts[v] == 1}


def node_channels(config, info):
    """Channels of active CAN nodes, routed through the master MQTT gateway."""
    profile = mqtt_profile(config)
    if not profile:
        return {}
    prefix, out, broadcast = profile
    topics = config.get("topics")
    root = topics.get("root", "myhome") if isinstance(topics, dict) else "myhome"
    master_name = prefix.split("/", 1)[1].lower() if "/" in prefix else ""
    can = config.get("can")
    conf = can.get("conf") if isinstance(can, dict) else None
    if not isinstance(conf, dict):
        return {}
    result = {}
    names = set()
    for original, child in conf.items():
        if not isinstance(child, dict):
            continue
        mac = _can_key(original)
        opts = child.get("can")
        if not mac or mac in result or not isinstance(opts, dict):
            continue
        name, addr = opts.get("name"), opts.get("addr")
        if (
            not isinstance(name, str)
            or not segment(name)
            or name.lower() == master_name
            or name.lower() in names
            or type(addr) is not int
            or not 1 <= addr <= 255
        ):
            continue
        names.add(name.lower())
        # Remote nodes have no master's protected pins/CS/MPU limits.
        remote_info = {"mpu": "stm32", "cs": None, "build": {"protected": []}}
        channels_list = _channel_list(
            child,
            remote_info,
            f"{root}/{name}",
            out,
            broadcast,
            prefix + "/$state",
            prefix + "/$info",
            protect=False,
            topics=topics if isinstance(topics, dict) else {},
        )
        node = {"mac": mac, "name": name, "addr": addr}
        addresses = _can_item_ids(child.get("items"))
        for channel in channels_list:
            item_key = channel["key"]
            if item_key in addresses:
                channel["can_item_id"] = addresses[item_key]
            channel["item"] = item_key
            channel["key"] = f"{name}/{item_key}"
            channel["node"] = node
        result[mac] = channels_list
    return result


def all_channels(config, info):
    result = channels(config, info)
    for channels_list in node_channels(config, info).values():
        result.extend(channels_list)
    return result


def relays(config, info):
    return [
        c for c in channels(config, info) if c["type"] == 6 and config["items"][c["key"]][0] == 6
    ]


def fingerprints(flash, ram):
    # ETags identify the source. These checksums describe the actual bytes read.
    return {
        key: f"{zlib.crc32(raw):08x}" if raw is not None else None
        for key, raw in (("flash_crc32", flash), ("ram_crc32", ram))
    }


def channel_counts(ram):
    counts = Counter(driver(spec) for spec in ram.get("items", {}).values())
    return {
        (
            TYPES[t]
            if t is not None and 0 <= t < len(TYPES)
            else f"#{t}"
            if t is not None
            else "JSON"
        ): n
        for t, n in counts.most_common()
    }


def log_levels(info):
    log = info.get("log")
    if not isinstance(log, dict):
        return None
    if not all(type(log.get(k)) is int and 0 <= log[k] <= 9 for k in ("serial", "udp")):
        return None
    return {
        k: log[k] for k in ("serial", "udp", "ready", "paused") if k in log and type(log[k]) is int
    }


@dataclass
class Snapshot:
    info: dict
    flash: bytes | None
    ram: bytes | None

    @property
    def source(self):
        if self.ram is not None:
            return "ram"
        # Matching revisions identify the source of the active configuration,
        # not the current runtime values. Never synthesize a RAM dump or CRC.
        if (
            self.flash is not None
            and self.info.get("stored") == "present"
            and self.info.get("active")
            and self.info.get("etag")
            and self.info["etag"] == self.info.get("saved_etag")
        ):
            return "flash"
        return None

    def active_config(self):
        raw = self.ram if self.ram is not None else self.flash if self.source == "flash" else None
        return decode(raw) if raw is not None else {}

    def summary(self):
        flash = decode(self.flash) if self.flash is not None else {}
        ram = decode(self.ram) if self.ram is not None else {}
        for config in (flash, ram):
            if not isinstance(config.get("items", {}), dict) or not isinstance(
                config.get("in", {}), (dict, list)
            ):
                raise StudioError("Неизвестный формат items или in.")
        info = self.info
        config = flash if self.source == "flash" else ram
        active = config.get("items", {})
        saved = flash.get("items", {})
        channels = relays(config, info) if "items" in config else []
        return {
            **fingerprints(self.flash, self.ram),
            **{
                k: info.get(k)
                for k in ("mac", "mpu", "fw", "etag", "saved_etag", "stored", "active")
            },
            "flash_size": len(self.flash or b""),
            "ram_size": len(self.ram or b""),
            "source": self.source,
            "items": len(active),
            "inputs": len(config.get("in", {})),
            "relays": channels,
            "different": sum(
                active.get(k) != saved.get(k) or (k in saved) != (k in active)
                for k in active.keys() | saved.keys()
            )
            if self.flash and self.ram
            else None,
        }


@asynccontextmanager
async def connection(network, ip, port, mac, *, timeout=150):
    ip = await network.manual(ip)
    try:
        local = network.route(ip)
    except StudioError:
        local = None
    transport = httpx.AsyncHTTPTransport(local_address=local, trust_env=False)
    try:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(
                base_url=f"http://{ip}:{port}",
                transport=transport,
                timeout=8,
                headers={"Accept-Encoding": "identity", "Connection": "close"},
                trust_env=False,
            ) as client,
        ):
            # Never follow the public PWA redirect or send credentials to it.
            async with network.request(client, "GET", "/") as response:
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
        raise Unreachable(
            "Нет ответа от платы. Проверьте питание, адрес и интерфейс.", 502
        ) from None


async def capture(
    network,
    ip,
    port,
    mac,
    auth,
    *,
    info_only=False,
    levels=False,
    include_ram=False,
    verify_channel=None,
):
    async with connection(network, ip, port, mac) as (client, _):

        async def read(path, limit=262144):
            async with network.request(client, "GET", path, auth=auth) as response:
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
        if verify_channel is not None:
            config, expected = verify_channel
            key = expected["key"]
            if not before["active"]:
                raise StudioError("Канал недоступен. Обновите снимок.", 409)
            if expected.get("node"):
                # Remote node channels live in can.conf of the active tree.
                raw = await read("/ram/")
                try:
                    live = decode(raw.decode("utf-8-sig"))
                except (UnicodeError, StudioError):
                    raise StudioError("Не удалось прочитать канал контроллера.", 502) from None
                if next((c for c in all_channels(live, before) if c["key"] == key), None) != expected:
                    raise StudioError("Параметры канала изменились. Обновите снимок.", 409)
            else:
                # /ram/<name> serializes only one driver, unlike /ram/ (whole tree).
                if not segment(key) or key in (".", ".."):
                    raise StudioError("Канал недоступен. Обновите снимок.", 409)
                raw = await read("/ram/" + key)
                try:
                    item = json.loads(raw, object_pairs_hook=unique)
                except (ValueError, RecursionError):
                    raise StudioError("Не удалось прочитать канал контроллера.", 502) from None
                if not isinstance(item, list) or channels(
                    {**config, "items": {key: item}}, before
                ) != [expected]:
                    raise StudioError("Параметры канала изменились. Обновите снимок.", 409)
            if before != await info():
                raise ReadingChanged("При проверке канала изменилась конфигурация.", 409)
            return Snapshot(before, None, None)
        if info_only:
            if levels and "log" not in before:
                # Compatibility only for old API v1. Never keep or return the
                # credential area of LHC3. A generated MAC may be blank on disk.
                async with network.request(client, "GET", "/config.bin", auth=auth) as response:
                    if response.status_code == 401:
                        raise LoginRejected("Плата отклонила логин или пароль.", 403)
                    if response.status_code == 200:
                        async for header in response.aiter_raw(chunk_size=13):
                            if (
                                len(header) == 13
                                and header[:4] == b"LHC3"
                                and header[4:10] in (bytes.fromhex(mac), bytes(6), b"\xff" * 6)
                            ):
                                before["log"] = {
                                    "serial": header[12] & 15,
                                    "udp": header[12] >> 4,
                                    "legacy": 1,
                                }
                            break
            return Snapshot(before, None, None)
        flash = await read("/config.json") if before["stored"] == "present" else None
        ram = await read("/ram/") if include_ram and before["active"] else None
        if before != await info():
            raise ReadingChanged("Во время чтения изменилась конфигурация. Повторите импорт.", 409)
        return Snapshot(before, flash, ram)


class ControllerAccess:
    """Resolve access once per operation, including reconnects after a reset."""

    def __init__(self, network, row, options, auth=None, *, mpu=None, previous=None):
        self.network = network
        self.row = row
        self.mpu = mpu
        self.factory = (
            options.get("factory_username") or FACTORY_AUTH[0],
            options.get("factory_password") or FACTORY_AUTH[1],
        )
        self.site = (
            (options.get("site_username") or self.factory[0], options["site_password"])
            if options.get("site_password")
            else None
        )
        self.auth = auth or self.site or self.factory
        if any(
            ":" in a[0] or not a[0].isascii() or not a[1].isascii() or not a[0].isprintable()
            for a in (self.auth, self.factory, self.site)
            if a
        ):
            raise StudioError("Проверьте реквизиты HTTP/OTA. Нужен логин и пароль ASCII.")
        self.previous = previous
        self.verified = False

    @property
    def default(self):
        return self.verified and self.auth == self.factory

    async def read(
        self, *, info_only=False, attempts=1, levels=False, include_ram=False, verify_channel=None
    ):
        # A rejected login is the only reason to change credentials. Never try
        # another pair after a different MAC, malformed reply or transport error.
        candidates = list(
            dict.fromkeys(a for a in (self.auth, self.previous, self.site, self.factory) if a)
        )
        deadline = asyncio.get_running_loop().time() + 40
        for attempt in range(attempts):
            try:
                while candidates:
                    try:
                        snap = await capture(
                            self.network,
                            self.row["ip"],
                            self.row["port"],
                            self.row["mac"],
                            candidates[0],
                            info_only=info_only,
                            levels=levels,
                            include_ram=include_ram,
                            verify_channel=verify_channel,
                        )
                    except LoginRejected:
                        candidates.pop(0)
                        if not candidates:
                            self.verified = False
                            raise
                        continue
                    if self.mpu and snap.info["mpu"] != self.mpu:
                        raise StudioError("Устройство с этим MAC имеет другой MPU.", 409)
                    self.mpu = snap.info["mpu"]
                    self.auth = candidates[0]
                    self.verified = True
                    self.previous = None
                    return snap
            except StudioError as exc:
                if (
                    include_ram
                    or (not isinstance(exc, ReadingChanged) and exc.status != 502)
                    or attempt == attempts - 1
                    or asyncio.get_running_loop().time() >= deadline
                ):
                    raise
                await asyncio.sleep(2)
