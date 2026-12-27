import asyncio
from time import time_ns
from types import SimpleNamespace

from lighthub_core.controller import Snapshot
from lighthub_core.store import Store
from studio.logs import Logs


def test_rotating_journal_isolated_filtered_and_restored(tmp_path):
    store = Store(tmp_path)
    options = {"log_limit": 100, "log_persist": True, "log_archive_limit": 100}
    first = ("192.0.2.1", 514)
    second = ("192.0.2.2", 514)
    for i, (ip, _) in enumerate((first, second)):
        snap = Snapshot({"mac": f"AA001122330{i}", "mpu": "due"}, None, None)
        store.save(snap, ["Котельная", "Гараж"][i], ip, 80)
    devices = {d["ip"]: d["id"] for d in store.devices()}
    a, b = devices[first[0]], devices[second[0]]
    store.queue(b, "door", "test", "mqtt", "topic", {"state_topic": "door/state"})
    log = Logs(store, options)
    log.subscriptions(SimpleNamespace(identity="mqtt"))
    log.mqtt("unrelated", "ON")
    log.mqtt("door/state", "OFF")
    log.datagram_received(b"private-sample", second)
    log.datagram_received(b"otapwd sensitive", first)
    log.datagram_received(b"not adopted", ("192.0.2.99", 514))
    for i in range(90):
        log.datagram_received(f"test {i}".encode(), first)
    asyncio.run(log.flush())
    paused = log.view()["cursor"]
    for i in range(90, 110):
        log.datagram_received(f"test {i}".encode(), first)
    asyncio.run(log.flush())
    assert log.view()["rotated"] == 10
    assert log.view()["unknown"] == log.view()["filtered"] == 1
    assert len(log.view(a)["entries"]) == 100
    assert log.view(a, until=paused)["entries"][0]["value"] == "test 89"
    assert log.view(q="гараж OFF", source="MQTT")["entries"][0]["device"] == b
    assert log.view(b, source="UDP")["entries"][0]["value"] == "private-sample"
    assert b"private-sample" not in (tmp_path / "studio.sqlite").read_bytes()
    assert store.db.execute("SELECT COUNT(*) FROM controller_log").fetchone()[0] == 102
    restored = Logs(store, options)
    assert restored.view()["entries"] == log.view()["entries"]
    assert restored.view(a, before=paused)["entries"][0]["value"] == "test 88"
    store.forget_device(a)
    restored.reindex()
    assert len(restored.view()["entries"]) == 2
    paused = Logs(store, {"log_persist": False})
    assert not paused.view()["entries"]
    assert len(paused.view(archive=True)["entries"]) == 2


def test_archive_outlives_memory_and_filters_severity_and_dates(tmp_path, monkeypatch):
    store = Store(tmp_path)
    addr = ("192.0.2.1", 514)
    device = store.save(
        Snapshot({"mac": "AABBCCDDEEFF", "mpu": "due"}, None, None), "Room", addr[0], 80
    )
    options = {"log_limit": 100, "log_archive_limit": 600, "log_retention_days": 2}
    log = Logs(store, options)
    now = time_ns()
    monkeypatch.setattr("studio.logs.time_ns", lambda: now)
    log.datagram_received(b"<131>192.0.2.1 room[0]: MBUS: failed", addr)
    start = log.cursor
    log.datagram_received(b"<12>MQTT: delayed", addr)
    log.datagram_received(b"<192>bad PRI", addr)
    log.append(device, "MQTT", "door/state", "ON")
    for i in range(540):
        log.datagram_received(f"<7>DEBUG: {i}".encode(), addr)
    assert not log.view(levels="01234")["entries"]
    asyncio.run(log.flush())
    reopened = Logs(store, options)
    assert len(reopened.view()["entries"]) == 100
    page = reopened.view(archive=True)
    assert page["more"] and len(page["entries"]) == 150
    assert (
        reopened.view(archive=True, before=page["entries"][-1]["seq"])["entries"][0]["value"]
        == "<7>DEBUG: 389"
    )
    assert [
        e["severity"] for e in reopened.view(device, archive=True, levels="01234")["entries"]
    ] == [4, 3]
    assert reopened.view(archive=True, levels="3", q="room mbus")["entries"][0]["seq"] == start
    assert not reopened.view(archive=True, levels="3", start=start + 1)["entries"]
    assert len(reopened.view(archive=True, until=start)["entries"]) == 1
    assert len(reopened.view(archive=True, levels="x")["entries"]) == 2
    now += 3 * 86400 * 10**9
    assert not Logs(store, options).view(archive=True)["entries"]
    assert store.db.execute("SELECT COUNT(*) FROM controller_log").fetchone()[0] == 0


def test_log_storage_failure_retries_without_losing_new_messages(tmp_path):
    store = Store(tmp_path)
    device = store.save(
        Snapshot({"mac": "AABBCCDDEEFF", "mpu": "due"}, None, None), "Room", "192.0.2.1", 80
    )
    options = {"log_persist": True}
    log = Logs(store, options)
    store.db.execute(
        "CREATE TRIGGER broken BEFORE INSERT ON controller_log BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    log.datagram_received(b"first", ("192.0.2.1", 514))
    asyncio.run(log.flush())
    assert log.view()["storage_error"]
    store.db.execute("DROP TRIGGER broken")
    log.datagram_received(b"second", ("192.0.2.1", 514))
    log.stop.set()
    asyncio.run(log.writer())
    assert not log.view()["storage_error"]
    assert [e["value"] for e in Logs(store, options).view(device)["entries"]] == ["second", "first"]
