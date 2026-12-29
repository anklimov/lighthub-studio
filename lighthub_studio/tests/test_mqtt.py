import asyncio
import json
from contextlib import suppress
from types import SimpleNamespace

import aiomqtt
import pytest
from amqtt.broker import Broker as LocalServer
from lighthub_core import StudioError
from lighthub_core.broker import Broker, discovery
from lighthub_core.can import event
from lighthub_core.controller import Snapshot, channels
from lighthub_core.store import Store
from studio.homeassistant import HomeAssistant
from studio.logs import Logs


def test_upgrade_preserves_identity_and_renamed_ha_entity(tmp_path):
    store = Store(tmp_path)
    ram = b'{"mqtt":["demo","host"],"items":{"th":[14,[]]}}'
    d = store.get(store.save(Snapshot({"mac": "AABBCCDDEEFF"}, None, ram), "Test", "192.0.2.1", 80))
    payload = discovery(d, "legacy", channels(json.loads(ram), {})[0], "Reading", "sensor", "hum")
    store.db.executescript("""DROP TABLE publication;
        CREATE TABLE publication(device TEXT REFERENCES device,item TEXT,channel TEXT UNIQUE,
        broker TEXT,topic TEXT UNIQUE,payload TEXT,action TEXT,PRIMARY KEY(device,item));""")
    with store.db:
        store.db.execute(
            "INSERT INTO publication VALUES(?,?,?,?,?,?,?)",
            (
                d["id"],
                "th",
                "legacy",
                "host:1883/homeassistant",
                "original/config",
                json.dumps(payload),
                "sent",
            ),
        )
    store.db.close()
    store = Store(tmp_path)
    ha = HomeAssistant({}, tmp_path)
    (tmp_path / ".storage").mkdir()
    (tmp_path / ".storage/core.entity_registry").write_text(
        json.dumps(
            {
                "data": {
                    "entities": [
                        {
                            "unique_id": payload["unique_id"],
                            "entity_id": "sensor.renamed",
                            "platform": "mqtt",
                        }
                    ]
                }
            }
        )
    )
    ha.refresh_entities()
    broker = Broker(store, {"mqtt_host": "host"}, ha)
    old = broker.view()[0]
    assert old["entity"] == "sensor.renamed" and old["topic"] == "original/config"
    assert old["settings"] == {"template": "sensor", "subpath": "hum", "state_topic": ""}
    store.queue(
        d["id"], "th", "second", broker.identity, "second/config", dict(payload, name="Other")
    )
    assert len(broker.view()) == 2
    assert json.loads(store.publication(d["id"], "legacy")["payload"]) == payload


def test_telemetry_without_discovery(tmp_path, monkeypatch):
    class Client:
        def __init__(self):
            self.topics = set()

        async def subscribe(self, topic):
            self.topics.add(topic)

        async def unsubscribe(self, topic):
            self.topics.remove(topic)

    now = 1000
    monkeypatch.setattr("lighthub_core.broker.monotonic", lambda: now)
    store = Store(tmp_path)
    info = {"mac": "AABBCCDDEEFF", "etag": "v1"}
    ram = b'{"mqtt":["room","host"],"topics":{"root":"lab"}}'
    device = store.save(Snapshot(info, None, ram), "Room", "192.0.2.1", 80)
    card = store.devices()[0]
    broker = Broker(store, {"mqtt_host": "host"})
    broker.client = Client()
    asyncio.run(broker.subscriptions())
    assert "lab/room/$can" in broker.client.topics

    def message(key, value, retained=False):
        broker.receive(
            SimpleNamespace(topic="lab/room/$" + key, payload=value.encode(), retain=retained)
        )

    message("state", "ready", True)
    message("info", json.dumps(info), True)
    assert broker.telemetry(card)["state"] == "retained"
    message("stats/uptime", "1234")
    message("stats/freeheap", "20200")
    assert broker.telemetry(card) == {
        "state": "online",
        "uptime": 1234,
        "freeheap": 20200,
        "changed": False,
    }
    message("info", json.dumps(dict(info, busy=1, etag="v2")))
    assert broker.telemetry(card)["state"] == "busy" and broker.telemetry(card)["changed"]
    message("info", '{"mac":"other"}')
    assert broker.telemetry(card) == {"state": "mismatch"}
    message("info", json.dumps(info))
    now += 100
    assert broker.telemetry(card)["state"] == "stale" and "uptime" not in broker.telemetry(card)
    message("state", "disconnected")
    assert broker.telemetry(card) == {"state": "offline"}
    store.save(Snapshot(info, None, ram.replace(b"room", b"new")), "Room", "192.0.2.1", 80)
    asyncio.run(broker.subscriptions())
    assert (
        "lab/new/$state" in broker.client.topics and "lab/room/$state" not in broker.client.topics
    )
    store.forget_device(device)
    asyncio.run(broker.subscriptions())
    assert not broker.client.topics


NODE = "02:00:00:00:00:A1"


def test_can_event_contract():
    assert event(b'{"mac":"0200000000a1","known":false}')["mac"] == NODE
    for msg in (
        b'{"id":1,"id":2,"status":3}',
        b'{"id":1,"uptime":0,"status":2}',
        b"\xff",
        b'{"id":true,"uptime":1}',
        b'{"id":1,"uptime":4294967296}',
        b'{"id":1,"status":1024}',
        b'{"id":0,"status":1}',
        b'{"id":1,"status":0}',
        b'{"id":21,"status":3,"known":false}',
        b'{"id":21,"freeheap":1,"uptime":2}',
        b'{"id":21,"freeheap":-1}',
        b'{"id":21,"freeheap":4294967296}',
        b'{"mac":"0200000000a1","known":false,"id":12}',
        b'{"mac":"0200000000a1","known":1}',
        b'{"mac":"0200000000a1","known":true,"target":2}',
        b'{"mac":"bad","known":false}',
        b'{"id":21,"uptime":0,"ota":"foo"}',
    ):
        assert event(msg) is None


class CanFixture:
    def __init__(self, tmp_path, monkeypatch):
        self.store = Store(tmp_path)
        self.broker = Broker(self.store, {"mqtt_host": "host"})
        self.can = self.broker.can
        self.now = 1000
        monkeypatch.setattr("lighthub_core.can.monotonic", lambda: self.now)
        monkeypatch.setattr("lighthub_core.broker.monotonic", lambda: self.now)
        self.broker.client = SimpleNamespace(subscribe=self.subscribe, unsubscribe=self.subscribe)
        self.a = self.save(1)
        self.b = self.save(2)

    async def subscribe(self, topic):
        pass

    def save(self, num, nodes=None, version="v1", prefix=None):
        name = f"room{num}"
        conf = {k: {"can": {"addr": addr}} for k, addr in (nodes or {}).items()}
        config = {"mqtt": [prefix or name, "host"], "can": {"addr": num, "conf": conf}}
        info = {
            "mac": f"0011223344{num:02d}",
            "active": 1,
            "can_events": 1,
            "can_addr": num,
            "can": 1,
            "etag": version,
            "saved_etag": version,
            "stored": "present",
        }
        d = self.store.save(
            Snapshot(info, json.dumps(config).encode(), None), name, "192.0.2.1", 80
        )
        asyncio.run(self.broker.subscriptions())
        self.send(d, info, "info", True)
        return d

    def send(self, d, payload, key="can", retain=False):
        topic = self.broker.profiles[d] + "/$" + key
        self.broker.receive(
            SimpleNamespace(topic=topic, payload=json.dumps(payload).encode(), retain=retain)
        )

    def nodes(self):
        return self.can.view()["nodes"]


@pytest.mark.parametrize("reverse", [False, True])
def test_can_discovery_merge_and_profiles(tmp_path, monkeypatch, reverse):
    f = CanFixture(tmp_path, monkeypatch)
    a, b = f.a, f.b
    unknown = {"mac": NODE, "known": False}
    owner = dict(unknown, known=True, id=21)
    f.send(a, unknown, retain=True)
    f.send(a, {"id": 21, "uptime": 0})
    assert f.nodes() == []
    f.send(a, dict(unknown, mode="recovery", target=1, ota_capable=True))
    f.now += 1
    f.send(b, unknown)
    assert f.nodes() == []
    f.now += 1
    f.send(a, unknown)
    (n,) = f.nodes()
    assert n["candidate"] and len(n["sources"]) == 2 and n["profile"]["mode"] == "recovery"
    for mode in ("app", "boot", "app"):
        f.send(a, dict(unknown, target=1, mode=mode, ota_capable=False))
        f.send(b, unknown)
        assert f.nodes()[0]["profile"]["mode"] == mode
    for device, msg in [(b, unknown), (a, owner)] if reverse else [(a, owner), (b, unknown)]:
        f.send(device, msg)
    (n,) = f.nodes()
    assert n["owner"] == a and not n["candidate"] and n["id"] == 21
    f.send(b, {"id": 21, "uptime": 1})
    assert f.nodes()[0]["uptime"] is None
    for d in (a, b):
        f.can.set_bus(d, "Lab")
    f.send(b, {"id": 21, "uptime": 0})
    assert f.nodes()[0]["uptime"] == 0
    f.send(b, dict(owner, target=72, mode="boot", ota_capable=True))
    (n,) = f.nodes()
    assert n["uptime"] is None and any("владельцев" in p for p in n["problems"])
    assert any("профили" in p for p in n["problems"])
    f.send(b, unknown)
    f.send(a, {"mac": NODE, "known": True})
    assert any("корректного" in p for p in f.nodes()[0]["problems"])


def test_can_restart_and_address_reuse(tmp_path, monkeypatch):
    f = CanFixture(tmp_path, monkeypatch)
    a, b = f.a, f.b
    other = "02:00:00:00:00:A2"
    f.save(1, {NODE: 21})
    f.save(2, {other: 21})
    f.can.set_bus(a, "A")
    f.can.set_bus(b, "B")
    f.broker = Broker(f.store, {"mqtt_host": "host"})
    f.can = f.broker.can
    f.broker.client = SimpleNamespace(subscribe=f.subscribe)
    asyncio.run(f.broker.subscriptions())
    for d in (a, b):
        f.send(d, f.store.snapshot(d).info, "info", True)
    f.send(a, {"id": 21, "uptime": 1000})
    f.send(b, {"id": 21, "status": 1023})
    assert [(n["bus"], n["uptime"], n["state"]) for n in f.nodes()] == [
        ("A", 1000, "fresh"),
        ("B", None, "fresh"),
    ]
    f.send(a, 999, "stats/interval")
    f.now += 91
    assert f.nodes()[0]["state"] == "stale"
    f.save(1, {"02:00:00:00:00:A3": 21}, "v2")
    assert f.nodes()[0]["age"] is None
    f.can.set_bus(b, "A")
    f.send(a, {"id": 21, "uptime": 11})
    assert all(
        n["uptime"] is None and any("Конфликт" in p for p in n["problems"]) for n in f.nodes()
    )
    f.broker.client = None
    f.broker.refresh_profiles()
    assert all(n["state"] == "unknown" for n in f.nodes())


def test_can_ignores_wrong_identity_legacy_and_conflicting_profiles(tmp_path, monkeypatch):
    f = CanFixture(tmp_path, monkeypatch)
    a = f.a
    info = f.store.snapshot(a).info
    msg = {"mac": NODE, "known": True, "id": 1}
    for changes in (
        {"can_events": None},
        {"can_events": 2},
        {"can_events": True},
        {"mac": "other"},
    ):
        f.send(a, dict(info, **changes), "info")
        f.send(a, msg)
        assert not f.nodes()
    f.save(2, prefix="room1")
    f.send(a, info, "info")
    f.send(a, msg)
    assert not f.nodes()
    f.save(2)
    f.send(a, msg)
    assert len(f.nodes()) == 1
    f.save(1, prefix="moved")
    assert not f.nodes() and "myhome/room1/$can" not in f.broker.subscribed


def test_can_node_period_and_observer_loss(tmp_path, monkeypatch):
    f = CanFixture(tmp_path, monkeypatch)
    f.save(1, {NODE: 21})
    for uptime in (0, 60, 120):
        f.send(f.a, {"id": 21, "uptime": uptime})
        if uptime == 120:
            f.send(f.a, {"id": 21, "freeheap": 12345})
        f.now += 60
    assert f.nodes()[0]["uptime"] == 120 and f.nodes()[0]["freeheap"] == 12345
    f.now += 40
    f.send(f.a, 999, "stats/uptime")
    assert f.nodes()[0]["state"] == "fresh"
    f.now += 81
    assert f.nodes()[0]["state"] == "stale"
    f.now += 10
    assert f.nodes()[0]["state"] == "unknown"
    f.send(f.a, {"id": 21, "uptime": 0})
    assert f.nodes()[0]["state"] == "fresh"
    f.now += 91
    f.send(f.a, 1111, "stats/uptime")
    assert f.nodes()[0]["state"] == "stale"


def test_can_change_of_owner_revision_and_reconnect(tmp_path, monkeypatch):
    f = CanFixture(tmp_path, monkeypatch)
    f.save(1, {NODE: 21})
    f.send(f.a, {"id": 21, "uptime": 17})
    f.send(f.a, dict(f.store.snapshot(f.a).info, etag="other"), "info")
    f.send(f.a, {"id": 21, "uptime": 18})
    (n,) = f.nodes()
    assert n["uptime"] is None and any("устарел" in p for p in n["problems"])
    f.save(1, {NODE: 22}, "other")
    f.send(f.a, {"id": 21, "uptime": 19})
    assert f.nodes()[0]["age"] is None
    f.broker.monitors.clear()
    f.broker.profile_version = None
    f.broker.subscribed.clear()
    asyncio.run(f.broker.subscriptions())
    f.send(f.a, {"id": 22, "uptime": 20})
    assert f.nodes()[0]["state"] == "unknown"
    f.send(f.a, f.store.snapshot(f.a).info, "info", True)
    f.send(f.a, {"id": 22, "uptime": 21})
    assert f.nodes()[0]["uptime"] == 21


def test_can_restart_with_unapplied_flash(tmp_path, monkeypatch):
    f = CanFixture(tmp_path, monkeypatch)
    f.save(1, {NODE: 21})
    info = dict(f.store.snapshot(f.a).info, saved_etag="pending")
    f.store.save(
        Snapshot(info, b'{"can":{"addr":1},"mqtt":["pending","host"]}', None),
        "room1",
        "192.0.2.1",
        80,
        archive=False,
    )
    f.broker = Broker(f.store, {"mqtt_host": "host"})
    f.can = f.broker.can
    f.broker.client = SimpleNamespace(subscribe=f.subscribe)
    asyncio.run(f.broker.subscriptions())
    assert f.broker.profiles[f.a] == "myhome/room1"
    f.send(f.a, info, "info", True)
    f.send(f.a, {"id": 21, "status": 1})
    assert f.nodes()[0]["state"] == "fresh"


def test_can_fallback_prefix_must_have_its_own_identity(tmp_path, monkeypatch):
    f = CanFixture(tmp_path, monkeypatch)
    info = f.store.snapshot(f.a).info
    config = {"mqtt": [["room1", "primary"], ["alternate", "host"]], "can": {"addr": 1}}
    f.store.save(Snapshot(info, json.dumps(config).encode(), None), "room1", "192.0.2.1", 80)
    asyncio.run(f.broker.subscriptions())
    prefix = "myhome/alternate/$"
    assert {prefix + "can", prefix + "info", "myhome/room1/$can"} <= f.broker.subscribed

    def send(key, msg):
        f.broker.receive(
            SimpleNamespace(topic=prefix + key, payload=json.dumps(msg).encode(), retain=False)
        )

    msg = {"mac": NODE, "known": True, "id": 21}
    send("can", msg)
    assert not f.nodes()
    send("info", dict(info, mac="wrong"))
    send("can", msg)
    assert not f.nodes()
    send("info", info)
    send("can", msg)
    assert f.nodes()[0]["owner"] == f.a
    f.save(1)
    assert not f.nodes() and prefix + "can" not in f.broker.subscribed


def test_discovery_lifecycle(tmp_path):
    async def scenario():
        host = "127.0.0.1"
        server = LocalServer(
            {
                "listeners": {"default": {"type": "tcp", "bind": host + ":0"}},
                "plugins": {
                    "amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}
                },
            }
        )
        await server.start()
        port = server._servers["default"].instance.sockets[0].getsockname()[1]
        store = Store(tmp_path)
        info = {
            "mac": "DE0102030405",
            "mpu": "due",
            "fw": "test",
            "api": 1,
            "active": 1,
            "busy": 0,
            "etag": "v1",
        }
        ram = b'{"mqtt":["board","broker"],"topics":{"root":"lab"},"items":{"desk":[6,22],"th":[14,[35,"meter",{"hum":{"emit":"th/2hum"},"temp":{"emit":"temp2"}}]]}}'
        device = store.get(store.save(Snapshot(info, None, ram), "Office", "192.168.10.11", 80))
        summary = store.history(device["id"])[0]
        relay = summary["relays"][0]
        logs = Logs(store, {})
        broker = Broker(
            store,
            {"mqtt_host": host, "mqtt_port": port},
            on_event=logs.mqtt,
            on_change=logs.subscriptions,
        )
        runner = asyncio.create_task(broker.run())
        try:
            async with asyncio.timeout(12), aiomqtt.Client(host, port) as ha:
                await ha.subscribe("homeassistant/light/#")
                await ha.subscribe(relay["command"])
                await ha.publish(
                    relay["identity"], json.dumps(dict(info, etag="old")), qos=1, retain=True
                )
                await ha.publish(relay["availability"], "ready", qos=1, retain=True)
                while broker.status != "online":
                    await asyncio.sleep(0.01)
                with pytest.raises(StudioError, match="MAC"):
                    await broker.publish(device, summary, relay, "Desk")
                assert not store.publications()
                await ha.publish(relay["identity"], json.dumps(info), qos=1, retain=True)
                await broker.publish(device, summary, relay, "Desk")
                msg = await anext(ha.messages)
                topic = str(msg.topic)
                assert topic.startswith("homeassistant/light/") and topic.endswith("/config")
                payload = json.loads(msg.payload)
                assert payload["command_topic"] == "lab/board/desk" and payload["retain"] is False
                assert payload["state_topic"] == "lab/s_out/desk"
                assert broker.view()[0]["action"] == "sent" and broker.view()[0]["value"] is None
                async with aiomqtt.Client(host, port) as late:
                    await late.subscribe(topic)
                    copy = await anext(late.messages)
                    assert copy.retain and copy.payload == msg.payload
                await ha.publish(relay["state"], "ON", qos=1)
                light_id = broker.view()[0]["id"]
                await broker.publish(device, summary, relay, "Renamed", publication_id=light_id)
                update = await anext(ha.messages)
                assert (
                    str(update.topic) == topic
                    and json.loads(update.payload)["unique_id"] == payload["unique_id"]
                )
                assert broker.view()[0]["value"] == "ON"
                event = logs.view(device["id"], q="ON", source="MQTT")["entries"][0]
                assert event["topic"] == relay["state"]
                await ha.publish("homeassistant/status", "online", qos=1)
                assert (await anext(ha.messages)).payload == update.payload
                (tmp_path / "configuration.yaml").write_text(
                    "mqtt:\n  light:\n    - command_topic: lab/in/desk\n"
                )
                broker.ha = HomeAssistant({}, tmp_path)
                await broker.sync()
                assert broker.view()[0]["action"] == "manual"
                assert relay["state"] not in logs.topics
                with pytest.raises(StudioError, match="ручной"):
                    await broker.publish(device, summary, relay, "Duplicate")
                await broker.remove(device["id"], light_id)
                deletion = await anext(ha.messages)
                assert str(deletion.topic) == topic and not deletion.payload
                assert not broker.view()
                await ha.subscribe("homeassistant/sensor/#")
                await broker.publish(device, summary, relay, "Measurement", "value")
                measurement = await anext(ha.messages)
                assert str(measurement.topic).startswith("homeassistant/sensor/")
                fields = json.loads(measurement.payload)
                assert (
                    fields["state_topic"] == "lab/s_out/desk/set" and "command_topic" not in fields
                )
                await broker.remove(device["id"], broker.view()[0]["id"])
                assert not (await anext(ha.messages)).payload
                assert not logs.topics
                with pytest.raises(StudioError):
                    await broker.remove(device["id"], "unknown")
                sensor = channels(json.loads(ram), info)[1]
                assert sensor["emits"] == ["th/2hum", "lab/s_out/temp2"]
                for path, kind, value in zip(
                    sensor["emits"], ["humidity", "temperature"], ["31.50", "23.00"], strict=True
                ):
                    await ha.publish(path, value, qos=1, retain=True)
                    await broker.publish(device, summary, sensor, kind, kind, state_topic=path)
                    msg = await anext(ha.messages)
                    assert json.loads(msg.payload)["state_topic"] == path
                while any(p["value"] is None for p in broker.view()):
                    await asyncio.sleep(0.01)
                hum, temp = broker.view()
                assert hum["id"] != temp["id"] and [hum["value"], temp["value"]] == [
                    "31.50",
                    "23.00",
                ]
                with pytest.raises(StudioError, match="уже используется"):
                    await broker.publish(
                        device, summary, sensor, "Copy", "sensor", state_topic="th/2hum"
                    )
                await broker.publish(
                    device,
                    summary,
                    sensor,
                    "New",
                    "temperature",
                    state_topic="th/2temp",
                    publication_id=temp["id"],
                )
                msg = await anext(ha.messages)
                assert (
                    str(msg.topic) == temp["topic"]
                    and json.loads(msg.payload)["state_topic"] == "th/2temp"
                )
                assert (
                    "lab/s_out/temp2" not in broker.subscribed and broker.view()[1]["value"] is None
                )
                await broker.remove(device["id"], hum["id"])
                assert (
                    not (await anext(ha.messages)).payload and broker.view()[0]["id"] == temp["id"]
                )
                assert "th/2hum" not in broker.subscribed
        finally:
            runner.cancel()
            with suppress(asyncio.CancelledError):
                await runner
            store.db.close()
            await server.shutdown()

    asyncio.run(scenario())


def test_can_channel_discovery_uses_master_gateway(tmp_path):
    async def scenario():
        store = Store(tmp_path)
        info = {
            "mac": "DE0102030405",
            "mpu": "due",
            "fw": "test",
            "api": 1,
            "active": 1,
            "busy": 0,
            "etag": "v1",
            "saved_etag": "v1",
            "stored": "present",
            "build": {"protected": [7]},
        }
        config = {
            "mqtt": ["edem", "broker"],
            "topics": {"root": "myhome"},
            "items": {"desk": [6, 22]},
            "can": {
                "addr": 14,
                "conf": {
                    "DE:48:4E:03:B3:DF": {
                        "can": {"addr": 22, "name": "sonar"},
                        "items": {"relay1": [[6, 1], 7], "th": [14, []]},
                    }
                },
            },
        }
        device_id = store.save(
            Snapshot(info, None, json.dumps(config).encode()), "Master", "192.0.2.1", 80
        )
        device = store.get(device_id)
        card = store.devices()[0]
        relay = next(c for c in card["channels"] if c["key"] == "sonar/relay1")
        assert relay["item"] == "relay1"
        assert relay["node"] == {"mac": "DE:48:4E:03:B3:DF", "name": "sonar", "addr": 22}
        assert relay["command"] == "myhome/sonar/relay1"
        assert relay["state"] == "myhome/s_out/relay1"
        assert relay["availability"] == "myhome/edem/$state"
        assert relay["identity"] == "myhome/edem/$info"
        assert relay["pin"] == 7  # master's protected pins do not hide the remote pin
        assert [c["key"] for c in card["channels"]] == ["desk", "sonar/relay1", "sonar/th"]

        broker = Broker(store, {"mqtt_host": "host"})
        published = []

        class Client:
            async def subscribe(self, topic):
                pass

            async def unsubscribe(self, topic):
                pass

            async def publish(self, topic, payload, qos=0, retain=False):
                published.append((topic, payload, retain))

        async def verify(relay, summary):
            pass

        broker.client = Client()
        broker.verify = verify
        await broker.publish(device, store.snapshot(device_id).summary(), relay, "Relay")
        topic, payload, retain = published[-1]
        assert topic.startswith("homeassistant/light/lh_") and topic.endswith("/config")
        assert retain is True
        data = json.loads(payload)
        assert data["command_topic"] == "myhome/sonar/relay1"
        assert data["state_topic"] == "myhome/s_out/relay1"
        assert data["availability_topic"] == "myhome/edem/$state"
        view = broker.view()[0]
        assert view["key"] == "sonar/relay1"
        assert view["settings"]["node"] == {
            "mac": "DE:48:4E:03:B3:DF",
            "name": "sonar",
            "addr": 22,
        }

    asyncio.run(scenario())
