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
from time import monotonic, time_ns

from cryptography.exceptions import InvalidTag
from lighthub_core import StudioError

SENSITIVE = re.compile(r'pass|secret|pwd|token|authorization|"mqtt"|credential', re.IGNORECASE)
PRIORITY = re.compile(r"^<([0-9]{1,3})>")
DAY_US = 86400 * 1000000


def severity(entry):
    # RFC 3164/5424 PRI = facility * 8 + severity. Old encrypted rows keep
    # the complete datagram, so the same decoder works across upgrades.
    match = PRIORITY.match(entry["value"]) if entry["source"] == "UDP" else None
    if match and (pri := int(match[1])) <= 191:
        return pri % 8
    return None


class Logs(asyncio.DatagramProtocol):
    def __init__(self, store, options):
        self.store = store
        self.limit = max(100, min(10000, options.get("log_limit", 2000)))
        self.persist = options.get("log_persist", True)
        self.days = max(1, min(3650, options.get("log_retention_days", 90)))
        self.archive_limit = max(100, min(1000000, options.get("log_archive_limit", 100000)))
        self.pending = defaultdict(lambda: deque(maxlen=10000))
        self.dropped = 0
        self.wake = asyncio.Event()
        self.last_cleanup = monotonic()
        self.archive_lock = asyncio.Semaphore(2)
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
        db.execute("CREATE INDEX IF NOT EXISTS controller_log_time ON controller_log(seq)")
        with db:
            self.expire(db)
            for device in self.names:
                self.prune(db, device)
        if self.persist:
            for device in self.names:
                for row in db.execute(
                    "SELECT seq,data FROM controller_log WHERE device=? ORDER BY seq DESC LIMIT ?",
                    (device, self.limit),
                ):
                    self.cursor = max(self.cursor, row["seq"])
                    entry = self.decode(device, row["seq"], row["data"])
                    if entry:
                        self.rings[device].appendleft(entry)

    def decode(self, device, seq, blob):
        try:
            return json.loads(self.store.open(f"log:{device}:{seq}", blob))
        except (InvalidTag, StudioError, ValueError, IndexError):
            self.storage_error = True
            return None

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
            self.pending.pop(device, None)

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
            (device, device, self.archive_limit),
        )

    def expire(self, db):
        db.execute(
            "DELETE FROM controller_log WHERE seq < ?", (time_ns() // 1000 - self.days * DAY_US,)
        )

    def write_batch(self, pending, cleanup):
        # A separate connection keeps encryption and disk sync off the UDP loop.
        with closing(sqlite3.connect(self.store.database, timeout=1)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            if cleanup:
                with db:
                    self.expire(db)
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
                        if start + 500 >= len(entries):
                            self.prune(db, device)

    async def flush(self):
        cleanup = monotonic() - self.last_cleanup >= 3600
        pending = {device: list(queue) for device, queue in self.pending.items() if queue}
        if not pending and not cleanup:
            return
        try:
            await asyncio.to_thread(self.write_batch, pending, cleanup)
            for device, entries in pending.items():
                queue = self.pending.get(device)
                while queue and queue[0]["seq"] <= entries[-1]["seq"]:
                    queue.popleft()
            if cleanup:
                self.last_cleanup = monotonic()
            self.storage_error = False
        except sqlite3.Error:
            self.storage_error = True

    async def writer(self):
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=5)
            except TimeoutError:
                pass
            self.wake.clear()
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
        if self.persist:
            queue = self.pending[device]
            if len(queue) == queue.maxlen:
                self.dropped += 1
            queue.append(ring[-1])
            if len(queue) == 500:
                self.wake.set()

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

    def archived(self, device, start, end):
        # Release the read lock between chunks, including for a rare keyword.
        with closing(sqlite3.connect(self.store.database)) as db:
            clause = "AND device=?" if device else ""
            while end >= start:
                rows = db.execute(
                    f"""SELECT device,seq,data FROM controller_log
                    WHERE seq BETWEEN ? AND ? {clause} ORDER BY seq DESC LIMIT 512""",
                    (start, end, device) if device else (start, end),
                ).fetchall()
                for key, seq, blob in rows:
                    entry = self.decode(key, seq, blob)
                    if entry:
                        yield entry
                if len(rows) < 512:
                    break
                end = rows[-1][1] - 1

    def view(
        self,
        device=None,
        q="",
        source="",
        until=None,
        before=None,
        levels="",
        archive=False,
        start=0,
    ):
        words = q.casefold().split()
        names = self.names
        if archive:
            end = min(
                until if until is not None else 2**63 - 1,
                (before - 1) if before is not None else 2**63 - 1,
            )
            stream = self.archived(device, max(start, time_ns() // 1000 - self.days * DAY_US), end)
        else:
            streams = [
                reversed(ring) for key, ring in self.rings.items() if not device or key == device
            ]
            stream = heapq.merge(*streams, key=lambda e: e["seq"], reverse=True)
        entries = []
        for e in stream:
            if (
                (source and e["source"] != source)
                or (until is not None and e["seq"] > until)
                or (before is not None and e["seq"] >= before)
            ):
                continue
            level = severity(e)
            if levels and ("x" if level is None else str(level)) not in levels:
                continue
            name = names.get(e["device"])
            if name is None:
                continue
            if words:
                text = f"{name} {e['topic']} {e['value']}".casefold()
                if not all(word in text for word in words):
                    continue
            entries.append(dict(e, name=name, severity=level))
            if len(entries) > 150:
                break
        return {
            "state": self.state,
            "port": self.port,
            "limit": self.limit,
            "persist": self.persist,
            "days": self.days,
            "archive_limit": self.archive_limit,
            "dropped": self.dropped,
            "storage_error": self.storage_error,
            "filtered": self.filtered,
            "unknown": self.unknown,
            "rotated": self.rotated,
            "cursor": self.cursor,
            "more": len(entries) > 150,
            "entries": entries[:150],
        }
