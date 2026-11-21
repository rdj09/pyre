"""The built front end (app/static) and how the desktop server carries it.

* The bundle in app/static is current: its build-info.json hash matches the sources in ui/
  (rebuild with ``npm run build`` in ui/ after changing them).
* It loads nothing from the internet, and the brand text matches app/theme.py.
* Offline (spec R2): the desktop server -- new front end at /, its API, the classic
  workbench at /classic -- starts and serves everything with all outbound network blocked.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urljoin

from app.api.server import STATIC_DIR
from app.theme import LEGAL_LINE
from desktop import launcher
from tests.desktop_support import NetworkBlock, demo_project, fetch, workbench_sandbox

REPO = Path(__file__).resolve().parent.parent
UI = REPO / "ui"
EXTERNAL = re.compile(r"""(?:url\(\s*['"]?|src=['"]|href=['"]|@import\s+['"]?)(?:https?:)?//""")


def source_hash(root: Path) -> str:
    """Same as ``sourceHash`` in ui/vite.config.ts."""
    files: list[str] = []
    for part in ("src", "public"):
        for path in (root / part).rglob("*"):
            if path.is_file() and not path.name.endswith((".test.ts", ".test.tsx")):
                files.append(path.relative_to(root).as_posix())
    files += ["index.html", "package.json", "vite.config.ts"]
    digest = hashlib.sha256()
    for rel in sorted(files):
        digest.update(rel.encode() + b"\0")
        text = (root / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")
        digest.update(text.encode("utf-8") + b"\0")
    return digest.hexdigest()


class _Refs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Any]]) -> None:
        for name, value in attrs:
            if name in ("src", "href") and value:
                self.refs.append(value)


class TestBundle(unittest.TestCase):
    def test_bundle_matches_the_sources(self):
        info = json.loads((STATIC_DIR / "build-info.json").read_text(encoding="utf-8"))
        self.assertEqual(
            info["source_sha256"], source_hash(UI),
            "app/static is out of date: run `npm run build` in ui/ and commit app/static",
        )

    def test_nothing_loads_from_the_internet(self):
        files = [STATIC_DIR / "index.html", *sorted((STATIC_DIR / "ui").glob("*"))]
        self.assertTrue(any(p.suffix == ".js" for p in files))
        for path in files:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertIsNone(EXTERNAL.search(text), path.name)
                self.assertNotIn("fonts.googleapis", text)
                self.assertNotIn("cdn.", text.replace("cdn.bokeh", ""))

    def test_index_references_only_this_server(self):
        parser = _Refs()
        parser.feed((STATIC_DIR / "index.html").read_text(encoding="utf-8"))
        self.assertTrue(parser.refs)
        for ref in parser.refs:
            self.assertTrue(ref.startswith("/"), ref)
            if ref.startswith("/ui/") or ref == "/favicon.svg":
                self.assertTrue((STATIC_DIR / ref.lstrip("/")).is_file(), ref)

    def test_legal_line_matches_the_panel_theme(self):
        brand = (UI / "src" / "lib" / "brand.ts").read_text(encoding="utf-8")
        self.assertIn(f'"{LEGAL_LINE}"', brand)

    def test_fonts_come_from_the_brand_assets(self):
        css = (UI / "src" / "styles" / "base.css").read_text(encoding="utf-8")
        for weight in (400, 500, 600, 700):
            self.assertIn(f"/assets/fonts/Montserrat-{weight}.woff2", css)
            self.assertTrue((REPO / "app" / "assets" / "fonts" /
                             f"Montserrat-{weight}.woff2").is_file())


class TestServedOffline(unittest.TestCase):
    server: ClassVar[launcher.AppServer]
    network: ClassVar[NetworkBlock]

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        tmp = stack.enter_context(workbench_sandbox())
        cls.network = stack.enter_context(NetworkBlock())
        launcher.prepare_project(demo_project(tmp / "projects"))
        cls.server = launcher.start_server()
        stack.callback(cls.server.stop)

    def get(self, path: str) -> tuple[int, str, bytes]:
        return fetch(urljoin(self.server.url, path))

    def test_new_front_end_and_its_assets(self):
        status, content_type, body = self.get("/")
        self.assertEqual((status, content_type), (200, "text/html"))
        parser = _Refs()
        parser.feed(body.decode("utf-8"))
        for ref in parser.refs:
            with self.subTest(ref=ref):
                self.assertEqual(self.get(ref)[0], 200)
        for weight in (400, 700):
            self.assertEqual(self.get(f"/assets/fonts/Montserrat-{weight}.woff2")[0], 200)
        self.assertEqual(self.get("/assets/brand/freyja-wordmark-offwhite.svg")[0], 200)
        self.assertEqual(self.get("/claims")[0], 200)  # an app route serves the app
        self.assertEqual(self.network.attempts, [])

    def test_api_opened_the_startup_project(self):
        status, _, body = self.get("/api/state")
        self.assertEqual(status, 200)
        snap = json.loads(body)
        self.assertEqual(snap["project"]["name"], "Demo")
        self.assertEqual(snap["data"]["claims"]["count"], 3)
        status, _, body = self.get("/api/grid/claims?view=by_row")
        self.assertEqual(len(json.loads(body)["rows"]), 4)

    def test_classic_workbench_shares_the_project(self):
        status, content_type, _ = self.get("/classic")
        self.assertEqual((status, content_type), (200, "text/html"))
        self.assertEqual(self.network.attempts, [])

    def test_the_front_end_counts_as_an_open_window(self):
        self.get("/api/state")
        self.assertGreaterEqual(self.server.sessions.open_sessions, 1)


if __name__ == "__main__":
    unittest.main()
