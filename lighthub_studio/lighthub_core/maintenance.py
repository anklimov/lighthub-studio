"""Named controller operations. Never replay a write with an uncertain result."""

import asyncio
import re
import struct
from urllib.parse import urlsplit

import httpx

from . import StudioError
from .controller import (
    LoginRejected,
    ReadingChanged,
    connection,
    decode,
    log_levels,
)
from .document import TOKEN
from .network import valid_mac
from .projects import BOARDS, check_baseline, hardware_from_info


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


async def send(network, row, auth, path, body=b""):
    async with (
        connection(network, row["ip"], row["port"], row["mac"]) as (client, _),
        network.request(client, "POST", path, auth=auth, content=body, timeout=100) as response,
    ):
        if response.status_code == 401:
            raise LoginRejected(f"{path}: контроллер отклонил доступ.", 403)
        if response.status_code != 200:
            raise StudioError(
                f"{path}: HTTP {response.status_code}. Проверьте состояние платы.", 502
            )


async def maintain(
    store, projects, access, ha, request, image=None, before_push=None, before_load=None
):
    row = access.row
    device = row["id"]
    action = request.action
    if row["latest"] != request.snapshot:
        raise StudioError("Обновите карточку контроллера.", 409)
    last = store.snapshot(device)
    original = access.auth
    # A missing-item confirmation may resubmit the operation. Defer a costly
    # backup until project validation has passed, including on the first attempt.
    deferred = request.backup and request.include_ram and action in ("push", "deploy")
    metadata_only = deferred or (not request.backup and action != "pwd")
    before = await access.read(
        attempts=3, info_only=metadata_only, include_ram=not metadata_only and request.include_ram
    )
    if any(last.info.get(k) != before.info.get(k) for k in ("fw", "etag", "saved_etag")) and not (
        access.default and original != access.auth and action in ("deploy", "push", "otapwd")
    ):
        raise StudioError(
            "Состояние платы изменилось. Обновите карточку и повторите операцию.", 409
        )
    info = before.info
    data = b""
    path = "/command/" + action
    tag = None
    if action == "log":
        if request.serial is None or request.udp is None:
            raise StudioError("Укажите уровни Serial и UDP (0–9).")
        data = f"{request.serial} {request.udp}\n".encode()
    elif action == "pwd":
        password = ha.mqtt_password(before)
        if not password:
            raise StudioError("Нет совместимых реквизитов MQTT в HA.")
        data = (password + "\n").encode()
    elif action == "otapwd":
        if request.use_site:
            if not access.site:
                raise StudioError("Задайте пароль сайта в настройках Studio.")
            if access.site[0] != access.auth[0]:
                raise StudioError(
                    "Логин HTTP/OTA задан в прошивке. Логин сайта не совпадает с логином платы.",
                    409,
                )
            if access.site == access.auth:
                store.set_credentials(device, access.auth)
                return "Доступ сайта уже действует."
            password = access.site[1]
        else:
            password = request.new_password.get_secret_value()
        if not re.fullmatch(r"[!-~]{8,15}", password) or password == access.auth[1]:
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
        if info["stored"] != "present":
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
            version = projects.read(request.project, request.revision)
            board = version["board"]
            if board and info["mpu"] not in BOARDS["profiles"][board]["mpu"]:
                raise StudioError("Шаблон проекта не подходит для MPU контроллера.", 409)
            check_baseline(
                doc, board, hardware_from_info(info), request.confirmed, version["can_boards"]
            )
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
    elif action not in ("reboot", "clear"):
        raise StudioError("Неизвестная команда.")

    def update(snap, archive=False):
        store.save(
            snap,
            row["name"],
            row["ip"],
            row["port"],
            access.auth if row["auth"] or action == "otapwd" and not archive else None,
            archive=archive,
            before=action if archive else None,
            target=tag,
        )

    async def write(path, body=b"", expected=info):
        try:
            await send(access.network, row, access.auth, path, body)
        except LoginRejected:
            # Only an explicit 401 proves that the board did not execute this POST.
            if access.default:
                raise
            access.auth = access.factory
            access.verified = False
            fresh = await access.read(info_only=True)
            if not access.default or any(
                fresh.info.get(k) != expected.get(k) for k in ("fw", "etag", "saved_etag")
            ):
                raise StudioError("Доступ или ревизия изменились. Обновите карточку.", 409)
            if action == "otapwd":
                raise StudioError(
                    "Доступ сброшен. Повторите смену пароля с заводским доступом.", 409
                )
            await send(access.network, row, access.auth, path, body)

    if deferred:
        before = await access.read(attempts=3, include_ram=request.include_ram)
        if before.info != info:
            raise ReadingChanged("Состояние изменилось перед записью. Обновите карточку.", 409)
    if action in ("push", "deploy") and before_push:
        await before_push(info, doc)
        project = projects.row(request.project)
        if project["revision" if action == "deploy" else "baseline"] != request.revision:
            raise StudioError("Проект изменился перед записью. Откройте актуальную версию.", 409)
    if request.backup:
        update(before, True)
    if action == "otapwd":
        # ArduinoOTA caches Basic Auth at startup. Keep both until login succeeds.
        with store.db:
            store.db.execute(
                "INSERT INTO pending_access VALUES(?,?)",
                (device, store.seal(device + ":pending", (access.auth[0], password))),
            )
    try:
        await write(path, data)
    except StudioError as exc:
        if action == "otapwd" and exc.status in (403, 409):
            store.set_credentials(device, original if row["auth"] else None)
        raise
    if action == "pwd":
        return "Плата приняла команду pwd. Переподключение MQTT — после перезапуска."
    if action == "clear":
        # clear erases system settings, but does not stop the running configuration.
        try:
            after = await access.read(info_only=True, attempts=3)
        except StudioError as exc:
            raise StudioError(
                f"Плата приняла clear, результат не подтверждён. Проверьте адрес и доступ. {exc.message}",
                exc.status,
            ) from None
        if after.info["stored"] != "absent":
            raise StudioError("Плата приняла clear, но отсутствие Flash не подтверждено.", 409)
        update(after)
        return "Flash очищена. Перезапуск не выполнялся. После перезапуска проверьте адрес и заводской доступ."
    if action == "log":
        after = await access.read(info_only=True, attempts=3, levels=True)
        actual = log_levels(after.info)
        if not actual:
            return "Плата приняла log. Эта прошивка не сообщает уровни, проверить результат нельзя."
        if any(
            after.info.get(k) != info.get(k)
            for k in ("fw", "etag", "saved_etag", "active", "stored")
        ):
            raise StudioError(
                "Конфигурация изменилась во время настройки журнала. Обновите карточку.", 409
            )
        legacy = after.info["log"].get("legacy")
        if not legacy:
            # A log-only request did not replace either document.
            current = before if request.backup else last
            current.info = after.info
            update(current)
        levels = f"Serial: {actual['serial']} · UDP: {actual['udp']}."
        if (actual["serial"], actual["udp"]) != (request.serial, request.udp):
            raise StudioError("Плата вернула другие уровни. " + levels, 409)
        return ("Проверены сохранённые уровни. " if legacy else "Уровни проверены. ") + levels
    if action == "otapwd":
        await write("/command/reboot")
        access.auth = store.pending(device)
        access.verified = False
    if action in ("push", "deploy", "restore"):
        try:
            written = await access.read(attempts=3)
        except StudioError as exc:
            raise StudioError(
                f"Файл отправлен, запись во Flash не подтверждена. load не запущен. {exc.message}",
                exc.status,
            ) from None
        if (
            written.flash != data
            or written.info.get("saved_etag") != tag
            or written.info.get("get") != 0
        ):
            raise StudioError(
                "Flash или ревизия не совпали. load не запущен. Обновите карточку контроллера.",
                409,
            )
        update(written)
        if not request.apply:
            return f"Flash: записано и проверено {len(data)} Б · {tag}. Команда load не отправлялась. Активная ревизия: {written.info.get('etag') or 'нет'}."
        try:
            if before_load:
                before_load()
            await write("/command/load", expected=written.info)
        except StudioError as exc:
            raise StudioError(
                f"Flash проверена · {tag}. Применение не подтверждено: {exc.message}",
                exc.status,
            ) from None
    restart = action in ("otapwd", "reboot", "firmware")
    known = written if action in ("push", "deploy", "restore") else before

    async def finish(after):
        # Poll only /info. Reuse the just verified Flash for load;
        # after a pull or reboot read the final file once, not on every poll.
        if after.info["stored"] == "present":
            saved = after.info.get("saved_etag")
            if (
                not restart
                and action != "get"
                and known.flash
                and saved
                and saved == known.info.get("saved_etag")
            ):
                after.flash = known.flash
            else:
                current = await access.read(attempts=3)
                if current.info != after.info:
                    raise ReadingChanged(
                        "Состояние изменилось после проверки. Обновите карточку.", 409
                    )
                after = current
        update(after)

    # Due may temporarily stop serving the MAC redirect after load.
    # Retry only verification reads; never repeat the write or load.
    deadline = asyncio.get_running_loop().time() + 48
    await asyncio.sleep(4 if restart else 2.5)
    for i in range(16):
        if asyncio.get_running_loop().time() >= deadline:
            break
        try:
            after = await access.read(info_only=True)
        except StudioError as exc:
            if not isinstance(exc, ReadingChanged) and exc.status not in (502, 403):
                raise
            if exc.status == 403 and not restart:
                raise
        else:
            v = after.info
            if v.get("mpu") != info["mpu"]:
                raise StudioError("MPU не совпадает.", 409)
            if action in ("load", "deploy", "push", "restore") and v["stored"] == "invalid":
                update(after)
                offset = v.get("parse_offset")
                where = f" Разбор остановился после {offset} Б." if type(offset) is int else ""
                raise StudioError(
                    f"Контроллер не смог загрузить Flash · {tag or 'без ETag'}.{where} "
                    "Проверьте JSON и объём памяти. Можно восстановить предыдущий снимок.",
                    409,
                )
            if action == "otapwd":
                if access.auth != store.pending(device):
                    access.auth = store.pending(device)
                    access.verified = False
                    await asyncio.sleep(2)
                    continue
                store.set_credentials(device, access.auth)
                await finish(after)
                return "Новый HTTP-пароль проверен и сохранён."
            if restart:
                await finish(after)
                if action == "firmware":
                    store.set_credentials(device, access.auth if row["auth"] else None)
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
                await finish(after)
                if action in ("push", "deploy", "restore"):
                    return f"Flash: записано и проверено {len(data)} Б. Применено в RAM · {tag}."
                if action == "get" and v.get("etag") == info.get("etag"):
                    return "Запрос отправлен. Ревизия не изменилась; проверьте журнал портала."
                return f"Активная конфигурация: {v.get('etag') or 'без ETag'}."
        await asyncio.sleep(2.5)
    if action in ("push", "deploy", "restore"):
        raise StudioError(
            f"Flash проверена · {tag}. После load активная ревизия не подтверждена. Проверьте состояние платы.",
            502,
        )
    raise StudioError(
        "Команда отправлена, результат не подтверждён. Проверьте доступ и снимки.", 502
    )
