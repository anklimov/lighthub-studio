import asyncio
import json
from contextlib import suppress
from types import SimpleNamespace

import aiomqtt
import pytest
from amqtt.broker import Broker as LocalServer
from lighthub_core import StudioError
from lighthub_core.broker import Broker, discovery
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
