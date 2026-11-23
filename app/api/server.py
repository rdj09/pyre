"""Tornado handlers for the local API and the built front end.

The desktop launcher passes ``routes(api)`` to ``pn.serve`` as ``extra_patterns``, so one
server on 127.0.0.1 carries the new front end at ``/``, its API at ``/api/...`` and the
classic Panel workbench at ``/classic``. Everything runs on the server's IOLoop thread, so
the ``WorkbenchApi`` (and the ``WorkbenchState`` it wraps) is never used from two threads.

Requests are only accepted for this machine: the ``Host`` header must be 127.0.0.1 or
localhost (a web page elsewhere cannot rebind its name to this port), and every command
(POST) needs the ``X-Freyja`` header and a JSON body, which a page on another origin
cannot send without a CORS preflight this server never answers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
from pathlib import Path
from typing import Any, Callable, Optional

from tornado import web
from tornado.ioloop import PeriodicCallback

from app.api.service import ApiError, WorkbenchApi

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
TICK_MS = 50  # how often background simulation progress is folded in
LONG_POLL_SECONDS = 25.0
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
CSRF_HEADER = "X-Freyja"


class Hub:
    """The API plus what the handlers share: change notification for long polls and the
    periodic tick that folds in simulation progress."""

    def __init__(self, api: WorkbenchApi,
                 on_request: Optional[Callable[[], None]] = None) -> None:
        self.api = api
        self.on_request = on_request  # the launcher counts the front end as open
        self._changed: Optional[asyncio.Event] = None
        self._tick: Optional[PeriodicCallback] = None

    @property
    def changed(self) -> asyncio.Event:
        if self._changed is None:
            self._changed = asyncio.Event()
        return self._changed

    def notify(self) -> None:
        event, self._changed = self.changed, asyncio.Event()
        event.set()

    def seen(self) -> None:
        """A request arrived (on the server's IOLoop): tick from now on, and tell the
        launcher the front end is open."""
        self.start()
        if self.on_request is not None:
            self.on_request()

    def start(self) -> None:
        """Start ticking (call on the server's IOLoop)."""
        if self._tick is None:
            self._tick = PeriodicCallback(self.tick, TICK_MS)
            self._tick.start()

    def stop(self) -> None:
        if self._tick is not None:
            self._tick.stop()
            self._tick = None

    def tick(self) -> None:
        if self.api.tick():
            self.notify()

    async def wait_for(self, after: int, timeout: float) -> None:
        """Return once ``api.rev`` is past ``after``, or after ``timeout`` seconds."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self.api.rev <= after:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except asyncio.TimeoutError:
                return


class BaseHandler(web.RequestHandler):
    hub: Hub
    ACCEPTS: tuple[str, ...] = ("application/json",)  # request bodies a POST may carry

    def initialize(self, hub: Hub) -> None:
        self.hub = hub

    @property
    def api(self) -> WorkbenchApi:
        return self.hub.api

    def prepare(self) -> None:
        host = (self.request.host_name or "").lower()
        if host not in LOCAL_HOSTS:
            raise web.HTTPError(403, "local requests only")
        self.hub.seen()
        if self.request.method == "POST":
            if self.request.headers.get(CSRF_HEADER) != "1":
                raise web.HTTPError(403, "missing header")
            content_type = self.request.headers.get("Content-Type", "")
            if self.request.body and not content_type.startswith(self.ACCEPTS):
                raise web.HTTPError(415, "JSON only")

    def set_default_headers(self) -> None:
        self.set_header("Cache-Control", "no-store")
        self.set_header("X-Content-Type-Options", "nosniff")

    def body(self) -> dict[str, Any]:
        if not self.request.body:
            return {}
        try:
            data = json.loads(self.request.body)
        except ValueError as exc:
            raise web.HTTPError(400, "invalid JSON") from exc
        if not isinstance(data, dict):
            raise web.HTTPError(400, "expected a JSON object")
        return data

    def reply(self, payload: Any, status: int = 200) -> None:
        self.set_status(status)
        self.set_header("Content-Type", "application/json; charset=utf-8")
        self.finish(json.dumps(payload, allow_nan=False, default=str))

    def run(self, fn: Callable[[], Any]) -> None:
        """Answer with ``fn()``; an ``ApiError`` becomes its status and message. A command
        that changed anything wakes the long polls."""
        rev = self.api.rev
        try:
            payload = fn()
        except ApiError as exc:
            self.reply(exc.to_dict(), exc.status)
            return
        except Exception:
            log.exception("API request failed: %s %s", self.request.method, self.request.uri)
            self.reply({"error": "Something went wrong. The details are in the log."}, 500)
            return
        finally:
            if self.api.rev != rev:
                self.hub.notify()
        self.reply(payload)


class StateHandler(BaseHandler):
    """``GET /api/state?after=N``: the snapshot, once ``rev`` is past ``N`` (long poll)."""

    async def get(self) -> None:
        after = self.get_argument("after", None)
        if after is not None:
            try:
                seen = int(after)
            except ValueError as exc:
                raise web.HTTPError(400, "after must be a number") from exc
            if seen <= self.api.rev:  # a page ahead of us saw an earlier server: answer now
                await self.hub.wait_for(seen, LONG_POLL_SECONDS)
        connection = self.request.connection
        stream = getattr(connection, "stream", None)
        if stream is not None and stream.closed():  # the page went away
            return
        self.hub.seen()
        self.run(self.api.snapshot)


class RecentHandler(BaseHandler):
    def get(self) -> None:
        self.run(self.api.recent_projects)


class ProjectHandler(BaseHandler):
    """``POST /api/projects/<create|open|demo|close|from-previous>``; ``GET
    /api/projects/previous?path=`` reads a previous project without opening it."""

    def get(self, action: str) -> None:
        if action != "previous":
            raise web.HTTPError(404)
        path = self.get_argument("path", "")
        self.run(lambda: self.api.previous_project(path))

    def post(self, action: str) -> None:
        body = self.body()
        actions: dict[str, Callable[[], Any]] = {
            "create": lambda: self.api.create_project(str(body.get("name") or ""),
                                                      body.get("folder") or None),
            "open": lambda: self.api.open_project(str(body.get("path") or ""),
                                                  bool(body.get("force"))),
            "demo": lambda: self.api.open_demo(body.get("folder") or None),
            "close": self.api.close_project,
            "from-previous": lambda: self.api.create_from_previous(
                str(body.get("name") or ""), str(body.get("path") or ""),
                version_id=body.get("version_id") if isinstance(body.get("version_id"), int)
                else None,
                folder=body.get("folder") or None,
                **{k: body.get(k) is not False for k in
                   ("contract", "settings", "claims", "exposures", "notes", "roll_forward")}),
        }
        if action not in actions:
            raise web.HTTPError(404)
        self.run(actions[action])


class GridHandler(BaseHandler):
    def get(self, entity: str) -> None:
        view = self.get_argument("view", "by_claim")
        self.run(lambda: self.api.grid(entity, view))


class CellHandler(BaseHandler):
    """``POST /api/cell`` (edit) and ``POST /api/cell/revert``; ``GET /api/cell/history``."""

    def post(self, action: str = "") -> None:
        body = self.body()
        for name in ("entity", "key", "field"):
            if not isinstance(body.get(name), str):
                self.reply({"error": f"{name} is required"}, 400)
                return
        if action == "":
            if "value" not in body:
                self.reply({"error": "value is required"}, 400)
                return
            self.run(lambda: self.api.set_cell(body["entity"], body["key"], body["field"],
                                               body["value"]))
        elif action == "revert":
            self.run(lambda: self.api.revert_cell(body["entity"], body["key"], body["field"]))
        else:
            raise web.HTTPError(404)

    def get(self, action: str = "") -> None:
        if action != "history":
            raise web.HTTPError(404)
        entity, key, field = (self.get_argument(n) for n in ("entity", "key", "field"))
        self.run(lambda: self.api.cell_history(entity, key, field))


class CellsHandler(BaseHandler):
    """``POST /api/cells``: a paste, ``{"entity", "cells": [{"key", "field", "value"}]}``."""

    def post(self) -> None:
        body = self.body()
        cells = body.get("cells")
        if not isinstance(body.get("entity"), str) or not isinstance(cells, list) or not all(
            isinstance(c, dict) for c in cells
        ):
            self.reply({"error": "entity and a list of cells are required"}, 400)
            return
        self.run(lambda: self.api.set_cells(body["entity"], cells))


class CommandHandler(BaseHandler):
    """``POST /api/<undo|redo|recalculate|revert-all>``."""

    def post(self, action: str) -> None:
        body = self.body()
        actions: dict[str, Callable[[], Any]] = {
            "undo": self.api.undo,
            "redo": self.api.redo,
            "recalculate": self.api.recalculate,
            "revert-all": lambda: self.api.revert_all(body.get("entity") or None),
        }
        if action not in actions:
            raise web.HTTPError(404)
        self.run(actions[action])


class ContractHandler(BaseHandler):
    """``GET /api/contract``: the contract and layers editor. ``POST /api/contract``:
    ``{"values": {...}}`` creates the contract, ``{"field", "value"}`` edits one field."""

    def get(self) -> None:
        self.run(self.api.contract_detail)

    def post(self) -> None:
        body = self.body()
        if isinstance(body.get("values"), dict):
            self.run(lambda: self.api.create_contract(body["values"]))
        elif isinstance(body.get("field"), str) and "value" in body:
            self.run(lambda: self.api.set_contract_field(body["field"], body["value"]))
        else:
            self.reply({"error": "send values (a new contract) or a field and value"}, 400)


class LayersHandler(BaseHandler):
    """``POST /api/layers/<add|remove|set>``: add ``{"values"}``, remove ``{"id"}``, set
    ``{"id", "field", "value"}`` or several fields as one change ``{"id", "values"}``."""

    def post(self, action: str) -> None:
        body = self.body()
        if action == "add":
            values = body.get("values")
            if not isinstance(values, dict):
                self.reply({"error": "values are required"}, 400)
                return
            self.run(lambda: self.api.add_layer(values))
        elif action == "remove":
            self.run(lambda: self.api.remove_layer(body.get("id")))
        elif action == "set":
            if isinstance(body.get("values"), dict):
                self.run(lambda: self.api.set_layer_fields(body.get("id"), body["values"]))
            elif isinstance(body.get("field"), str) and "value" in body:
                self.run(lambda: self.api.set_layer_field(body.get("id"), body["field"],
                                                          body["value"]))
            else:
                self.reply({"error": "send a field and value, or values"}, 400)
        else:
            raise web.HTTPError(404)


class ModelHandler(BaseHandler):
    """``GET /api/models/<key>``: a model's screen. ``POST /api/models/<key>/settings``
    ``{"key", "value"}``; ``/reset`` ``{"key"?}`` (no key: every setting);
    ``/year`` ``{"year", "column", "value"}`` (the burn cost's per-year table)."""

    def get(self, model: str, action: str = "") -> None:
        if action:
            raise web.HTTPError(404)
        self.run(lambda: self.api.model_page(model))

    def post(self, model: str, action: str = "") -> None:
        body = self.body()
        if action == "settings":
            if not isinstance(body.get("key"), str) or "value" not in body:
                self.reply({"error": "key and value are required"}, 400)
                return
            self.run(lambda: self.api.set_setting(model, body["key"], body["value"]))
        elif action == "reset":
            self.run(lambda: self.api.reset_setting(model, body.get("key")))
        elif action == "year" and model == "burn_cost":
            if not isinstance(body.get("column"), str) or "value" not in body:
                self.reply({"error": "year, column and value are required"}, 400)
                return
            self.run(lambda: self.api.set_year(body.get("year"), body["column"], body["value"]))
        else:
            raise web.HTTPError(404)


class ChartsHandler(BaseHandler):
    """``GET /api/charts/<page>``: the charts of a data screen (``claims``)."""

    def get(self, page: str) -> None:
        self.run(lambda: self.api.charts(page))


class VersionsHandler(BaseHandler):
    """``GET /api/versions`` (the list), ``GET /api/versions/<id>`` (its edits);
    ``POST /api/versions/save`` ``{"label", "final"?}``, ``/restore`` ``{"id"}``,
    ``/copy`` ``{"id", "label"?}``, ``/final`` ``{"id", "final"}``."""

    def get(self, version_id: str = "") -> None:
        if version_id:
            self.run(lambda: self.api.version_detail(version_id))
        else:
            self.run(self.api.versions)

    def post(self, action: str) -> None:
        body = self.body()
        actions: dict[str, Callable[[], Any]] = {
            "save": lambda: self.api.save_version(str(body.get("label") or ""),
                                                  bool(body.get("final"))),
            "restore": lambda: self.api.restore_version(body.get("id")),
            "copy": lambda: self.api.copy_version(body.get("id"), str(body.get("label") or "")),
            "final": lambda: self.api.mark_final(body.get("id"), bool(body.get("final"))),
        }
        if action not in actions:
            raise web.HTTPError(404)
        self.run(actions[action])


class CompareHandler(BaseHandler):
    """``GET /api/compare?a=original&b=current`` (or version ids)."""

    def get(self) -> None:
        a, b = self.get_argument("a", "original"), self.get_argument("b", "current")
        self.run(lambda: self.api.compare(a, b))


class ReportHandler(BaseHandler):
    """``GET /api/report`` (file names, whether provisional), ``/api/report/view`` (the
    HTML, shown in the app) and ``/api/report/download?format=html|xlsx``."""

    def get(self, action: str = "") -> None:
        from app.report import excel_bytes, render_html

        if action == "":
            self.run(self.api.report_info)
            return
        if action not in ("view", "download"):
            raise web.HTTPError(404)
        fmt = self.get_argument("format", "html")
        if fmt not in ("html", "xlsx") or (action == "view" and fmt != "html"):
            raise web.HTTPError(400, "format must be html or xlsx")
        try:
            report, name = self.api.report(self.get_argument("provisional", "0") == "1")
            body = (render_html(report).encode("utf-8") if fmt == "html"
                    else excel_bytes(report).getvalue())
        except ApiError as exc:
            self.reply(exc.to_dict(), exc.status)
            return
        except Exception:
            log.exception("report failed")
            self.reply({"error": "The report could not be built. The details are in the log."},
                       500)
            return
        if fmt == "html":
            self.set_header("Content-Type", "text/html; charset=utf-8")
            # The report is data: nothing in it may run or reach out.
            self.set_header("Content-Security-Policy",
                            "default-src 'none'; style-src 'unsafe-inline'; font-src data:; "
                            "img-src data:")
        else:
            self.set_header("Content-Type", "application/vnd.openxmlformats-officedocument."
                                            "spreadsheetml.sheet")
        if action == "download":
            self.set_header("Content-Disposition", f'attachment; filename="{name}.{fmt}"')
        self.finish(body)


class NotesHandler(BaseHandler):
    """``GET /api/notes`` (every section); ``POST /api/notes`` ``{"section", "markdown"}``."""

    def get(self) -> None:
        self.run(self.api.notes)

    def post(self) -> None:
        body = self.body()
        if not isinstance(body.get("section"), str) or not isinstance(body.get("markdown"), str):
            self.reply({"error": "section and markdown are required"}, 400)
            return
        self.run(lambda: self.api.save_note(body["section"], body["markdown"]))


class ImportUploadHandler(BaseHandler):
    """``POST /api/import/upload?entity=claims&filename=x.csv``: the file's bytes as the
    body (``application/octet-stream``); nothing is saved."""

    ACCEPTS = ("application/octet-stream",)

    def post(self) -> None:
        entity = self.get_argument("entity", "")
        filename = self.get_argument("filename", "")
        data = self.request.body or b""
        self.run(lambda: self.api.import_upload(entity, filename, data))


class ImportHandler(BaseHandler):
    """``POST /api/import/<layout|check|load>``: ``{"id", "sheet", "header_row"}`` for
    the columns, plus ``"mapping"`` and ``"dayfirst"`` to check or load."""

    def post(self, action: str) -> None:
        body = self.body()
        job, sheet = str(body.get("id") or ""), str(body.get("sheet") or "")
        header = body.get("header_row")
        if action == "layout":
            self.run(lambda: self.api.import_layout(job, sheet, header))
            return
        mapping = body.get("mapping")
        if not isinstance(mapping, dict) or not isinstance(header, int):
            self.reply({"error": "id, sheet, header_row and mapping are required"}, 400)
            return
        dayfirst = body.get("dayfirst", True) is not False
        decimal_comma = body.get("decimal_comma") is True
        command = self.api.import_check if action == "check" else self.api.import_load
        self.run(lambda: command(job, sheet, header, mapping, dayfirst, decimal_comma))


class ChangesHandler(BaseHandler):
    def get(self) -> None:
        try:
            limit = max(1, min(2000, int(self.get_argument("limit", "200"))))
        except ValueError as exc:
            raise web.HTTPError(400, "limit must be a number") from exc
        self.run(lambda: self.api.changes(limit))


class FrontEndHandler(BaseHandler):
    """The built front end (``app/static``): files by path, ``index.html`` for the rest
    (the app's own routes), and a plain page when it has not been built."""

    def get(self, path: str = "") -> None:
        root = STATIC_DIR.resolve()
        target = (root / path).resolve() if path else root / "index.html"
        if root not in target.parents and target != root / "index.html":
            raise web.HTTPError(404)
        if not target.is_file():
            if "." in Path(path).name:  # a missing asset, not an app route
                raise web.HTTPError(404)
            target = root / "index.html"
        if not target.is_file():
            self.set_status(503)
            self.set_header("Content-Type", "text/html; charset=utf-8")
            self.finish(
                "<!doctype html><title>Freyja</title><p>The new workbench has not been "
                "built. Run <code>npm run build</code> in <code>ui/</code>, or open the "
                '<a href="/classic">classic workbench</a>.</p>'
            )
            return
        content_type, _ = mimetypes.guess_type(target.name)
        self.set_header("Content-Type", content_type or "application/octet-stream")
        if target.name != "index.html":  # hashed file names: safe to cache
            self.set_header("Cache-Control", "public, max-age=31536000, immutable")
        self.finish(target.read_bytes())


# The front end's own screens (``ui/src/lib/router.tsx``): served index.html on reload.
APP_ROUTES = ("start", "overview", "claims", "exposures", "import", "contract", "experience",
              "burn-cost", "freq-sev", "exposure-rating", "simulation", "changes", "versions",
              "compare", "report")


def routes(hub: Hub) -> list[tuple[str, type, dict[str, Any]]]:
    """URL patterns for ``pn.serve(extra_patterns=...)`` (or a plain ``tornado`` app)."""
    kw = {"hub": hub}
    return [
        (r"/api/state", StateHandler, kw),
        (r"/api/projects/recent", RecentHandler, kw),
        (r"/api/projects/(create|open|demo|close|from-previous|previous)", ProjectHandler, kw),
        (r"/api/grid/([a-z]+)", GridHandler, kw),
        (r"/api/cell/?", CellHandler, kw),
        (r"/api/cell/(revert|history)", CellHandler, kw),
        (r"/api/cells", CellsHandler, kw),
        (r"/api/(undo|redo|recalculate|revert-all)", CommandHandler, kw),
        (r"/api/changes", ChangesHandler, kw),
        (r"/api/contract", ContractHandler, kw),
        (r"/api/layers/(add|remove|set)", LayersHandler, kw),
        (r"/api/models/([a-z_]+)/?", ModelHandler, kw),
        (r"/api/models/([a-z_]+)/(settings|reset|year)", ModelHandler, kw),
        (r"/api/charts/([a-z_]+)", ChartsHandler, kw),
        (r"/api/versions/?", VersionsHandler, kw),
        (r"/api/versions/([0-9]+)", VersionsHandler, kw),
        (r"/api/versions/(save|restore|copy|final)", VersionsHandler, kw),
        (r"/api/compare", CompareHandler, kw),
        (r"/api/notes", NotesHandler, kw),
        (r"/api/import/upload", ImportUploadHandler, kw),
        (r"/api/import/(layout|check|load)", ImportHandler, kw),
        (r"/api/report/?", ReportHandler, kw),
        (r"/api/report/(view|download)", ReportHandler, kw),
        (r"/", FrontEndHandler, kw),
        (r"/(ui/.+|favicon\.svg)", FrontEndHandler, kw),
        (rf"/({'|'.join(APP_ROUTES)})/?", _AppRouteHandler, kw),
    ]


class _AppRouteHandler(FrontEndHandler):
    def get(self, path: str = "") -> None:
        super().get("")


def make_app(hub: Hub, **settings: Any) -> web.Application:
    """A standalone Tornado application (tests, or serving without Panel)."""
    return web.Application(routes(hub), **settings)


