"""LightSpot LHFW v1: validate the entire package before authorizing a reboot."""

import base64
import hashlib
import re
import struct
import zlib

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from . import StudioError

BASE, CAPACITY, PAGE = 0x08003400, 107520, 1024
HEADER = struct.Struct("<4sBBHHHHHIII32s36s")
PROFILE = (b"LHFW", 1, 1, 160, 1, 1, 1, 1, BASE)
ECDSA = ec.ECDSA(hashes.SHA256())


def load_key(directory, *, operator=False):
    name = "operator.pem" if operator else "firmware.pub"
    try:
        raw = (directory / name).read_bytes()
        if operator:
            key = serialization.load_pem_private_key(raw, password=None)
            valid = isinstance(key, ec.EllipticCurvePrivateKey)
        else:
            key = serialization.load_pem_public_key(raw)
            valid = isinstance(key, ec.EllipticCurvePublicKey)
        if valid and isinstance(key.curve, ec.SECP256R1):
            return key
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
        pass
    raise StudioError(f"Проверьте ключ P-256 can-ota/{name} на сервере Studio.", 409)


def package(encoded, directory):
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise StudioError("Неверная кодировка файла LHFW.") from None
    if not 172 <= len(blob) <= 108100:
        raise StudioError("Неверный размер файла LHFW.")
    fields = HEADER.unpack_from(blob)
    size, page, digest, name = fields[9:]
    if fields[:9] != PROFILE or page != PAGE or not re.fullmatch(rb"[ -~]{1,35}\0+", name):
        raise StudioError("Требуется подписанный LHFW v1 для LightSpot F103RB, разметка 1, ключ 1.")
    if not 8 <= size <= CAPACITY or len(blob) != 160 + size + 4 * ((size + PAGE - 1) // PAGE):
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
