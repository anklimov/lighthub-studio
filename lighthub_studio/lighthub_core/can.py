"""CAN discovery v1. A network controller observes the bus, not necessarily its own nodes."""

import re
from collections import defaultdict
from time import monotonic

from . import StudioError
from .controller import decode
from .lhfw import MAX_CAPACITY


def integer(n, low=1, high=255):
    return type(n) is int and low <= n <= high


def mac_key(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?i)(?:[0-9a-f]{12}|[0-9a-f]{2}([:-])(?:[0-9a-f]{2}\1){4}[0-9a-f]{2})", value
    ):
        return None
    return ":".join(re.findall("..", value.upper().replace(":", "").replace("-", "")))


def event(payload):
    if len(payload) > 1024:
        return None
    try:
        msg = decode(payload.decode("utf-8"))
    except (StudioError, UnicodeError):
        return None
    if "ota" in msg:
        if (
            isinstance(msg["ota"], str)
            and re.fullmatch("[0-9a-f]{16}", msg["ota"])
            and integer(msg.get("id"))
            and msg.get("stage")
            in ("entering", "manifest", "writing", "verifying", "trial", "done", "failed")
            and integer(msg.get("verified_bytes"), 0, MAX_CAPACITY)
            and not {
                "mac",
                "known",
                "uptime",
                "status",
                "target",
                "mode",
                "ota_capable",
            }.intersection(msg)
        ):
            return {k: msg[k] for k in ("ota", "id", "stage", "verified_bytes")}
        return None
    addr = msg.get("id")
    extra = {"target", "mode", "ota_capable"}
    if "mac" in msg or "known" in msg:
        mac = mac_key(msg.get("mac"))
        known = msg.get("known")
        if not mac or type(known) is not bool or "uptime" in msg or "status" in msg:
            return None
        if "id" in msg and (not known or not integer(addr)):
            return None
        result = {"mac": mac, "known": known, "id": addr}
        if extra.intersection(msg):
            if (
                not integer(msg.get("target"), 0)
                or msg.get("mode") not in ("app", "boot", "recovery")
                or type(msg.get("ota_capable")) is not bool
            ):
                return None
            result.update({k: msg[k] for k in extra})
        return result
    if not integer(addr) or extra.intersection(msg):
        return None
    if "freeheap" in msg:
        if "uptime" in msg or "status" in msg:
            return None
        return {"id": addr, "freeheap": msg["freeheap"]} if integer(
            msg["freeheap"], 0, 0xFFFFFFFF
        ) else None
    if ("uptime" in msg) == ("status" in msg):
        return None
    if integer(msg.get("uptime"), 0, 0xFFFFFFFF):
        return {"id": addr, "uptime": msg["uptime"]}
    if integer(msg.get("status"), 1, 1023):
        return {"id": addr, "status": msg["status"]}


def addresses(doc):
    """Keep the original key for the editor. Do not silently merge duplicate spellings."""
    can = doc.get("can")
    if not isinstance(can, dict):
        return None, {}, []
    own = can.get("addr")
    nodes, problems = {}, []
    conf = can.get("conf", {})
    if not isinstance(conf, dict):
        return None, {}, ["can.conf должен быть объектом"]
    for key, child in conf.items():
        mac = mac_key(key)
        if not mac or mac in nodes:
            problems.append(f"Некорректный или повторный MAC в can.conf: {key}")
            continue
        opts = child.get("can") if isinstance(child, dict) else None
        if not isinstance(opts, dict):
            opts = {}
        addr, name = opts.get("addr"), opts.get("name")
        nodes[mac] = {
            "key": key,
            "id": addr if integer(addr) else None,
            "name": name if isinstance(name, str) else "",
        }
    return own if integer(own) else None, nodes, problems


def supports(info, field):
    return integer(info.get(field), 1, 1)


class CanRegistry:
    def __init__(self, store):
        self.store = store
        self.masters = {}
        self.lookups = {}  # (observer, mac) -> latest response and optional extended profile
        self.metrics = {}  # (observer, id) -> activity tied to a particular owner and MAC
        self.traffic = {}  # ID-only activity reserves an address but never creates a node
        self.connected = False
        self.on_progress = None

    def refresh(self, devices):
        masters = {}
        for device, name, info, config, profile, draft in devices:
            own, nodes, problems = addresses(config)
            planned, drafts, errors = addresses(draft)
            settings = self.store.can_settings(device)
            if not (
                info.get("can")
                or info.get("can_events")
                or info.get("can_node")
                or info.get("can_ota")
                or "can" in config
                or "can" in draft
                or settings
            ):
                continue
            prior = self.masters.get(device, {})
            if (prior.get("profile"), prior.get("bus", "")) != (profile, settings.get("bus", "")):
                self.forget_source(device)
            if prior.get("nodes") != nodes or prior.get("info", {}).get("etag") != info.get("etag"):
                self.metrics = {
                    k: v
                    for k, v in self.metrics.items()
                    if v["owner"] != device or nodes.get(v["mac"], {}).get("id") == v["id"]
                }
                if prior:
                    self.lookups = {
                        k: v
                        for k, v in self.lookups.items()
                        if k[0] != device or not v["known"] or v.get("etag") == info.get("etag")
                    }
            if not info.get("active") or not config:
                problems.append("Нет снимка активной конфигурации")
            elif "can" not in config:
                problems.append("В активной конфигурации нет секции can")
            if info.get("can_addr") is not None and info["can_addr"] != own:
                problems.append("CAN ID мастера не совпадает со снимком")
            # Keep only bus addressing, never MQTT credentials or nested channel data.
            active_can = (
                {
                    "can": {
                        "addr": own,
                        "conf": {
                            n["key"]: {"can": {"addr": n["id"], "name": n["name"]}}
                            for n in nodes.values()
                        },
                    }
                }
                if "can" in config
                else {}
            )
            masters[device] = {
                "name": name,
                "info": info,
                "profile": profile,
                "addr": own,
                "active_can": active_can,
                "nodes": nodes,
                "draft": drafts,
                "planned": planned,
                "problems": problems + errors,
                "settings": settings,
                "bus": settings.get("bus", ""),
            }
        for device in self.masters.keys() - masters.keys():
            self.forget_source(device)
        self.masters = masters

    def forget_source(self, device):
        self.traffic = {k: t for k, t in self.traffic.items() if k[0] != device}
        for cache in (self.lookups, self.metrics):
            for key in list(cache):
                if key[0] == device or cache[key].get("owner") == device:
                    del cache[key]

    def set_bus(self, device, bus):
        master = self.masters.get(device)
        if not master:
            raise StudioError("Обновите сведения о CAN-мастере.", 409)
        if master["bus"] != bus:
            # Keep MAC observations from their original sources. ID-only evidence
            # cannot move across topology changes.
            self.metrics = {
                k: v for k, v in self.metrics.items() if k[0] != device and v["owner"] != device
            }
            master["bus"] = master["settings"]["bus"] = bus
            self.store.save_can(device, master["settings"])

    def peers(self, device):
        bus = self.masters[device]["bus"]
        return [d for d, m in self.masters.items() if d == device or (bus and m["bus"] == bus)]

    def source(self, device, data=None):
        master = self.masters[device]
        if data is None:
            data = master.get("monitor", {})
        info = data.get("info", {})
        return (
            self.connected
            and not master.get("ambiguous")
            and data.get("state") in (None, "ready")
            and info.get("mac") == master["info"]["mac"]
            and supports(info, "can_events")
            and integer(info.get("active"), 1, 1)
        )

    def available(self, device, now):
        if not self.source(device):
            return False
        data = self.masters[device]["monitor"]
        # A master's heartbeat only measures the observer connection, never node age.
        last = max(data.get("live", 0), data.get("can_live", 0), data.get("connected_at", 0))
        return not last or now - last <= max(90, 3 * data.get("interval", 30))

    def monitor(self, routes, monitors, connected):
        self.connected = connected
        for d, m in self.masters.items():
            prefixes = [p for p, _, _ in m["profile"] if p in routes]
            choices = [monitors[p] for p in prefixes if len(routes[p]) == 1]
            m["ambiguous"] = bool(prefixes and not choices)
            m["monitor"] = max(
                choices,
                default={},
                key=lambda data: (
                    self.source(d, data),
                    max(data.get("live", 0), data.get("can_live", 0)),
                ),
            )

    def stale(self, device):
        master = self.masters[device]
        info = master.get("monitor", {}).get("info", {})
        return bool(
            info
            and any(
                info.get(k) != master["info"].get(k)
                for k in ("mac", "etag", "saved_etag", "active", "fw", "can_addr")
                if k in info
            )
        )

    def binding(self, device, addr, now):
        """Only explicit bus membership permits another observer's ID to resolve a MAC."""
        peers = self.peers(device)
        matches = set()
        for d in peers:
            master = self.masters[d]
            if addr == master["addr"] or addr == master.get("monitor", {}).get("info", {}).get(
                "can_addr"
            ):
                return None
            for mac, node in master["nodes"].items():
                if node["id"] == addr:
                    if self.stale(d):
                        return None
                    matches.add((d, mac))
        for (d, mac), seen in self.lookups.items():
            if (
                d in peers
                and seen["id"] == addr
                and now - seen["at"] <= 90
                and seen["etag"] == self.masters[d].get("monitor", {}).get("info", {}).get("etag")
            ):
                matches.add((d, mac))
        if len(matches) != 1:
            return None
        owner, mac = next(iter(matches))
        for d in peers:
            node = self.masters[d]["nodes"].get(mac)
            seen = self.lookups.get((d, mac))
            if node and (d != owner or node["id"] != addr):
                return None
            if (
                seen
                and not seen.get("previous")
                and now - seen["at"] <= 90
                and ((seen["known"] and d != owner) or (d == owner and seen["id"] != addr))
            ):
                return None
        return owner, mac

    def receive(self, device, payload, data):
        if device not in self.masters or not self.source(device, data):
            return
        msg = event(payload)
        if not msg:
            return
        now = monotonic()
        master = self.masters[device]
        master["monitor"] = data
        data["can_live"] = now
        addr = msg["id"]
        if "ota" in msg:
            if self.on_progress:
                self.on_progress(device, msg)
            return
        if "mac" in msg:
            mac = msg["mac"]
            key = (device, mac)
            old = self.lookups.get(key, {})
            if not old and len(self.lookups) >= 4096:
                return
            details = old.get("details")
            if "mode" in msg:
                details = {
                    "at": now,
                    "mode": msg["mode"],
                    "target": msg["target"],
                    "ota_capable": msg["ota_capable"],
                }
            if old and old["id"] is not None and old["id"] != addr:
                self.metrics = {
                    k: v for k, v in self.metrics.items() if v["mac"] != mac or v["owner"] != device
                }
            self.lookups[key] = {
                "known": msg["known"],
                "id": addr,
                "first": now if old.get("known") and not msg["known"] else old.get("first", now),
                "at": now,
                "details": details,
                "etag": master["monitor"]["info"].get("etag"),
            }
            pending = master["settings"].get("pending", {})
            if addr and pending.get(mac) == [addr, master["info"].get("etag")]:
                del pending[mac]
                self.store.save_can(device, master["settings"])
            return
        self.traffic[device, addr] = now
        binding = self.binding(device, addr, now)
        if binding:
            owner, mac = binding
            key = (device, addr)
            prev = self.metrics.get(key, {})
            if (prev.get("owner"), prev.get("mac")) != binding:
                prev = {}
            if "uptime" in msg:
                # Infer a node's own cadence only from repeated, consistent uptime deltas.
                if "uptime" in prev:
                    delta = msg["uptime"] - prev["uptime"]
                    if delta < 0:
                        prev.pop("period", None)
                        prev.pop("delta", None)
                    elif delta and abs(now - prev["uptime_at"] - delta) <= 2:
                        if abs(prev.get("delta", -2) - delta) <= 1:
                            prev["period"] = delta
                        prev["delta"] = delta
                prev["uptime_at"] = now
            prev.update(msg, at=now, mac=mac, owner=owner)
            self.metrics[key] = prev

    def reservations(self, device, skip_draft=False):
        ids = defaultdict(set)
        for d in self.peers(device):
            m = self.masters[d]
            for addr in [
                m["addr"],
                m["info"].get("can_addr"),
                m.get("monitor", {}).get("info", {}).get("can_addr"),
                None if skip_draft and d == device else m["planned"],
            ]:
                if integer(addr):
                    ids[addr].add((d, None))
            for table in (m["nodes"], {} if skip_draft and d == device else m["draft"]):
                for mac, n in table.items():
                    if n["id"]:
                        ids[n["id"]].add((d, mac))
            for (src, mac), v in self.lookups.items():
                if src == d and v["id"]:
                    ids[v["id"]].add((d, mac))
        peers = self.peers(device)
        for (src, addr), at in self.traffic.items():
            if src in peers and monotonic() - at <= 90 and addr not in ids:
                ids[addr].add((src, "traffic"))
        return ids

    def service_target(self, device, mac, addr, bus, etag, *, ota=False):
        master = self.masters.get(device)
        if (
            not master
            or master["bus"] != bus
            or not etag
            or master["info"].get("etag") != etag
            or not master["addr"]
            or master["problems"]
            or master["nodes"].get(mac, {}).get("id") != addr
            or mac_key(master["info"]["mac"]) == mac
        ):
            raise StudioError("Проверьте активную привязку CAN и снимок мастера.", 409)
        now = monotonic()
        reserved = self.reservations(device)
        if (
            self.binding(device, addr, now) != (device, mac)
            or reserved[addr] != {(device, mac)}
            or reserved[master["addr"]] != {(device, None)}
        ):
            raise StudioError("Конфликт адреса CAN или устаревший снимок мастера.", 409)
        for d, peer in self.masters.items():
            if peer["bus"] != bus:
                continue
            seen = self.lookups.get((d, mac), {})
            if d != device and (mac in peer["nodes"] or mac in peer["draft"] or seen.get("known")):
                raise StudioError("У MAC несколько владельцев. Проверьте шину CAN.", 409)
            details = seen.get("details")
            if (
                ota
                and details
                and now - details["at"] <= 90
                and (details["target"] not in (0, 1) or not details["ota_capable"])
            ):
                raise StudioError(
                    "Профиль lookup несовместим с LightSpot OTA. Проверьте узел.", 409
                )
        return master["addr"]

    def changes(self, device, doc):
        own, nodes, problems = addresses(doc)
        if problems:
            raise StudioError(problems[0], 409)
        used = {own}
        for mac, n in nodes.items():
            if not n["id"] or n["id"] in used:
                raise StudioError(f"{mac}: неверный или занятый CAN ID {n['id']}.", 409)
            used.add(n["id"])
        active = self.masters.get(device, {}).get("nodes", {})
        return {
            mac: n["id"]
            for mac, n in nodes.items()
            if not n["id"] or n["id"] != active.get(mac, {}).get("id")
        }

    def validate(self, device, doc, info, plan):
        """Check the final artifact, not the values offered by a previous UI refresh."""
        changes = self.changes(device, doc)
        own, nodes, _ = addresses(doc)
        if not changes and not plan:
            return {}
        if not plan and device not in self.masters:
            # A standalone project can bootstrap a controller with no active bus.
            return {}
        if device not in self.masters or not own or (plan and not info.get("active")):
            raise StudioError("Нужен активный мастер с адресом CAN.", 409)
        m = self.masters[device]
        if plan:
            if (
                plan.bus != m["bus"]
                or plan.etag != info.get("etag")
                or plan.device != device
                or changes != {plan.mac: plan.id}
                or nodes[plan.mac]["key"] != plan.mac
            ):
                raise StudioError("Привязка или ревизия мастера изменилась. Проверьте проект.", 409)
            if not supports(info, "can_events") or info.get("can_addr") != own or m["addr"] != own:
                raise StudioError("Мастер не подтвердил can_events:1 и свой CAN ID.", 409)
            if not self.available(device, monotonic()) or self.stale(device) or m["problems"]:
                raise StudioError("Обновите снимок мастера и проверьте MQTT.", 409)
            sources = [
                d
                for (d, mac) in self.lookups
                if mac == plan.mac and self.masters[d]["bus"] == m["bus"]
            ]
            if (
                not sources
                or (not m["bus"] and device not in sources)
                or any(self.lookups[d, plan.mac]["known"] for d in sources)
                or not any(self.available(d, monotonic()) for d in sources)
                or monotonic() - min(self.lookups[d, plan.mac]["first"] for d in sources) < 2
            ):
                raise StudioError("Кандидат CAN не подтверждён или уже привязан.", 409)
            if any(
                plan.mac in other["nodes"] or (d != device and plan.mac in other["draft"])
                for d, other in self.masters.items()
                if other["bus"] == m["bus"]
            ):
                raise StudioError("MAC уже привязан. Обновите список устройств.", 409)
            if m["nodes"].keys() - nodes.keys():
                raise StudioError(
                    "В проекте отсутствуют действующие узлы CAN. Сверьте проект с мастером.", 409
                )
        used = self.reservations(device, skip_draft=True)
        if plan:
            for addr, bindings in used.items():
                if len(bindings) > 1:
                    raise StudioError(f"Конфликт CAN ID {addr} на выбранной шине.", 409)
        if used.get(own, set()) - {(device, None)}:
            raise StudioError(f"Конфликт адреса мастера CAN {own}.", 409)
        for mac, node in nodes.items():
            addr = node["id"]
            if not addr or addr == own or used.get(addr, set()) - {(device, mac)}:
                raise StudioError(f"{mac}: неверный или занятый CAN ID {addr}.", 409)
            used[addr].add((device, mac))
            for other in self.peers(device):
                peer = self.masters[other]
                if other != device and (
                    mac in peer["nodes"]
                    or mac in peer["draft"]
                    or self.lookups.get((other, mac), {}).get("known")
                ):
                    raise StudioError(f"{mac}: уже привязан к {peer['name']}.", 409)
        return changes

    def applied(self, device, project, changes, etag, started):
        settings = self.store.can_settings(device)
        settings["deployed"] = [project, etag]
        pending = settings.setdefault("pending", {})
        for mac, (addr, previous) in list(pending.items()):
            if previous == self.masters[device]["info"].get("etag"):
                pending[mac] = [addr, etag]
            else:
                del pending[mac]
        for mac, addr in changes.items():
            seen = self.lookups.get((device, mac), {})
            if seen.get("at", -1) >= started and seen.get("id") == addr:
                pending.pop(mac, None)
                seen["etag"] = etag
            else:
                pending[mac] = [addr, etag]
                if seen and seen["at"] < started:
                    seen["previous"] = True
        self.store.save_can(device, settings)
        if device in self.masters:
            self.masters[device]["settings"] = settings

    def view(self, health=None):
        now = monotonic()
        masters = {}
        reservations = {}
        groups = defaultdict(set)
        for d, m in self.masters.items():
            info = m.get("monitor", {}).get("info", {})
            problems = list(m["problems"])
            if m.get("ambiguous"):
                problems.append("Один MQTT-префикс у нескольких контроллеров")
            if self.stale(d):
                problems.append("Снимок устарел · проверьте HTTP")
            if (health or {}).get(d, {}).get("state") in ("error", "offline"):
                problems.append("Мастер недоступен по HTTP")
            if info and info.get("mac") != m["info"]["mac"]:
                problems.append("MAC в MQTT не совпадает с мастером")
            if info and supports(info, "can_events") != supports(m["info"], "can_events"):
                problems.append("Версия can_events в HTTP и MQTT различается · проверьте HTTP")
            if not self.available(d, now):
                problems.append(
                    "Нет связи с CAN-мостом"
                    if supports(m["info"], "can_events")
                    else "Требуется прошивка с can_events:1"
                )
            elif not m["addr"]:
                problems.append("Нет CAN ID мастера в активной конфигурации")
            reserved = self.reservations(d)
            reservations[d] = reserved
            if m["addr"] and len(reserved[m["addr"]]) > 1:
                problems.append(f"Конфликт адреса мастера {m['addr']}")
            masters[d] = {
                "bus": m["bus"],
                "addr": m["addr"],
                "name": m["name"],
                "problems": problems,
                "events": supports(m["info"], "can_events") and supports(info, "can_events"),
                "node": supports(m["info"], "can_node"),
                "ota": supports(m["info"], "can_ota"),
                "command": supports(m["info"], "can"),
                "etag": m["info"].get("etag"),
                "used": sorted(reserved),
            }
            for mac in m["nodes"].keys() | m["draft"].keys():
                groups[m["bus"], mac].add(d)
        for d, mac in self.lookups:
            groups[self.masters[d]["bus"], mac].add(d)
        nodes = []
        for (bus, mac), devices in sorted(groups.items()):
            seen = {d: self.lookups[d, mac] for d in devices if (d, mac) in self.lookups}
            owners = sorted(
                d
                for d in devices
                if mac in self.masters[d]["nodes"] or seen.get(d, {}).get("known")
            )
            drafts = sorted(d for d in devices if mac in self.masters[d]["draft"])
            candidate = not owners and not drafts
            if candidate and now - min(v["first"] for v in seen.values()) < 2:
                continue
            owner = (owners or drafts or [None])[0]
            m = self.masters.get(owner, {})
            active = m.get("nodes", {}).get(mac)
            draft = m.get("draft", {}).get(mac)
            node = active or draft or {}
            addr = active["id"] if active else seen.get(owner, {}).get("id") or node.get("id")
            problems = []
            if len(set(owners + drafts)) > 1:
                problems.append(
                    "Несколько владельцев: "
                    + ", ".join(masters[d]["name"] for d in sorted(set(owners + drafts)))
                )
            if owner:
                problems.extend(masters[owner]["problems"])
                if not addr or (owner in seen and seen[owner]["known"] and not seen[owner]["id"]):
                    problems.append("Нет корректного CAN ID · исправьте can.addr")
                if (
                    active
                    and owner in seen
                    and not seen[owner].get("previous")
                    and seen[owner]["id"] != addr
                ):
                    problems.append("Ответ мастера расходится с can.conf")
                if addr and reservations[owner].get(addr, set()) - {(owner, mac)}:
                    problems.append(f"Конфликт CAN ID {addr}")
                if not active:
                    problems.append(
                        "Только в проекте · ожидается применение"
                        if not owners
                        else "Обновите снимок мастера"
                    )
                elif not draft or draft["id"] != addr:
                    problems.append("Привязка в проекте отличается от активной")
            details = [v["details"] for v in seen.values() if v["details"]]
            profile = {}
            if details:
                newest = max(details, key=lambda x: x["at"])
                profile = dict(newest, age=int(now - newest["at"]))
                del profile["at"]
                if len({v["target"] for v in details if v["target"] and now - v["at"] <= 90}) > 1:
                    problems.append("Несовместимые аппаратные профили")
            metrics = {
                d: v
                for (d, i), v in self.metrics.items()
                if i == addr
                and v["mac"] == mac
                and v["owner"] == owner
                and self.binding(d, i, now) == (owner, mac)
            }
            times = {d: v["at"] for d, v in seen.items()}
            for d, v in metrics.items():
                times[d] = max(times.get(d, 0), v["at"])
            age = int(now - max(times.values())) if times else None
            peers = self.peers(next(iter(devices))) if bus else sorted(devices)
            if candidate:
                for d in peers:
                    problems.extend(f"{masters[d]['name']}: {p}" for p in masters[d]["problems"])
            connected = any(self.available(d, now) for d in peers)
            latest = max(metrics.values(), key=lambda x: x.get("at", -1), default={})
            timeout = max(90, 3 * latest.get("period", 0))
            state = (
                "unknown"
                if not connected
                else "fresh"
                if age is not None and age < timeout
                else "stale"
            )
            pending = m.get("settings", {}).get("pending", {}).get(mac)
            nodes.append(
                {
                    "mac": mac,
                    "bus": bus,
                    "owner": owner,
                    "id": addr,
                    "name": node.get("name", ""),
                    "candidate": candidate,
                    "active": bool(active and addr),
                    "confirmed": bool(
                        active
                        and addr
                        and seen.get(owner, {}).get("id") == addr
                        and not self.stale(owner)
                    ),
                    "scheme": draft and draft["key"],
                    "problems": problems,
                    "profile": profile,
                    "age": age,
                    "uptime": latest.get("uptime"),
                    "freeheap": latest.get("freeheap"),
                    "state": state,
                    "waiting": bool(active and pending == [addr, m["info"].get("etag")]),
                    "sources": [
                        {
                            "device": d,
                            "age": int(now - times[d]),
                            "known": seen.get(d, {}).get("known"),
                        }
                        for d in sorted(times)
                    ],
                    "choices": [d for d in peers if self.source(d) and not masters[d]["problems"]]
                    if candidate
                    else [],
                }
            )
        return {"masters": masters, "nodes": nodes}
