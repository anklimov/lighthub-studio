import asyncio
from types import SimpleNamespace

from lighthub_core.controller import Snapshot
from lighthub_core.store import Store
from studio.logs import Logs


def test_rotating_journal_isolated_filtered_and_restored(tmp_path):
    store = Store(tmp_path)
    options = {"log_limit": 100, "log_persist": True}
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
    assert not Logs(store, {}).view()["entries"]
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
