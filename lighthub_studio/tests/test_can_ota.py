import asyncio
import base64
import hashlib
import json
import re
import struct
import zlib
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from lighthub_core import StudioError, lhfw
from lighthub_core.broker import Broker
from lighthub_core.can_ota import Gateway, UploadBody
from lighthub_core.controller import Snapshot
from lighthub_core.network import Network
from lighthub_core.store import Store
from studio.api import create_app

MASTER = "001122334455"
MAC = "DE:54:71:48:17:2E"
SHORT = MAC.replace(":", "")
TARGET = {"mac": MAC, "id": 21, "bus": "lab", "etag": "a", "automatic": True}
INFO = {
    "api": 1,
    "mac": MASTER,
    "mpu": "due",
    "fw": "new",
    "active": 1,
    "can": 1,
    "busy": 0,
    "can_addr": 14,
    "etag": "a",
    "saved_etag": "a",
    "stored": "present",
    "can_node": 1,
    "can_events": 1,
    "can_ota": 1,
}
NODE = {
    "mac": SHORT,
    "id": 21,
    "mode": "recovery",
    "target": 1,
    "layout": 1,
    "boot": 1,
    "base": 0x08003400,
    "max": 107520,
    "page_size": 1024,
    "fw": None,
    "image_id": None,
    "confirmed": False,
    "reason": None,
}


def encode(blob):
    return base64.b64encode(blob).decode()


def test_upload_body_is_single_http_request_with_bounded_chunks():
    blob = bytes(range(256)) * 9
    chunks = []

    async def collect():
        async for chunk in UploadBody(blob):
            chunks.append(chunk)

    asyncio.run(collect())
    assert b"".join(chunks) == blob
    assert all(0 < len(chunk) <= 1024 for chunk in chunks)
    assert len(chunks) == 3


def make_package(path, size=90804, pc=0x08003409):
    firmware, operator = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    pem = serialization.Encoding.PEM
    (path / "firmware.pub").write_bytes(
        firmware.public_key().public_bytes(pem, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    (path / "operator.pem").write_bytes(
        operator.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    image = struct.pack("<II", 0x20005000, pc) + b"x" * (size - 8)
    digest = hashlib.sha256(image).digest()
    header = struct.pack(
        "<4sBB5H3I32s36s",
        b"LHFW",
        1,
        1,
        160,
        1,
        1,
        1,
        1,
        0x08003400,
        size,
        1024,
        digest,
        b"release",
    )
    signature = utils.decode_dss_signature(firmware.sign(header, ec.ECDSA(hashes.SHA256())))
    blob = header + b"".join(n.to_bytes(32, "big") for n in signature)
    for offset in range(0, size, 1024):
        page = image[offset : offset + 1024]
        blob += struct.pack("<I", zlib.crc32(page)) + page
    return blob, digest.hex(), operator.public_key()


def test_can_keys_upload_without_host_login(tmp_path):
    firmware = ec.generate_private_key(ec.SECP256R1())
    operator = ec.generate_private_key(ec.SECP256R1())
    pem = serialization.Encoding.PEM
    firmware_pub = (
        firmware.public_key()
        .public_bytes(pem, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    operator_pem = operator.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    operator_pub = (
        operator.public_key()
        .public_bytes(pem, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    key_dir = tmp_path / "can-ota"
    app = create_app(tmp_path, {"mqtt_host": "host"}, key_dir=key_dir)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 1)),
            base_url="http://studio/api/v1/",
            headers={"X-LightHub-Studio": "1"},
        ) as client:
            initial = (await client.get("can/keys")).json()
            assert initial["ready"] is False
            assert not initial["firmware"]["present"] and not initial["operator"]["present"]
            assert (await client.post("can/keys", json={})).status_code == 422
            first = await client.post("can/keys", json={"operator": operator_pem})
            assert first.is_success and not first.json()["ready"]
            assert first.json()["operator"]["fingerprint"] == lhfw.fingerprint(
                operator.public_key()
            )
            same = await client.post("can/keys", json={"firmware": operator_pub})
            assert same.status_code == 409 and not (key_dir / "firmware.pub").exists()
            bad = await client.post("can/keys", json={"firmware": "PRIVATE KEY"})
            assert bad.status_code == 422
            saved = await client.post("can/keys", json={"firmware": firmware_pub})
            assert saved.is_success and saved.json()["ready"]
            assert saved.json()["firmware"]["fingerprint"] == lhfw.fingerprint(
                firmware.public_key()
            )
            assert "PRIVATE KEY" not in saved.text
            assert (key_dir / "operator.pem").stat().st_mode & 0o777 == 0o600
            assert (key_dir / "firmware.pub").stat().st_mode & 0o777 == 0o644
            before = (key_dir / "operator.pem").read_bytes()
            bad = await client.post("can/keys", json={"operator": "not a key"})
            assert bad.status_code == 422
            assert (key_dir / "operator.pem").read_bytes() == before

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "size,total",
    [(1025, 1193), (90804, 91320), (107520, 108100), (490496, 492572)],
)
def test_validate_lhfw(tmp_path, size, total):
    blob, image_id, _ = make_package(tmp_path, size)
    assert len(blob) == total
    assert lhfw.package(encode(blob), tmp_path)[1] == {
        "fw": "release",
        "length": size,
        "image_id": image_id,
    }
    for pos in (0, 5, 8, 10, 12, 14, 16, 20, 24, 28, 95, 96, 160, -1):
        corrupt = bytearray(blob)
        corrupt[pos] ^= 1
        with pytest.raises(StudioError):
            lhfw.package(encode(corrupt), tmp_path)
    for invalid in (
        blob[:-1],
        blob + b"x",
        make_package(tmp_path, pc=0x08000009)[0],
        make_package(tmp_path, size=490497)[0],
    ):
        with pytest.raises(StudioError):
            lhfw.package(encode(invalid), tmp_path)


def test_full_image_enters_boot_before_capacity_check(monkeypatch):
    from contextlib import asynccontextmanager

    async def check(boot_max, expected_error):
        gateway = Gateway(None, MAC, 21, "a", lambda: 14)
        nodes = [
            dict(
                NODE,
                mode="app",
                max=107520,
                fw="old",
                image_id="a" * 64,
                confirmed=True,
            ),
            dict(NODE, mode="boot", max=boot_max),
        ]

        @asynccontextmanager
        async def verified(*args, **kwargs):
            yield None

        gateway.verified = verified

        async def node(client):
            return nodes.pop(0)

        gateway.node = node
        authorized = []
        uploaded = []

        async def authorize(client, job, operator, session, manifest=None):
            authorized.append(manifest is not None)

        async def upload(client, job, blob, operator, sid):
            uploaded.append(job.image["length"])

        gateway.authorize = authorize
        gateway.upload = upload
        job = SimpleNamespace(
            job="0123456789abcdef",
            image={"length": 162904, "image_id": "b" * 64},
            stage="",
            reported="",
            updated=None,
        )
        if expected_error:
            with pytest.raises(StudioError):
                await gateway.install(job, b"blob", None, "a" * 64)
            assert authorized == [False] and not uploaded
        else:
            await gateway.install(job, b"blob", None, "a" * 64)
            assert authorized == [False] and uploaded == [162904]

    async def scenario():
        original = asyncio.sleep

        async def no_sleep(delay):
            await original(0)

        monkeypatch.setattr("lighthub_core.can_ota.asyncio.sleep", no_sleep)
        await check(490496, False)
        await check(107520, True)

    asyncio.run(scenario())


def test_node_capacity_profiles():
    async def check(capacity, valid=True):
        gateway = Gateway(None, MAC, 21, "a", lambda: 14)
        node = dict(
            NODE,
            max=capacity,
            mode="app",
            fw="release",
            image_id="a" * 64,
            confirmed=True,
        )

        async def request(client, path):
            return node

        gateway.request = request
        if valid:
            assert (await gateway.node(None))["max"] == capacity
        else:
            with pytest.raises(StudioError):
                await gateway.node(None)

    async def scenario():
        await check(107520)
        await check(490496)
        for capacity in (107519, 490497, 111616 * 1024):
            await check(capacity, False)

    asyncio.run(scenario())


class Board:
    """HTTP/1.1 fixture. Read the actual socket in small portions and hold the final reply."""

    def __init__(self, path, scenario):
        self.blob, self.digest, self.operator = make_package(path)
        self.scenario = scenario
        self.info = INFO.copy()
        self.node = NODE.copy()
        if scenario == "app":
            self.node.update(mode="app", fw="old", image_id="0" * 64, confirmed=True)
        self.paths = []
        self.sessions = []
        self.received = asyncio.Event()
        self.respond = asyncio.Event()
        self.errors = []
        self.uploaded = False
        self.busy_rechecks = 0

    async def serve(self, reader, writer):
        try:
            request = (await reader.readuntil(b"\r\n\r\n")).decode().splitlines()
            method, path, proto = request[0].split()
            self.paths.append(path)
            assert proto == "HTTP/1.1"
            headers = httpx.Headers(line.split(": ", 1) for line in request[1:] if line)
            assert headers["connection"] == "close"
            if path == "/":
                assert "authorization" not in headers
                mac = self.info["mac"]
                writer.write(f"HTTP/1.1 301 Moved\r\nLocation: /?mac={mac}\r\n\r\n".encode())
                return
            assert headers["authorization"] == "Basic " + encode(b"arduino:password")
            status = 200
            if method == "GET":
                assert path in ("/api/v1/info", "/api/v1/can/node/" + SHORT)
                if (
                    self.scenario == "busy_recheck"
                    and self.uploaded
                    and path.endswith("node/" + SHORT)
                    and not self.busy_rechecks
                ):
                    self.busy_rechecks = 1
                    status = 409
                    data = {"error": "busy"}
                else:
                    data = self.info if path.endswith("info") else self.node
            elif path == "/command/can":
                assert await reader.readexactly(int(headers["content-length"])) == b"get 21\n"
                data = {}
            else:
                assert method == "POST"
                assert headers["content-type"] == "application/octet-stream"
                assert not {"transfer-encoding", "expect", "content-encoding"}.intersection(headers)
                assert len(headers.get_list("content-length")) == 1
                size = int(headers["content-length"])
                match = re.fullmatch(
                    r"/api/v1/can/(begin|proof|ota)/" + SHORT + "/([0-9a-f]{16})", path
                )
                kind, job = match.groups()
                if kind == "begin":
                    self.job = job
                    sid = await reader.readexactly(size)
                    assert size == 2 and sid != bytes(2) and sid not in self.sessions
                    self.sessions.append(sid)
                    action = "enter" if self.node["mode"] == "app" else "install"
                    data = {"id": 21, "job": job, "nonce": "00112233445566FF", "action": action}
                    if self.scenario == "wrong_action":
                        data["action"] = "enter"
                elif kind == "proof":
                    assert job == self.job and size == 64
                    sig = await reader.readexactly(size)
                    signature = utils.encode_dss_signature(
                        int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
                    )
                    entering = self.node["mode"] == "app"
                    self.operator.verify(
                        signature,
                        b"LHOTA1"
                        + bytes.fromhex(SHORT)
                        + self.sessions[-1]
                        + bytes.fromhex("00112233445566ff")
                        + (b"reboot ota" if entering else self.blob[:160]),
                        ec.ECDSA(hashes.SHA256()),
                    )
                    if entering:
                        self.node.update(mode="boot")
                        return  # lost reboot ACK
                    data = {"stage": "pending_manifest"}
                else:
                    assert job == self.job and size == len(self.blob)
                    body = bytearray()
                    while len(body) < size:
                        body.extend(await reader.readexactly(min(1024, size - len(body))))
                        await asyncio.sleep(0.001)
                    assert bytes(body) == self.blob
                    self.uploaded = True
                    self.received.set()
                    await self.respond.wait()
                    if self.scenario in ("lost", "cancel", "recovery", "busy_recheck"):
                        if self.scenario == "lost":
                            self.node.update(
                                mode="app", image_id=self.digest, fw="release", confirmed=True
                            )
                        return
                    data = {
                        "job": job,
                        "mac": SHORT,
                        "id": 21,
                        "image_id": self.digest,
                        "stage": "done",
                        "verified_bytes": 90804,
                    }
                    if self.scenario == "mismatch":
                        data["job"] = "invalid"
                        self.node.update(mode="app", fw="other", image_id="0" * 64, confirmed=True)
            writer.write(
                f"HTTP/1.1 {status} OK\r\nConnection: close\r\nContent-Type: application/json\r\n\r\n".encode()
                + json.dumps(data).encode()
            )
        except Exception as exc:  # noqa: BLE001 - surface socket handler failures in the test
            self.errors.append(exc)
        finally:
            writer.close()


@pytest.mark.parametrize(
    "scenario", ["app", "lost", "recovery", "cancel", "wrong_action", "mismatch", "busy_recheck"]
)
def test_studio_can_job(tmp_path, monkeypatch, scenario):
    board = Board(tmp_path, scenario)
    brokers = []

    def attach(*args, **kwargs):
        brokers.append(Broker(*args, **kwargs))
        return brokers[-1]

    async def local(self, address):
        return "127.0.0.1"

    monkeypatch.setattr(Network, "manual", local)
    monkeypatch.setattr("studio.api.Broker", attach)

    async def run(server):
        store = Store(tmp_path)
        flash = json.dumps(
            {"mqtt": ["demo", "host"], "can": {"addr": 14, "conf": {MAC: {"can": {"addr": 21}}}}}
        ).encode()
        device = store.save(
            Snapshot(INFO, flash, None), "Master", "192.0.2.1", server.sockets[0].getsockname()[1]
        )
        store.save_can(device, {"bus": "lab"})
        peer = store.save(
            Snapshot(dict(INFO, mac="001122334466", can_addr=15), b'{"can":{"addr":15}}', None),
            "Observer",
            "192.0.2.2",
            80,
        )
        store.save_can(peer, {"bus": "lab"})
        store.db.close()
        app = create_app(tmp_path, {"http_gap_ms": 0, "mqtt_host": "host"}, key_dir=tmp_path)
        broker = brokers[0]
        transport = httpx.ASGITransport(app=app, client=("172.30.32.2", 1))

        def tab():
            return httpx.AsyncClient(
                transport=transport,
                base_url="http://studio/api/v1/",
                headers={"X-LightHub-Studio": "1"},
            )

        base = f"devices/{device}/can/"
        data = dict(TARGET, current=board.node["image_id"], image=encode(board.blob))
        async with tab() as client:
            if scenario == "app":
                board.info["mac"] = "001122334477"
                assert (await client.post(base + "node", json=TARGET)).status_code == 409
                assert board.paths == ["/"]
                for change in ({"mpu": "esp32"}, {"etag": "new"}, {"can_node": True}):
                    board.info = dict(INFO, **change)
                    assert (await client.post(base + "node", json=TARGET)).status_code == 409
                board.info = INFO.copy()
                board.node["id"] = 22
                assert (await client.post(base + "node", json=TARGET)).status_code == 409
                board.node["id"] = 21
                assert not board.sessions
                broker.can.masters[peer]["nodes"]["AA:BB:CC:DD:EE:FF"] = {"id": 21}
                assert (await client.post(base + "ota", json=data)).status_code == 409
                broker.can.masters[peer]["nodes"].clear()
            assert (await client.post(base + "node", json=TARGET)).json() == board.node
            assert (await client.post(base + "get", json=TARGET)).is_success
            assert (await client.post(base + "ota", json=dict(data, id=22))).status_code == 409
            assert (
                await client.post(base + "ota", json=dict(data, image=encode(board.blob[:-1])))
            ).status_code == 400
            launched = await client.post(base + "ota", json=data)
            assert launched.status_code == 202, launched.text
            job = launched.json()["job"]
        async with tab() as client:

            async def status():
                return (await client.get("context")).json()["can"]["nodes"][0]["job"]

            if scenario != "wrong_action":
                await asyncio.wait_for(board.received.wait(), 4)
                assert board.job == job
                assert (await client.post(base + "ota", json=data)).status_code == 409
                assert (await client.post(f"devices/{device}/check", json={})).status_code == 409
                same_bus = await client.post(f"devices/{peer}/can/node", json=TARGET)
                assert same_bus.status_code == 409 and "Шина CAN занята" in same_bus.text
                assert (await status())["verified_bytes"] == 0
                if scenario == "app":

                    async def subscribe(*args):
                        pass

                    broker.client = SimpleNamespace(subscribe=subscribe)
                    await broker.subscriptions()

                    def send(key, value, retain=False):
                        broker.receive(
                            SimpleNamespace(
                                topic="myhome/demo/$" + key,
                                payload=json.dumps(value).encode(),
                                retain=retain,
                            )
                        )

                    send("info", INFO)
                    msg = {"ota": job, "stage": "writing", "id": 21, "verified_bytes": 2048}
                    send("can", msg, True)
                    send("can", dict(msg, id=22))
                    send("can", dict(msg, ota="a" * 16))
                    assert (await status())["verified_bytes"] == 0
                    send("can", msg)
                    assert (await status())["verified_bytes"] == 2048
                    send("can", dict(msg, stage="done", verified_bytes=90804))
                    assert (await status())["running"]
                if scenario == "cancel":
                    assert (await client.post(base + "ota/" + job + "/cancel", json={})).is_success
                board.respond.set()
            async with asyncio.timeout(4):
                while (result := await status())["running"]:
                    await asyncio.sleep(0.01)
            expected = {
                "wrong_action": "failed",
                "cancel": "recovery",
                "recovery": "recovery",
                "mismatch": "unknown",
                "busy_recheck": "recovery",
            }.get(scenario, "done")
            assert result["stage"] == expected, result
            assert len(board.sessions) == (2 if scenario == "app" else 1)
            assert sum("/can/ota/" in p for p in board.paths) == (scenario != "wrong_action")
            if scenario in ("lost", "cancel", "recovery"):
                assert board.paths[-4:] == ["/", "/api/v1/info", "/", "/api/v1/can/node/" + SHORT]
            if scenario == "busy_recheck":
                assert board.busy_rechecks == 1
                assert board.paths.count("/api/v1/can/node/" + SHORT) >= 2
            if scenario == "wrong_action":
                assert not any("/proof/" in p for p in board.paths)

    async def scenario_test():
        async with await asyncio.start_server(board.serve, "127.0.0.1", 0) as server:
            try:
                await run(server)
            finally:
                if board.errors:
                    raise board.errors[0]

    asyncio.run(scenario_test())
