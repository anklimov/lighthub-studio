import asyncio
import json
import re
from collections import deque
from datetime import UTC, datetime


class Logs(asyncio.DatagramProtocol):
    def __init__(self):
        self.udp = deque(maxlen=400)
        self.state = "UDP выключен"
        self.transport = None

    async def start(self, options):
        port = options.get("syslog_port", 0)
        if not port:
            return
        try:
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: self, local_addr=(options.get("interface_ip") or "0.0.0.0", port)
            )
            self.state = f"UDP :{port}"
        except OSError:
            self.state = f"Не удалось открыть UDP :{port}"

    def datagram_received(self, data, addr):
        value = data[:1024].decode("utf8", "replace").strip()
        if re.search(
            r"pass|secret|pwd|token|authorization|\"mqtt\"|credential", value, re.IGNORECASE
        ):
            return
        self.udp.append({"time": datetime.now(UTC).isoformat(), "topic": addr[0], "value": value})

    def view(self, row, broker):
        topics = set()
        for pub in broker.store.publications():
            if pub["device"] == row["id"] and pub["broker"] == broker.identity:
                topics.update(
                    v for k, v in json.loads(pub["payload"]).items() if k.endswith("_topic")
                )
        entries = [e for e in broker.events if e["topic"] in topics]
        entries.extend(e for e in self.udp if e["topic"] == row["ip"])
        return {
            "state": self.state,
            "entries": sorted(entries, key=lambda e: e["time"], reverse=True)[:100],
        }
