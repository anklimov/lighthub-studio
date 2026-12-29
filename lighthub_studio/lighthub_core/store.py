import json
import os
import sqlite3
from datetime import UTC, datetime
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import StudioError


class Store:
    """Single writer. Encrypt documents before SQLite sees them, including journals."""

    def __init__(self, path):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = path / "studio.key"
        database = path / "studio.sqlite"
        if not key.exists():
            if database.exists():
                raise RuntimeError("Missing studio.key. Restore it together with studio.sqlite.")
            with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
                file.write(AESGCM.generate_key(256))
        self.cipher = AESGCM(key.read_bytes())
        self.database = database
        self.db = sqlite3.connect(database)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS device (
                id TEXT PRIMARY KEY, mac TEXT UNIQUE NOT NULL, name TEXT, ip TEXT, port INTEGER,
                auth BLOB, latest TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS snapshot (
                id TEXT PRIMARY KEY, device TEXT REFERENCES device, created TEXT,
                summary BLOB, info BLOB, flash BLOB, ram BLOB
            );
            CREATE INDEX IF NOT EXISTS history ON snapshot(device, created DESC);
            CREATE TABLE IF NOT EXISTS live_state (
                device TEXT PRIMARY KEY REFERENCES device ON DELETE CASCADE,
                sid TEXT UNIQUE REFERENCES snapshot ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS operation_options (
                action TEXT PRIMARY KEY, backup INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS can_settings (
                device TEXT PRIMARY KEY REFERENCES device ON DELETE CASCADE, data BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project (
                id TEXT PRIMARY KEY, device TEXT UNIQUE REFERENCES device, name TEXT NOT NULL,
                source TEXT NOT NULL, snapshot TEXT REFERENCES snapshot, protected BLOB NOT NULL,
                revision INTEGER NOT NULL, baseline INTEGER
            );
            CREATE TABLE IF NOT EXISTS draft (
                project TEXT REFERENCES project, revision INTEGER, created TEXT NOT NULL,
                data BLOB NOT NULL, approved INTEGER NOT NULL,
                PRIMARY KEY(project,revision)
            );
            CREATE TABLE IF NOT EXISTS pending_access (
                device TEXT PRIMARY KEY REFERENCES device ON DELETE CASCADE, auth BLOB NOT NULL
            );
        """)
        # 0.7 already assigned a UUID to each Discovery config. Promote it
        # without touching retained topics, payloads, or pending actions.
        with self.db:
            self.db.execute("BEGIN")
            columns = self.db.execute("PRAGMA table_info(publication)").fetchall()
            legacy = columns and not any(c["name"] == "settings" for c in columns)
            if legacy:
                self.db.execute("ALTER TABLE publication RENAME TO publication_v7")
            self.db.execute("""CREATE TABLE IF NOT EXISTS publication (
                device TEXT REFERENCES device, item TEXT, channel TEXT PRIMARY KEY,
                broker TEXT, topic TEXT UNIQUE, payload TEXT, action TEXT, settings TEXT
            )""")
            if legacy:
                self.db.execute("INSERT INTO publication SELECT *, NULL FROM publication_v7")
                self.db.execute("DROP TABLE publication_v7")

    def seal(self, label, value):
        if value is None:
            return None
        nonce = os.urandom(12)
        if not isinstance(value, bytes):
            value = json.dumps(value, ensure_ascii=False).encode()
        return b"\x01" + nonce + self.cipher.encrypt(nonce, value, label.encode())

    def open(self, label, data):
        if data[0] != 1:
            raise StudioError("Неизвестный формат снимка.")
        return self.cipher.decrypt(data[1:13], data[13:], label.encode())

    def get(self, device):
        row = self.db.execute("SELECT * FROM device WHERE id=?", (device,)).fetchone()
        if not row:
            raise StudioError("Устройство не найдено.", 404)
        return row

    def credentials(self, row):
        if not row["auth"]:
            raise StudioError("Для повторного чтения введите логин и пароль.")
        return tuple(json.loads(self.open(row["id"] + ":auth", row["auth"])))

    def pending(self, device):
        row = self.db.execute(
            "SELECT auth FROM pending_access WHERE device=?", (device,)
        ).fetchone()
        if row:
            return tuple(json.loads(self.open(device + ":pending", row["auth"])))

    def set_credentials(self, device, auth):
        with self.db:
            self.db.execute(
                "UPDATE device SET auth=? WHERE id=?",
                (self.seal(device + ":auth", auth), device),
            )
            self.db.execute("DELETE FROM pending_access WHERE device=?", (device,))

    def forget_device(self, device):
        self.get(device)
        if any(row["device"] == device for row in self.publications()):
            raise StudioError("Сначала удалите публикации этого контроллера в Studio.", 409)
        with self.db:
            self.db.execute(
                "UPDATE project SET device=NULL,snapshot=NULL WHERE device=?", (device,)
            )
            self.db.execute("DELETE FROM publication WHERE device=?", (device,))
            self.db.execute("DELETE FROM snapshot WHERE device=?", (device,))
            self.db.execute("DELETE FROM device WHERE id=?", (device,))

    def snapshot(self, device):
        sid = self.get(device)["latest"]
        row = self.db.execute("SELECT * FROM snapshot WHERE id=?", (sid,)).fetchone()
        return self._snapshot(row)

    def _snapshot(self, row):
        from .controller import Snapshot

        sid = row["id"]

        def part(key):
            return self.open(sid + ":" + key, row[key]) if row[key] else None

        return Snapshot(json.loads(part("info")), part("flash"), part("ram"))

    def previous_active_config(self, device, etag):
        # A Push without load replaces Flash, but an archived pre-write snapshot
        # can still identify the running revision after a service restart.
        rows = self.db.execute(
            """SELECT * FROM snapshot WHERE device=? AND id != (SELECT latest FROM device WHERE id=?)
               ORDER BY created DESC LIMIT 50""",
            (device, device),
        )
        for row in rows:
            info = json.loads(self.open(row["id"] + ":info", row["info"]))
            if info.get("active") and info.get("etag") == etag:
                snap = self._snapshot(row)
                if snap.source:
                    return snap.active_config()
        return {}

    def can_settings(self, device):
        row = self.db.execute("SELECT data FROM can_settings WHERE device=?", (device,)).fetchone()
        return json.loads(self.open(device + ":can", row["data"])) if row else {}

    def save_can(self, device, settings):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO can_settings VALUES(?,?)",
                (device, self.seal(device + ":can", settings)),
            )

    def preferences(self):
        return {
            r["action"]: bool(r["backup"])
            for r in self.db.execute("SELECT * FROM operation_options")
        }

    def prefer(self, action, backup):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO operation_options VALUES(?,?)",
                (action, int(backup)),
            )

    def save(self, snapshot, name, ip, port, auth=None, *, archive=True, before=None, target=None):
        summary = snapshot.summary()
        if before:
            summary.update(before=before, target=target)
        mac = summary["mac"]
        row = self.db.execute("SELECT id FROM device WHERE mac=?", (mac,)).fetchone()
        device = row["id"] if row else uuid4().hex
        sid = uuid4().hex
        created = datetime.now(UTC).isoformat()
        fields = {
            "summary": summary,
            "info": snapshot.info,
            "flash": snapshot.flash,
            "ram": snapshot.ram,
        }
        with self.db:
            # Keep one rolling encrypted readout for the card, separate from history.
            # An imported project owns its own immutable copy of the source.
            old = self.db.execute("SELECT sid FROM live_state WHERE device=?", (device,)).fetchone()
            if old:
                self.db.execute("UPDATE project SET snapshot=NULL WHERE snapshot=?", (old["sid"],))
                self.db.execute("DELETE FROM snapshot WHERE id=?", (old["sid"],))
            self.db.execute(
                """
                INSERT INTO device VALUES(?,?,?,?,?,?,?) ON CONFLICT(mac) DO UPDATE SET
                    name=excluded.name, ip=excluded.ip, port=excluded.port,
                    auth=excluded.auth, latest=excluded.latest
            """,
                (device, mac, name, ip, port, self.seal(device + ":auth", auth), sid),
            )
            self.db.execute(
                "INSERT INTO snapshot VALUES(?,?,?,?,?,?,?)",
                (
                    sid,
                    device,
                    created,
                    *(self.seal(sid + ":" + k, v) for k, v in fields.items()),
                ),
            )
            if not archive:
                self.db.execute("INSERT INTO live_state VALUES(?,?)", (device, sid))
        return device

    def _summary(self, sid, created, summary, snap=None):
        from .controller import fingerprints

        data = json.loads(self.open(sid + ":summary", summary))
        if "flash_crc32" not in data:
            # Old archives did not store checksums. Derive them from the immutable
            # encrypted files, never from current controller state.
            if snap is None:
                row = self.db.execute(
                    "SELECT flash,ram FROM snapshot WHERE id=?", (sid,)
                ).fetchone()
                files = [
                    self.open(sid + ":" + k, row[k]) if row[k] else None for k in ("flash", "ram")
                ]
            else:
                files = [snap.flash, snap.ram]
            data.update(fingerprints(*files))
        return dict(id=sid, created=created, **data)

    def history(self, device, limit=50):
        rows = self.db.execute(
            """
            SELECT id, created, summary FROM snapshot WHERE device=?
            AND id NOT IN (SELECT sid FROM live_state) ORDER BY created DESC LIMIT ?
        """,
            (device, limit),
        )
        return [self._summary(r["id"], r["created"], r["summary"]) for r in rows]

    def devices(self, device=None):
        from .controller import all_channels, channel_counts, log_levels

        rows = self.db.execute(
            """SELECT d.id, mac, name, ip, port, auth IS NOT NULL AS remembered, latest, created,
                summary FROM device d JOIN snapshot s ON d.latest=s.id
                WHERE (? IS NULL OR d.id=?) ORDER BY name""",
            (device, device),
        )
        result = []
        for row in rows:
            snap = self.snapshot(row["id"])
            config = snap.active_config()
            network = snap.info.get("network")
            syslog = config.get("syslog")
            result.append(
                dict(
                    {k: row[k] for k in ("id", "mac", "name", "ip", "port", "remembered")},
                    snapshot=self._summary(row["latest"], row["created"], row["summary"], snap),
                    channels=all_channels(config, snap.info),
                    types=channel_counts(config),
                    log=log_levels(snap.info),
                    syslog_port=(syslog[1] if len(syslog) > 1 and type(syslog[1]) is int else 514)
                    if isinstance(syslog, list) and syslog
                    else None,
                    network={
                        k: network.get(k) for k in ("ip", "dns", "gw", "mask", "dhcp_fallback")
                    }
                    if isinstance(network, dict)
                    else None,
                    pending=bool(self.pending(row["id"])),
                    portal={k: snap.info.get(k) for k in ("get", "save", "server", "uri")},
                )
            )
        return result

    def publications(self):
        return self.db.execute("SELECT * FROM publication WHERE action != 'removed'").fetchall()

    def publication(self, device, channel):
        return self.db.execute(
            "SELECT * FROM publication WHERE device=? AND channel=? AND action!='removed'",
            (device, channel),
        ).fetchone()

    def queue(self, device, key, channel, broker, topic, payload, settings=None):
        with self.db:
            self.db.execute(
                """
                INSERT INTO publication VALUES(?,?,?,?,?,?,'publish',?)
                ON CONFLICT(channel) DO UPDATE SET payload=excluded.payload, settings=excluded.settings,
                    broker=excluded.broker, topic=excluded.topic, action='publish'
            """,
                (
                    device,
                    key,
                    channel,
                    broker,
                    topic,
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(settings) if settings else None,
                ),
            )

    def action(self, channel, action):
        with self.db:
            self.db.execute("UPDATE publication SET action=? WHERE channel=?", (action, channel))
