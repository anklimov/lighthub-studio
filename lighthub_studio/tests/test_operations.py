import asyncio
import json
from base64 import b64encode

import httpx
import pytest
from lighthub_core import StudioError
from lighthub_core.channels import TEMPLATES, render
from lighthub_core.controller import Snapshot, channels, decode
from lighthub_core.maintenance import portal, push_revision
from lighthub_core.network import Network
from studio.api import create_app
from studio.homeassistant import HomeAssistant

MAC = "001122334455"
RAW = b'{"mqtt":["demo","host",1883,"user","mqtt-private"],"items":{"lamp":[6,22]}}'


def test_routes_and_portal(monkeypatch):
    async def scenario():
        net = Network()
        assert await net.manual("192.0.2.83") == "192.0.2.83"
        for invalid in ("127.0.0.1", "172.30.32.2", "169.254.169.254", "http://host/"):
            with pytest.raises(StudioError):
                await net.manual(invalid)

        def serve(request):
            assert request.url.path == "/cnf/00-11-22-33-44-55.config.json"
            assert "authorization" not in request.headers
            if request.url.scheme == "http":
                return httpx.Response(
                    308, headers={"Location": f"https://portal{request.url.path}"}
                )
            return httpx.Response(200, content=RAW)

        client = httpx.AsyncClient
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **kw: client(transport=httpx.MockTransport(serve), **kw),
        )
        assert await portal("http://portal/cnf/", MAC) == RAW.decode()
        with pytest.raises(StudioError):
            await portal("http://another/cnf", MAC)

    asyncio.run(scenario())


def test_mqtt_index_and_profiles(tmp_path):
    (tmp_path / "configuration.yaml").write_text(
        "mqtt: !include mqtt.yaml\nhomeassistant:\n  packages: !include_dir_named packages\n"
    )
    (tmp_path / "mqtt.yaml").write_text(
        "light:\n  - command_topic: lab/all/lamp/cmd\n    state_topic: lab/s_out/lamp/cmd\n"
    )
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/air.yaml").write_text(
        "mqtt:\n  - climate:\n      temperature_state_topic: lab/s_out/air/set\n"
    )
    ha = HomeAssistant({}, tmp_path)
    ha.refresh()
    assert ha.status == "checked"
    assert ha.matches({"command_topic": "lab/demo/lamp/cmd"}, "all") == ["lab/all/lamp/cmd"]
    assert ha.matches({"temperature_state_topic": "lab/s_out/air/set"}) == ["lab/s_out/air/set"]
    (tmp_path / "mqtt.yaml").write_text("sensor:\n  - state_topic: !secret topic\n")
    ha.refresh()
    assert ha.status == "partial" and not ha.matches({"state_topic": "lab/s_out/lamp/cmd"})
    (tmp_path / ".storage").mkdir()
    (tmp_path / ".storage/core.config_entries").write_text(
        json.dumps(
            {
                "data": {
                    "entries": [
                        {
                            "domain": "mqtt",
                            "data": {
                                "broker": "host",
                                "port": 1883,
                                "username": "user",
                                "password": "from-ha",
                            },
                        }
                    ]
                }
            }
        )
    )
    assert ha.mqtt_password(Snapshot({}, None, RAW)) == "from-ha"
    assert not ha.mqtt_password(Snapshot({}, None, RAW.replace(b"host", b"other")))
    doc = decode(RAW)
    doc["items"] = {f"k{i}": [[i, 100], 22] for i in range(24)}
    items = channels(doc, {"mpu": "due"})
    assert len(items) == 24
    for template in TEMPLATES:
        domain, fields = render(items[0], template)
        assert "availability_topic" in fields and "mqtt-private" not in str(fields)
        if domain in ("sensor", "binary_sensor"):
            assert "command_topic" not in fields
    assert render(items[13])[1]["temperature_state_topic"] == "myhome/s_out/k13/set"
    assert render(items[2])[1]["hs_command_topic"] == "myhome/demo/k2/set"
    assert render(items[20])[1]["state_topic"] == "myhome/s_out/k20/set"


def test_manage_controller_via_ingress(tmp_path, monkeypatch):
    info = {
        "api": 1,
        "mac": MAC,
        "mpu": "due",
        "fw": "demo",
        "active": 1,
        "busy": 0,
        "max": 65534,
        "stored": "present",
        "etag": "initial",
        "saved_etag": "initial",
        "get": 1,
    }
    writes = []
    flash = RAW
    current = "password"
    pending = None
    corrupt = False
    boot_reads = 0

    def board(request):
        nonlocal flash, current, pending, boot_reads
        path = request.url.path
        if path == "/":
            if boot_reads:
                boot_reads -= 1
                return httpx.Response(503)
            return httpx.Response(301, headers={"Location": f"/?mac={MAC}"})
        token = b64encode(("arduino:" + current).encode()).decode()
        if request.headers["authorization"] != "Basic " + token:
            return httpx.Response(401)
        if request.method == "GET":
            data = {
                "/api/v1/info": json.dumps(info).encode(),
                "/config.json": flash,
                "/ram/": flash,
            }[path]
            return httpx.Response(200, stream=httpx.ByteStream(data))
        writes.append((path, request.content))
        if path == "/config.json":
            flash = request.content
            info.update(saved_etag=push_revision(flash), get=0)
            if corrupt:
                flash += b" "
        elif path == "/command/load":
            info["etag"] = info["saved_etag"]
            boot_reads = 8
        elif path == "/sketch":
            current = "password"
            flash = RAW
            info.update(fw="after-ota", get=1, etag="portal", saved_etag="portal")
            boot_reads = 2
        elif path == "/command/otapwd":
            pending = request.content.decode().strip()
        elif path == "/command/reboot":
            current = pending
        return httpx.Response(200)

    async def no_wait(_):
        pass

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(board))
    monkeypatch.setattr(asyncio, "sleep", no_wait)

    async def scenario():
        nonlocal corrupt, current, flash
        app = create_app(
            tmp_path,
            {
                "mqtt_host": "host",
                "mqtt_username": "user",
                "mqtt_password": "from-ha",
                "portal_url": "http://lighub.com/cnf/",
            },
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 1234)),
            base_url="http://studio/api/v1/",
            headers={"X-LightHub-Studio": "1"},
        ) as client:
            assert (await client.get("context")).json()["portal"] == "http://lazyhome.ru/cnf"
            data = {
                "ip": "192.0.2.83",
                "mac": MAC,
                "name": "Test",
                "username": "arduino",
                "password": "password",
                "remember": True,
                "source": "file",
                "text": RAW.decode().replace("22]", "23]"),
            }
            result = (await client.post(f"devices/{MAC}/adopt", json=data)).json()
            assert result["default"] and result["mqtt"] and not writes
            pid = result["project"]
            path = f"devices/{result['id']}"

            async def operate(action, **values):
                cards = await client.get("devices")
                assert "from-ha" not in cards.text and "mqtt-private" not in cards.text
                sid = cards.json()[0]["snapshot"]["id"]
                return await client.post(
                    path + "/operate",
                    json=dict(snapshot=sid, action=action, saved=True, **values),
                )

            origin = (await client.get(path + "/snapshots")).json()[0]["id"]
            assert (await operate("push", project=pid, revision=1)).status_code == 409
            assert (await operate("firmware", image="YWJj", mpu="due")).status_code == 400
            assert not writes
            p = (await client.get("projects/" + pid)).json()
            assert (
                await client.put("projects/" + pid, json=dict(p, approve=True))
            ).status_code == 200
            assert (await operate("push", project=pid, revision=2)).status_code == 200
            assert flash == RAW.replace(b"22]", b"23]") and writes[-1][0] == "/command/load"
            assert (await operate("restore", origin=origin)).status_code == 200 and flash == RAW
            assert (await operate("pwd")).status_code == 200 and writes[-1] == (
                "/command/pwd",
                b"from-ha\n",
            )
            assert (await operate("otapwd", new_password="new-password")).status_code == 200
            assert current == "new-password" and writes[-1] == ("/command/reboot", b"")
            assert (await operate("log", serial=6, udp=4)).status_code == 200
            assert writes[-1] == ("/command/log", b"6 4\n")
            p = (await client.get("projects/" + pid)).json()
            edited = json.loads(p["text"])
            edited["items"]["lamp"][1] = 24
            draft = (
                await client.put(
                    "projects/" + pid,
                    json=dict(p, text=json.dumps(edited), approve=False),
                )
            ).json()
            assert draft["revision"] == 3 and draft["baseline"] == 2
            count = len(writes)
            assert (await operate("deploy", project=pid, revision=2)).status_code == 409
            assert (await operate("deploy", project=pid, revision=3)).status_code == 200
            assert flash == RAW.replace(b"22]", b"24]")
            assert writes[count:] == [("/config.json", flash), ("/command/load", b"")]
            # OTA resets HTTP and loads a different configuration from the portal.
            image = b64encode(bytes.fromhex("0080082001000800") + bytes(16384)).decode()
            result = await operate("firmware", image=image, mpu="due")
            assert result.json()["default"] and result.json()["mqtt"]
            assert flash == RAW and writes[-1][0] == "/sketch"
            assert (await operate("otapwd", new_password="other-password")).status_code == 200
            # External flashing: permit the changed revisions only for a new snapshot.
            current = "password"
            info.update(fw="usb", etag="factory", saved_etag="factory")
            count = len(writes)
            assert (await operate("deploy", project=pid, revision=3)).status_code == 403
            assert (await client.post(path + "/readopt", json={})).json() == {
                "default": True,
                "mqtt": True,
            }
            assert (await client.get("projects/" + pid)).json() == draft
            assert len(writes) == count
            assert (await operate("deploy", project=pid, revision=3)).status_code == 200
            assert flash == RAW.replace(b"22]", b"24]")
            corrupt = True
            assert (await operate("push", project=pid, revision=2)).status_code == 409
            assert writes[-1][0] == "/config.json"
            assert len((await client.get(path + "/snapshots")).json()) >= 7

    asyncio.run(scenario())
