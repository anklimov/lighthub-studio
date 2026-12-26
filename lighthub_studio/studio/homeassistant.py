"""Read-only HA adapter. Never return HA config documents to the browser."""

import json
import re
from pathlib import Path

import yaml
from lighthub_core.controller import decode


class HomeAssistant:
    def __init__(self, options, root=Path("/homeassistant")):
        self.options = options
        self.root = root
        self.skip = options.get("skip_manual_mqtt", True)
        self.topics = set()
        self.status = "unavailable"
        self._files = {}

    def refresh(self):
        root = self.root.resolve()
        if self._files and self.status == "checked":
            try:
                if all(p.stat().st_mtime_ns == stamp for p, stamp in self._files.items()):
                    return
            except OSError:
                pass
        topics = set()
        files = {}
        issues = []
        budget = 125000
        visited = set()

        def allowed(p):
            return p.is_relative_to(root) and all(
                not k.startswith(".") for k in p.relative_to(root).parts
            )

        def read(p, scope=""):
            p = p.resolve()
            if (
                not allowed(p)
                or p.suffix not in (".yaml", ".yml")
                or len(files) > 200
                or p.stat().st_size > 4_194_304
            ):
                raise ValueError()
            if (p, scope) in visited:
                return
            visited.add((p, scope))
            files[p] = p.stat().st_mtime_ns
            node = yaml.compose(p.read_bytes(), Loader=yaml.BaseLoader)
            if node:
                walk(node, p.parent, scope)

        def walk(node, parent, scope):
            nonlocal budget
            budget -= 1
            if budget < 0:
                raise ValueError()
            if node.tag.startswith("!include"):
                p = (parent / node.value).resolve()
                if not allowed(p):
                    raise ValueError()
                if node.tag == "!include":
                    read(p, scope)
                elif p.is_dir():
                    files[p] = p.stat().st_mtime_ns
                    for child in sorted(p.rglob("*.yaml")):
                        if allowed(child):
                            read(child, scope)
                else:
                    issues.append("include")
            elif isinstance(node, yaml.SequenceNode):
                for child in node.value:
                    walk(child, parent, scope)
            elif isinstance(node, yaml.MappingNode):
                legacy = any(k.value == "platform" and v.value == "mqtt" for k, v in node.value)
                for k, v in node.value:
                    name = str(k.value).split(" ")[0]
                    if scope == "mqtt" or legacy:
                        if (
                            name.endswith("_topic")
                            and name != "availability_topic"
                            and isinstance(v, yaml.ScalarNode)
                        ):
                            if v.tag.startswith("!") or "{{" in v.value:
                                issues.append("dynamic")
                            else:
                                topics.add(v.value)
                        elif not name.endswith("_topic"):
                            walk(v, parent, "mqtt")
                    elif name == "mqtt":
                        walk(v, parent, "mqtt")
                    elif name in ("packages", "homeassistant") or scope == "packages":
                        walk(v, parent, "packages")
                    elif name in (
                        "light",
                        "climate",
                        "sensor",
                        "switch",
                        "fan",
                        "number",
                        "binary_sensor",
                        "cover",
                        "humidifier",
                        "button",
                    ):
                        walk(v, parent, "platform")

        try:
            read(root / "configuration.yaml")
            self.status = "partial" if issues else "checked"
        except (OSError, ValueError, TypeError, yaml.YAMLError, RecursionError, RuntimeError):
            self.status = "partial" if files else "unavailable"
        self.topics = topics
        self._files = files

    def matches(self, payload, broadcast="in"):
        # Also compare the broadcast path in installations using <root>/in/<item>.
        result = set()
        for key, topic in payload.items():
            if not key.endswith("_topic") or key == "availability_topic":
                continue
            if topic in self.topics:
                result.add(topic)
            if "command" in key:
                parts = topic.split("/")
                if len(parts) >= 3:
                    parts[1] = broadcast
                    if "/".join(parts) in self.topics:
                        result.add("/".join(parts))
        return sorted(result)

    def mqtt_password(self, snapshot):
        """Only for the same broker, port and non-empty user. Never transfer Supervisor tokens."""
        if not snapshot.ram:
            return None
        profiles = decode(snapshot.ram).get("mqtt")
        if not isinstance(profiles, list) or not profiles:
            return None
        if not isinstance(profiles[0], list):
            profiles = [profiles]
        if any(not isinstance(p, list) or len(p) < 4 or not p[3] for p in profiles):
            return None
        try:
            entries = json.loads((self.root / ".storage/core.config_entries").read_bytes())["data"][
                "entries"
            ]
            candidates = [
                entry["data"]
                for entry in entries
                if entry.get("domain") == "mqtt" and not entry.get("disabled_by")
            ]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            candidates = []
        opt = self.options
        if not opt.get("supervisor_mqtt") and opt.get("mqtt_host"):
            candidates.append(
                {
                    "broker": opt["mqtt_host"],
                    "port": opt.get("mqtt_port", 1883),
                    "username": opt.get("mqtt_username"),
                    "password": opt.get("mqtt_password"),
                }
            )
        for c in candidates:
            if not isinstance(c, dict):
                continue
            value = c.get("password")
            if (
                isinstance(value, str)
                and re.fullmatch(r"[!-~]{1,15}", value)
                and all(
                    p[1:4] == [c.get("broker"), c.get("port", 1883), c.get("username")]
                    for p in profiles
                )
            ):
                return value
