"""Desktop launcher (``desktop/launcher.py``), all without a display: options, backend choice,
the window with its browser fallback, the single-instance guard, process set-up, and a
server that starts, answers, accepts the window's websocket and stops -- releasing the open
project's ``project.lock``."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest import mock

import panel as pn
from tornado.httpclient import HTTPClientError, HTTPRequest
from tornado.websocket import websocket_connect

import app.db
from app.calc import worker as calc_worker
from app.project import recent
from app.project.store import LOCK_NAME, ProjectStore
from desktop import launcher
from tests.desktop_support import demo_project, fetch, workbench_sandbox

REPO = Path(__file__).resolve().parent.parent


def _hello() -> Any:
    return pn.pane.Markdown("hello from the desktop test")


def _has(*names: str):
    return lambda name: name in names


class FakeWebview:
    """Stands in for the pywebview module: records the window, ``start`` blocks no one."""

    def __init__(self, error: Optional[Exception] = None):
        self.settings: dict[str, Any] = {"ALLOW_DOWNLOADS": False}
        self.windows: list[tuple[tuple, dict]] = []
        self.started: list[dict] = []
        self._error = error

    def create_window(self, *args: Any, **kwargs: Any) -> object:
        self.windows.append((args, kwargs))
        return object()

    def start(self, **kwargs: Any) -> None:
        self.started.append(kwargs)
        if self._error is not None:
            raise self._error


class TestParseArgs(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(launcher.parse_args([]),
                         launcher.Options(project=None, browser=False, port=0))

    def test_all_options(self):
        options = launcher.parse_args(["--project", "Acme.freyja", "--browser", "--port", "8123"])
        self.assertEqual(options, launcher.Options(Path("Acme.freyja"), True, 8123))
        forced = launcher.parse_args(["--project", "Acme.freyja", "--force"])
        self.assertEqual(forced, launcher.Options(Path("Acme.freyja"), False, 0, force=True))

    def test_force_needs_a_project(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            launcher.parse_args(["--force"])

    def test_bad_port(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            launcher.parse_args(["--port", "70000"])

    def test_python_m_desktop_help(self):
        out = subprocess.run(
            [sys.executable, "-m", "desktop", "--help"], cwd=REPO, capture_output=True,
            text=True, timeout=60, check=True,
        ).stdout
        self.assertIn("--project", out)
        self.assertIn("--browser", out)


class TestChooseBackend(unittest.TestCase):
    def test_browser_when_asked(self):
        everything = _has("webview", "clr", "objc", "gi", "qtpy")
        self.assertEqual(launcher.choose_backend(True, platform="win32", has_module=everything),
                         launcher.BROWSER)

    def test_browser_without_pywebview(self):
        self.assertEqual(launcher.choose_backend(platform="win32", has_module=_has("clr")),
                         launcher.BROWSER)

    def test_windows_and_macos_need_their_toolkit(self):
        self.assertEqual(
            launcher.choose_backend(platform="win32", has_module=_has("webview", "clr")),
            launcher.WEBVIEW)
        self.assertEqual(launcher.choose_backend(platform="win32", has_module=_has("webview")),
                         launcher.BROWSER)
        self.assertEqual(
            launcher.choose_backend(platform="darwin", has_module=_has("webview", "objc")),
            launcher.WEBVIEW)

    def test_linux_needs_a_display_and_a_toolkit(self):
        gtk = _has("webview", "gi")
        self.assertEqual(launcher.choose_backend(platform="linux", environ={}, has_module=gtk),
                         launcher.BROWSER)
        for env in ({"DISPLAY": ":0"}, {"WAYLAND_DISPLAY": "wayland-0"}):
            self.assertEqual(launcher.choose_backend(platform="linux", environ=env,
                                                     has_module=gtk), launcher.WEBVIEW)
        self.assertEqual(launcher.choose_backend(platform="linux", environ={"DISPLAY": ":0"},
                                                 has_module=_has("webview")), launcher.BROWSER)

    def test_this_machine(self):
        self.assertIn(launcher.choose_backend(), (launcher.WEBVIEW, launcher.BROWSER))


class TestRunWindow(unittest.TestCase):
    def test_opens_the_titled_window_and_keeps_its_storage(self):
        fake = FakeWebview()
        storage = Path(tempfile.gettempdir()) / "freyja-webview"
        self.assertTrue(launcher.run_window("http://127.0.0.1:1234/", storage_dir=storage,
                                            webview=fake))
        (args, kwargs), = fake.windows
        self.assertEqual(args, (launcher.WINDOW_TITLE, "http://127.0.0.1:1234/"))
        self.assertEqual(args[0], "Freyja Pricing Workbench")
        self.assertEqual(kwargs["min_size"], launcher.MIN_WINDOW_SIZE)
        self.assertEqual(fake.started, [{"private_mode": False, "storage_path": str(storage)}])
        self.assertTrue(fake.settings["ALLOW_DOWNLOADS"])  # Export to Excel
        self.assertTrue(fake.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"])

    def test_private_without_storage(self):
        fake = FakeWebview()
        launcher.run_window("http://127.0.0.1:1/", webview=fake)
        self.assertEqual(fake.started, [{"private_mode": True, "storage_path": None}])

    def test_false_when_no_window_can_open(self):
        fake = FakeWebview(error=RuntimeError("You must have either QT or GTK"))
        with self.assertLogs("freyja.desktop", "WARNING"):
            self.assertFalse(launcher.run_window("http://127.0.0.1:1/", webview=fake))

    @unittest.skipIf(launcher.choose_backend() == launcher.WEBVIEW,
                     "a GUI is available here: the real pywebview would open a window")
    def test_real_pywebview_without_a_gui_falls_back(self):
        try:
            import webview  # noqa: F401
        except ImportError:
            self.skipTest("pywebview is not installed")
        with tempfile.TemporaryDirectory() as storage, \
                self.assertLogs("freyja.desktop", "WARNING"), \
                self.assertLogs("pywebview", "ERROR"):
            self.assertFalse(launcher.run_window("http://127.0.0.1:9/", storage_dir=Path(storage)))


class TestSessionTracker(unittest.TestCase):
    def test_idle_after_the_last_session_closes(self):
        tracker = launcher.SessionTracker()
        self.assertFalse(tracker.idle.is_set())  # no session yet is not "closed"
        tracker.opened()
        tracker.opened()
        tracker.closed()
        self.assertFalse(tracker.idle.is_set())
        tracker.closed()
        self.assertTrue(tracker.idle.is_set())
        self.assertEqual(tracker.open_sessions, 0)
        tracker.opened()  # a reload or a new tab: busy again
        self.assertFalse(tracker.idle.is_set())

    def test_wrapped_factory(self):
        tracker = launcher.SessionTracker()
        self.assertEqual(tracker.wrap(lambda: "view")(), "view")
        self.assertEqual(tracker.open_sessions, 1)  # outside a server: never destroyed

        def broken() -> None:
            raise ValueError("no app")

        with self.assertRaises(ValueError):
            tracker.wrap(broken)()
        self.assertEqual(tracker.open_sessions, 1)

    def test_wait_until_closed(self):
        tracker = launcher.SessionTracker()
        server: Any = SimpleNamespace(url="http://127.0.0.1:1/", sessions=tracker,
                                      is_alive=lambda: True)
        tracker.opened()
        threading.Timer(0.2, tracker.closed).start()
        with contextlib.redirect_stdout(io.StringIO()):
            launcher.wait_until_closed(server, poll=0.05)  # returns: last tab closed
            server.is_alive = lambda: False
            tracker.opened()
            launcher.wait_until_closed(server, poll=0.05)  # returns: server stopped

            def interrupted() -> bool:
                raise KeyboardInterrupt

            server.is_alive = interrupted
            launcher.wait_until_closed(server, poll=0.05)  # returns: Ctrl+C


class TestProjectGuard(unittest.TestCase):
    def setUp(self):
        sandbox = workbench_sandbox()
        self.tmp = sandbox.__enter__()
        self.addCleanup(sandbox.__exit__, None, None, None)
        store = ProjectStore.create(self.tmp / "projects" / "Acme.freyja", "Acme")
        store.close()
        self.folder = store.path

    def _lock(self, **info: Any) -> None:
        (self.folder / LOCK_NAME).write_text(json.dumps(info), encoding="utf-8")

    def test_makes_it_the_project_the_workbench_opens(self):
        other = ProjectStore.create(self.tmp / "projects" / "Other.freyja", "Other")
        other.close()
        recent.remember(other.path)
        # without the .freyja suffix, relative to nothing in particular: normalised
        self.assertEqual(launcher.prepare_project(self.tmp / "projects" / "Acme"), self.folder)
        self.assertEqual(recent.recent_projects()[:2], [self.folder, other.path])

    def test_no_project_there(self):
        with self.assertRaisesRegex(launcher.LaunchError, "no Freyja project"):
            launcher.prepare_project(self.tmp / "projects" / "Missing.freyja")

    def test_refuses_a_project_open_in_another_live_process(self):
        self._lock(pid=os.getppid(), host=socket.gethostname(), user="someone")
        with self.assertRaisesRegex(launcher.LaunchError, "already open in another Freyja"):
            launcher.prepare_project(self.folder)
        self.assertEqual(recent.recent_projects(), [])
        # the other process's lock is left alone
        self.assertEqual(json.loads((self.folder / LOCK_NAME).read_text())["pid"], os.getppid())

    def test_another_computers_lock_needs_force(self):
        foreign = {"pid": 1, "host": "laptop-7", "user": "carol",
                   "opened_at": "2026-11-17T08:05:00+00:00"}
        self._lock(**foreign)
        with self.assertRaises(launcher.LaunchError) as refused:
            launcher.prepare_project(self.folder)
        for text in ("laptop-7", "carol", "2026-11-17 08:05 UTC", "--force"):
            self.assertIn(text, str(refused.exception))
        self.assertEqual(recent.recent_projects(), [])
        self.assertEqual(json.loads((self.folder / LOCK_NAME).read_text()), foreign)
        with self.assertLogs("freyja.desktop", level="WARNING"):
            self.assertEqual(launcher.prepare_project(self.folder, force=True), self.folder)
        self.assertEqual(recent.recent_projects(), [self.folder])

    def test_force_never_overrides_another_window_on_this_computer(self):
        self._lock(pid=os.getppid(), host=socket.gethostname(), user="someone")
        with self.assertRaisesRegex(launcher.LaunchError, "already open in another Freyja"):
            launcher.prepare_project(self.folder, force=True)

    def test_main_passes_force_to_the_workbench(self):
        self._lock(pid=1, host="laptop-7", user="carol")
        server = mock.Mock(url="http://127.0.0.1:1/")
        with mock.patch.object(launcher, "start_server", return_value=server) as start, \
                mock.patch.object(launcher, "choose_backend", return_value=launcher.BROWSER), \
                mock.patch.object(launcher, "open_browser"), \
                mock.patch.object(launcher, "wait_until_closed"), \
                mock.patch.object(launcher, "prepare_process"), \
                mock.patch.object(launcher, "_configure_logging"), \
                self.assertLogs("freyja.desktop", level="WARNING"):
            self.assertEqual(launcher.main(["--project", str(self.folder), "--force"]), 0)
            start.assert_called_once_with(port=0, force_project=self.folder)
            start.reset_mock()
            with self.assertLogs("freyja.desktop", level="ERROR"):
                self.assertEqual(launcher.main(["--project", str(self.folder)]), 2)
            start.assert_not_called()

    def test_stale_foreign_or_broken_locks_do_not_count(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        for info in ({"pid": dead.pid, "host": socket.gethostname()},
                     {"pid": os.getppid(), "host": "another-machine"},
                     {"pid": os.getpid(), "host": socket.gethostname()}):
            self._lock(**info)
            self.assertIsNone(launcher.project_in_use(self.folder), info)
        (self.folder / LOCK_NAME).write_text("not json", encoding="utf-8")
        self.assertIsNone(launcher.project_in_use(self.folder))
        (self.folder / LOCK_NAME).write_text("[1, 2]", encoding="utf-8")
        self.assertIsNone(launcher.project_in_use(self.folder))
        self.assertEqual(launcher.prepare_project(self.folder), self.folder)


class TestPrepareProcess(unittest.TestCase):
    def test_from_source(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MPLBACKEND", None)
            os.environ.pop(launcher.LEGACY_DB_ENV, None)
            launcher.prepare_process(frozen=False)
            self.assertEqual(os.environ["MPLBACKEND"], "Agg")
            self.assertNotIn(launcher.LEGACY_DB_ENV, os.environ)

    def test_frozen_moves_the_legacy_db_and_missing_output(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {recent.CONFIG_ENV: home}), \
                mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            os.environ.pop(launcher.LEGACY_DB_ENV, None)
            launcher.prepare_process(frozen=True)
            self.assertEqual(os.environ[launcher.LEGACY_DB_ENV], str(Path(home) / "workbench.db"))
            stream = sys.stdout
            self.assertIs(sys.stderr, stream)
            print("to the log", file=stream)
            stream.close()
            log_file = Path(home) / "logs" / "desktop.log"
            self.assertIn("to the log", log_file.read_text(encoding="utf-8"))

    def test_frozen_keeps_an_explicit_legacy_db(self):
        with mock.patch.dict(os.environ, {launcher.LEGACY_DB_ENV: "/somewhere/wb.db"}):
            launcher.prepare_process(frozen=True)
            self.assertEqual(os.environ[launcher.LEGACY_DB_ENV], "/somewhere/wb.db")

    def test_legacy_db_moves_before_the_workbench_reads_it(self):
        self.assertEqual(launcher.LEGACY_DB_ENV, app.db.LEGACY_DB_ENV)
        with tempfile.TemporaryDirectory() as home:
            env = {k: v for k, v in os.environ.items() if k != launcher.LEGACY_DB_ENV}
            # the child imports exactly what this process does (src/ or an installed wheel)
            path = os.pathsep.join(str(Path(entry).resolve()) for entry in sys.path if entry)
            env.update({recent.CONFIG_ENV: home, "PYTHONPATH": path})
            out = subprocess.run(
                [sys.executable, "-c",
                 "from desktop import launcher; launcher.prepare_process(frozen=True); "
                 "import app.main, app.db; print(app.db.DB_PATH)"],
                cwd=REPO, env=env, capture_output=True, text=True, timeout=120, check=True,
            ).stdout
            self.assertEqual(out.strip().splitlines()[-1], str(Path(home) / "workbench.db"))


async def _websocket(port: int, token: str, origin: str) -> str:
    request = HTTPRequest(f"ws://127.0.0.1:{port}/ws", headers={"Origin": origin})
    try:
        conn = await websocket_connect(request, subprotocols=["bokeh", token])
    except HTTPClientError as exc:
        return f"refused {exc.code}"
    message = await conn.read_message()
    conn.close()
    return "accepted" if message and '"ACK"' in str(message) else f"odd reply {message!r}"


class TestServer(unittest.TestCase):
    def test_starts_answers_and_stops(self):
        server = launcher.start_server(_hello)
        self.addCleanup(server.stop)
        self.assertTrue(server.url.startswith("http://127.0.0.1:"))
        status, _type, body = fetch(server.url)
        self.assertEqual(status, 200)
        token = re.search(r'"token":\s*"([^"]+)"', body.decode()).group(1)  # type: ignore[union-attr]
        # the window's own origin may open the websocket; another site's page may not
        self.assertEqual(asyncio.run(_websocket(server.port, token, server.url.rstrip("/"))),
                         "accepted")
        with self.assertLogs("bokeh", "ERROR"):
            self.assertEqual(asyncio.run(_websocket(server.port, token, "http://example.com")),
                             "refused 403")
        self.assertEqual(server.sessions.open_sessions, 1)
        server.stop()
        server.stop()  # idempotent
        self.assertFalse(server.is_alive())
        self.assertFalse(launcher.answers(server.url + "liveness"))
        self.assertTrue(server.sessions.idle.is_set())  # stopping ended the session

    def test_port_in_use(self):
        with socket.socket() as busy:
            busy.bind((launcher.HOST, 0))
            busy.listen()
            port = busy.getsockname()[1]
            with mock.patch.object(threading, "excepthook"), \
                    self.assertRaisesRegex(launcher.LaunchError, f"port {port}"):
                launcher.start_server(_hello, port=port, ready_timeout=30)

    def test_stopping_releases_the_project_lock(self):
        with workbench_sandbox() as tmp:
            folder = launcher.prepare_project(demo_project(tmp / "projects"))
            server = launcher.start_server()  # the workbench itself
            self.addCleanup(server.stop)
            self.assertEqual(fetch(server.url)[0], 200)  # a session: it opens the project
            lock = json.loads((folder / LOCK_NAME).read_text(encoding="utf-8"))
            self.assertEqual(lock["pid"], os.getpid())
            worker = calc_worker._SHARED  # the session simulates in the shared worker
            self.assertIsNotNone(worker)
            server.stop()
            self.assertFalse((folder / LOCK_NAME).exists())
            self.assertIsNone(calc_worker._SHARED)
            self.assertTrue(worker.closed)

    def test_stop_shuts_the_worker_down_even_if_the_thread_fails(self):
        thread = mock.Mock(**{"stop.side_effect": RuntimeError("stuck")})
        server = launcher.AppServer(thread, launcher.HOST, 1, launcher.SessionTracker())
        with mock.patch("app.calc.worker.shutdown_shared_worker") as shutdown:
            with self.assertRaises(RuntimeError):
                server.stop()
            server.stop()  # idempotent
        shutdown.assert_called_once_with()


class TestPackaging(unittest.TestCase):
    """The build files stay in step with the tree (the build itself runs on Windows)."""

    def test_spec_is_valid_python_naming_existing_files(self):
        spec = (REPO / "desktop" / "freyja.spec").read_text(encoding="utf-8")
        compile(spec, "freyja.spec", "exec")
        for folder in re.findall(r'ROOT / "([^"]+)" / "([^"]+)"', spec):
            self.assertTrue((REPO.joinpath(*folder)).exists(), folder)
        self.assertIn('"pyre._core"', spec)

    def test_desktop_extra_and_build_script(self):
        pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(pyproject, r'\ndesktop = \[\s*"pywebview>=5",?\s*\]')
        script = (REPO / "desktop" / "build_windows.ps1").read_text(encoding="utf-8")
        for step in ("maturin", "[panel,excel,curve-fitting,desktop]", "pytest",
                     "desktop\\freyja.spec"):
            self.assertIn(step, script)

    def test_exe_icon_is_a_multi_size_windows_icon(self):
        spec = (REPO / "desktop" / "freyja.spec").read_text(encoding="utf-8")
        self.assertIn('icon=str(ROOT / "desktop" / "freyja.ico")', spec)
        data = (REPO / "desktop" / "freyja.ico").read_bytes()
        # ICONDIR: reserved 0, type 1 (icon), count; then 16-byte entries whose width and
        # height bytes are 0 for 256 px.
        reserved, kind, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = {data[6 + 16 * i] or 256 for i in range(count)}
        self.assertTrue({16, 32, 48, 256} <= sizes, sizes)

    def test_install_option_copies_the_app_and_adds_shortcuts(self):
        script = (REPO / "desktop" / "build_windows.ps1").read_text(encoding="utf-8")
        for part in ("[switch]$Install", 'Programs\\Freyja', "WScript.Shell",
                     'GetFolderPath("Desktop")', 'GetFolderPath("Programs")',
                     '"$Installed,0"', "Freyja.lnk"):
            self.assertIn(part, script)


class TestMain(unittest.TestCase):
    def setUp(self) -> None:
        real = launcher.start_server
        self.servers: list[launcher.AppServer] = []

        def start(**kwargs: Any) -> launcher.AppServer:
            server = real(_hello, **kwargs)
            self.servers.append(server)
            return server

        for name, value in {
            "start_server": start, "prepare_process": lambda: None,
            "_configure_logging": lambda: None,
            "_window_storage": lambda: Path(tempfile.gettempdir()) / "freyja-webview",
        }.items():
            patcher = mock.patch.object(launcher, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_window(self):
        with mock.patch.object(launcher, "choose_backend", return_value=launcher.WEBVIEW), \
                mock.patch.object(launcher, "run_window", return_value=True) as window, \
                mock.patch.object(launcher, "open_browser") as browser:
            self.assertEqual(launcher.main([]), 0)
        (server,) = self.servers
        window.assert_called_once_with(server.url, storage_dir=mock.ANY)
        browser.assert_not_called()
        self.assertFalse(server.is_alive())  # closing the window stopped the server

    def test_falls_back_to_the_browser(self):
        with mock.patch.object(launcher, "choose_backend", return_value=launcher.WEBVIEW), \
                mock.patch.object(launcher, "run_window", return_value=False), \
                mock.patch.object(launcher, "open_browser") as browser, \
                mock.patch.object(launcher, "wait_until_closed") as wait:
            self.assertEqual(launcher.main(["--port", "0"]), 0)
        (server,) = self.servers
        browser.assert_called_once_with(server.url)
        wait.assert_called_once_with(server)
        self.assertFalse(server.is_alive())

    def test_browser_option(self):
        with mock.patch.object(launcher, "run_window") as window, \
                mock.patch.object(launcher, "open_browser"), \
                mock.patch.object(launcher, "wait_until_closed"):
            self.assertEqual(launcher.main(["--browser"]), 0)
        window.assert_not_called()

    def test_bad_project_exits_before_serving(self):
        with workbench_sandbox() as tmp, self.assertLogs("freyja.desktop", "ERROR") as logs:
            self.assertEqual(launcher.main(["--project", str(tmp / "nope.freyja")]), 2)
        self.assertIn("no Freyja project", "\n".join(logs.output))
        self.assertEqual(self.servers, [])


if __name__ == "__main__":
    unittest.main()
