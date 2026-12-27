"""Named controller operations. Read before writes, never retry writes automatically."""

import asyncio
import re
import struct
from urllib.parse import urlsplit

import httpx

from . import StudioError
from .controller import (
    FACTORY_AUTH,
    ReadingChanged,
    capture,
    connection,
    decode,
    reconnect,
)
from .document import TOKEN
from .network import valid_mac
from .projects import BOARDS, check_baseline


async def portal(base, mac):
    if not valid_mac(mac):
        raise StudioError("Неверный MAC.")
    filename = "-".join(re.findall("..", mac.lower())) + ".config.json"
    url = base.rstrip("/") + "/" + filename
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.query
            or parsed.fragment
        ):
            raise StudioError("Проверьте portal_url в настройках Studio.")
        async with (
            asyncio.timeout(18),
            httpx.AsyncClient(trust_env=False, timeout=10) as client,
        ):
            for attempt in range(2):
                async with client.stream(
                    "GET", url, headers={"Accept-Encoding": "identity"}
                ) as response:
                    upgrade = "https:" + url[5:]
                    if (
                        not attempt
                        and parsed.scheme == "http"
                        and response.is_redirect
                        and response.headers.get("location") == upgrade
                    ):
                        url = upgrade
                        continue
                    if response.status_code != 200:
                        raise StudioError(
                            f"Портал: {filename} → HTTP {response.status_code}. Проверьте portal_url.",
                            502,
                        )
                    buf = bytearray()
                    async for chunk in response.aiter_bytes(16384):
                        buf.extend(chunk)
                        if len(buf) > 262144:
                            raise StudioError("Ответ портала превышает 256 КиБ.")
                    text = buf.decode("utf-8-sig")
                    decode(text)
                    return text
    except (ValueError, httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError):
        raise StudioError(
            f"Не удалось прочитать {filename}. Проверьте адрес портала.", 502
        ) from None


def firmware_matches(mpu, image):
    if not 16384 <= len(image) <= 3 * 1024 * 1024:
        return False
    if mpu == "due":
        stack, start = struct.unpack_from("<II", image)
        return (
            stack == 0x20088000
            and 0x80000 < start < 0x80000 + len(image)
            and start % 2 == 1
            and len(image) <= 262144
        )
    if mpu in ("esp32", "esp32-c3", "esp32c3"):
        chip = 0 if mpu == "esp32" else 5
        return (
            image[0] == 0xE9
            and int.from_bytes(image[12:14], "little") == chip
            and image[32:36] == bytes.fromhex("3254cdab")
        )
    return False


def push_revision(raw):
    value = 2166136261
    for byte in raw:
        value = ((value ^ byte) * 16777619) & 0xFFFFFFFF
    return f"p-{value:08x}"


async def read_device(network, row, auth):
    return await capture(network, row["ip"], row["port"], row["mac"], auth)


async def send(network, row, auth, path, body=b""):
    async with (
        connection(network, row["ip"], row["port"], row["mac"]) as (client, _),
        client.stream("POST", path, auth=auth, content=body, timeout=100) as response,
    ):
        if response.status_code != 200:
            raise StudioError(
                f"{path}: HTTP {response.status_code}. Проверьте состояние платы.", 502
            )


async def maintain(store, projects, network, ha, row, auth, request, image=None):
    device = row["id"]
    action = request.action
    if row["latest"] != request.snapshot:
        raise StudioError("Обновите карточку контроллера.", 409)
    last = store.snapshot(device)
    before = await read_device(network, row, auth)
    if any(last.info.get(k) != before.info.get(k) for k in ("mpu", "fw", "etag", "saved_etag")):
        raise StudioError("Состояние платы изменилось. Сделайте новый снимок.", 409)
    info = before.info
    data = b""
    path = "/command/" + action
    tag = None
    if action == "log":
        data = f"{request.serial} {request.udp}\n".encode()
    elif action == "pwd":
        password = ha.mqtt_password(before)
        if not password:
            raise StudioError("Нет совместимых реквизитов MQTT в HA.")
        data = (password + "\n").encode()
    elif action == "otapwd":
        password = request.new_password.get_secret_value()
        if not re.fullmatch(r"[!-~]{8,15}", password) or password == auth[1]:
            raise StudioError("Нужен новый пароль: 8–15 знаков ASCII без пробелов.")
        if store.pending(device):
            raise StudioError("Сначала проверьте доступ после предыдущей смены пароля.")
        data = (password + "\n").encode()
    elif action == "get":
        if request.server:
            if not re.fullmatch(
                r"[\w.-]+(?::\d{1,5})?(?:/[\w./-]*)?", request.server, re.ASCII
            ) or request.server.upper() in ("ON", "OFF"):
                raise StudioError("Адрес: host[:port][/base], до 31 знака.")
            data = request.server.encode()
    elif action == "load":
        if not before.flash:
            raise StudioError("Нет сохранённого файла.")
        tag = info.get("saved_etag")
    elif action == "firmware":
        if not image or request.mpu != info["mpu"] or not firmware_matches(info["mpu"], image):
            raise StudioError("Нужен совместимый образ приложения .bin для Due или ESP32/C3.")
        path = "/sketch"
        data = image
    elif action in ("push", "deploy", "restore"):
        if action in ("push", "deploy"):
            project = projects.row(request.project)
            if action == "deploy":
                if (
                    project["device"] not in (device, None)
                    or project["revision"] != request.revision
                ):
                    raise StudioError("Проект изменился или привязан к другой плате.", 409)
            elif (
                project["device"] != device
                or not request.revision
                or project["baseline"] != request.revision
            ):
                raise StudioError("Выберите актуальный утверждённый эталон этого контроллера.", 409)
            raw = projects.artifact(request.project, request.revision)
            doc = decode(raw)
            board = projects.read(request.project, request.revision)["board"]
            if board and info["mpu"] not in BOARDS["profiles"][board]["mpu"]:
                raise StudioError("Шаблон проекта не подходит для MPU контроллера.", 409)
            check_baseline(doc, board, projects.hardware({"device": device}))
            data = "".join(TOKEN.findall(raw.decode())).encode()
        else:
            saved = store.db.execute(
                "SELECT flash FROM snapshot WHERE id=? AND device=?",
                (request.origin, device),
            ).fetchone()
            if not saved or not saved["flash"]:
                raise StudioError("Нет файла Flash в этом снимке.")
            data = store.open(request.origin + ":flash", saved["flash"])
            decode(data)
        if (
            not data.startswith(b"{")
            or not isinstance(info.get("max"), int)
            or len(data) > info["max"]
        ):
            raise StudioError(
                f"Файл {len(data)} Б не подходит для Push (лимит {info.get('max')} Б)."
            )
        path = "/config.json"
        tag = push_revision(data)
    elif action != "reboot":
        raise StudioError("Неизвестная команда.")

    def backup(snap):
        store.save(snap, row["name"], row["ip"], row["port"], auth if row["auth"] else None)

    backup(before)
    if action == "otapwd":
        # ArduinoOTA caches Basic Auth at startup. Keep both until login succeeds.
        with store.db:
            store.db.execute(
                "INSERT INTO pending_access VALUES(?,?)",
                (device, store.seal(device + ":pending", (auth[0], password))),
            )
    await send(network, row, auth, path, data)
    if action in ("pwd", "log"):
        return (
            "Плата приняла команду "
            + action
            + (". Переподключение MQTT — после перезапуска." if action == "pwd" else ".")
        )
    if action == "otapwd":
        await send(network, row, auth, "/command/reboot")
        auth = store.pending(device)
    if action in ("push", "deploy", "restore"):
        written = await read_device(network, row, auth)
        if (
            written.flash != data
            or written.info.get("saved_etag") != tag
            or written.info.get("get") != 0
        ):
            raise StudioError(
                "Flash или ревизия не совпали. load не запущен. Проверьте историю снимков.",
                409,
            )
        await send(network, row, auth, "/command/load")
    restart = action in ("otapwd", "reboot", "firmware")
    # Due may temporarily stop serving the MAC redirect after load.
    # Retry only verification reads; never repeat the write or load.
    deadline = asyncio.get_running_loop().time() + 48
    await asyncio.sleep(4 if restart else 2.5)
    for i in range(16):
        if asyncio.get_running_loop().time() >= deadline:
            break
        try:
            if action == "firmware":
                after, auth = await reconnect(
                    network, row["ip"], row["port"], row["mac"], auth, attempts=2
                )
            else:
                after = await read_device(network, row, auth)
        except StudioError as exc:
            if not isinstance(exc, ReadingChanged) and exc.status not in (502, 403):
                raise
            if exc.status == 403 and not restart:
                raise
        else:
            v = after.info
            if v.get("mpu") != info["mpu"]:
                raise StudioError("MPU не совпадает.", 409)
            if action == "otapwd":
                store.set_credentials(device, auth)
                store.save(after, row["name"], row["ip"], row["port"], auth)
                return "Новый HTTP-пароль проверен и сохранён."
            if restart:
                backup(after)
                if action == "firmware":
                    store.set_credentials(
                        device, auth if row["auth"] or auth == FACTORY_AUTH else None
                    )
                return f"Плата отвечает. Версия: {v['fw']}." + (
                    " Версия не изменилась."
                    if action == "firmware" and v["fw"] == info["fw"]
                    else ""
                )
            if (
                v.get("active")
                and (not tag or v.get("etag") == tag)
                and (action != "get" or v.get("etag") != info.get("etag") or i >= 3)
            ):
                backup(after)
                if action == "get" and v.get("etag") == info.get("etag"):
                    return "Запрос отправлен. Ревизия не изменилась; проверьте журнал портала."
                return f"Активная конфигурация: {v.get('etag') or 'без ETag'}."
        await asyncio.sleep(2.5)
    raise StudioError(
        "Команда отправлена, результат не подтверждён. Проверьте доступ и снимки.", 502
    )
