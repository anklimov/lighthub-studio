import asyncio
import json
from ipaddress import IPv4Address, IPv4Interface

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from lighthub_core import StudioError
from lighthub_core.controller import Snapshot, capture
from lighthub_core.network import Network
from lighthub_core.store import Store
from studio.api import create_app

MAC = "DE0102030405"
INFO = {
    "mac": MAC,
    "mpu": "due",
    "fw": "test",
    "api": 1,
    "active": 1,
    "busy": 0,
    "etag": "v1",
    "saved_etag": "v1",
    "stored": "present",
}
FLASH = b'{"mqtt":[["lamp","broker",1883,"user","mqtt-private"]],"items":{"desk":[6,22,null,null],"unknown":[99,1]},"in":[{"#":42}],"other":"opaque"}\n'
RAM = FLASH.replace(b"99,1", b"99,2")
IP = "192.168.10.22"


def test_snapshot_encrypted_roundtrip(tmp_path):
    store = Store(tmp_path)
    auth = ("example", "http-private")
    device = store.save(Snapshot(INFO, FLASH, RAM), "Lamp", IP, 80, auth)
    store.db.close()
    store = Store(tmp_path)
    assert store.credentials(store.get(device)) == auth
    row = store.db.execute("SELECT * FROM snapshot").fetchone()
    assert store.open(row["id"] + ":flash", row["flash"]) == FLASH
    assert store.open(row["id"] + ":ram", row["ram"]) == RAM
    with pytest.raises(InvalidTag):
        store.open(row["id"] + ":ram", row["flash"])
    assert store.save(Snapshot(INFO, FLASH, RAM), "New name", "192.168.10.23", 80) == device
    assert len(store.history(device)) == 2
    assert not store.devices()[0]["remembered"]
    store.db.close()
    raw = (tmp_path / "studio.sqlite").read_bytes()
    assert all(value not in raw for value in (b"mqtt-private", b"http-private", b"opaque"))


def test_relay_filter():
    v = Snapshot(INFO, FLASH, RAM).summary()
    assert v["different"] == 1 and v["inputs"] == 1
    assert [r["command"] for r in v["relays"]] == ["myhome/lamp/desk"]
    for data in (
        RAM.replace(b"desk", b"#"),
        RAM.replace(b"lamp", b"in"),
        RAM.replace(b"6,22", b"16,22"),
    ):
        assert not Snapshot(INFO, FLASH, data).summary()["relays"]
    assert not Snapshot(dict(INFO, build={"protected": [22]}), FLASH, RAM).summary()["relays"]
    with pytest.raises(StudioError):
        Snapshot(INFO, b'{"items":{},"items":{}}', RAM).summary()


def test_local_segments():
    net = Network()
    net.interfaces = [IPv4Interface("192.168.10.1/24")]
    net.local = {IPv4Address("192.168.10.1")}
    assert net.route(IP) == "192.168.10.1"
    for ip in [
        "localhost",
        "127.0.0.1",
        "192.168.10.1",
        "192.168.10.255",
        "192.168.11.3",
        "172.30.32.2",
    ]:
        with pytest.raises(StudioError):
            net.route(ip)


def test_missing_redirect_requires_fresh_mdns_identity(monkeypatch):
    seen = []
    found = []

    def board(request):
        seen.append(request.url.path)
        if request.url.path == "/":
            assert "authorization" not in request.headers
            return httpx.Response(301)
        data = {
            "/api/v1/info": json.dumps(INFO).encode(),
            "/config.json": FLASH,
            "/ram/": RAM,
        }
        return httpx.Response(200, stream=httpx.ByteStream(data[request.url.path]))

    async def scan(self):
        return found

    monkeypatch.setattr(Network, "scan", scan)
    monkeypatch.setattr(Network, "route", lambda self, ip: "192.168.10.1")
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(board))
    for endpoint in [
        (IP, 80, "DE0000000000"),
        (IP, 81, MAC),
        ("192.168.10.42", 80, MAC),
    ]:
        found[:] = [dict(zip(("ip", "port", "mac"), endpoint, strict=True))]
        with pytest.raises(StudioError):
            asyncio.run(capture(Network(), IP, 80, MAC, ("a", "b")))
    assert seen == ["/"] * 3
    found[:] = [{"ip": IP, "port": 80, "mac": MAC}]
    assert asyncio.run(capture(Network(), IP, 80, MAC, ("a", "b"))).flash == FLASH


def test_ingress_and_import(tmp_path, monkeypatch):
    calls = []

    def board(request):
        calls.append(request.url.path)
        assert request.method == "GET" and request.url.host == IP
        if request.url.path == "/":
            assert "authorization" not in request.headers
            return httpx.Response(
                301,
                headers={"Location": f"http://external.invalid/?mac={MAC}&name=lamp"},
            )
        assert "authorization" in request.headers
        data = {
            "/api/v1/info": json.dumps(INFO).encode(),
            "/config.json": FLASH,
            "/ram/": RAM,
        }
        return httpx.Response(200, stream=httpx.ByteStream(data[request.url.path]))

    monkeypatch.setattr(Network, "route", lambda self, ip: "192.168.10.1")
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(board))

    async def scenario():
        app = create_app(tmp_path, {})

        def ingress(ip):
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=(ip, 1234)),
                base_url="http://studio/api/v1/",
            )

        async with app.router.lifespan_context(app):
            async with ingress("192.168.10.15") as client:
                assert (
                    await client.get("devices", headers={"X-Forwarded-For": "172.30.32.2"})
                ).status_code == 403
            async with ingress("172.30.32.2") as client:
                assert (await client.post("probes", json={"ip": IP})).status_code == 403
                client.headers.update({"X-LightHub-Studio": "1"})
                form = {
                    "ip": IP,
                    "mac": MAC,
                    "name": "Lamp",
                    "username": "test",
                    "password": "http-private",
                    "remember": True,
                }
                path = f"devices/{MAC}/adopt"
                bad = await client.post(path, json=dict(form, port=99999))
                assert bad.status_code == 422 and "http-private" not in bad.text
                response = await client.post(path, json=form)
                assert response.status_code == 200
                assert calls == [
                    "/",
                    "/api/v1/info",
                    "/config.json",
                    "/ram/",
                    "/api/v1/info",
                ]
                result = await client.get("devices")
                assert "private" not in result.text and "opaque" not in result.text
                device = result.json()[0]
                assert device["remembered"] and device["snapshot"]["items"] == 2
                assert (await client.get(f"devices/{device['id']}/snapshots")).json() == [
                    device["snapshot"]
                ]
                await client.delete(f"devices/{device['id']}/access/http")
                assert not (await client.get("devices")).json()[0]["remembered"]
        calls.clear()
        with pytest.raises(StudioError):
            await capture(Network(), IP, 80, "DE0000000000", ("a", "b"))
        assert calls == ["/"]

    asyncio.run(scenario())
