import json

import pytest
from lighthub_core import StudioError
from lighthub_core.controller import Snapshot
from lighthub_core.projects import Projects
from lighthub_core.store import Store


def test_snapshot_is_not_the_master(tmp_path):
    store = Store(tmp_path)
    info = {"mac": "001122334455", "mpu": "due", "cs": 53, "active": 1, "stored": "present"}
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
    with pytest.raises(StudioError):
        projects.save(pid, 1, p["text"].replace("Studio: mqtt", "secret"), {}, None, False)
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
        draft["text"].replace("25", "-42"),
        draft["text"].replace("25", "53"),
        draft["text"].replace('"item":"lamp"', '"item":"broken"'),
    ]:
        with pytest.raises(StudioError):
            projects.save(pid, 3, invalid, positions, "lh22", True)
    assert projects.read(pid)["baseline"] == 2
    row = projects.row(pid)
    secret = json.loads(reopened.open(pid + ":protected", row["protected"]))
    assert secret["extra"] == '{"secret":"opaque"}'
    reopened.db.close()
