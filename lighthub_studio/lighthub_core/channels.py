"""Device-addressed MQTT Discovery templates based on LightHub MQTT installations."""

import re

from . import StudioError

TEMPLATES = {
    "light": "Свет · вкл/выкл",
    "dimmer": "Свет · яркость",
    "hs": "Свет · HSV",
    "rgbw": "Свет · HSV и температура",
    "switch": "Выключатель",
    "cmd": "Выключатель · /cmd",
    "sensor": "Датчик",
    "temperature": "Температура · °C",
    "humidity": "Влажность · %",
    "value": "Датчик · /set",
    "binary_sensor": "Дискретный датчик",
    "number": "Число · /set",
    "fan": "Вентилятор",
    "thermostat": "Термостат",
    "ac": "Кондиционер",
    "humidifier": "Увлажнитель",
    "cover": "Привод",
    "button": "Кнопка",
}
DEFAULTS = [
    "dimmer",
    "rgbw",
    "hs",
    "dimmer",
    "dimmer",
    "thermostat",
    "light",
    "switch",
    "thermostat",
    "fan",
    "ac",
    "hs",
    "cover",
    "thermostat",
    "sensor",
    "sensor",
    "switch",
    "rgbw",
    "fan",
    "sensor",
    "value",
    "humidifier",
    "sensor",
    "switch",
]
TYPES = [
    "DMX",
    "DMXRGBW",
    "DMXRGB",
    "PWM",
    "MBUSDIM",
    "THERMO",
    "RELAY",
    "GROUP",
    "VCTEMP",
    "MBUSVC",
    "ACHAIER",
    "SPILED",
    "MOTOR",
    "PID",
    "MBUS",
    "UARTBRDG",
    "RELAYPWM",
    "DMXRGBWW",
    "VENTS",
    "ELEVATOR",
    "COUNTER",
    "HUM",
    "MERCURY",
    "SPRINKLR",
]


def driver(spec):
    if not isinstance(spec, list) or not spec:
        return None
    code = spec[0][0] if isinstance(spec[0], list) and spec[0] else spec[0]
    if isinstance(code, str) and code.upper() in TYPES:
        return TYPES.index(code.upper())
    return code if type(code) is int else None


def render(channel, template=None, subpath="", state_topic=""):
    kind = template or channel.get("template", "light")
    if kind not in TEMPLATES:
        raise StudioError("Неизвестный шаблон MQTT.")
    if subpath and not all(
        re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", part) for part in subpath.split("/")
    ):
        raise StudioError("Укажите подканал без начального и конечного /.")
    tail = "/" + subpath if subpath else ""
    command = channel["command"] + tail
    if state_topic and (
        re.search(r"[+#\x00-\x1f]", state_topic)
        or state_topic.strip() != state_topic
        or "${" in state_topic
    ):
        raise StudioError("Укажите полный MQTT-топик без масок и переменных.")
    state = state_topic or channel["state"] + tail
    domain = {
        "dimmer": "light",
        "hs": "light",
        "rgbw": "light",
        "cmd": "switch",
        "thermostat": "climate",
        "ac": "climate",
        "value": "sensor",
        "temperature": "sensor",
        "humidity": "sensor",
    }.get(kind, kind)
    data = {
        "availability_topic": channel["availability"],
        "payload_available": "ready",
        "payload_not_available": "disconnected",
    }

    def pair(field="", suffix=""):
        data[field + "command_topic"] = command + suffix
        data[field + "state_topic"] = state + suffix

    if domain in ("sensor", "binary_sensor"):
        data.update(state_topic=state + ("/set" if kind == "value" and not state_topic else ""))
        if kind in ("temperature", "humidity"):
            data.update(
                device_class=kind,
                unit_of_measurement="°C" if kind == "temperature" else "%",
                state_class="measurement",
            )
    elif domain == "climate":
        pair("mode_", "/cmd")
        pair("temperature_", "/set")
        data.update(
            modes=["off", "heat", "auto"],
            mode_state_template="{{ value | lower }}",
            current_temperature_topic=state + "/temp",
        )
        if kind == "ac":
            data.update(
                modes=["off", "cool", "heat", "auto", "dry", "fan_only"],
                fan_modes=["auto", "high", "medium", "low"],
                fan_mode_state_template="{{ value | lower }}",
                swing_modes=["on", "off"],
                swing_mode_state_template="{{ value | lower }}",
            )
            pair("fan_mode_", "/fan")
            pair("swing_mode_", "/swing")
    elif domain == "number":
        pair(suffix="/set")
        data.update(min=0, max=255, step=1)
    elif domain == "button":
        data.update(command_topic=command + "/cmd", payload_press="TOGGLE")
    elif domain == "cover":
        pair(suffix="/cmd")
        data.update(
            payload_open="ON",
            payload_close="OFF",
            payload_stop="HALT",
            state_open="ON",
            state_closed="OFF",
        )
    else:
        pair(suffix="" if kind in ("switch", "light") else "/cmd")
        data.update(payload_on="ON", payload_off="OFF")
        if kind == "fan":
            pair("percentage_", "/set")
            data.update(speed_range_min=1, speed_range_max=255)
        if kind == "humidifier":
            pair("target_humidity_", "/set")
            data.update(min_humidity=20, max_humidity=60, current_humidity_topic=state + "/val")
        if kind in ("dimmer", "hs", "rgbw"):
            pair("brightness_", "/set")
            data["brightness_scale"] = 255
        if kind in ("hs", "rgbw"):
            pair("hs_", "/set")
            data.update(
                hs_value_template="{% set a=value.split(',') %}{% if not value.startswith('RGB') and a|length >= 2 %}{{ a[0] ~ ',' ~ a[1] }}{% endif %}",
                brightness_value_template="{% set a=value.split(',') %}{% if not value.startswith('RGB') and a|length >= 3 %}{{ a[2] }}{% endif %}",
            )
        if kind == "rgbw":
            data.update(
                color_temp_command_topic=command + "/temp",
                color_temp_state_topic=state + "/set",
                color_temp_value_template="{% set a=value.split(',') %}{% if not value.startswith('RGB') and a|length >= 4 %}{{ a[3] }}{% endif %}",
            )
    if domain not in ("sensor", "binary_sensor"):
        data["retain"] = False
    if any(len(topic.encode()) >= 64 for field, topic in data.items() if field.endswith("_topic")):
        raise StudioError("Топик слишком длинный для прошивки.")
    return domain, data


def destinations(payload):
    return {v for k, v in payload.items() if k.endswith("_topic") and k != "availability_topic"}
