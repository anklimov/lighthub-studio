import asyncio
import json
import re
import ssl
from time import monotonic
from uuid import uuid4

import aiomqtt

from . import StudioError
from .can import CanRegistry
from .channels import TEMPLATES, destinations, render
from .controller import CAN_FIELDS, MONITOR_TOPICS, channels, decode, monitor_profiles
from .document import TOKEN
from .maintenance import push_revision
from .projects import Projects


def discovery(device, channel, relay, name, template=None, subpath="", state_topic=""):
    project = "lh_" + device["id"]
    return {
        "name": name,
        "unique_id": f"{project}_{channel}",
        "device": {"identifiers": [project], "name": device["name"], "manufacturer": "LightHub"},
        **render(relay, template, subpath, state_topic)[1],
    }


def legacy_settings(payload, relay):
    # Older databases kept only the rendered Discovery payload.
    if relay:
        for kind in TEMPLATES:
            try:
                fields = render(relay, kind)[1]
                field = next(
                    k for k in fields if k.endswith("_topic") and k != "availability_topic"
                )
                base = relay["command" if "command" in field else "state"]
                suffix = fields[field][len(base) :]
                path = payload.get(field, "").removeprefix(base)
                if suffix:
                    path = path.removesuffix(suffix)
                path = path.lstrip("/")
                if render(relay, kind, path)[1] == {
                    k: v for k, v in payload.items() if k not in ("name", "unique_id", "device")
                }:
                    return {"template": kind, "subpath": path, "state_topic": ""}
            except StudioError:
                continue
    return None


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
        self.subscribed = set()
        self.profiles = {}
        self.routes = {}
        self.monitors = {}
        self.version = None
        self.can = CanRegistry(store)
        self.projects = Projects(store)
        self.profile_version = None
        self.lock = asyncio.Lock()
        self.sync_failed = False

    @property
    def status(self):
        if not self.options.get("mqtt_host"):
            return "missing"
        return "online" if self.client else "offline"

    def view(self):
        result = []
        legacy = {}
        for row in self.store.publications():
            payload = json.loads(row["payload"])
            same = row["broker"] == self.identity
            device = row["device"]
            state = payload.get("state_topic", payload.get("mode_state_topic"))
            if row["settings"]:
                settings = json.loads(row["settings"])
            else:
                if device not in legacy:
                    snap = self.store.snapshot(device)
                    legacy[device] = {
                        c["key"]: c for c in channels(snap.active_config(), snap.info)
                    }
                settings = legacy_settings(payload, legacy[device].get(row["item"]))
            result.append(
                {
                    "id": row["channel"],
                    "settings": settings,
                    "entity": self.ha.entity(payload["unique_id"]) if self.ha and same else None,
                    "state_topic": state,
                    "device": row["device"],
                    "key": row["item"],
                    "name": payload["name"],
                    "action": row["action"] if same else "other",
                    "value": self.values.get(state) if same else None,
                    "availability": self.values.get(payload["availability_topic"])
                    if same
                    else None,
                    "topic": row["topic"],
                }
            )
        return result

    def telemetry(self, device):
        prefix = self.profiles.get(device["id"])
        if self.status == "offline":
            return {"state": "broker_offline"}
        if not prefix or not self.client:
            return None
        data = self.monitors[prefix]
        now = monotonic()
        info = data.get("info", {})
        if info and info.get("mac") != device["mac"]:
            return {"state": "mismatch"}
        if not info and list(self.profiles.values()).count(prefix) > 1:
            return {"state": "ambiguous"}
        interval = data.get("interval", 30)
        limit = max(90, interval * 3)
        state = data.get("state")
        if state == "disconnected":
            return {"state": "offline"}
        if not data.get("live"):
            status = "retained" if data else "waiting"
        elif now - data["live"] > limit:
            status = "stale"
        elif info.get("busy"):
            status = "busy"
        elif state == "ready" or (state is None and info.get("active") == 1):
            status = "online"
        else:
            status = "waiting"
        result = {
            "state": status,
            "changed": any(
                k in info and info[k] != device["snapshot"].get(k)
                for k in ("etag", "saved_etag", "fw", "active")
            ),
        }
        for key in ("uptime", "freeheap"):
            if key in data and now - data[key][1] <= limit:
                result[key] = data[key][0]
        return result

    def receive(self, msg):
        topic = str(msg.topic)
        if topic not in self.subscribed:
            return
        prefix, _, key = topic.partition("/$")
        if prefix in self.monitors and key:
            d = self.monitors[prefix]
            if key == "can":
                routes = self.routes.get(prefix, ())
                if not msg.retain and len(routes) == 1:
                    self.can.receive(next(iter(routes)), msg.payload, d)
                return
            if key == "info":
                try:
                    info = decode(msg.payload) if len(msg.payload) <= 16384 else None
                    if isinstance(info, dict) and isinstance(info.get("mac"), str):
                        d["info"] = {
                            k: info[k]
                            for k in (
                                "mac",
                                "etag",
                                "saved_etag",
                                "fw",
                                "active",
                                "busy",
                                *CAN_FIELDS,
                            )
                            if k in info
                        }
                        if not msg.retain:
                            d["live"] = monotonic()
                        else:
                            d.setdefault("connected_at", monotonic())
                    else:
                        d.pop("info", None)
                except StudioError:
                    d.pop("info", None)
                return
            if key.startswith("stats/"):
                name = key[6:]
                if re.fullmatch(rb"\d{1,10}", msg.payload):
                    n = int(msg.payload)
                    if name == "interval":
                        if 1 <= n <= 3600:
                            d[name] = n
                    else:
                        d[name] = (n, monotonic())
                        if not msg.retain:
                            d["live"] = monotonic()
                return
            if key == "state":
                d["state"] = (
                    msg.payload.decode()
                    if msg.payload in (b"ready", b"disconnected")
                    else "unknown"
                )
                if not msg.retain:
                    d["live"] = monotonic()
        value = msg.payload.decode("utf8", "replace")
        if not re.fullmatch(
            r"(?:[0-9., +%-]{1,48}|ON|OFF|ready|disconnected|HEAT|COOL|AUTO|DRY|FAN_ONLY|HALT)",
            value,
        ):
            value = f"[{len(msg.payload)} Б]"
        if self.on_event:
            self.on_event(topic, value)
        self.values[topic] = value

    def profile_versions(self):
        return tuple(
            self.store.db.execute(
                """SELECT d.id,d.latest,d.name,p.id,p.revision FROM device d
               LEFT JOIN project p ON p.device=d.id ORDER BY d.id"""
            )
        )

    def refresh_profiles(self):
        version = self.profile_versions()
        if version != self.profile_version:
            self.profiles = {}
            routes = {}
            devices = []
            for device, _, name, pid, revision in version:
                snap = self.store.snapshot(device)
                config = snap.active_config()
                draft = {}
                if pid:
                    raw = self.projects.artifact(pid, revision)
                    draft = decode(raw)
                    # A pending Flash update can leave the last deployed revision in RAM.
                    if not snap.source and snap.info.get("active") and snap.info.get("etag"):
                        compact = "".join(TOKEN.findall(raw.decode())).encode()
                        if push_revision(compact) == snap.info["etag"]:
                            config = draft
                if not config and snap.info.get("active") and snap.info.get("etag"):
                    config = self.store.previous_active_config(device, snap.info["etag"])
                profiles = monitor_profiles(config)
                prior = self.can.masters.get(device)
                if (
                    not config
                    and prior
                    and snap.info.get("active")
                    and snap.info.get("etag")
                    and prior["info"].get("etag") == snap.info["etag"]
                ):
                    # Preserve the verified active bus while Push has only replaced Flash.
                    config = prior["active_can"]
                    profiles = prior["profile"]
                if profiles:
                    self.profiles[device] = profiles[0][0]
                for prefix, _, _ in profiles:
                    routes.setdefault(prefix, set()).add(device)
                devices.append((device, name, snap.info, config, profiles, draft))
            self.routes = routes
            self.monitors = {p: self.monitors.get(p, {}) for p in routes}
            self.can.refresh(devices)
            self.profile_version = version
        self.can.monitor(self.routes, self.monitors, bool(self.client))
        return version

    async def subscriptions(self):
        self.version = self.refresh_profiles()
        wanted = {f"{p}/${k}" for p in self.monitors for k in MONITOR_TOPICS}
        for row in self.store.publications():
            if row["broker"] == self.identity and row["action"] not in ("manual", "remove"):
                wanted.update(
                    v
                    for k, v in json.loads(row["payload"]).items()
                    if k.endswith("_topic") and "command" not in k
                )
        if self.on_change:
            self.on_change(self)
        client = self.client
        if not client:
            return
        for topic in self.subscribed - wanted:
            await client.unsubscribe(topic)
            self.subscribed.discard(topic)
            self.values.pop(topic, None)
        # Subscribe to the identity first, before accepting live CAN evidence.
        for topic in sorted(wanted - self.subscribed, key=lambda t: not t.endswith("/$info")):
            self.subscribed.add(topic)
            try:
                await client.subscribe(topic)
            except (aiomqtt.MqttError, OSError, TimeoutError):
                self.subscribed.discard(topic)
                raise

    async def watch(self):
        # Consume incoming retained messages concurrently with initial subscriptions.
        await self.sync()
        while True:
            await asyncio.sleep(3)
            async with self.lock:
                if self.client and self.profile_versions() != self.version:
                    await self.subscriptions()

    async def listen(self, client, birth):
        async for msg in client.messages:
            if str(msg.topic) == birth:
                if msg.payload == b"online" and not msg.retain:
                    await asyncio.sleep(1)
                    await self.sync()
            else:
                self.receive(msg)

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
                    tasks = [
                        asyncio.create_task(self.listen(client, birth)),
                        asyncio.create_task(self.watch()),
                    ]
                    try:
                        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
            except (aiomqtt.MqttError, OSError, TimeoutError, StudioError):
                pass
            finally:
                self.client = None
                self.values.clear()
                self.subscribed.clear()
                self.monitors.clear()
                self.profiles.clear()
                self.routes.clear()
                self.version = None
                self.profile_version = None
                self.can.monitor({}, {}, False)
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
                await self.subscriptions()

    async def deliver(self, row):
        # The only retained writes are to discovery topics owned by this database.
        client = self.client
        removing = row["action"] == "remove"
        payload = json.loads(row["payload"])
        try:
            if not client:
                raise StudioError("Брокер MQTT недоступен.", 503)
            if not removing and self.ha and self.ha.skip:
                snap = self.store.snapshot(row["device"])
                config = snap.active_config()
                if any(self.ha.conflicts(payload, config, row["item"])):
                    self.store.action(row["channel"], "manual")
                    return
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

    def check_destination(self, device, key, publication_id, domain, fields):
        old = self.store.publication(device, publication_id) if publication_id else None
        if publication_id:
            if not old or old["item"] != key or old["action"] == "remove":
                raise StudioError("Публикация изменилась. Обновите список.", 409)
            self.same_broker(old)
            if not old["topic"].startswith(f"{self.prefix}/{domain}/"):
                raise StudioError("Для смены типа сущности удалите старую публикацию.", 409)
        used = destinations(fields)
        for row in self.store.publications():
            if row["channel"] == publication_id or row["broker"] != self.identity:
                continue
            other = json.loads(row["payload"])
            if destinations(other) & used:
                raise StudioError(
                    f"Топик уже используется в Studio: «{other['name']}». Выберите другой или измените публикацию.",
                    409,
                )

    async def publish(
        self,
        device,
        summary,
        relay,
        name,
        template=None,
        subpath="",
        allow_manual=False,
        state_topic="",
        publication_id=None,
    ):
        async with self.lock:
            domain, fields = render(relay, template, subpath, state_topic)
            if self.ha:
                await asyncio.to_thread(self.ha.refresh)
                config = self.store.snapshot(device["id"]).active_config()
                if any(self.ha.conflicts(fields, config, relay["key"])) and (
                    self.ha.skip or not allow_manual
                ):
                    raise StudioError("Найден ручной MQTT-канал в HA. Проверьте конфигурацию.", 409)
            self.check_destination(device["id"], relay["key"], publication_id, domain, fields)
            await self.verify(relay, summary)
            channel = publication_id or uuid4().hex
            topic = f"{self.prefix}/{domain}/lh_{device['id']}/ch_{channel}/config"
            payload = discovery(device, channel, relay, name, template, subpath, state_topic)
            settings = {
                "template": template or relay["template"],
                "subpath": subpath,
                "state_topic": state_topic,
            }
            if relay.get("node"):
                settings["node"] = relay["node"]
            self.store.queue(
                device["id"],
                relay["key"],
                channel,
                self.identity,
                topic,
                payload,
                settings,
            )
            await self.update_subscriptions()
            await self.deliver(self.store.publication(device["id"], channel))

    async def update_subscriptions(self):
        try:
            await self.subscriptions()
        except (aiomqtt.MqttError, OSError, TimeoutError):
            self.sync_failed = True
            self.version = None
            raise StudioError("Брокер не подтвердил обновление подписок MQTT.", 503) from None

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
            await self.deliver(self.store.publication(device, key))
            await self.update_subscriptions()
