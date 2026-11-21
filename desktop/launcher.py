"""Freyja desktop launcher: serve the workbench on 127.0.0.1 and show it in a window.

``python -m desktop [--project PATH] [--force] [--browser] [--port N]``

Kept thin, and every step is a function that runs without a display:

* ``prepare_process`` -- process-wide settings, before anything imports the workbench;
* ``prepare_project`` -- single instance per project (``project.lock``), a project another
  computer has open only with ``--force``, and make the project the one the workbench opens
  at start (the most recently used one);
* ``start_server`` -- the server on a background thread; returns once it answers. By
  default it serves the new front end at ``/`` with its local API (``app/api``) and the
  classic Panel workbench at ``/classic``, all over one shared ``WorkbenchState``;
  ``--classic`` (or an explicit Panel ``app``) serves the classic workbench alone at ``/``;
* ``choose_backend`` / ``run_window`` -- a pywebview window when pywebview and a GUI
  toolkit are available, otherwise ``open_browser`` + ``wait_until_closed``.

``main`` strings them together and always stops the server when the window closes (or the
browser session ends): that destroys the sessions -- each closes its project, which releases
``project.lock`` -- and then shuts the shared simulation worker process down.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

log = logging.getLogger("freyja.desktop")

WINDOW_TITLE = "Freyja Pricing Workbench"
HOST = "127.0.0.1"
WEBVIEW = "webview"
BROWSER = "browser"
READY_TIMEOUT = 120.0  # seconds: the first start of a packaged build imports a lot
WINDOW_SIZE = (1440, 900)
MIN_WINDOW_SIZE = (1024, 680)
# Same name as app.db.LEGACY_DB_ENV; not imported from there because app.db reads it on import.
LEGACY_DB_ENV = "FREYJA_LEGACY_DB"

# The GUI toolkits pywebview drives, per platform: any one of them is enough.
_GUI_MODULES = {"win32": ("clr", "qtpy"), "darwin": ("objc", "qtpy")}
_OTHER_GUI_MODULES = ("gi", "qtpy")  # Linux/BSD: GTK or Qt, and a display

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LaunchError(RuntimeError):
    """The workbench could not be started; the message is written for the user."""


@dataclass(frozen=True)
class Options:
    project: Optional[Path]
    browser: bool
    port: int
    force: bool = False
    classic: bool = False


def parse_args(argv: Optional[Sequence[str]] = None) -> Options:
    parser = argparse.ArgumentParser(
        prog="freyja", description="Freyja Pricing Workbench (desktop window over a local server)."
    )
    parser.add_argument(
        "--project", type=Path, metavar="PATH", help="open this project folder (<name>.freyja)"
    )
    parser.add_argument(
        "--force", action="store_true",
        help="open the --project even if its project.lock says another computer has it open "
             "(Freyja cannot check another computer; changes from two at once can conflict)",
    )
    parser.add_argument(
        "--browser", action="store_true", help="use the default web browser instead of a window"
    )
    parser.add_argument(
        "--port", type=int, default=0, help=f"serve on this port of {HOST} (default: a free one)"
    )
    parser.add_argument(
        "--classic", action="store_true",
        help="open the classic workbench only (the new one also links to it at /classic)",
    )
    ns = parser.parse_args(argv)
    if not 0 <= ns.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if ns.force and ns.project is None:
        parser.error("--force needs --project")
    return Options(project=ns.project, browser=ns.browser, port=ns.port, force=ns.force,
                   classic=ns.classic)


# -- process --------------------------------------------------------------------------------


def prepare_process(frozen: Optional[bool] = None) -> None:
    """Process-wide settings; call before anything imports the workbench (``app.*``).

    Matplotlib (curve fitting) always draws off-screen: no GUI backend in a server thread.
    In the packaged (frozen) app the legacy database moves to ``~/.freyja/workbench.db``
    rather than the install folder, and with no console (a windowed build) output goes to
    ``~/.freyja/logs/desktop.log``.
    """
    os.environ.setdefault("MPLBACKEND", "Agg")
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return
    from app.project.recent import config_dir  # does not import app.db

    home = config_dir()
    os.environ.setdefault(LEGACY_DB_ENV, str(home / "workbench.db"))
    _redirect_missing_streams(home / "logs" / "desktop.log")


def _redirect_missing_streams(log_file: Path) -> None:
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        stream = open(log_file, "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


# -- project --------------------------------------------------------------------------------


def project_in_use(folder: Path) -> Optional[str]:
    """Why ``folder`` is open in another Freyja process on this machine, or ``None``.

    Reads ``project.lock`` without taking it. A lock left behind by a process that has
    exited does not count, nor one from another machine (``prepare_project`` refuses that
    one unless forced).
    """
    from app.project.store import LOCK_NAME, pid_alive

    try:
        info = json.loads((folder / LOCK_NAME).read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
        host = str(info.get("host") or "")
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if host != socket.gethostname() or pid in (0, os.getpid()) or not pid_alive(pid):
        return None
    return (
        f"{folder.name} is already open in another Freyja window (process {pid}). "
        "Switch to that window, or close it first."
    )


def prepare_project(path: Path | str, *, force: bool = False) -> Path:
    """Make the project at ``path`` the one the workbench opens; returns its folder.

    The workbench opens the most recently used project at start, so this puts ``path`` at
    the top of the recent list. ``LaunchError`` if there is no project there, another live
    Freyja process on this machine has it open (one instance per project, even with
    ``force``), or its ``project.lock`` names another computer and ``force`` is not set
    (the workbench is then started with ``force_project`` so it takes the lock over).
    """
    from app.project import recent
    from app.project.store import DB_NAME, locked_elsewhere, normalise_path

    folder = normalise_path(path).resolve()
    if not (folder / DB_NAME).is_file():
        raise LaunchError(
            f"There is no Freyja project at {folder} (a project is a <name>.freyja folder "
            f"holding {DB_NAME})."
        )
    in_use = project_in_use(folder)
    if in_use:
        raise LaunchError(in_use)
    elsewhere = locked_elsewhere(folder)
    if elsewhere is not None:
        if not force:
            raise LaunchError(f"{elsewhere} To open it anyway, start with --force.")
        log.warning("%s Opening it anyway (--force).", elsewhere)
    recent.remember(folder)
    if recent.recent_projects()[:1] != [folder]:
        raise LaunchError(
            f"Could not record {folder} as the project to open: is {recent.config_dir()} "
            "writable?"
        )
    return folder


# -- server ---------------------------------------------------------------------------------


def free_port(host: str = HOST) -> int:
    """A TCP port on ``host`` that nothing is listening on right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def answers(url: str, timeout: float = 2.0) -> bool:
    """Whether ``url`` answers 200 (never through a proxy: it is on this machine)."""
    try:
        with _NO_PROXY.open(url, timeout=timeout) as response:
            return bool(response.status == 200)
    except (OSError, ValueError):
        return False


UI_GRACE_SECONDS = 40.0  # the new front end long-polls every 25 s at most


class SessionTracker:
    """Counts the open browser sessions; ``idle`` is set when the last one has closed.

    Panel sessions open and close explicitly. The new front end has no session: it is
    open while it keeps asking the API (``touch``), and counts as closed once it has been
    quiet for ``UI_GRACE_SECONDS``.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._open = 0
        self._ui_seen: Optional[float] = None
        self._clock = clock
        self.idle = threading.Event()

    @property
    def open_sessions(self) -> int:
        with self._lock:
            ui = self._ui_seen is not None and self._clock() - self._ui_seen < UI_GRACE_SECONDS
            return self._open + (1 if ui else 0)

    def touch(self) -> None:
        """The new front end asked the API something (it is open)."""
        with self._lock:
            self._ui_seen = self._clock()
            self.idle.set()  # wait_until_closed re-checks open_sessions on every poll

    def opened(self) -> None:
        with self._lock:
            self._open += 1
            self.idle.clear()

    def closed(self) -> None:
        with self._lock:
            self._open = max(0, self._open - 1)
            if self._open == 0:
                self.idle.set()

    def wrap(self, factory: Callable[[], Any]) -> Callable[[], Any]:
        """``factory`` (a Panel app function, run once per session), counted."""

        def tracked_app() -> Any:
            import panel as pn

            self.opened()
            try:
                view = factory()
            except BaseException:
                self.closed()
                raise
            if pn.state.curdoc is not None:
                pn.state.on_session_destroyed(lambda _context: self.closed())
            return view

        return tracked_app


class AppServer:
    """The workbench's Panel server on its own thread (``panel.io.threads.StoppableThread``)."""

    def __init__(self, thread: Any, host: str, port: int, sessions: SessionTracker,
                 on_stop: Optional[Callable[[], None]] = None):
        self._thread = thread
        self.host = host
        self.port = port
        self.sessions = sessions
        self._on_stop = on_stop
        self._stopped = False

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def is_alive(self) -> bool:
        return bool(self._thread.is_alive())

    def wait_ready(self, timeout: float = READY_TIMEOUT) -> None:
        """Return once the server answers; ``LaunchError`` if it stops or takes too long."""
        deadline = time.monotonic() + timeout
        probe = self.url + "liveness"
        while not answers(probe):
            if not self.is_alive():
                raise LaunchError(
                    f"The workbench server stopped while starting (is port {self.port} in use?)."
                )
            if time.monotonic() > deadline:
                raise LaunchError(f"The workbench did not answer on {self.url} in {timeout:g} s.")
            time.sleep(0.1)

    def stop(self) -> None:
        """Stop serving (idempotent): ends every session, so open projects are closed, then
        stops the background simulation process the sessions shared."""
        if self._stopped:
            return
        self._stopped = True
        try:
            self._thread.stop()
        finally:
            try:
                if self._on_stop is not None:
                    self._on_stop()  # the new front end's project: release project.lock
            finally:
                shutdown_worker()


def shutdown_worker() -> None:
    """Stop the workbench's shared simulation process (``app.calc.worker``), if running."""
    from app.calc.worker import shutdown_shared_worker

    shutdown_shared_worker()


def start_server(
    app: Optional[Callable[[], Any]] = None,
    *,
    port: int = 0,
    host: str = HOST,
    ready_timeout: float = READY_TIMEOUT,
    force_project: Optional[Path] = None,
    classic: bool = False,
) -> AppServer:
    """Serve the workbench on ``host:port`` (0: a free port) from a background thread, once
    it answers. ``force_project``: open that project even if another computer has it open
    (``--force``).

    Default: the new front end at ``/`` and its API, the classic workbench at ``/classic``,
    over one shared state. ``classic`` (or an explicit Panel ``app`` function, as the tests
    pass) serves that Panel app alone at ``/``, as before the redesign."""
    import panel as pn

    from app.main import build_app  # also pins every JS/CSS resource to this server
    from app.theme import ASSETS_DIR

    if app is None and not classic:
        return _start_new_ui(port=port, host=host, ready_timeout=ready_timeout,
                             force_project=force_project)
    if app is None:
        app = functools.partial(build_app, force_project=force_project)
    port = port or free_port(host)
    sessions = SessionTracker()
    thread = pn.serve(
        sessions.wrap(app),
        port=port,
        address=host,
        # The window loads http://127.0.0.1:<port>/; Bokeh would accept only localhost:<port>.
        websocket_origin=[f"{host}:{port}", f"localhost:{port}"],
        show=False,
        threaded=True,
        verbose=False,
        liveness=True,
        static_dirs={"assets": str(ASSETS_DIR)},
    )
    server = AppServer(thread, host, port, sessions)
    try:
        server.wait_ready(ready_timeout)
    except BaseException:
        server.stop()
        raise
    return server


def _start_new_ui(
    *, port: int, host: str, ready_timeout: float, force_project: Optional[Path]
) -> AppServer:
    """The new front end at ``/``, its API at ``/api`` and the classic workbench at
    ``/classic``, all over one ``WorkbenchState`` (``app.api``)."""
    import panel as pn

    from app.api.server import Hub, routes
    from app.api.service import WorkbenchApi
    from app.calc.worker import shared_worker
    from app.db import DB_PATH, init_db
    from app.main import build_classic_app
    from app.theme import ASSETS_DIR

    init_db(DB_PATH)
    api = WorkbenchApi()
    api.state.calc.use_worker(shared_worker())  # simulate in the background
    api.open_startup_project(force_path=force_project)
    sessions = SessionTracker()
    hub = Hub(api, on_request=sessions.touch)
    port = port or free_port(host)
    thread = pn.serve(
        {"classic": sessions.wrap(functools.partial(build_classic_app, api.state))},
        port=port,
        address=host,
        websocket_origin=[f"{host}:{port}", f"localhost:{port}"],
        show=False,
        threaded=True,
        verbose=False,
        liveness=True,
        static_dirs={"assets": str(ASSETS_DIR)},
        extra_patterns=routes(hub),
    )
    server = AppServer(thread, host, port, sessions, on_stop=api.close)
    try:
        server.wait_ready(ready_timeout)
    except BaseException:
        server.stop()
        raise
    return server


# -- window or browser ----------------------------------------------------------------------


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def choose_backend(
    force_browser: bool = False,
    *,
    platform: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
    has_module: Callable[[str], bool] = _has_module,
) -> str:
    """``WEBVIEW`` if a pywebview window can be opened here, else ``BROWSER``."""
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    if force_browser or not has_module("webview"):
        return BROWSER
    toolkits = _GUI_MODULES.get(platform)
    if toolkits is None:
        if not (environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")):
            return BROWSER
        toolkits = _OTHER_GUI_MODULES
    return WEBVIEW if any(has_module(name) for name in toolkits) else BROWSER


def run_window(url: str, *, storage_dir: Optional[Path] = None, webview: Any = None) -> bool:
    """Show ``url`` in a pywebview window and block until it is closed.

    ``False`` if no window could be opened (no GUI toolkit, no WebView2 runtime, ...): the
    caller then falls back to the browser. ``webview`` is the pywebview module (tests pass
    a stand-in); ``storage_dir`` keeps the window's local storage (the dark-mode choice).
    """
    if webview is None:
        try:
            import webview as pywebview
        except ImportError:
            log.warning("pywebview is not installed; using the web browser instead.")
            return False
        webview = pywebview
    webview.settings["ALLOW_DOWNLOADS"] = True  # "Export to Excel" saves a file
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.create_window(
        WINDOW_TITLE, url, width=WINDOW_SIZE[0], height=WINDOW_SIZE[1], min_size=MIN_WINDOW_SIZE
    )
    try:
        webview.start(
            private_mode=storage_dir is None,
            storage_path=None if storage_dir is None else str(storage_dir),
        )
    except Exception:  # WebViewException, or the toolkit failing to load
        log.warning(
            "Could not open a desktop window; using the web browser instead.", exc_info=True
        )
        return False
    return True


def open_browser(url: str) -> None:
    if not webbrowser.open(url, new=1):
        log.warning("Could not start a web browser; open %s yourself.", url)


def wait_until_closed(server: AppServer, poll: float = 0.5) -> None:
    """Block while the workbench is open in a browser: until its last tab is closed (Bokeh
    drops a closed tab's session within about half a minute), the server stops, or Ctrl+C."""
    print(
        f"{WINDOW_TITLE} is running at {server.url}\n"
        "Close its browser tab, or press Ctrl+C here, to stop it.",
        flush=True,
    )
    try:
        while server.is_alive():
            if server.sessions.idle.wait(poll) and server.sessions.open_sessions == 0:
                return
    except KeyboardInterrupt:
        return


def _window_storage() -> Path:
    from app.project.recent import config_dir

    return config_dir() / "webview"


def _configure_logging() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s: %(message)s")
    log.setLevel(logging.INFO)


def main(argv: Optional[Sequence[str]] = None) -> int:
    options = parse_args(argv)
    prepare_process()
    _configure_logging()
    try:
        folder = None
        if options.project is not None:
            folder = prepare_project(options.project, force=options.force)
        extra = {"classic": True} if options.classic else {}
        server = start_server(port=options.port, force_project=folder if options.force else None,
                              **extra)
    except LaunchError as exc:
        log.error("%s", exc)
        return 2
    try:
        if choose_backend(options.browser) == WEBVIEW and run_window(
            server.url, storage_dir=_window_storage()
        ):
            return 0
        open_browser(server.url)
        wait_until_closed(server)
        return 0
    finally:
        server.stop()
