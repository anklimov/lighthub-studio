"""Build the offline Russian manual from the same Markdown as GitHub and HA."""

import base64
import json
import re
import sys
from html import escape
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "lighthub_studio/frontend/package.json").read_text())["version"]
REPO = f"https://github.com/anklimov/lighthub-studio/tree/v{VERSION}"
CHAPTERS = {
    "lighthub_studio/README.md": "Установка и обновление",
    "lighthub_studio/DOCS.md": "Руководство пользователя",
    "docs/editor.md": "Практикум: кнопка и свет",
    "docs/network.md": "Сеть и удалённый доступ",
    "docs/mqtt.md": "MQTT и Home Assistant",
    "docs/recovery.md": "Восстановление",
    "docs/troubleshooting.md": "Диагностика",
    "docs/controller.md": "Протокол контроллера",
    "docs/architecture.md": "Архитектура и сборка",
}
PAGES = {ROOT / name: f"ch{i}" for i, name in enumerate(CHAPTERS, 1)}
STYLE = """
*{box-sizing:border-box}
body{margin:0;color:#17283f;background:#f7f9fc;font:17px/1.6 system-ui,sans-serif}
nav{position:fixed;inset:0 auto 0 0;width:19rem;overflow:auto;background:#112744;
    color:white;padding:2rem 1.4rem}
nav strong{font-size:1.55rem;letter-spacing:-.04em}
nav small,.num{display:block;color:#9cdad3;font-weight:650;letter-spacing:.08em}
nav ol{padding-left:1.5rem;color:#97b1cb;font-variant-numeric:tabular-nums}
nav a{color:white;display:block;padding:.42rem;text-decoration:none}
nav a:hover,nav a:focus{background:#234772}
main{margin-left:19rem;background:white}
article{max-width:60rem;margin:auto;padding:3rem clamp(1.2rem,4vw,4rem);overflow-wrap:anywhere}
article+article{border-top:5px solid #e8eff6}
.num{color:#087565;font-size:.82rem}
h1,h2,h3{line-height:1.2;letter-spacing:-.025em;scroll-margin-top:1.2rem}
h1{font-size:2rem;margin:.5rem 0 1.3rem}h2{font-size:1.45rem;margin-top:2rem}
:target:is(h2,h3){border-left:4px solid #088776;padding-left:.6rem}
a{color:#1156b2;text-underline-offset:.18em}
li+li{margin-top:.45rem}
code{background:#edf3f9;padding:.08em .25em;border-radius:4px;font-size:.9em}
pre{background:#102944;color:white;border-radius:8px;padding:1rem;white-space:pre-wrap}
pre code{background:none;padding:0}
img{display:block;width:100%;border:1px solid #dae5ef;border-radius:10px}
table{border-collapse:collapse;font-size:.92em;width:100%}
td,th{text-align:left;vertical-align:top;padding:.6rem;border:1px solid #d5e0ec}
th{background:#e4effb}tr:nth-child(even){background:#f7fafc}
@media(max-width:950px){nav{position:static;width:auto}main{margin:0}
body{font-size:16px}article{padding:1.5rem 1rem}td,th{padding:.35rem}}
@media print{body{background:white;font-size:10pt}nav{display:none}main{margin:0}
article{padding:0}article+article{break-before:page;border:0}
h1,h2,h3{break-after:avoid}tr,img,pre{break-inside:avoid}
pre,code{color:inherit;background:none}a{color:inherit}article>a:last-child{display:none}}
"""


def build():
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    anchors = set(PAGES.values())
    links = set()
    nav, body = [], []
    for i, (path, page) in enumerate(PAGES.items(), 1):
        title = CHAPTERS[path.relative_to(ROOT).as_posix()]
        nav.append(f'<li><a href="#{page}">{escape(title)}</a></li>')
        tokens = md.parse(path.read_text(encoding="utf-8"))
        for index, block in enumerate(tokens):
            if block.type == "heading_open":
                heading = tokens[index + 1].content
                slug = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
                anchor = f"{page}-{slug}"
                if anchor in anchors:
                    raise ValueError(f"Duplicate heading: {path} {heading}")
                block.attrSet("id", anchor)
                anchors.add(anchor)
            for token in block.children or []:
                if token.type == "image":
                    image = path.parent / token.attrGet("src")
                    encoded = base64.b64encode(image.read_bytes()).decode("ascii")
                    token.attrSet("src", f"data:image/png;base64,{encoded}")
                elif token.type == "link_open":
                    url = urlsplit(token.attrGet("href"))
                    if url.scheme:
                        continue
                    target = (path.parent / unquote(url.path)).resolve() if url.path else path
                    if target in PAGES:
                        anchor = PAGES[target] + (
                            "-" + unquote(url.fragment) if url.fragment else ""
                        )
                        links.add(anchor)
                        token.attrSet("href", "#" + anchor)
                    else:
                        if not target.exists():
                            raise FileNotFoundError(target)
                        token.attrSet("href", f"{REPO}/{target.relative_to(ROOT).as_posix()}")
        body.append(
            f'<article id="{page}"><span class="num">ГЛАВА {i:02} / {len(PAGES):02}</span>'
            + md.renderer.render(tokens, md.options, {})
            + '<a href="#contents">↑ К оглавлению</a></article>'
        )
    if links - anchors:
        raise ValueError(f"Missing anchors: {links - anchors}")
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LightHub Studio {VERSION} · Руководство</title><style>{STYLE}</style></head>
<body><nav id="contents"><strong>LightHub Studio</strong>
<small>HOME ASSISTANT · {VERSION}</small><ol>{"".join(nav)}</ol></nav>
<main>{"".join(body)}</main></body></html>"""


if __name__ == "__main__":
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    output = directory / f"LightHub-Studio-{VERSION}-ru.html"
    output.write_text(build(), encoding="utf-8")
    print(output)
