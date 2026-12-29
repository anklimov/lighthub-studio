"""LightSpot LHFW v1: validate the entire package before authorizing a reboot."""

import base64
import hashlib
import os
import re
import struct
import tempfile
import zlib

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from . import StudioError

BASE, CAPACITY, MAX_CAPACITY, PAGE = 0x08003400, 107520, 490496, 1024
MAX_FILE = 160 + MAX_CAPACITY + 4 * ((MAX_CAPACITY + PAGE - 1) // PAGE)
HEADER = struct.Struct("<4sBBHHHHHIII32s36s")
PROFILE = (b"LHFW", 1, 1, 160, 1, 1, 1, 1, BASE)
ECDSA = ec.ECDSA(hashes.SHA256())
PEM_LIMIT = 8192
KEYS = {"firmware": ("firmware.pub", False), "operator": ("operator.pem", True)}


def _parse(raw, operator):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if not raw or len(raw) > PEM_LIMIT:
        raise ValueError
    if operator:
        key = serialization.load_pem_private_key(raw, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError
    else:
        key = serialization.load_pem_public_key(raw)
        if not isinstance(key, ec.EllipticCurvePublicKey):
            raise ValueError
    if not isinstance(key.curve, ec.SECP256R1):
        raise TypeError
    return key


def fingerprint(key):
    if isinstance(key, ec.EllipticCurvePrivateKey):
        key = key.public_key()
    point = key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return hashlib.sha256(point[1:]).hexdigest()


def keys_status(directory):
    result = {"ready": False, "firmware": {}, "operator": {}, "error": None}
    loaded = {}
    for role, (name, operator) in KEYS.items():
        entry = {"present": False, "valid": False, "fingerprint": None}
        path = directory / name
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            pass
        except OSError:
            result["error"] = f"Не удалось прочитать can-ota/{name}."
        else:
            entry["present"] = True
            try:
                key = _parse(raw, operator)
            except (ValueError, TypeError, UnsupportedAlgorithm):
                result["error"] = f"Проверьте ключ P-256 can-ota/{name}."
            else:
                entry.update(valid=True, fingerprint=fingerprint(key))
                loaded[role] = key
        result[role] = entry
    if len(loaded) == 2:
        if loaded["firmware"].public_numbers() == loaded["operator"].public_key().public_numbers():
            result["error"] = "Ключи выпуска и оператора совпадают."
        else:
            result["ready"] = True
    return result


def _write(path, raw, mode):
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as file:
            file.write(raw)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def save_keys(directory, firmware=None, operator=None):
    if firmware is None and operator is None:
        raise StudioError("Выберите файл ключа.", 422)
    supplied = {"firmware": firmware, "operator": operator}
    parsed = {}
    for role, raw in supplied.items():
        if raw is None:
            continue
        try:
            parsed[role] = _parse(raw, KEYS[role][1])
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise StudioError(f"Проверьте ключ P-256 can-ota/{KEYS[role][0]}.", 422) from None
    current = {}
    for role, (_, is_operator) in KEYS.items():
        if role in parsed:
            current[role] = parsed[role]
            continue
        try:
            current[role] = load_key(directory, operator=is_operator)
        except StudioError:
            pass
    if (
        "firmware" in current
        and "operator" in current
        and current["firmware"].public_numbers()
        == current["operator"].public_key().public_numbers()
    ):
        raise StudioError("Для выпуска и авторизации нужны разные ключи.", 409)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for role, key in parsed.items():
            name, is_operator = KEYS[role]
            raw = (
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
                if is_operator
                else key.public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
            _write(directory / name, raw, 0o600 if is_operator else 0o644)
    except OSError:
        raise StudioError(
            "Не удалось записать ключи в can-ota. Проверьте доступ к каталогу конфигурации Studio.",
            500,
        ) from None
    return keys_status(directory)


def load_key(directory, *, operator=False):
    name = "operator.pem" if operator else "firmware.pub"
    try:
        raw = (directory / name).read_bytes()
        return _parse(raw, operator)
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
        pass
    raise StudioError(f"Проверьте ключ P-256 can-ota/{name} на сервере Studio.", 409)


def package(encoded, directory):
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise StudioError("Неверная кодировка файла LHFW.") from None
    if not 172 <= len(blob) <= MAX_FILE:
        raise StudioError("Неверный размер файла LHFW.")
    fields = HEADER.unpack_from(blob)
    size, page, digest, name = fields[9:]
    if fields[:9] != PROFILE or page != PAGE or not re.fullmatch(rb"[ -~]{1,35}\0+", name):
        raise StudioError("Требуется подписанный LHFW v1 для LightSpot F103RB, разметка 1, ключ 1.")
    if not 8 <= size <= MAX_CAPACITY or len(blob) != 160 + size + 4 * ((size + PAGE - 1) // PAGE):
        raise StudioError("Размер LHFW не совпадает с манифестом или слотом приложения.")
    sha = hashlib.sha256()
    for pos in range(160, len(blob), PAGE + 4):
        data = blob[pos + 4 : pos + 4 + PAGE]
        if zlib.crc32(data) != struct.unpack_from("<I", blob, pos)[0]:
            raise StudioError("Не совпадает CRC32 страницы LHFW.")
        sha.update(data)
    if sha.digest() != digest:
        raise StudioError("Не совпадает SHA-256 приложения.")
    sp, pc = struct.unpack_from("<II", blob, 164)
    if not (
        0x20000000 < sp <= 0x20005000
        and sp % 8 == 0
        and pc & 1
        and BASE + 8 <= pc - 1 < BASE + size
    ):
        raise StudioError("Некорректные векторы запуска LightSpot.")
    key = load_key(directory)
    signature = utils.encode_dss_signature(
        int.from_bytes(blob[96:128], "big"), int.from_bytes(blob[128:160], "big")
    )
    try:
        key.verify(signature, blob[:96], ECDSA)
    except InvalidSignature:
        raise StudioError("Ключ выпуска не подтверждает подпись LHFW.") from None
    return blob, {"fw": name.rstrip(b"\0").decode(), "image_id": digest.hex(), "length": size}, key


def proof(operator, mac, session, nonce, action):
    message = b"LHOTA1" + bytes.fromhex(mac) + session + bytes.fromhex(nonce) + action
    r, s = utils.decode_dss_signature(operator.sign(message, ECDSA))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")
