import asyncio
import json
import re
import ssl
from uuid import uuid4

import aiomqtt

from . import StudioError
from .channels import destinations, render
from .controller import decode


def discovery(device, channel, relay, name, template=None, subpath=""):
    project = "lh_" + device["id"]
    return {
        "name": name,
        "unique_id": f"{project}_{channel}",
        "device": {"identifiers": [project], "name": device["name"], "manufacturer": "LightHub"},
        **render(relay, template, subpath)[1],
    }


class Broker:
    def __init__(self, store, options, ha=None, on_event=None, on_change=None):
        self.ha = ha
        self.on_event = on_event
        self.on_change = on_change
        self.store = store
        self.options = options
        self.prefix = options.get("discovery_prefix", "homeassistant")
        if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", self.prefix):
            raise ValueError("Invalid discovery_prefix")
        self.identity = f"{options.get('mqtt_host')}:{options.get('mqtt_port', 1883)}/{self.prefix}"
        self.client = None
        self.values = {}
        self.lock = asyncio.Lock()
        self.sync_failed = False

    @property
    def status(self):
        if not self.options.get("mqtt_host"):
            return "missing"
        return "online" if self.client else "offline"

    def view(self):
        result = []
        for row in self.store.publications():
            payload = json.loads(row["payload"])
            same = row["broker"] == self.identity
            result.append(
                {
                    "device": row["device"],
                    "key": row["item"],
                    "name": payload["name"],
                    "action": row["action"] if same else "other",
                    "value": self.values.get(
                        payload.get("state_topic", payload.get("mode_state_topic"))
                    )
                    if same
                    else None,
                    "availability": self.values.get(payload["availability_topic"])
                    if same
                    else None,
                    "topic": row["topic"],
                }
            )
        return result

    def connect(self):
        opt = self.options
        return aiomqtt.Client(
            opt["mqtt_host"],
            opt.get("mqtt_port", 1883),
            username=opt.get("mqtt_username") or None,
            password=opt.get("mqtt_password") or None,
            tls_context=ssl.create_default_context() if opt.get("mqtt_tls") else None,
            timeout=6,
            max_queued_incoming_messages=128,
        )

    async def run(self):
        opt = self.options
        if not opt.get("mqtt_host"):
            return
        while True:
            try:
                async with self.connect() as client:
                    self.client = client
                    birth = self.prefix + "/status"
                    await client.subscribe(birth)
                    await self.sync()
                    async for msg in client.messages:
                        topic = str(msg.topic)
                        if topic == birth:
                            if msg.payload == b"online" and not msg.retain:
                                await asyncio.sleep(1)
                                await self.sync()
                        else:
                            value = msg.payload.decode("utf8", "replace")
                            if not re.fullmatch(
                                r"(?:[0-9., +%-]{1,48}|ON|OFF|ready|disconnected|HEAT|COOL|AUTO|DRY|FAN_ONLY|HALT)",
                                value,
                            ):
                                value = f"[{len(msg.payload)} Б]"
                            if self.on_event:
                                self.on_event(topic, value)
                            self.values[topic] = value
            except (aiomqtt.MqttError, OSError, TimeoutError, StudioError):
                pass
            finally:
                self.client = None
                self.values.clear()
            await asyncio.sleep(8)

    async def sync(self):
        async with self.lock:
            if self.ha and self.ha.skip:
                await asyncio.to_thread(self.ha.refresh)
            self.sync_failed = False
            try:
                for row in self.store.publications():
                    if row["broker"] == self.identity:
                        await self.deliver(row)
            finally:
                if self.on_change:
                    self.on_change(self)

    async def deliver(self, row):
        # The only retained writes are to discovery topics owned by this database.
        client = self.client
        removing = row["action"] == "remove"
        payload = json.loads(row["payload"])
        try:
            if not client:
                raise StudioError("Брокер MQTT недоступен.", 503)
            if not removing:
                if self.ha and self.ha.skip:
                    snap = self.store.snapshot(row["device"])
                    topics = decode(snap.ram).get("topics", {}) if snap.ram else {}
                    broadcast = topics.get("bcst", "in") if isinstance(topics, dict) else "in"
                    if self.ha.matches(payload, broadcast):
                        self.store.action(row["channel"], "manual")
                        return
                for topic in {
                    v for k, v in payload.items() if k.endswith("_topic") and "command" not in k
                }:
                    await client.subscribe(topic)
            await client.publish(
                row["topic"], b"" if removing else row["payload"], qos=1, retain=True
            )
            self.store.action(row["channel"], "removed" if removing else "sent")
        except (aiomqtt.MqttError, OSError, TimeoutError):
            self.sync_failed = True
            raise StudioError(
                "Нет подтверждения MQTT. Действие сохранено для повторной отправки.", 503
            ) from None

    async def verify(self, relay, summary):
        """Check the selected broker against HTTP without issuing any device command."""
        if not self.client:
            raise StudioError("Проверьте подключение Studio к MQTT.", 503)
        try:
            async with asyncio.timeout(7), self.connect() as check:
                await check.subscribe(relay["identity"])
                await check.subscribe(relay["availability"])
                ready = matched = False
                async for msg in check.messages:
                    if str(msg.topic) == relay["identity"]:
                        if len(msg.payload) > 16384:
                            break
                        info = json.loads(msg.payload)
                        matched = isinstance(info, dict) and all(
                            info.get(k) == summary[k] for k in ("mac", "etag", "mpu", "active")
                        )
                        if not matched or info.get("busy") != 0:
                            break
                    else:
                        ready = msg.payload == b"ready"
                    if matched and ready:
                        return
        except (ValueError, RecursionError, aiomqtt.MqttError, OSError, TimeoutError):
            pass
        raise StudioError(
            "MQTT не подтвердил MAC, ревизию и ready. Проверьте брокер или повторите через 20 секунд.",
            409,
        )

    async def publish(
        self, device, summary, relay, name, template=None, subpath="", allow_manual=False
    ):
        async with self.lock:
            domain, fields = render(relay, template, subpath)
            if self.ha:
                await asyncio.to_thread(self.ha.refresh)
                if self.ha.matches(fields, relay.get("broadcast", "in")) and (
                    self.ha.skip or not allow_manual
                ):
                    raise StudioError("Найден ручной MQTT-канал в HA. Проверьте конфигурацию.", 409)
            await self.verify(relay, summary)
            old = self.store.publication(device["id"], relay["key"])
            for row in self.store.publications():
                if old and row["channel"] == old["channel"]:
                    self.same_broker(row)
                    if not row["topic"].startswith(f"{self.prefix}/{domain}/"):
                        raise StudioError("Для смены типа сущности удалите старую публикацию.", 409)
                    continue
                other = json.loads(row["payload"])
                if row["broker"] == self.identity and destinations(other) & destinations(fields):
                    raise StudioError("Этот топик уже используется другим каналом Studio.", 409)
            channel = old["channel"] if old else uuid4().hex
            topic = f"{self.prefix}/{domain}/lh_{device['id']}/ch_{channel}/config"
            payload = discovery(device, channel, relay, name, template, subpath)
            self.store.queue(device["id"], relay["key"], channel, self.identity, topic, payload)
            if self.on_change:
                self.on_change(self)  # retained state can arrive during subscribe
            await self.deliver(self.store.publication(device["id"], relay["key"]))

    def same_broker(self, row):
        if row["broker"] != self.identity:
            raise StudioError("Верните прежний брокер и префикс перед удалением публикации.", 409)

    async def remove(self, device, key):
        async with self.lock:
            row = self.store.publication(device, key)
            if not row or row["action"] == "removed":
                raise StudioError("Публикация не найдена.", 404)
            self.same_broker(row)
            if not self.client:
                raise StudioError("Брокер MQTT недоступен.", 503)
            self.store.action(row["channel"], "remove")
            if self.on_change:
                self.on_change(self)
            await self.deliver(self.store.publication(device, key))
