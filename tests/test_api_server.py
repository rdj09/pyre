"""The local API over HTTP (app/api/server.py): routes, local-only guard, long poll."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.parse
from pathlib import Path
from unittest import mock

from tornado.testing import AsyncHTTPTestCase, gen_test

from app.api import server
from app.api.service import WorkbenchApi
from app.project import recent

HEADERS = {"X-Freyja": "1", "Content-Type": "application/json"}


class ApiServerTestCase(AsyncHTTPTestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {
            recent.CONFIG_ENV: str(self.tmp / "config"),
            recent.PROJECTS_ENV: str(self.tmp / "projects"),
        })
        self.env.start()
        self.api = WorkbenchApi()
        self.hub = server.Hub(self.api)
        super().setUp()

    def tearDown(self) -> None:
        super().tearDown()
        self.api.close()
        self.env.stop()

    def get_app(self):
        return server.make_app(self.hub)

    def get_url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.get_http_port()}{path}"

    def post(self, path: str, body: dict | None = None, headers: dict | None = None):
        return self.fetch(path, method="POST", body=json.dumps(body or {}),
                          headers=HEADERS if headers is None else headers)

    def json(self, response) -> dict:
        return json.loads(response.body)


class TestRoutes(ApiServerTestCase):
    def test_state_without_project(self):
        response = self.fetch("/api/state")
        self.assertEqual(response.code, 200)
        self.assertIsNone(self.json(response)["project"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_demo_edit_undo_round_trip(self):
        snap = self.json(self.post("/api/projects/demo"))
        self.assertEqual(snap["project"]["name"], "Demo XoL")
        edit = self.post("/api/cell", {"entity": "claims", "key": "CLM001|24",
                                       "field": "cumulative_incurred", "value": 300000})
        self.assertEqual(edit.code, 200)
        self.assertTrue(self.json(edit)["changed"])
        grid = self.json(self.fetch("/api/grid/claims?view=by_row"))
        marked = {r["key"]: r["edited"] for r in grid["rows"]}
        self.assertIn("cumulative_incurred", marked["CLM001|24"])
        history = self.json(self.fetch(
            "/api/cell/history?entity=claims&key=CLM001%7C24&field=cumulative_incurred"))
        self.assertEqual(history["original"], 250000.0)
        undo = self.json(self.post("/api/undo"))
        self.assertTrue(undo["done"].startswith("Undone"))
        self.assertEqual(self.json(self.fetch("/api/changes?limit=5"))[0]["status"], "undone")

    def test_paste(self):
        self.post("/api/projects/demo")
        response = self.post("/api/cells", {"entity": "exposures", "cells": [
            {"key": "EXP2022", "field": "exposure_value", "value": 1_100_000},
            {"key": "EXP2023", "field": "exposure_value", "value": 1_300_000}]})
        self.assertEqual(response.code, 200)
        self.assertEqual(self.json(response)["changed"], 2)
        self.assertEqual(self.post("/api/cells", {"entity": "claims"}).code, 400)

    def test_bad_edit_is_a_400_with_a_message(self):
        self.post("/api/projects/demo")
        response = self.post("/api/cell", {"entity": "claims", "key": "CLM001|24",
                                           "field": "cumulative_incurred", "value": "abc"})
        self.assertEqual(response.code, 400)
        self.assertIn("cumulative_incurred", self.json(response)["error"])
        missing = self.post("/api/cell", {"entity": "claims", "key": "CLM001|24",
                                          "field": "status"})
        self.assertEqual(missing.code, 400)

    def test_command_without_a_project_is_409(self):
        self.assertEqual(self.post("/api/undo").code, 409)

    def test_recent_and_create(self):
        created = self.post("/api/projects/create", {"name": "Acme"})
        self.assertEqual(created.code, 200)
        recent_list = self.json(self.fetch("/api/projects/recent"))
        self.assertEqual(recent_list[0]["name"], "Acme")

    def test_unknown_routes(self):
        self.assertEqual(self.post("/api/projects/explode").code, 404)
        self.assertEqual(self.fetch("/api/grid/layers").code, 404)


class TestGuards(ApiServerTestCase):
    def test_commands_need_the_header(self):
        response = self.post("/api/projects/demo", headers={"Content-Type": "application/json"})
        self.assertEqual(response.code, 403)
        self.assertIsNone(self.api.state.project)

    def test_commands_need_json(self):
        response = self.fetch("/api/projects/demo", method="POST", body="name=x",
                              headers={"X-Freyja": "1", "Content-Type": "text/plain"})
        self.assertEqual(response.code, 415)

    def test_other_hosts_are_refused(self):
        response = self.fetch("/api/state", headers={"Host": "evil.example:80"})
        self.assertEqual(response.code, 403)

    def test_invalid_json(self):
        response = self.fetch("/api/undo", method="POST", body="{nope", headers=HEADERS)
        self.assertEqual(response.code, 400)


class TestLongPoll(ApiServerTestCase):
    @gen_test(timeout=10)
    async def test_long_poll_returns_when_rev_moves(self):
        rev = self.api.rev
        pending = self.http_client.fetch(self.get_url(f"/api/state?after={rev}"))
        # A command arrives while the poll waits.
        await self.http_client.fetch(self.get_url("/api/projects/demo"), method="POST",
                                     body="{}", headers=HEADERS)
        response = await pending
        snap = json.loads(response.body)
        self.assertGreater(snap["rev"], rev)
        self.assertEqual(snap["project"]["name"], "Demo XoL")

    @gen_test(timeout=10)
    async def test_long_poll_times_out_with_the_same_state(self):
        with mock.patch.object(server, "LONG_POLL_SECONDS", 0.2):
            response = await self.http_client.fetch(
                self.get_url(f"/api/state?after={self.api.rev}"))
        self.assertEqual(json.loads(response.body)["rev"], self.api.rev)

    def test_hub_tick_notifies(self):
        self.api.open_demo()
        self.hub.tick()  # settles the fingerprint
        rev = self.api.rev
        session = self.api.state.project
        row = session.row_of("claims", "CLM002|12")
        self.api.state.apply_project(lambda p: p.set_cell("claims", row, "status", "Closed"))
        self.hub.tick()
        self.assertGreater(self.api.rev, rev)


class TestFrontEnd(ApiServerTestCase):
    def test_index_and_app_routes(self):
        index = server.STATIC_DIR / "index.html"
        if not index.is_file():
            response = self.fetch("/")
            self.assertEqual(response.code, 503)
            self.assertIn(b"/classic", response.body)
            return
        for path in ("/", "/claims", "/overview/", *(f"/{r}" for r in server.APP_ROUTES)):
            response = self.fetch(path)
            self.assertEqual(response.code, 200, path)
            self.assertIn(b"<div id=\"root\">", response.body)

    def test_missing_asset_is_404_and_no_escape(self):
        self.assertEqual(self.fetch("/ui/missing-file.js").code, 404)
        self.assertEqual(self.fetch("/ui/../../service.py").code, 404)


class TestScreens(ApiServerTestCase):
    """The contract editor, model screens, versions, compare, report and notes over HTTP."""

    def setUp(self) -> None:
        super().setUp()
        self.post("/api/projects/demo")
        self.api.state.calc.settle(180)

    def test_every_screen_route_is_served(self):
        router = (Path(server.__file__).parents[2] / "ui" / "src" / "lib" / "router.tsx")
        text = router.read_text(encoding="utf-8")
        for route in server.APP_ROUTES:
            self.assertIn(f'"{route}"', text, route)

    def test_contract_and_layers(self):
        detail = self.json(self.fetch("/api/contract"))
        self.assertEqual(detail["layers"][0]["id"], 1)
        edit = self.post("/api/layers/set", {"id": 1, "field": "occurrence_limit",
                                             "value": "250k"})
        self.assertEqual(edit.code, 200)
        self.assertEqual(self.json(edit)["state"]["layers"][0]["shorthand"], "250k xs 100k")
        bad = self.post("/api/layers/set", {"id": 1, "field": "written_line", "value": 2})
        self.assertEqual(bad.code, 400)
        self.assertIn("100%", self.json(bad)["error"])
        self.assertEqual(self.post("/api/contract", {"field": "cedent_name",
                                                     "value": "Acme"}).code, 200)
        added = self.post("/api/layers/add", {"values": {}})
        self.assertEqual(self.json(added)["id"], 2)
        self.assertEqual(self.post("/api/layers/remove", {"id": 2}).code, 200)
        self.assertEqual(self.post("/api/layers/explode", {}).code, 404)

    def test_models(self):
        page = self.json(self.fetch("/api/models/burn_cost"))
        self.assertEqual(page["title"], "Burn cost")
        self.assertEqual(self.post("/api/models/burn_cost/settings",
                                   {"key": "tail_factor", "value": "1.1"}).code, 200)
        self.assertEqual(self.post("/api/models/burn_cost/year",
                                   {"year": 2023, "column": "weight", "value": 2}).code, 200)
        self.assertEqual(self.post("/api/models/burn_cost/reset", {}).code, 200)
        self.assertEqual(self.post("/api/models/aggregate/year", {"year": 1, "column": "x",
                                                                  "value": 1}).code, 404)
        self.assertEqual(self.fetch("/api/models/nothing").code, 404)
        charts = self.json(self.fetch("/api/charts/claims"))["charts"]
        self.assertEqual(charts[0]["kind"], "heatmap")

    def test_versions_and_compare(self):
        saved = self.post("/api/versions/save", {"label": "Base"})
        self.assertEqual(self.json(saved)["id"], 1)
        listed = self.json(self.fetch("/api/versions"))
        self.assertEqual(listed["versions"][0]["label"], "Base")
        self.assertEqual(self.fetch("/api/versions/1").code, 200)
        self.assertEqual(self.post("/api/versions/final", {"id": 1, "final": True}).code, 200)
        self.assertEqual(self.post("/api/versions/restore", {"id": 1}).code, 200)
        self.assertEqual(self.post("/api/versions/copy", {"id": 1}).code, 200)
        self.assertEqual(self.post("/api/versions/remove", {"id": 1}).code, 404)
        compare = self.json(self.fetch("/api/compare?a=1&b=current"))
        self.assertEqual(compare["a"]["label"], "#1 Base")

    def test_report(self):
        info = self.json(self.fetch("/api/report"))
        view = self.fetch("/api/report/view")
        self.assertEqual(view.code, 200)
        self.assertIn("default-src 'none'", view.headers["Content-Security-Policy"])
        self.assertNotIn("Content-Disposition", view.headers)
        html = self.fetch("/api/report/download?format=html")
        self.assertEqual(html.headers["Content-Disposition"],
                         f'attachment; filename="{info["html"]}"')
        xlsx = self.fetch("/api/report/download?format=xlsx")
        self.assertEqual(xlsx.body[:2], b"PK")  # a zip: the workbook
        self.assertEqual(self.fetch("/api/report/download?format=pdf").code, 400)

    def test_notes(self):
        saved = self.post("/api/notes", {"section": "aggregate", "markdown": "*Seed fixed*"})
        self.assertEqual(saved.code, 200)
        self.assertIn("<em>Seed fixed</em>", self.json(saved)["note"]["html"])
        self.assertEqual(self.post("/api/notes", {"section": "aggregate"}).code, 400)


class TestImportOverHttp(ApiServerTestCase):
    """A file is sent as raw bytes; only the upload takes a body that is not JSON."""

    CSV = ("claim_id,currency,contract_limit,loss_date,development_month,cumulative_paid,"
           "cumulative_incurred\nN1,USD,1000000,2022-01-05,12,100,200\n").encode()

    def setUp(self) -> None:
        super().setUp()
        self.post("/api/projects/demo")

    def upload(self, headers: dict):
        return self.fetch("/api/import/upload?entity=claims&filename=new.csv", method="POST",
                          body=self.CSV, headers=headers)

    def test_upload_check_load(self):
        raw = {"Content-Type": "application/octet-stream", "X-Freyja": "1"}
        layout = self.json(self.upload(raw))
        body = {"id": layout["id"], "sheet": layout["sheet"], "header_row": 1,
                "mapping": layout["mapping"]}
        self.assertTrue(self.json(self.post("/api/import/check", body))["ok"])
        loaded = self.post("/api/import/load", body)
        self.assertEqual(loaded.code, 200)
        self.assertEqual(self.json(loaded)["state"]["data"]["claims"]["count"], 1)
        self.assertEqual(self.post("/api/import/check", {**body, "header_row": "1"}).code, 400)

    def test_upload_needs_the_header_and_raw_bytes(self):
        self.assertEqual(self.upload({"Content-Type": "application/octet-stream"}).code, 403)
        self.assertEqual(self.upload({"Content-Type": "text/plain", "X-Freyja": "1"}).code, 415)
        # and the JSON routes still refuse raw bytes
        response = self.fetch("/api/import/check", method="POST", body=self.CSV,
                              headers={"Content-Type": "application/octet-stream",
                                       "X-Freyja": "1"})
        self.assertEqual(response.code, 415)


class TestFromPreviousOverHttp(ApiServerTestCase):
    def test_read_then_create(self):
        source = self.json(self.post("/api/projects/demo"))["project"]["path"]
        quoted = urllib.parse.quote(source)
        summary = self.json(self.fetch(f"/api/projects/previous?path={quoted}"))
        self.assertEqual(summary["contract"]["id"], "DEMO-2024")
        created = self.post("/api/projects/from-previous",
                            {"name": "Next year", "path": source, "claims": False})
        self.assertEqual(created.code, 200)
        snap = self.json(created)
        self.assertEqual((snap["project"]["name"], snap["contract"]["id"]),
                         ("Next year", "DEMO-2025"))
        self.assertIsNone(snap["data"]["claims"])
        self.assertEqual(self.fetch("/api/projects/create").code, 404)  # GET: only previous
