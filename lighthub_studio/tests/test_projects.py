import json

import pytest
from lighthub_core import StudioError
from lighthub_core.controller import Snapshot
from lighthub_core.projects import MissingItems, Projects, check_baseline
from lighthub_core.store import Store
from lighthub_core.transfer import export_history, import_history, pack, unpack


def test_water_gpio_claims_only_hardware_fields():
    items = {
        "mist": [["HUM", 4], [[-22, 23, 54, 7, 10, 4, 20, 50, -37], {"a": {"N": 2, "pin": 25}}]],
        "yard": [
            "SPRINKLR",
            {"": {"vIn": 3, "rDren": -24, "wMax": -45, "wCtr": 46}, "z": {"pin": 9, "set": 10}},
        ],
        "dimmer": [3, [2, 4, 7, 10, 20, 50]],
    }
    doc = {"items": items}
    check_baseline(doc, None, {})
    for n in (22, 23, 54, 37, 25, 3, 24, 45, 46, 9):
        with pytest.raises(StudioError, match=f"MPU {n} "):
            check_baseline({**doc, "in": [{"#": n}]}, None, {})
    items["yard"] = [23, ["yard", {"rPump": 8, "one": {"pin": -8}}]]
    with pytest.raises(StudioError, match="MPU 8 "):
        check_baseline(doc, None, {})
    check_baseline(
        {"items": {"mist": [21, [[79, 23, 54]]], "yard": [23, {"": {"wCtr": 79, "wMin": 79}}]}},
        None,
        {"mpu": "due"},
    )


def test_can_controllers_own_their_pins_templates_and_references():
    child = {"items": {"light": [[6, 2], 53]}}
    master = {"can": {"conf": {"a": child, "b": child}}, "items": {"light": [6, 53]}}
    check_baseline(master, "lh20", {"cs": 10})
    with pytest.raises(StudioError, match="CAN b: MPU 53"):
        check_baseline(master, "lh20", {}, can_boards={"b": "lh22"})
    child["in"] = {"53": {}}
    with pytest.raises(StudioError, match="CAN a: MPU 53"):
        check_baseline(master, None, {})
    master["can"]["conf"]["a"] = {"in": [{"#": 10, "item": "light"}]}
    del child["in"]
    with pytest.raises(MissingItems) as exc:
        check_baseline(master, "lh20", {"cs": 10})
    assert exc.value.keys == ["CAN a · light"]
    check_baseline(master, "lh20", {"cs": 10}, exc.value.keys)


def test_snapshot_is_not_the_master(tmp_path):
    store = Store(tmp_path)
    info = {
        "mac": "001122334455",
        "mpu": "due",
        "cs": 53,
        "active": 1,
        "stored": "present",
        "build": {"protected": [25, 42]},
    }
    flash = b'{"mqtt":["demo","localhost",1883,"user","mqtt-private"],"items":{"lamp":[6,25],"future":[999,1.2300e+4]},"in":[{"#":42,"item":"lamp","scmd":"ON"}],"extra":{"secret":"opaque"}}'
    ram = flash.replace(b'"ON"', b'"OFF"')
    device = store.save(Snapshot(info, flash, ram), "Test", "192.168.10.3", 80)
    projects = Projects(store)
    sid = store.get(device)["latest"]
    with pytest.raises(StudioError):
        projects.create("Other", None, "flash", sid, None)
    p = projects.create("Test", device, "flash", sid, None)
    pid = p["id"]
    assert not p["baseline"] and '"ON"' in p["text"] and "1.2300e+4" in p["text"]
    assert "mqtt-private" not in str(p) and "opaque" not in str(p)
    assert "\n" in p["text"] and "localhost" in p["text"]
    token = json.loads(p["text"])["mqtt"][4]
    with pytest.raises(StudioError):
        projects.save(pid, 1, p["text"].replace("localhost", token), {}, None, False)
    positions = {"item:lamp": {"x": 25, "y": 44}}
    p = projects.save(pid, 1, p["text"], positions, "lh22", True)
    assert p["baseline"] == 2
    with pytest.raises(StudioError) as err:
        projects.save(pid, 1, p["text"], {}, None, False)
    assert err.value.status == 409
    store.save(Snapshot(info, ram, ram), "Test", "192.168.10.3", 80)
    assert projects.read(pid)["text"] == p["text"]
    draft = projects.save(pid, 2, p["text"].replace('"ON"', '"OFF"'), positions, "lh22", False)
    assert draft["baseline"] == 2 and draft["revision"] == 3
    store.db.close()
    assert b"mqtt-private" not in (tmp_path / "studio.sqlite").read_bytes()
    reopened = Store(tmp_path)
    projects = Projects(reopened)
    assert projects.read(pid, 2)["text"] == p["text"]
    assert projects.read(pid)["layout"] == positions
    for invalid in [
        draft["text"].replace("      25", "      -42"),
        draft["text"].replace("      25", "      53"),
        draft["text"].replace('"item": "lamp"', '"item": "broken"'),
    ]:
        with pytest.raises(StudioError):
            projects.save(pid, 3, invalid, positions, "lh22", True)
    assert projects.read(pid)["baseline"] == 2
    assert json.loads(projects.artifact(pid, 2)) == json.loads(flash)
    obj = json.loads(draft["text"])
    obj["mqtt"][1] = "newhost"
    obj["syslog"] = ["log", 514]
    obj["extra"]["secret"] = "changed"
    version = projects.save(pid, 3, json.dumps(obj), positions, "lh22", False)
    assert "changed" not in str(version)
    full = json.loads(projects.artifact(pid, 4))
    assert full["extra"]["secret"] == "changed" and full["mqtt"][4] == "mqtt-private"
    assert full["syslog"] == ["log", 514] and full["mqtt"][1] == "newhost"
    latest = projects.create("Test", device, "ram", sid, None, expected=4)
    assert latest["baseline"] == 2 and latest["revision"] == 5
    with pytest.raises(StudioError):
        projects.create("Test", device, "flash", sid, None, expected=4)
    old = projects.read(pid, 2)
    projects.save(pid, 5, old["text"], positions, None, False, old["base"])
    assert json.loads(projects.artifact(pid, 6)) == json.loads(flash)
    reopened.forget_device(device)
    assert not reopened.devices() and not reopened.history(device)
    assert projects.read(pid)["device"] is None and projects.read(pid)["baseline"] == 2
    reopened.db.close()


def test_legacy_protected_sections(tmp_path):
    store = Store(tmp_path)
    projects = Projects(store)
    pid = projects.create("Old", None, "empty", None, None)["id"]
    old = {"text": '{"items":{},"mqtt":"⟪Studio: mqtt⟫"}', "layout": {}, "board": None}
    protected = {"mqtt": '["node","host",1883,"user","old-password"]'}
    with store.db:
        store.db.execute(
            "UPDATE project SET protected=?", (store.seal(pid + ":protected", protected),)
        )
        store.db.execute("UPDATE draft SET data=?", (store.seal(pid + ":draft:1", old),))
    p = projects.read(pid)
    assert "host" in p["text"] and "old-password" not in str(p)
    assert p["text"] == projects.read(pid)["text"]
    projects.save(pid, 1, p["text"].replace("host", "host2"), {}, None, False)
    assert json.loads(projects.artifact(pid, 2))["mqtt"] == [
        "node",
        "host2",
        1883,
        "user",
        "old-password",
    ]
    store.db.close()


def test_portable_history_uses_independent_key(tmp_path):
    a = Store(tmp_path / "a")
    source = Projects(a)
    original = '{"items":{},"mqtt":["demo","host",1883,"user","mqtt-private"],"can":{"conf":{"unit":{"items":{"meter":[[22,4],[1,9600,"8N1",2,"meter-private",10000]]}}}}}'
    p = source.create("Example", None, "file", None, original)
    assert "meter-private" not in p["text"]
    source.save(
        p["id"],
        1,
        p["text"].replace("host", "host2"),
        {"item:x": {"x": 4, "y": 1}},
        "lh22",
        True,
        annotations={"item:x": "Гостиная"},
        can_boards={"unit": "lh20"},
    )
    password = "portable-archive"
    blob = pack(export_history(source, p["id"], 2), password)
    a.db.close()
    assert b"mqtt-private" not in blob
    with pytest.raises(StudioError):
        unpack(blob, "incorrect-key")
    with pytest.raises(StudioError):
        unpack(blob[:-1] + bytes([blob[-1] ^ 1]), password)
    b = Store(tmp_path / "b")
    target = Projects(b)
    archive = unpack(blob, password)
    restored = import_history(target, archive, "Copy", None, None)
    assert restored["revision"] == 2 and restored["baseline"] is None
    assert restored["layout"]["item:x"]["x"] == 4 and restored["board"] == "lh22"
    assert restored["annotations"] == {"item:x": "Гостиная"}
    assert restored["can_boards"] == {"unit": "lh20"}
    assert "meter-private" not in str(restored)
    assert not target.read(restored["id"], 1)["annotations"]
    assert "Гостиная" not in target.artifact(restored["id"], 2).decode()
    assert "mqtt-private" not in str(restored)
    assert json.loads(target.artifact(restored["id"], 1)) == json.loads(original)
    assert json.loads(target.artifact(restored["id"], 2))["mqtt"][1] == "host2"
    archive.versions[1].text = '{"password":"⟪secret:unknown⟫"}'
    with pytest.raises(StudioError):
        import_history(target, archive, "Partial", None, None)
    assert len(target.listing()) == 1
    b.db.close()
