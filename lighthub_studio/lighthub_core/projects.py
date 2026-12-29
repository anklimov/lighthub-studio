"""Editable logic and immutable versions. This module has no device transport."""

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from . import StudioError
from .channels import driver
from .controller import decode
from .document import mask, materialize, migrate_legacy, pretty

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


def can_configs(doc):
    can = doc.get("can")
    configs = can.get("conf") if isinstance(can, dict) else None
    if isinstance(configs, dict):
        for key, child in configs.items():
            if isinstance(child, dict):
                yield key, child


def check_logic(obj):
    def check_keys(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in ("__proto__", "constructor", "prototype"):
                    raise StudioError("Недопустимый ключ JSON.")
                check_keys(child)
        if isinstance(value, list):
            for child in value:
                check_keys(child)

    if not isinstance(obj.get("items", {}), dict) or not isinstance(
        obj.get("in", {}), (dict, list)
    ):
        raise StudioError("items должен быть объектом, in — массивом или объектом.")
    check_keys(obj)
    for key, child in can_configs(obj):
        if not isinstance(child.get("items", {}), dict) or not isinstance(
            child.get("in", {}), (dict, list)
        ):
            raise StudioError(f"CAN {key}: проверьте структуру items и in.")


def hardware_from_info(info):
    return {
        "mpu": info["mpu"],
        "cs": info.get("cs"),
        "protected": info.get("build", {}).get("protected", []),
    }


class MissingItems(StudioError):
    def __init__(self, keys):
        self.keys = sorted(keys)
        super().__init__(
            "Не найдены каналы: "
            + ", ".join(self.keys)
            + ". Команды по этим ссылкам не выполнятся.",
            428,
        )


def water_pins(code, arg, limit):
    """Only physical GPIO parameters, never timers, setpoints or action targets."""
    zones = arg[1] if isinstance(arg, list) and len(arg) > 1 else arg
    if code == 21:
        if not isinstance(arg, list) or not arg or not isinstance(arg[0], list):
            return
        params = arg[0]
        for i, default in enumerate((22, 23, 54)):
            if i < len(params):
                pin = params[i]
                yield default if not pin or (type(pin) is int and abs(pin) >= limit) else pin
        if len(params) > 8 and params[8] is not None:
            yield params[8]
    elif code == 23 and isinstance(zones, dict):
        root = zones.get("", zones)
        if isinstance(root, dict):
            for name in ("vIn", "rDren", "rPump", "wMax", "wMin", "fbDren", "fbPump", "wCtr"):
                if root.get(name) is not None:
                    yield root[name]
    if isinstance(zones, dict):
        for name, zone in zones.items():
            if name and isinstance(zone, dict) and zone.get("pin") is not None:
                yield zone["pin"]


def check_baseline(doc, board, hardware, confirmed=(), can_boards=None):
    missing = check_controller(doc, board, hardware)
    for key, child in can_configs(doc):
        try:
            local = check_controller(child, (can_boards or {}).get(key), {})
        except StudioError as exc:
            raise StudioError(f"CAN {key}: {exc.message}", exc.status) from None
        missing.update(f"CAN {key} · {name}" for name in local)
    if missing and missing != set(confirmed):
        raise MissingItems(missing)


def check_controller(doc, board, hardware):
    profile = BOARDS["profiles"].get(board, {})
    base = BOARDS["profiles"].get(profile.get("based_on"), profile)
    # PROTECTED_PINS is a command authorization policy, not a pin reservation.
    reserved = set(base.get("reserved", []))
    reserved.add(hardware.get("cs"))
    pin_count = {"due": 79, "mega2560": 70}.get(hardware.get("mpu"), 256)
    occupied = set()

    def claim(pin):
        if type(pin) is not int or not 1 <= abs(pin) <= 255:
            raise StudioError("Проверьте номер пина.")
        if abs(pin) in reserved or abs(pin) in occupied:
            raise StudioError(f"MPU {abs(pin)} занят или зарезервирован.")
        occupied.add(abs(pin))

    items = doc.get("items", {})
    for spec in items.values():
        code = driver(spec)
        if code in (3, 5, 6, 16):
            arg = spec[1] if len(spec) > 1 else None
            pins = arg if isinstance(arg, list) and code != 6 else [arg]
            if not pins:
                raise StudioError("Нужен пин выхода.")
            for pin in pins if code == 3 else pins[:1]:
                claim(pin)
        elif code in (21, 23) and len(spec) > 1:
            for pin in water_pins(code, spec[1], pin_count):
                if type(pin) is int and abs(pin) >= pin_count:
                    continue  # PINS_COUNT is the driver's disconnected pin sentinel.
                claim(pin)

    missing = set()

    def reference(item):
        if isinstance(item, str) and (key := item.split("/")[0]) and key not in items:
            missing.add(key)

    def check_actions(entry):
        if isinstance(entry, dict):
            reference(entry.get("item"))
            for k, v in entry.items():
                if not k.startswith("@"):
                    check_actions(v)
        elif isinstance(entry, list):
            for v in entry:
                check_actions(v)

    check_actions(doc.get("ow"))
    for spec in items.values():
        if not isinstance(spec, list) or len(spec) < 2:
            continue
        code, arg = driver(spec), spec[1]
        check_actions(arg)
        if code == 7 and isinstance(arg, list):
            for member in arg:
                reference(member)
        elif code == 8:
            reference(arg)
        elif code == 9 and isinstance(arg, list) and len(arg) > 1:
            reference(arg[1])

    inputs = doc.get("in", {})
    pairs = enumerate(inputs) if isinstance(inputs, list) else inputs.items()
    for key, entry in pairs:
        if not isinstance(entry, dict):
            continue
        pin = entry.get(
            "#",
            int(key) if isinstance(key, str) and re.fullmatch(r"-?\d{1,4}", key) else None,
        )
        if entry.get("T") not in (5, 6, 16, 128, 129, 130, 131):
            if isinstance(pin, list):
                for n in pin[: 3 if entry.get("T") == 32 else 1]:
                    claim(n)
            elif pin is not None:
                claim(pin)
        check_actions(entry)
    return missing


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

    def delete(self, pid, revision):
        with self.db:
            row = self.row(pid)
            if row["device"] or row["revision"] != revision:
                raise StudioError(
                    "Проект изменился или привязан к контроллеру. Обновите список.", 409
                )
            self.db.execute("DELETE FROM draft WHERE project=?", (pid,))
            self.db.execute("DELETE FROM project WHERE id=?", (pid,))

    def create(self, name, device, source, snapshot, text, expected=None):
        pid = uuid4().hex
        source_etag = None
        if device:
            self.store.get(device)
        if source in ("flash", "ram"):
            row = self.db.execute(
                "SELECT * FROM snapshot WHERE id=? AND device=?", (snapshot, device)
            ).fetchone()
            if not row or not row[source]:
                raise StudioError("Источник отсутствует у выбранного контроллера.", 404)
            text = self.store.open(snapshot + ":" + source, row[source]).decode("utf-8-sig")
            info = json.loads(self.store.open(snapshot + ":info", row["info"]))
            source_etag = info.get("etag" if source == "ram" else "saved_etag")
        else:
            snapshot = None
            if source in ("empty", "example"):
                text = EXAMPLE if source == "example" else EMPTY
        if not text:
            raise StudioError("Выберите непустой JSON-файл.")
        check_logic(decode(text))
        if source in ("flash", "ram") or "\n" not in text.strip():
            text = pretty(text)
        editable, vault = mask(text)
        if expected is not None:
            old = self.db.execute("SELECT * FROM project WHERE device=?", (device,)).fetchone()
            if not old or old["revision"] != expected:
                raise StudioError("Версия изменилась. Обновите список проектов.", 409)
            pid = old["id"]
            previous = self.read(pid)
            with self.db:
                self.db.execute(
                    "UPDATE project SET source=?,snapshot=? WHERE id=?",
                    (source, snapshot, pid),
                )
                self._append(
                    pid,
                    expected + 1,
                    editable,
                    {},
                    previous["board"],
                    False,
                    vault,
                    source,
                    previous["annotations"],
                    previous["can_boards"],
                    source_etag=source_etag,
                )
            return self.read(pid)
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
                        self.store.seal(pid + ":protected", {}),
                    ),
                )
                self._append(
                    pid, 1, editable, {}, None, False, vault, source, source_etag=source_etag
                )
        except sqlite3.IntegrityError:
            raise StudioError("У контроллера уже есть проект. Обновите список.", 409) from None
        return self.read(pid)

    def _append(
        self,
        pid,
        revision,
        text,
        layout,
        board,
        approve,
        vault,
        source,
        annotations=None,
        can_boards=None,
        source_etag=None,
        can_plan=None,
    ):
        data = {
            "text": text,
            "layout": layout,
            "annotations": annotations or {},
            "board": board,
            "can_boards": can_boards or {},
            "vault": vault,
            "source": source,
            "source_etag": source_etag,
            "can_plan": can_plan,
        }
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

    def save(
        self,
        pid,
        expected,
        text,
        layout,
        board,
        approve,
        base=None,
        annotations=None,
        confirmed=(),
        can_boards=None,
        can_plan=None,
    ):
        project = self.row(pid)
        if project["revision"] != expected:
            raise StudioError(
                "Проект уже изменён в другой вкладке. Скопируйте свой JSON и откройте проект заново.",
                409,
            )
        previous = self._data(pid, base or expected)
        original = materialize(text, previous["vault"])
        doc = decode(original)
        check_logic(doc)
        editable, vault = mask(original)
        if board:
            profile = BOARDS["profiles"].get(board)
            if not profile or (
                project["device"] and self.hardware(project)["mpu"] not in profile["mpu"]
            ):
                raise StudioError("Шаблон не подходит для MPU контроллера.")
        if can_boards is None:
            can_boards = previous.get("can_boards", {})
        if any(value not in BOARDS["profiles"] for value in can_boards.values()):
            raise StudioError("Неизвестный шаблон платы CAN.")
        if approve:
            check_baseline(doc, board, self.hardware(project), confirmed, can_boards)
        with self.db:
            self._append(
                pid,
                expected + 1,
                editable,
                layout,
                board,
                approve,
                vault,
                previous["source"],
                annotations if annotations is not None else previous.get("annotations"),
                can_boards,
                previous.get("source_etag"),
                can_plan,
            )
        return self.read(pid)

    def hardware(self, project):
        if not project["device"]:
            return {}
        sid = self.store.get(project["device"])["latest"]
        row = self.db.execute("SELECT info FROM snapshot WHERE id=?", (sid,)).fetchone()
        info = json.loads(self.store.open(sid + ":info", row["info"]))
        return hardware_from_info(info)

    def _data(self, pid, number):
        row = self.db.execute(
            "SELECT data FROM draft WHERE project=? AND revision=?", (pid, number)
        ).fetchone()
        if not row:
            raise StudioError("Версия не найдена.", 404)
        data = json.loads(self.store.open(f"{pid}:draft:{number}", row["data"]))
        if "vault" not in data:
            project = self.row(pid)
            protected = json.loads(self.store.open(pid + ":protected", project["protected"]))
            full = migrate_legacy(data["text"], protected)
            data["text"], data["vault"] = mask(
                pretty(full) if project["source"] in ("flash", "ram") else full
            )
            data["source"] = project["source"]
        elif "can_boards" not in data and any(can_configs(decode(data["text"]))):
            # Older projections did not mask positional credentials inside can.conf.
            data["text"], data["vault"] = mask(materialize(data["text"], data["vault"]))
        else:
            return data
        data["can_boards"] = {}
        with self.db:
            self.db.execute(
                "UPDATE draft SET data=? WHERE project=? AND revision=?",
                (self.store.seal(f"{pid}:draft:{number}", data), pid, number),
            )
        return data

    def artifact(self, pid, number):
        data = self._data(pid, number)
        return materialize(data["text"], data["vault"]).strip().encode()

    def read(self, pid, revision=None):
        project = self.row(pid)
        number = revision or project["revision"]
        data = self._data(pid, number)
        del data["vault"]
        if not data.get("source_etag") and project["snapshot"]:
            sid = project["snapshot"]
            snapshot = self.db.execute("SELECT info FROM snapshot WHERE id=?", (sid,)).fetchone()
            info = json.loads(self.store.open(sid + ":info", snapshot["info"]))
            data["source_etag"] = info.get("etag" if project["source"] == "ram" else "saved_etag")
        data.setdefault("annotations", {})
        data.setdefault("can_boards", {})
        data["base"] = number
        versions = self.db.execute(
            "SELECT revision,created,approved FROM draft WHERE project=? ORDER BY revision DESC",
            (pid,),
        )
        return {
            **{
                k: project[k]
                for k in (
                    "id",
                    "name",
                    "device",
                    "source",
                    "snapshot",
                    "revision",
                    "baseline",
                )
            },
            **data,
            "hardware": self.hardware(project),
            "versions": [dict(v) for v in versions],
        }
