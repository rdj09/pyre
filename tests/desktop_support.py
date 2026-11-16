"""Helpers for the desktop and offline tests: a sandboxed workbench (temporary projects
folder, recent list and legacy database), a demo project, fetching from the local server
without a proxy, and a network block that lets only this machine through."""

from __future__ import annotations

import contextlib
import errno
import ipaddress
import os
import socket
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from app.db import init_db
from app.project import recent
from app.project.session import ProjectSession
from app.service import parse_claims_csv, parse_exposures_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
# Modules that bound app.db.DB_PATH at import (``from app.db import DB_PATH``).
DB_PATH_MODULES = (
    "app.main", "app.pages.compare", "app.pages.diagnostics", "app.pages.model_library",
    "app.pages.models", "app.pages.project", "app.pages.results",
)
_LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@contextlib.contextmanager
def workbench_sandbox() -> Iterator[Path]:
    """A temporary folder for projects, the recent list and the legacy DB (never the user's)."""
    with tempfile.TemporaryDirectory() as name, contextlib.ExitStack() as stack:
        tmp = Path(name)
        stack.enter_context(mock.patch.dict(os.environ, {
            recent.CONFIG_ENV: str(tmp / "config"),
            recent.PROJECTS_ENV: str(tmp / "projects"),
        }))
        legacy = tmp / "workbench.db"
        init_db(legacy)
        for module in DB_PATH_MODULES:
            stack.enter_context(mock.patch(f"{module}.DB_PATH", legacy))
        yield tmp


def demo_project(folder: Path, name: str = "Demo") -> Path:
    """A closed project in ``folder`` holding the bundled demo claims and exposures."""
    session = ProjectSession.create(folder / f"{name}.freyja", name)
    try:
        session.load_many([
            ("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo data"),
            ("exposures", parse_exposures_csv(DEMO / "exposures_demo.csv"), "demo data"),
        ])
    finally:
        session.close()
    return session.path


def fetch(url: str, timeout: float = 60.0) -> tuple[int, str, bytes]:
    """``(status, content type, body)`` of a GET, never through a proxy."""
    try:
        with _OPENER.open(url, timeout=timeout) as response:
            return response.status, response.headers.get_content_type(), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get_content_type() if exc.headers else "", exc.read()


def is_loopback_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class NetworkBlock:
    """Inside ``with NetworkBlock() as block:`` connecting to, or resolving, any host but
    this machine raises ``OSError`` (ENETUNREACH), in every thread; ``block.attempts``
    lists what was refused."""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._stack = contextlib.ExitStack()

    def __enter__(self) -> NetworkBlock:
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_getaddrinfo = socket.getaddrinfo

        def connect(sock: socket.socket, address: Any) -> None:
            self._check(sock, address)
            real_connect(sock, address)

        def connect_ex(sock: socket.socket, address: Any) -> int:
            self._check(sock, address)
            return real_connect_ex(sock, address)

        def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            name = host.decode() if isinstance(host, bytes) else host
            if name and not is_loopback_host(str(name)):  # None/"": a local bind
                self._refuse(f"resolve {name}")
            return real_getaddrinfo(host, *args, **kwargs)

        self._stack.enter_context(mock.patch.object(socket.socket, "connect", connect))
        self._stack.enter_context(mock.patch.object(socket.socket, "connect_ex", connect_ex))
        self._stack.enter_context(mock.patch.object(socket, "getaddrinfo", getaddrinfo))
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stack.close()

    def _check(self, sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not is_loopback_host(
            str(address[0])
        ):
            self._refuse(f"connect {address}")

    def _refuse(self, what: str) -> None:
        self.attempts.append(what)
        raise OSError(errno.ENETUNREACH, f"network blocked by the offline test: {what}")
