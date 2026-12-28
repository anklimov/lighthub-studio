"""Portable project history, independent of the Studio installation key."""

import json
import os
from typing import Annotated
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import StudioError
from .controller import decode
from .document import mask, materialize
from .projects import BOARDS, check_logic

HEADER = b"LHBAK\x01"
LIMIT = 8 * 1024 * 1024
Annotations = Annotated[dict[str, Annotated[str, Field(max_length=120)]], Field(max_length=4096)]


class Point(BaseModel):
    x: float = Field(ge=-1000000, le=1000000)
    y: float = Field(ge=-1000000, le=1000000)


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=524288)
    layout: dict[str, Point] = Field(max_length=4096)
    annotations: Annotations = Field(default_factory=dict)
    board: str | None
    can_boards: dict[str, str] = Field(default_factory=dict, max_length=4096)
    revision: int = Field(ge=1)
    approved: bool
    created: str = Field(max_length=48)


class Archive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    versions: list[Version] = Field(min_length=1, max_length=1024)


def cipher(password, salt):
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode())
    return AESGCM(key)


def pack(raw, password):
    salt = os.urandom(16)
    nonce = os.urandom(12)
    return HEADER + salt + nonce + cipher(password, salt).encrypt(nonce, raw, HEADER)


def unpack(blob, password):
    if not blob.startswith(HEADER) or not 50 < len(blob) <= LIMIT + 50:
        raise StudioError("Неверный формат или размер .lhbak.")
    try:
        raw = cipher(password, blob[6:22]).decrypt(blob[22:34], blob[34:], HEADER)
        archive = Archive.model_validate_json(raw)
    except (InvalidTag, ValidationError, ValueError):
        raise StudioError(
            "Не удалось открыть .lhbak. Проверьте пароль и целостность файла."
        ) from None
    for i, version in enumerate(archive.versions, 1):
        if (
            version.revision != i
            or (version.board and version.board not in BOARDS["profiles"])
            or any(board not in BOARDS["profiles"] for board in version.can_boards.values())
        ):
            raise StudioError("Неподдерживаемая версия проекта или платы.")
        check_logic(decode(version.text))
    return archive


def export_history(projects, pid, expected):
    project = projects.read(pid)
    versions = []
    if project["revision"] != expected:
        raise StudioError("Версия изменилась. Откройте проект заново.", 409)
    if expected > 1024:
        raise StudioError("В проекте больше 1024 версий.")
    total = 0
    for meta in reversed(project["versions"]):
        data = projects._data(pid, meta["revision"])
        text = materialize(data["text"], data["vault"])
        version = {
            **meta,
            "approved": bool(meta["approved"]),
            "text": text,
            "layout": data["layout"],
            "annotations": data.get("annotations", {}),
            "board": data["board"],
            "can_boards": data.get("can_boards", {}),
        }
        total += len(json.dumps(version, ensure_ascii=False).encode())
        if total > LIMIT:
            raise StudioError("История превышает 8 МиБ.")
        versions.append(version)
    raw = Archive(name=project["name"], versions=versions).model_dump_json().encode()
    if len(raw) > LIMIT:
        raise StudioError("История превышает 8 МиБ.")
    return raw


def import_history(projects, archive, name, device, expected):
    """Re-seal each version. Imported approvals never supersede a local baseline."""
    db = projects.db
    if device:
        projects.store.get(device)
    old = db.execute("SELECT * FROM project WHERE device=?", (device,)).fetchone()
    if (old["revision"] if old else None) != expected:
        raise StudioError("Версия изменилась. Обновите список проектов.", 409)
    pid = old["id"] if old else uuid4().hex
    hardware = projects.hardware({"device": device})
    with db:
        if not old:
            db.execute(
                "INSERT INTO project VALUES(?,?,?,'backup',NULL,?,0,NULL)",
                (pid, device, name, projects.store.seal(pid + ":protected", {})),
            )
        for version in archive.versions:
            if (
                device
                and version.board
                and hardware["mpu"] not in BOARDS["profiles"][version.board]["mpu"]
            ):
                raise StudioError("MPU не совпадает. Импортируйте как отдельный проект.")
            editable, vault = mask(version.text)
            layout = version.model_dump()["layout"]
            projects._append(
                pid,
                (expected or 0) + version.revision,
                editable,
                layout,
                version.board,
                False,
                vault,
                "backup",
                version.annotations,
                version.can_boards,
            )
    return projects.read(pid)
