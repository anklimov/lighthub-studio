import asyncio
import json
from base64 import b64encode
from types import SimpleNamespace

import httpx
import pytest
from lighthub_core import StudioError
from lighthub_core.broker import Broker
from lighthub_core.channels import TEMPLATES, render
from lighthub_core.controller import Snapshot, channels, decode
from lighthub_core.maintenance import portal, push_revision
from lighthub_core.network import Network
from lighthub_core.store import Store
from studio.api import create_app
from studio.homeassistant import HomeAssistant

MAC = "001122334455"
RAW = b'{"mqtt":["demo","host",1883,"user","mqtt-private"],"items":{"lamp":[6,22]}}'


@pytest.mark.parametrize("existing", [False, True])
def test_can_provision_checks_peers_and_waits_for_owner(tmp_path, monkeypatch, existing):
    child = "02:00:00:00:00:A1"
    old = "02:00:00:00:00:A2"
    original = json.loads(RAW)
    original["can"] = {"addr": 14}
    if existing:
        original["can"]["conf"] = {old: {"can": {"addr": 22}}}
    info = {
        "api": 1,
        "mac": MAC,
        "mpu": "due",
        "fw": "demo",
        "can_events": 1,
        "can_addr": 14,
        "stored": "present",
        "etag": "a",
        "saved_etag": "a",
        "busy": 0,
        "active": 1,
        "max": 8192,
        "get": 1,
    }
    peer = dict(info, mac="000000000022", can_addr=15)
    flash = json.dumps(original).encode()
    store = Store(tmp_path)
    device = store.save(Snapshot(info, flash, None), "Demo", "192.0.2.1", 80)
    second = store.save(
        Snapshot(peer, b'{"can":{"addr":15},"mqtt":["second","host"]}', None),
        "Peer",
        "192.0.2.2",
        80,
    )
    store.db.close()
    writes = []
    now = 1000
    monkeypatch.setattr("lighthub_core.can.monotonic", lambda: now)
    monkeypatch.setattr("studio.api.monotonic", lambda: now)

    def board(request):
        nonlocal flash
        path = request.url.path
        target = peer if request.url.host == "192.0.2.2" else info
        if path == "/":
            return httpx.Response(301, headers={"Location": "/?mac=" + target["mac"]})
        if request.method == "GET":
            raw = json.dumps(target).encode() if path == "/api/v1/info" else flash
            return httpx.Response(200, stream=httpx.ByteStream(raw))
        assert target is info
        writes.append(path)
        if path == "/config.json":
            flash = request.content
            info.update(saved_etag=push_revision(flash), get=0)
        elif path == "/command/load":
            info["etag"] = info["saved_etag"]
        return httpx.Response(200)

    async def no_wait(_):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(board))

    def attach(*args, **kwargs):
        nonlocal broker
        broker = Broker(*args, **kwargs)
        return broker

    broker = None
    monkeypatch.setattr("studio.api.Broker", attach)

    def send(d, key, msg):
        broker.receive(
            SimpleNamespace(
                topic=broker.profiles[d] + "/$" + key,
                payload=json.dumps(msg).encode(),
                retain=False,
            )
        )

    async def scenario():
        nonlocal now
        app = create_app(tmp_path, {"mqtt_host": "host"})
        broker.client = SimpleNamespace(subscribe=no_wait)
        await broker.subscriptions()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 1)),
            base_url="http://studio/api/v1/",
            headers={"X-LightHub-Studio": "1"},
        ) as client:
            for d, meta in [(device, info), (second, peer)]:
                send(d, "info", meta)
                assert (await client.put(f"devices/{d}/can", json={"bus": "lab"})).is_success
            send(second, "can", {"mac": child, "known": False})
            send(second, "can", {"id": 11, "status": 7})
            now += 3
            v = (await client.get("context")).json()["can"]
            assert 11 in v["masters"][device]["used"]
            assert device in next(n for n in v["nodes"] if n["candidate"])["choices"]
            sid = broker.store.get(device)["latest"]
            p = (
                await client.post(
                    "projects",
                    json={"name": "Demo", "source": "flash", "device": device, "snapshot": sid},
                )
            ).json()
            doc = json.loads(p["text"])
            doc["can"].setdefault("conf", {})[child] = {"can": {"name": "lightspot", "addr": 15}}
            layout = {"item:lamp": {"x": 11, "y": 12}}
            plan = {"bus": "lab", "mac": child, "id": 15, "device": device, "etag": "a"}

            async def save(p):
                result = await client.put(
                    "projects/" + p["id"],
                    json=dict(
                        p,
                        text=json.dumps(doc),
                        layout=layout,
                        can_plan=plan,
                        can_boards={old: "lh22"} if existing else {},
                    ),
                )
                assert result.is_success
                return result.json()

            p = await save(p)

            async def deploy(revision, can_plan=plan):
                return await client.post(
                    f"devices/{device}/operate",
                    json={
                        "snapshot": sid,
                        "project": p["id"],
                        "revision": revision,
                        "action": "deploy",
                        "automatic": True,
                        "apply": True,
                        "backup": True,
                        "can_plan": can_plan,
                    },
                )

            blocked = await deploy(2)
            assert blocked.status_code == 409 and "CAN ID 15" in blocked.text
            doc = json.loads(p["text"])
            plan["id"] = doc["can"]["conf"][child]["can"]["addr"] = 21
            p = await save(p)
            reopened = (await client.get("projects/" + p["id"])).json()
            assert reopened["can_plan"] == plan
            assert (await deploy(3, None)).status_code == 409
            assert (await deploy(2)).status_code == 409
            peer["etag"] = "b"
            assert (await deploy(3)).status_code == 409 and not writes
            peer["etag"] = "a"
            result = await deploy(3)
            assert result.is_success, result.text
            assert writes == ["/config.json", "/command/load"]
            assert broker.store.history(device)[0]["before"] == "deploy"
            final = json.loads(flash)
            assert final["can"]["conf"].pop(child) == {"can": {"name": "lightspot", "addr": 21}}
            if not existing:
                del final["can"]["conf"]
            assert final == original and info["etag"] == push_revision(flash)
            assert p["layout"] == layout and p["can_boards"] == ({old: "lh22"} if existing else {})
            send(device, "info", info)
            send(second, "can", {"id": 21, "uptime": 0})

            def node():
                return next(n for n in broker.can.view()["nodes"] if n["mac"] == child)

            assert node()["waiting"] and node()["uptime"] == 0
            assert not (await client.get("projects/" + p["id"])).json().get("can_plan")
            send(device, "can", {"mac": child, "known": True, "id": 21})
            assert node()["confirmed"] and not node()["waiting"]
            assert (await deploy(3)).status_code == 409 and len(writes) == 2

    asyncio.run(scenario())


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
    config = {
        "mqtt": ["demo", "host"],
        "topics": {"root": "lab", "bcst": "all"},
        "items": {
            "lamp": [[7, 95], ["part"]],
            "part": [7, [{"item": "strip/cmd"}, "lamp"]],
            "strip": [17, 63],
        },
    }
    fields = render(channels(config, {})[-1])[1]
    assert ha.conflicts(fields, config, "strip") == ([], ["lab/all/lamp/cmd", "lab/s_out/lamp/cmd"])
    assert ha.conflicts({"state_topic": "lab/s_out/air/set"}, config, "strip") == (
        ["lab/s_out/air/set"],
        [],
    )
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


def test_access_checks_keep_history_and_recover_after_reset(tmp_path, monkeypatch):
    info = {
        "api": 1,
        "mac": MAC,
        "mpu": "due",
        "fw": "demo",
        "active": 0,
        "busy": 0,
        "stored": "absent",
    }
    store = Store(tmp_path)
    auth = ("arduino", "saved-login")
    device = store.save(Snapshot(info, None, None), "Test", "192.0.2.83", 80, auth)
    history = store.history(device)
    received = []

    def board(request):
        assert request.method == "GET"
        if state == "offline":
            raise httpx.ConnectError("offline")
        if request.url.path == "/":
            assert "authorization" not in request.headers
            mac = "001122334466" if state == "other" else MAC
            return httpx.Response(301, headers={"Location": f"/?mac={mac}"})
        received.append(request.headers["authorization"])
        if received[-1] != "Basic " + b64encode(f"arduino:{state}".encode()).decode():
            return httpx.Response(401)
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(info).encode()))

    async def no_wait(_):
        pass

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(board))
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    state = "offline"

    async def scenario():
        nonlocal state
        app = create_app(
            tmp_path,
            {
                "factory_username": "",
                "factory_password": "",
                "site_username": "different",
                "site_password": "private-site",
            },
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("172.30.32.2", 1234)),
            base_url=f"http://studio/api/v1/devices/{device}/",
            headers={"X-LightHub-Studio": "1"},
        ) as client:
            for state, expected in [
                ("offline", "offline"),
                ("other", "error"),
                ("unknown", "error"),
                (auth[1], "online"),
            ]:
                result = (await client.post("check")).json()
                assert result["health"]["state"] == expected
                assert store.credentials(store.get(device)) == auth
                if state in ("offline", "other"):
                    assert not received
            state = "password"
            info.update(fw="reflashed")
            result = (await client.post("check")).json()
            assert result["health"]["state"] == "factory"
            assert result["snapshot"]["fw"] == "reflashed"
            assert store.credentials(store.get(device)) == ("arduino", state)
            mismatch = await client.post(
                "operate",
                json={
                    "action": "otapwd",
                    "saved": True,
                    "use_site": True,
                    "snapshot": result["snapshot"]["id"],
                },
            )
            assert mismatch.status_code == 409 and "Логин" in mismatch.text
            assert store.history(device) == history

    asyncio.run(scenario())


def test_manage_controller_via_ingress(tmp_path, monkeypatch):
    info = {
        "api": 1,
        "mac": MAC,
        "mpu": "due",
        "fw": "demo",
        "active": 1,
        "busy": 0,
        "max": 65534,
        "build": {"protected": [24]},
        "stored": "present",
        "etag": "initial",
        "saved_etag": "initial",
        "get": 1,
    }
    writes = []
    reads = []
    flash = RAW
    current = "factory-test"
    pending = None
    corrupt = False
    fail_parse = False
    boot_reads = 0
    reset_on_post = False

    def board(request):
        nonlocal flash, current, pending, boot_reads, reset_on_post
        path = request.url.path
        if path == "/":
            if boot_reads:
                boot_reads -= 1
                return httpx.Response(503)
            return httpx.Response(301, headers={"Location": f"/?mac={MAC}"})
        if reset_on_post and request.method == "POST":
            reset_on_post = False
            current = "factory-test"
        token = b64encode(("board:" + current).encode()).decode()
        if request.headers["authorization"] != "Basic " + token:
            return httpx.Response(401)
        if request.method == "GET":
            reads.append(path)
            if path == "/config.bin":
                assert "log" not in info
                return httpx.Response(
                    200,
                    stream=httpx.ByteStream(
                        b"LHC3" + bytes(8) + b"\x57" + bytes(51) + b"private-value"
                    ),
                )
            data = {
                "/api/v1/info": json.dumps(info).encode(),
                "/config.json": flash,
                "/ram/": flash,
            }[path]
            return httpx.Response(200, stream=httpx.ByteStream(data))
        writes.append((path, request.content))
        if path == "/config.json":
            flash = request.content
            info.update(stored="present", saved_etag=push_revision(flash), get=0)
            if corrupt:
                flash += b" "
        elif path == "/command/log":
            serial, udp = map(int, request.content.split())
            info["log"] = {"serial": serial, "udp": udp, "ready": 1, "paused": 0}
        elif path == "/command/load":
            if fail_parse:
                info.update(active=0, stored="invalid", etag="", parse_offset=97)
            else:
                info.update(active=1, etag=info["saved_etag"])
            boot_reads = 8
        elif path == "/sketch":
            current = "factory-test"
            flash = RAW
            info.update(fw="after-ota", get=1, etag="portal", saved_etag="portal")
            boot_reads = 2
        elif path == "/command/otapwd":
            pending = request.content.decode().strip()
        elif path == "/command/reboot":
            current = pending
        elif path == "/command/clear" and not corrupt:
            flash = b""
            info.update(stored="absent", saved_etag="")
        return httpx.Response(200)

    async def no_wait(_):
        pass

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(board))
    monkeypatch.setattr(asyncio, "sleep", no_wait)

    async def scenario():
        nonlocal corrupt, current, flash, reset_on_post, fail_parse
        app = create_app(
            tmp_path,
            {
                "mqtt_host": "host",
                "mqtt_username": "user",
                "mqtt_password": "from-ha",
                "portal_url": "http://lighub.com/cnf/",
                "factory_username": "board",
                "factory_password": "factory-test",
                "site_username": "board",
                "site_password": "site-private",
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
                "automatic": True,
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
            checked = await client.post(path + "/check")
            assert checked.json()["health"]["state"] == "factory"
            levels = await client.post(path + "/levels")
            assert levels.json()["legacy"] and levels.json()["log"] == {"serial": 7, "udp": 5}
            assert "private-value" not in levels.text
            assert (
                "site-private" not in checked.text
                and "factory-test" not in (await client.get("context")).text
            )
            assert (await client.delete(f"projects/{pid}?revision=1")).status_code == 409
            standalone = (
                await client.post("projects", json={"name": "Spare", "source": "empty"})
            ).json()["id"]
            assert (await client.delete(f"projects/{standalone}?revision=2")).status_code == 409
            assert (await client.delete(f"projects/{standalone}?revision=1")).status_code == 200
            assert (await client.get(f"projects/{standalone}")).status_code == 404
            assert (await operate("push", project=pid, revision=1)).status_code == 409
            assert (await operate("firmware", image="YWJj", mpu="due")).status_code == 400
            assert not writes
            p = (await client.get("projects/" + pid)).json()
            assert (
                await client.put("projects/" + pid, json=dict(p, approve=True))
            ).status_code == 200
            assert "/ram/" not in reads
            reads.clear()
            assert (await operate("push", project=pid, revision=2)).status_code == 200
            assert reads.count("/config.json") == 2 and "/ram/" not in reads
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
            levels = (await client.post(path + "/levels")).json()
            assert not levels["legacy"] and levels["log"]["udp"] == 4
            assert (await client.get("devices")).json()[0]["log"]["serial"] == 6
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
            archive = (await client.get(path + "/snapshots")).json()[0]
            latest = (await client.get("devices")).json()[0]["snapshot"]
            assert archive["before"] == "deploy" and archive["target"] == latest[
                "saved_etag"
            ] == push_revision(flash)
            assert archive["flash_crc32"] != latest["flash_crc32"]
            # OTA resets HTTP and loads a different configuration from the portal.
            image = b64encode(bytes.fromhex("0080082001000800") + bytes(16384)).decode()
            result = await operate("firmware", image=image, mpu="due")
            assert result.json()["default"] and result.json()["mqtt"]
            assert flash == RAW and writes[-1][0] == "/sketch"
            assert (await operate("otapwd", new_password="other-password")).status_code == 200
            # External flashing: the old login is rejected, with new portal revisions.
            current = "factory-test"
            info.update(fw="usb", etag="factory", saved_etag="factory")
            count = len(writes)
            history = (await client.get(path + "/snapshots")).json()
            assert "/ram/" not in reads
            reads.clear()
            result = await operate("deploy", project=pid, revision=3, apply=False, backup=False)
            assert reads.count("/config.json") == 1 and "/ram/" not in reads
            assert result.json()["default"] and "заводским" in result.json()["message"]
            assert writes[count:] == [("/config.json", flash)]
            assert info["etag"] == "factory" and info["saved_etag"] == push_revision(flash)
            assert (await client.get(path + "/snapshots")).json() == history
            assert (await operate("load", backup=False)).status_code == 200
            assert info["etag"] == info["saved_etag"]
            assert (await client.get(path + "/snapshots")).json() == history
            assert (await operate("otapwd", use_site=True, backup=True)).status_code == 200
            assert current == "site-private"
            assert (await client.post(path + "/check")).json()["health"]["site"]
            reset_on_post = True
            reads.clear()
            result = await operate("log", serial=7, udp=0, backup=False)
            assert set(reads) == {"/api/v1/info"}
            assert result.json()["default"] and writes[-1][0] == "/command/log"
            assert len((await client.get(path + "/snapshots")).json()) == len(history) + 1
            assert (await client.get("context")).json()["backups"] == {
                "deploy": False,
                "load": False,
                "otapwd": True,
                "log": False,
            }
            count = len(writes)
            assert (await client.post(path + "/readopt", json={})).json() == {
                "default": True,
                "mqtt": True,
            }
            assert (await client.get("projects/" + pid)).json() == draft
            assert len(writes) == count
            history = (await client.get(path + "/snapshots")).json()
            assert (await operate("deploy", project=pid, revision=3)).status_code == 200
            assert (await client.get(path + "/snapshots")).json() == history
            assert flash == RAW.replace(b"22]", b"24]")
            problem = dict(
                draft,
                text=draft["text"][:-1] + ',"in":[{"#":54,"item":"bad","scmd":"OFF"}]}',
                approve=True,
            )
            warning = await client.put("projects/" + pid, json=problem)
            assert warning.status_code == 428 and warning.json()["missing"] == ["bad"]
            problem["confirmed"] = ["bad"]
            assert (await client.put("projects/" + pid, json=problem)).status_code == 200
            count = len(writes)
            for action in ("deploy", "push"):
                warning = await operate(
                    action, project=pid, revision=4, backup=True, include_ram=True
                )
                assert warning.status_code == 428 and warning.json()["missing"] == ["bad"]
                assert (
                    await operate(action, project=pid, revision=4, confirmed=["other"])
                ).status_code == 428
            assert len(writes) == count and "/ram/" not in reads
            assert (
                await operate(
                    "deploy",
                    project=pid,
                    revision=4,
                    confirmed=["bad"],
                    backup=True,
                    include_ram=True,
                )
            ).status_code == 200
            assert reads.count("/ram/") == 1 and b'"item":"bad"' in flash
            fail_parse = True
            count = len(writes)
            failed = await operate("load")
            assert failed.status_code == 409 and "97 Б" in failed.text
            assert writes[count:] == [("/command/load", b"")]
            assert (await client.get("devices")).json()[0]["snapshot"]["stored"] == "invalid"
            fail_parse = False
            assert (await operate("restore", origin=origin)).status_code == 200 and flash == RAW
            corrupt = True
            assert (
                await operate("push", project=pid, revision=4, confirmed=["bad"])
            ).status_code == 409
            assert writes[-1][0] == "/config.json"
            assert len((await client.get(path + "/snapshots")).json()) >= 7
            count = len(writes)
            assert (await operate("clear")).status_code == 409
            # Stale revision after the failed Push also blocks confirmed clear.
            assert (await operate("clear", confirm_clear=True)).status_code == 409
            assert len(writes) == count
            assert (await client.post(path + "/check")).status_code == 200
            # HTTP 200 on its own is insufficient: this board kept its Flash.
            failed = await operate("clear", confirm_clear=True, backup=False)
            assert failed.status_code == 409 and "не подтверждено" in failed.text
            assert writes[count:] == [("/command/clear", b"")]
            corrupt = False
            config = flash
            count = len(writes)
            result = await operate("clear", confirm_clear=True, backup=True)
            assert result.status_code == 200 and "Flash очищена" in result.text
            assert writes[count:] == [("/command/clear", b"")]
            card = (await client.get("devices")).json()[0]["snapshot"]
            assert card["stored"] == "absent" and card["active"] and not card["flash_size"]
            snapshot = (await client.get(path + "/snapshots")).json()[0]
            assert snapshot["before"] == "clear" and snapshot["flash_size"] == len(config)

    asyncio.run(scenario())
