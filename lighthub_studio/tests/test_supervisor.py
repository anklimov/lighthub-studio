import httpx
from studio.__main__ import supervisor


def test_ingress_and_optional_mqtt(monkeypatch):
    calls = []

    def proxy(request):
        assert request.headers["authorization"] == "Bearer private"
        assert request.url.host == "supervisor"
        calls.append(request.url.path)
        if request.url.path == "/addons/self/info":
            return httpx.Response(200, json={"data": {"ingress_port": 62481}})
        assert request.url.path == "/services/mqtt"
        if len(calls) == 2:
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={"data": {"host": "core-mosquitto", "port": 1883, "username": "studio"}},
        )

    client = httpx.Client
    monkeypatch.setenv("SUPERVISOR_TOKEN", "private")
    monkeypatch.setattr(
        httpx, "Client", lambda **args: client(transport=httpx.MockTransport(proxy), **args)
    )
    opts = {}
    assert supervisor(opts) == 62481 and not opts
    assert supervisor(opts) == 62481
    assert opts["mqtt_host"] == "core-mosquitto" and opts["mqtt_username"] == "studio"
    manual = {"mqtt_host": "external"}
    assert supervisor(manual) == 62481 and manual == {"mqtt_host": "external"}
    assert calls.count("/services/mqtt") == 2
