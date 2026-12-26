"""Editable logic and immutable versions. This module has no device transport."""

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from . import StudioError
from .controller import decode

BOARDS = json.loads(Path(__file__).with_name("boards.json").read_bytes())
EMPTY = '{\n  "items": {},\n  "in": {}\n}'
EXAMPLE = """{
  "items": {
    "door": [6, 25]
  },
  "in": {
    "42": {
      "T": 2,
      "click": {"item": "door", "icmd": "TOGGLE"}
    }
  }
}"""
LOGIC = {"items", "in"}
SECRET = re.compile(
    r"password|passwd|secret|token|api[_-]?key|credential|^pwd$|^pass$|^auth$", re.IGNORECASE
)


def check_logic(obj):
    def check_keys(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if SECRET.search(key) or key in ("__proto__", "constructor", "prototype"):
                    raise StudioError(
                        "В логике обнаружен защищённый ключ. Используйте файл без секретов."
                    )
                check_keys(child)
        if isinstance(value, list):
            for child in value:
                check_keys(child)

    if not isinstance(obj.get("items", {}), dict) or not isinstance(
        obj.get("in", {}), (dict, list)
    ):
        raise StudioError("items должен быть объектом, in — массивом или объектом.")
    for k in LOGIC:
        check_keys(obj.get(k))


def split_source(text):
    """Keep unknown top-level values verbatim on the server, including MQTT credentials."""
    doc = decode(text)
    check_logic(doc)
    decoder = json.JSONDecoder()
    protected = {}
    cursor = text.index("{") + 1
    result = []
    start = 0
    for key in doc:
        cursor = re.compile(r"[\s,]*").match(text, cursor).end()
        _, end = decoder.raw_decode(text, cursor)
        pos = re.compile(r"\s*:\s*").match(text, end).end()
        _, cursor = decoder.raw_decode(text, pos)
        if key not in LOGIC:
            protected[key] = text[pos:cursor]
            result.extend((text[start:pos], json.dumps(marker(key), ensure_ascii=False)))
            start = cursor
    result.append(text[start:])
    return "".join(result), protected


def marker(key):
    return f"⟪Studio: {key}⟫"


def validate(text, protected):
    doc = decode(text)
    check_logic(doc)
    if set(doc) - LOGIC != set(protected) or any(doc[k] != marker(k) for k in protected):
        raise StudioError("Редактируйте только items и in. Восстановите защищённые разделы.")
    return doc


def check_baseline(doc, board, hardware):
    profile = BOARDS["profiles"].get(board, {})
    base = BOARDS["profiles"].get(profile.get("based_on"), profile)
    reserved = set(base.get("reserved", [])) | set(hardware.get("protected", []))
    reserved.add(hardware.get("cs"))
    occupied = set()

    def claim(pin):
        if type(pin) is not int or not 1 <= abs(pin) <= 255:
            raise StudioError("Проверьте номер пина.")
        if abs(pin) in reserved or abs(pin) in occupied:
            raise StudioError(f"MPU {abs(pin)} занят или зарезервирован.")
        occupied.add(abs(pin))

    items = doc.get("items", {})
    for spec in items.values():
        if isinstance(spec, list) and spec and spec[0] == 6:
            claim(spec[1] if len(spec) > 1 else None)
    inputs = doc.get("in", {})
    pairs = enumerate(inputs) if isinstance(inputs, list) else inputs.items()
    for key, entry in pairs:
        if not isinstance(entry, dict):
            continue
        if isinstance(inputs, list):
            if type(entry.get("#")) is int:
                claim(entry["#"])
        elif re.fullmatch(r"-?\d{1,4}", key):
            claim(int(key))
        for event in (
            "click",
            "dclick",
            "tclick",
            "scmd",
            "rcmd",
            "lcmd",
            "scmd2",
            "scmd3",
            "lcmd2",
            "lcmd3",
        ):
            actions = entry.get(event)
            for action in actions if isinstance(actions, list) else [actions]:
                obj = action if isinstance(action, dict) else {}
                command = action if isinstance(action, str) else obj.get("icmd")
                item = obj.get("item", entry.get("item"))
                if command and isinstance(item, str) and item.split("/")[0] not in items:
                    raise StudioError(f"Проверьте назначение {event}: канал не найден.")


class Projects:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def listing(self):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT id, device, name, revision, baseline FROM project ORDER BY name"
            )
        ]

    def row(self, pid):
        row = self.db.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        if not row:
            raise StudioError("Проект не найден.", 404)
        return row

    def create(self, name, device, source, snapshot, text):
        pid = uuid4().hex
        if device:
            self.store.get(device)
        if source in ("flash", "ram"):
            row = self.db.execute(
                "SELECT * FROM snapshot WHERE id=? AND device=?", (snapshot, device)
            ).fetchone()
            if not row or not row[source]:
                raise StudioError("Источник отсутствует у выбранного контроллера.", 404)
            text = self.store.open(snapshot + ":" + source, row[source]).decode("utf-8-sig")
        else:
            snapshot = None
            if source != "file":
                text = EXAMPLE if source == "example" else EMPTY
        if not text:
            raise StudioError("Выберите непустой JSON-файл.")
        editable, protected = split_source(text)
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO project VALUES(?,?,?,?,?,?,0,NULL)",
                    (
                        pid,
                        device,
                        name,
                        source,
                        snapshot,
                        self.store.seal(pid + ":protected", protected),
                    ),
                )
                self._append(pid, 1, editable, {}, None, False)
        except sqlite3.IntegrityError:
            raise StudioError("У контроллера уже есть проект. Обновите список.", 409) from None
        return self.read(pid)

    def _append(self, pid, revision, text, layout, board, approve):
        data = {"text": text, "layout": layout, "board": board}
        self.db.execute(
            "INSERT INTO draft VALUES(?,?,?,?,?)",
            (
                pid,
                revision,
                datetime.now(UTC).isoformat(),
                self.store.seal(f"{pid}:draft:{revision}", data),
                int(approve),
            ),
        )
        self.db.execute(
            "UPDATE project SET revision=?,baseline=COALESCE(?,baseline) WHERE id=?",
            (revision, revision if approve else None, pid),
        )

    def save(self, pid, expected, text, layout, board, approve):
        project = self.row(pid)
        if project["revision"] != expected:
            raise StudioError(
                "Проект уже изменён в другой вкладке. Скопируйте свой JSON и откройте проект заново.",
                409,
            )
        doc = validate(text, json.loads(self.store.open(pid + ":protected", project["protected"])))
        if board:
            profile = BOARDS["profiles"].get(board)
            if not profile or (
                project["device"] and self.hardware(project)["mpu"] not in profile["mpu"]
            ):
                raise StudioError("Шаблон не подходит для MPU контроллера.")
        if approve:
            check_baseline(doc, board, self.hardware(project))
        with self.db:
            self._append(pid, expected + 1, text, layout, board, approve)
        return self.read(pid)

    def hardware(self, project):
        if not project["device"]:
            return {}
        sid = self.store.get(project["device"])["latest"]
        row = self.db.execute("SELECT info FROM snapshot WHERE id=?", (sid,)).fetchone()
        info = json.loads(self.store.open(sid + ":info", row["info"]))
        return {
            "mpu": info["mpu"],
            "cs": info.get("cs"),
            "protected": info.get("build", {}).get("protected", []),
        }

    def read(self, pid, revision=None):
        project = self.row(pid)
        number = revision or project["revision"]
        row = self.db.execute(
            "SELECT data FROM draft WHERE project=? AND revision=?", (pid, number)
        ).fetchone()
        if not row:
            raise StudioError("Версия не найдена.", 404)
        data = json.loads(self.store.open(f"{pid}:draft:{number}", row["data"]))
        versions = self.db.execute(
            "SELECT revision,created,approved FROM draft WHERE project=? ORDER BY revision DESC",
            (pid,),
        )
        return {
            **{
                k: project[k]
                for k in ("id", "name", "device", "source", "snapshot", "revision", "baseline")
            },
            **data,
            "hardware": self.hardware(project),
            "versions": [dict(v) for v in versions],
        }
