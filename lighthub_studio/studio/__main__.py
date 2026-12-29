import argparse
import json
import os
from pathlib import Path

import httpx
import uvicorn

from .api import create_app


def supervisor(options):
    with httpx.Client(
        base_url="http://supervisor",
        trust_env=False,
        timeout=10,
        headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]},
    ) as client:
        response = client.get("/addons/self/info")
        response.raise_for_status()
        port = response.json()["data"]["ingress_port"]
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise RuntimeError("Supervisor did not allocate an Ingress port")
        if not options.get("mqtt_host"):
            try:
                mqtt = client.get("/services/mqtt").raise_for_status().json()["data"]
                options.update(
                    supervisor_mqtt=True,
                    mqtt_host=mqtt["host"],
                    mqtt_port=mqtt["port"],
                    mqtt_tls=mqtt.get("ssl", False),
                    mqtt_username=mqtt.get("username"),
                    mqtt_password=mqtt.get("password"),
                )
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                print("MQTT service unavailable. HTTP import remains available.")
        return port


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dev", action="store_true", help="local loopback only, without Supervisor"
    )
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    os.umask(0o077)
    data = Path(".studio" if args.dev else "/data")
    config = data / "options.json"
    options = json.loads(config.read_bytes()) if config.exists() else {}
    port = args.port if args.dev else supervisor(options)
    app = create_app(
        data, options, dev=args.dev, key_dir=(data if args.dev else Path("/config")) / "can-ota"
    )
    uvicorn.run(
        app,
        host="127.0.0.1" if args.dev else "0.0.0.0",
        port=port,
        proxy_headers=False,
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    main()
