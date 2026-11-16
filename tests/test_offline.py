"""Offline guarantee (spec R2): the workbench, served the way the desktop app serves it,
loads every script, stylesheet, font and image from this machine, and it starts and renders
with all outbound network blocked.

One server for the whole class, started inside a ``NetworkBlock`` and with
``BOKEH_RESOURCES=cdn`` in the environment (which would otherwise put cdn.bokeh.org and
cdn.holoviz.org on the page). It opens a project holding the demo data, so the Diagnostics
charts (hvPlot/Bokeh figures) and the data tables (Tabulator) are part of the page. The crawl
fetches the page, every URL its HTML and its Bokeh document reference, and every URL the
fetched stylesheets reference (fonts, images), and scans the fetched scripts for absolute
URLs they would load.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import unittest
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any, ClassVar, Iterable, Optional
from unittest import mock
from urllib.parse import urldefrag, urljoin, urlsplit

import panel as pn
from bokeh.core.json_encoder import serialize_json
from bokeh.document import Document
from bokeh.models import GMapPlot, Plot
from bokeh.models.ui import TablerIcon
from bokeh.settings import settings as bokeh_settings

from app.main import build_app
from app.theme import APP_TITLE, use_local_resources
from desktop import launcher
from tests.desktop_support import (
    NetworkBlock,
    demo_project,
    fetch,
    is_loopback_host,
    workbench_sandbox,
)

# Elements whose attributes make the browser fetch something (``<a href>`` only navigates).
_LOAD_ATTRS = {
    "script": ("src",), "link": ("href",), "img": ("src", "srcset"),
    "source": ("src", "srcset"), "iframe": ("src",), "embed": ("src",), "object": ("data",),
    "video": ("src", "poster"), "audio": ("src",), "track": ("src",), "input": ("src",),
    "image": ("href", "xlink:href"), "use": ("href", "xlink:href"),
    "feimage": ("href", "xlink:href"),
}
_CSS_URL = re.compile(r"""url\(\s*(["']?)([^"')]+)\1\s*\)""", re.I)
_CSS_IMPORT = re.compile(r"""@import\s+(?:url\()?\s*["']?([^"')\s;]+)""", re.I)
_FONT_FACE = re.compile(r"@font-face\s*{([^}]*)}", re.I)
_FONT_SRC = re.compile(r"(?<![-\w])src\s*:\s*([^;}]+)", re.I)
_ABSOLUTE_URL = re.compile(r"""(?:https?:)?//[A-Za-z0-9.\-]+(?::\d+)?[^\s"'`<>()\\]*""")
_JS_URL = re.compile(r"""https?://[A-Za-z0-9.\-]+(?::\d+)?[^\s"'`<>()\\]*""")
# Developer tools fetch source maps only when open; the page never does.
_SOURCE_MAP = re.compile(r"""[/*]#\s*sourceMappingURL=\S+""")
_LOADABLE_PATH = re.compile(
    r"\.(?:m?js|css|woff2?|ttf|otf|eot|wasm|json|png|jpe?g|gif|svg|ico|webp)$", re.I
)
_CDN_HOSTS = {
    "cdn.jsdelivr.net", "unpkg.com", "cdn.holoviz.org", "cdn.bokeh.org", "cdnjs.cloudflare.com",
    "esm.sh", "cdn.skypack.dev", "ga.jspm.io", "fonts.googleapis.com", "fonts.gstatic.com",
    "code.jquery.com", "cdn.plot.ly", "maps.googleapis.com", "stackpath.bootstrapcdn.com",
    "use.fontawesome.com", "cdn.datatables.net",
}
# Loads that the bundled scripts can make, on code paths the workbench never takes; each
# gated one is checked against the document's models below.
_UNUSED_SCRIPT_LOADS: dict[str, tuple[str, Optional[type]]] = {
    "https://cdn.jsdelivr.net/npm/mathjax@3/": (
        "Bokeh's MathJax CDNProvider; BokehJS uses its BundleProvider (bokeh-mathjax.min.js, "
        "served here) by default", None),
    "https://cdn.jsdelivr.net/npm/@tabler/icons-webfont@": (
        "Bokeh's TablerIcon, i.e. a Panel widget with icon='<name>': use an SVG icon instead",
        TablerIcon),
    "https://maps.googleapis.com/maps/api/js": ("Bokeh's GMapPlot (Google Maps)", GMapPlot),
}
_RELATIVE_RESOURCE = re.compile(r"(?:\./)?(?:static|components|assets)/\S+")


class _Refs(HTMLParser):
    """The URLs an HTML fragment makes the browser load, its CSS, and its inline scripts."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.loads: list[str] = []
        self.styles: list[str] = []
        self.scripts: list[str] = []
        self._in: Optional[str] = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        values = {name.lower(): value or "" for name, value in attrs}
        for name in _LOAD_ATTRS.get(tag.lower(), ()):
            if values.get(name):
                if name == "srcset":
                    self.loads += [part.split()[0] for part in values[name].split(",") if part]
                else:
                    self.loads.append(values[name])
        if values.get("style"):
            self.styles.append(values["style"])
        self._in = tag.lower() if tag.lower() in ("style", "script") else None

    def handle_endtag(self, tag: str) -> None:
        self._in = None

    def groups(self) -> list[list[str]]:
        return [[url] for url in self.loads] + [g for css in self.styles for g in css_refs(css)]

    def handle_data(self, data: str) -> None:
        if self._in == "style":
            self.styles.append(data)
        elif self._in == "script":
            self.scripts.append(data)


def css_refs(css: str) -> list[list[str]]:
    """The URLs a stylesheet loads, as groups of alternatives: the ``src`` list of an
    ``@font-face`` is one group (the browser takes the first format it supports, e.g.
    Font Awesome's unbundled ``.svg`` fallbacks are never requested); any other URL is a
    group of its own."""
    groups = []
    for block in _FONT_FACE.findall(css):
        sources = [m.group(2) for src in _FONT_SRC.findall(block) for m in _CSS_URL.finditer(src)]
        if sources:
            groups.append(sources)
    rest = _FONT_FACE.sub("", css)
    return groups + [[m.group(2)] for m in _CSS_URL.finditer(rest)] + [
        [url] for url in _CSS_IMPORT.findall(rest)
    ]


def script_loads(js: str) -> list[str]:
    """Absolute URLs in a script that point at a fetchable file or a CDN."""
    found = []
    for url in _JS_URL.findall(_SOURCE_MAP.sub("", js)):
        parts = urlsplit(url)
        if is_loopback_host(parts.hostname or ""):
            continue
        if parts.hostname in _CDN_HOSTS or _LOADABLE_PATH.search(parts.path):
            found.append(url)
    return found


def document_strings(doc: Document) -> Iterable[str]:
    """Every string in the document's JSON (model properties, HTML pane text, CSS, ...)."""
    stack: list[Any] = [json.loads(serialize_json(doc.to_json()))]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def string_refs(text: str) -> tuple[list[list[str]], list[str]]:
    """``(loaded URLs as groups of alternatives, scripts)`` in one string of the document."""
    text = unescape(text)  # HTML panes carry escaped markup
    if re.search(r"<[A-Za-z!/]", text):
        refs = _Refs(text)
        return refs.groups(), refs.scripts
    if "url(" in text or "@import" in text:
        return css_refs(text), []
    if _ABSOLUTE_URL.fullmatch(text) or _RELATIVE_RESOURCE.fullmatch(text):
        return [[text]], []
    return [], []


@dataclass
class Crawl:
    fetched: dict[str, int] = field(default_factory=dict)  # local URL -> HTTP status
    loads: list[tuple[list[str], str]] = field(default_factory=list)  # (alternatives, where)
    external: list[tuple[str, str]] = field(default_factory=list)  # (URL, where it was)
    script_loads: list[tuple[str, str]] = field(default_factory=list)

    def missing(self) -> list[tuple[list[str], str]]:
        """Loads none of whose alternatives this server serves."""
        return [
            (urls, where) for urls, where in self.loads
            if urls and not any(self.fetched.get(url) == 200 for url in urls)
        ]

    def run(self, page_url: str, page: str, documents: list[Document]) -> Crawl:
        seen = {page_url}
        queue: list[str] = []

        def add(groups: Iterable[list[str]], base: str, where: str) -> None:
            for group in groups:
                local = []
                for ref in (r.strip() for r in group):
                    if not ref or ref.startswith(("data:", "blob:", "about:", "javascript:", "#")):
                        continue
                    url = urldefrag(urljoin(base, ref))[0]
                    parts = urlsplit(url)
                    if parts.scheme not in ("http", "https") or not is_loopback_host(
                        parts.hostname or ""
                    ):
                        self.external.append((url, where))
                        continue
                    local.append(url)
                    if url not in seen:
                        seen.add(url)
                        queue.append(url)
                if local and page_url not in local:
                    self.loads.append((local, where))

        def scripts(texts: Iterable[str], where: str) -> None:
            self.script_loads += [(url, where) for text in texts for url in script_loads(text)]

        refs = _Refs(page)
        add(refs.groups(), page_url, "the page")
        scripts(refs.scripts, "the page")
        for doc in documents:
            for text in document_strings(doc):
                groups, inline = string_refs(text)
                add(groups, page_url, "the Bokeh document")
                scripts(inline, "the Bokeh document")
        while queue:
            url = queue.pop()
            status, content_type, body = fetch(url)
            self.fetched[url] = status
            path = urlsplit(url).path
            if status != 200:
                continue
            if content_type == "text/css" or path.endswith(".css"):
                add(css_refs(body.decode("utf-8", "replace")), url, url)
            elif "javascript" in content_type or path.endswith((".js", ".mjs")):
                scripts([body.decode("utf-8", "replace")], url)
        return self


class TestLocalResourcesPin(unittest.TestCase):
    def test_pin_outranks_the_environment(self):
        setting = bokeh_settings.resources
        self.addCleanup(use_local_resources)
        setting.unset_value()
        with mock.patch.dict(os.environ, {"BOKEH_RESOURCES": "cdn"}):
            self.assertEqual(setting(default="server"), "cdn")
            use_local_resources()
            self.assertEqual(setting(default="server"), "server")


class TestOffline(unittest.TestCase):
    server: ClassVar[launcher.AppServer]
    network: ClassVar[NetworkBlock]
    documents: ClassVar[list[Document]]
    page_status: ClassVar[int]
    page: ClassVar[str]
    crawl: ClassVar[Crawl]

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        tmp = stack.enter_context(workbench_sandbox())
        stack.enter_context(mock.patch.dict(os.environ, {"BOKEH_RESOURCES": "cdn"}))
        cls.network = stack.enter_context(NetworkBlock())
        launcher.prepare_project(demo_project(tmp / "projects"))
        cls.documents = []

        def app() -> Any:
            doc = pn.state.curdoc
            assert doc is not None
            cls.documents.append(doc)
            return build_app()

        cls.server = launcher.start_server(app)
        stack.callback(cls.server.stop)
        status, _content_type, body = fetch(cls.server.url)
        cls.page_status, cls.page = status, body.decode("utf-8")
        cls.crawl = Crawl().run(cls.server.url, cls.page, cls.documents)

    def _models(self) -> list[Any]:
        return [model for doc in self.documents for model in doc.models]

    def test_page_renders_with_the_network_blocked(self):
        self.assertEqual(self.page_status, 200)
        self.assertIn(f"<title>{APP_TITLE}</title>", self.page)
        self.assertEqual(len(self.documents), 1)
        text = "\n".join(document_strings(self.documents[0]))
        self.assertIn("1. Load data", text)
        self.assertIn("Demo", text)  # the project opened with its data...
        self.assertTrue(any(isinstance(m, Plot) for m in self._models()))  # ...and charts
        self.assertEqual(self.network.attempts, [])

    def test_every_referenced_file_is_served_from_this_machine(self):
        self.assertEqual(self.crawl.external, [])
        self.assertEqual(self.crawl.missing(), [])
        paths = "\n".join(urlsplit(url).path for url in self.crawl.fetched)
        for expected in (
            "/static/js/bokeh.min.js", "/static/extensions/panel/panel.min.js",
            "tabulator.min.js", "tabulator_bootstrap5.min.css", "font-awesome",
            "/assets/fonts/Montserrat-400.woff2", "freyja.css", "/assets/theme-init.js",
        ):
            self.assertIn(expected, paths)
        self.assertIn("/webfonts/", paths)  # fonts a fetched stylesheet references

    def test_scripts_load_nothing_from_elsewhere(self):
        unexpected = [
            (url, where) for url, where in self.crawl.script_loads
            if not url.startswith(tuple(_UNUSED_SCRIPT_LOADS))
        ]
        self.assertEqual(unexpected, [])
        models = self._models()
        for prefix, (reason, model_type) in _UNUSED_SCRIPT_LOADS.items():
            if model_type is not None:
                used = [m for m in models if isinstance(m, model_type)]
                self.assertEqual(used, [], f"{prefix} would be loaded: {reason}")


if __name__ == "__main__":
    unittest.main()
