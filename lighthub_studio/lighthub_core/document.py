"""Lossless version storage. Replace credential values only in the editor projection."""

import json
import re
from uuid import uuid4

from . import StudioError
from .channels import driver
from .controller import decode

SECRET = re.compile(
    r"password|passwd|secret|token|api[_-]?key|credential|^pwd$|^pass$|^auth$|^psk$|^key$",
    re.IGNORECASE,
)
REF = "⟪secret:"
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[{}\[\],:]|[^\s{}\[\],:"]+')


def pretty(text):
    """Indent without roundtripping decimals, escaped strings or argument order."""
    decode(text)
    parts = []
    depth = 0
    previous = ""
    for token in TOKEN.findall(text):
        closing = token in ("]", "}")
        if closing:
            depth -= 1
        if (previous in ("[", "{", ",") and not closing) or (
            closing and previous not in ("[", "{")
        ):
            parts.append("\n" + "  " * depth)
        if previous == ":":
            parts.append(" ")
        parts.append(token)
        if token in ("[", "{"):
            depth += 1
            if depth > 64:
                raise StudioError("Слишком глубокая вложенность JSON.")
        previous = token
    result = "".join(parts)
    if len(result) > 524288:
        raise StudioError("После форматирования JSON превышает лимит редактора.")
    return result


def transform(text, replace):
    """Patch exact JSON spans by structural path (never global string substitution)."""
    obj = decode(text)
    decoder = json.JSONDecoder()
    gap = re.compile(r"[\s,:]*")
    changes = []

    def walk(value, pos, path):
        pos = gap.match(text, pos).end()
        if isinstance(value, (list, dict)):
            cursor = pos + 1
            for key, child in enumerate(value) if isinstance(value, list) else value.items():
                if isinstance(value, dict):
                    _, cursor = decoder.raw_decode(text, gap.match(text, cursor).end())
                cursor = walk(child, cursor, (*path, key))
            return gap.match(text, cursor).end() + 1
        _, end = decoder.raw_decode(text, pos)
        replacement = replace(path, value, text[pos:end])
        if replacement is not None:
            changes.append((pos, end, replacement))
        return end

    walk(obj, text.index("{"), ())
    start = 0
    result = []
    for pos, end, new in changes:
        result.extend((text[start:pos], new))
        start = end
    result.append(text[start:])
    return "".join(result)


def confidential(path, doc):
    if not path:
        return False
    if (
        len(path) > 3
        and path[:2] == ("can", "conf")
        and isinstance(doc["can"]["conf"][path[2]], dict)
    ):
        return confidential(path[3:], doc["can"]["conf"][path[2]])
    if isinstance(path[-1], str) and SECRET.search(path[-1]):
        return True
    if len(path) >= 4 and path[0] == "items" and path[2:4] == (1, 4):
        return driver(doc["items"][path[1]]) == 22
    return (path[0] == "mqtt" and len(path) in (2, 3) and path[-1] == 4) or (
        path[0] in ("wifi", "wlan") and path[-1] == 1
    )


def mask(text):
    doc = decode(text)
    vault = {}

    def replace(path, value, raw):
        if isinstance(value, str) and value.startswith(REF):
            raise StudioError("Исходник содержит неразрешённую ссылку на пароль.")
        if confidential(path, doc) and value not in (None, ""):
            token = REF + uuid4().hex[:16] + "⟫"
            vault[token] = [path, raw]
            return json.dumps(token, ensure_ascii=False)

    return transform(text, replace), vault


def materialize(text, vault):
    doc = decode(text)

    def replace(path, value, raw):
        if not isinstance(value, str) or not value.startswith(REF):
            return
        entry = vault.get(value)
        if not entry or tuple(entry[0]) != path or not confidential(path, doc):
            raise StudioError(
                "Неизвестная или перемещённая ссылка на пароль. Введите значение заново."
            )
        return entry[1]

    return transform(text, replace)


def migrate_legacy(text, protected):
    def replace(path, value, raw):
        if len(path) == 1 and path[0] in protected and value == f"⟪Studio: {path[0]}⟫":
            return protected[path[0]]

    return transform(text, replace)
