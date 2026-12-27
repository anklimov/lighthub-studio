import asyncio
import json
from contextlib import suppress

import aiomqtt
import pytest
from amqtt.broker import Broker as LocalServer
from lighthub_core import StudioError
from lighthub_core.broker import Broker
from lighthub_core.controller import Snapshot
from lighthub_core.store import Store
from studio.homeassistant import HomeAssistant
from studio.logs import Logs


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
        ram = b'{"mqtt":["board","broker"],"topics":{"root":"lab"},"items":{"desk":[6,22]}}'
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
                await broker.publish(device, summary, relay, "Renamed")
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
                await broker.remove(device["id"], relay["key"])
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
                await broker.remove(device["id"], relay["key"])
                assert not (await anext(ha.messages)).payload
                assert not logs.topics
                with pytest.raises(StudioError):
                    await broker.remove(device["id"], "unknown")
        finally:
            runner.cancel()
            with suppress(asyncio.CancelledError):
                await runner
            store.db.close()
            await server.shutdown()

    asyncio.run(scenario())
