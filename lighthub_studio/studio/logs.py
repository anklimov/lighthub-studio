"""Bounded controller journal. No disk or database work in the UDP callback."""

import asyncio
import heapq
import json
import re
import socket
import sqlite3
from collections import defaultdict, deque
from contextlib import closing
from datetime import UTC, datetime
from time import time_ns

from cryptography.exceptions import InvalidTag
from lighthub_core import StudioError

SENSITIVE = re.compile(r'pass|secret|pwd|token|authorization|"mqtt"|credential', re.IGNORECASE)


class Logs(asyncio.DatagramProtocol):
    def __init__(self, store, options):
        self.store = store
        self.limit = max(100, min(10000, options.get("log_limit", 2000)))
        self.persist = options.get("log_persist", False)
        self.port = options.get("syslog_port", 0)
        self.state = "UDP выключен"
        self.transport = None
        self.rings = defaultdict(lambda: deque(maxlen=self.limit))
        self.topics = defaultdict(set)
        self.filtered = 0
        self.unknown = 0
        self.rotated = 0
        self.storage_error = False
        self.stop = asyncio.Event()
        self.cursor = 0
        self.reindex()
        db = store.db
        db.execute("""CREATE TABLE IF NOT EXISTS controller_log (
            device TEXT REFERENCES device ON DELETE CASCADE,
            seq INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(device, seq)
        )""")
        with db:
            if not self.persist:
                db.execute("DELETE FROM controller_log")
            for device in self.names:
                self.prune(db, device)
        for row in db.execute("SELECT * FROM controller_log ORDER BY seq"):
            device, seq = row["device"], row["seq"]
            self.cursor = seq
            try:
                data = json.loads(store.open(f"log:{device}:{seq}", row["data"]))
            except (InvalidTag, StudioError, ValueError, IndexError):
                self.storage_error = True
                continue
            self.rings[device].append(data)
        self.saved = self.cursor

    def reindex(self):
        self.names = {}
        self.ips = {}
        for row in self.store.db.execute("SELECT id,name,ip FROM device"):
            self.names[row["id"]] = row["name"]
            ip = row["ip"]
            # A shared source address cannot identify an individual board.
            self.ips[ip] = row["id"] if ip not in self.ips else None
        for device in self.rings.keys() - self.names.keys():
            del self.rings[device]

    def subscriptions(self, broker):
        self.topics.clear()
        for pub in self.store.publications():
            if pub["broker"] == broker.identity and pub["action"] not in ("manual", "remove"):
                for key, topic in json.loads(pub["payload"]).items():
                    if key.endswith("_topic") and "command" not in key:
                        self.topics[topic].add(pub["device"])

    def prune(self, db, device):
        db.execute(
            """DELETE FROM controller_log WHERE device=? AND seq <= (
            SELECT seq FROM controller_log WHERE device=? ORDER BY seq DESC LIMIT 1 OFFSET ?
        )""",
            (device, device, self.limit),
        )

    def write_batch(self, pending):
        # A separate connection keeps encryption and disk sync off the UDP loop.
        with closing(sqlite3.connect(self.store.database, timeout=1)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            for device, entries in pending.items():
                for start in range(0, len(entries), 500):
                    rows = [
                        (device, e["seq"], self.store.seal(f"log:{device}:{e['seq']}", e))
                        for e in entries[start : start + 500]
                    ]
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        # The board may have been deleted while encrypting.
                        if not db.execute("SELECT 1 FROM device WHERE id=?", (device,)).fetchone():
                            break
                        db.executemany("INSERT OR IGNORE INTO controller_log VALUES(?,?,?)", rows)
                        self.prune(db, device)

    async def flush(self):
        if not self.persist or self.saved == self.cursor:
            return
        cursor = self.cursor
        pending = {
            device: [e for e in ring if e["seq"] > self.saved]
            for device, ring in self.rings.items()
            if ring and ring[-1]["seq"] > self.saved
        }
        try:
            await asyncio.to_thread(self.write_batch, pending)
            self.saved = cursor
            self.storage_error = False
        except sqlite3.Error:
            self.storage_error = True

    async def writer(self):
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=5)
            except TimeoutError:
                await self.flush()
        await self.flush()

    async def start(self, options):
        if not self.port:
            return
        try:
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: self, local_addr=(options.get("interface_ip") or "0.0.0.0", self.port)
            )
            self.state = f"UDP :{self.port}"
        except OSError:
            self.state = f"Не удалось открыть UDP :{self.port}"
            return
        try:
            sock = self.transport.get_extra_info("socket")
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        except OSError:
            pass  # Keep the OS default where a larger buffer is unavailable.

    def append(self, device, source, topic, value):
        ring = self.rings[device]
        self.cursor = max(self.cursor + 1, time_ns() // 1000)
        if len(ring) == self.limit:
            self.rotated += 1
        ring.append(
            {
                "seq": self.cursor,
                "device": device,
                "time": datetime.now(UTC).isoformat(),
                "source": source,
                "topic": topic,
                "value": value,
            }
        )

    def mqtt(self, topic, value):
        for device in self.topics.get(topic, ()):
            self.append(device, "MQTT", topic, value)

    def datagram_received(self, data, addr):
        device = self.ips.get(addr[0])
        if not device:
            self.unknown += 1
            return
        value = data[:1024].decode("utf8", "replace").strip()
        if not value or SENSITIVE.search(value):
            self.filtered += 1
            return
        self.append(device, "UDP", addr[0], value)

    def view(self, device=None, q="", source="", until=None, before=None):
        words = q.casefold().split()
        streams = [
            reversed(ring) for key, ring in self.rings.items() if not device or key == device
        ]
        entries = []
        for e in heapq.merge(*streams, key=lambda e: e["seq"], reverse=True):
            if (
                (source and e["source"] != source)
                or (until is not None and e["seq"] > until)
                or (before is not None and e["seq"] >= before)
            ):
                continue
            name = self.names[e["device"]]
            if words:
                text = f"{name} {e['topic']} {e['value']}".casefold()
                if not all(word in text for word in words):
                    continue
            entries.append(dict(e, name=name))
            if len(entries) > 150:
                break
        return {
            "state": self.state,
            "port": self.port,
            "limit": self.limit,
            "persist": self.persist,
            "storage_error": self.storage_error,
            "filtered": self.filtered,
            "unknown": self.unknown,
            "rotated": self.rotated,
            "cursor": self.cursor,
            "more": len(entries) > 150,
            "entries": entries[:150],
        }
