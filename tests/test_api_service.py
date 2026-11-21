"""The new front end's JSON service (app/api/service.py), without a server."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.api.service import (
    ApiError,
    WorkbenchApi,
    compact_amount,
    describe_change,
    display_value,
    layer_shorthand,
)
from app.project import recent


class ApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        patch = mock.patch.dict(os.environ, {
            recent.CONFIG_ENV: str(self.tmp / "config"),
            recent.PROJECTS_ENV: str(self.tmp / "projects"),
        })
        patch.start()
        self.addCleanup(patch.stop)
        self.api = WorkbenchApi()
        self.addCleanup(self.api.close)

    def demo(self) -> dict:
        return self.api.open_demo()


class TestShorthand(unittest.TestCase):
    def test_compact_amounts(self):
        self.assertEqual(compact_amount(200_000), "200k")
        self.assertEqual(compact_amount(1_500_000), "1.5m")
        self.assertEqual(compact_amount(950), "950")
        self.assertEqual(compact_amount(2_000_000_000), "2bn")

    def test_layer_shorthand(self):
        self.assertEqual(layer_shorthand("EXCESS_OF_LOSS", 100_000, 200_000, 1.0), "200k xs 100k")
        self.assertEqual(layer_shorthand("QUOTA_SHARE", 0, 0, 0.4), "40% quota share")
        # An occurrence limit of 0 cedes nothing: it is shown as 0, never as unlimited.
        self.assertEqual(layer_shorthand("EXCESS_OF_LOSS", 5e6, 0, 1.0), "0 xs 5m")
        self.assertEqual(layer_shorthand("AGGREGATE_STOP_LOSS", 0, 0, 1.0, 1e6, 0),
                         "Unlimited xs 1m a year")

    def test_display_value(self):
        self.assertEqual(display_value(300000.0), "300,000")
        self.assertEqual(display_value(None), "blank")
        self.assertEqual(display_value(True), "yes")


class TestNoProject(ApiTestCase):
    def test_snapshot_without_a_project(self):
        snap = self.api.snapshot()
        self.assertIsNone(snap["project"])
        self.assertEqual(snap["layers"], [])
        self.assertFalse(snap["ready"])
        json.dumps(snap, allow_nan=False)  # plain JSON

    def test_commands_need_a_project(self):
        with self.assertRaises(ApiError) as caught:
            self.api.undo()
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(ApiError):
            self.api.set_cell("claims", "CLM001|12", "status", "Closed")

    def test_empty_grids(self):
        grid = self.api.grid("claims")
        self.assertEqual(grid["rows"], [])
        self.assertFalse(grid["editable"])
        self.assertEqual(grid["columns"][0]["key"], "claim_id")

    def test_unknown_grid_and_view(self):
        with self.assertRaises(ApiError) as caught:
            self.api.grid("layers")
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(ApiError):
            self.api.grid("claims", "sideways")


class TestProjects(ApiTestCase):
    def test_create_and_reopen(self):
        snap = self.api.create_project("Acme XoL 2027")
        self.assertEqual(snap["project"]["name"], "Acme XoL 2027")
        path = snap["project"]["path"]
        self.assertEqual([p["path"] for p in self.api.recent_projects()], [path])
        self.assertTrue(self.api.recent_projects()[0]["open"])
        self.api.close_project()
        self.assertIsNone(self.api.snapshot()["project"])
        self.assertEqual(self.api.open_project(path)["project"]["path"], path)

    def test_bad_names_and_paths_are_api_errors(self):
        with self.assertRaises(ApiError):
            self.api.create_project("a/b")
        with self.assertRaises(ApiError):
            self.api.open_project(str(self.tmp / "missing.freyja"))
        with self.assertRaises(ApiError):
            self.api.open_project("  ")

    def test_startup_opens_the_most_recent_project(self):
        path = self.api.create_project("First")["project"]["path"]
        self.api.close()
        again = WorkbenchApi()
        self.addCleanup(again.close)
        again.open_startup_project()
        self.assertEqual(again.snapshot()["project"]["path"], path)

    def test_demo_is_priced_and_reopened_not_duplicated(self):
        snap = self.demo()
        self.assertTrue(snap["ready"])
        self.assertEqual(snap["contract"]["id"], "DEMO-2024")
        self.assertEqual(snap["layers"][0]["shorthand"], "200k xs 100k")
        again = self.api.open_demo()
        self.assertEqual(again["project"]["path"], snap["project"]["path"])
        self.assertEqual(len(self.api.recent_projects()), 1)

    def test_rev_counts_changes(self):
        start = self.api.rev
        self.demo()
        self.assertGreater(self.api.rev, start)


class TestSummary(ApiTestCase):
    def test_headline_figures_per_layer(self):
        snap = self.demo()
        layer = snap["summary"]["layers"][0]
        figures = {f["key"]: f for f in layer["figures"]}
        # examples/panel_demo/README.md: 150,000 + 200,000 ceded incurred over 2,200,000.
        self.assertEqual(figures["ceded_incurred"]["value"], 350_000.0)
        self.assertAlmostEqual(figures["loss_ratio"]["value"], 350_000 / 2_200_000)
        self.assertEqual(figures["ceded_incurred"]["unit"], "amount")
        self.assertEqual(figures["loss_ratio"]["unit"], "percent")
        self.assertEqual(figures["ceded_incurred"]["state"], "fresh")
        premium = figures["required_premium"]["value"]
        self.assertGreater(premium, 0)
        self.assertAlmostEqual(figures["rate_on_line"]["value"], premium / 200_000)
        self.assertEqual(snap["summary"]["programme"]["required_premium"], premium)

    def test_data_health(self):
        data = self.demo()["data"]
        self.assertEqual(data["claims"]["count"], 3)
        self.assertEqual(data["claims"]["rows"], 4)
        self.assertEqual(data["claims"]["years"], [2022, 2023])
        self.assertEqual(data["exposures"]["count"], 2)
        self.assertEqual(data["exposures"]["value"], 2_200_000.0)
        self.assertEqual(data["edits"]["claims"], 0)

    def test_currency(self):
        self.assertEqual(self.demo()["currency"], "USD")


class TestEditing(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.demo()

    def figure(self, snap: dict, key: str) -> float:
        return next(f["value"] for f in snap["summary"]["layers"][0]["figures"]
                    if f["key"] == key)

    def test_edit_updates_the_headline_at_once(self):
        result = self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 300_000)
        self.assertTrue(result["changed"])
        # CLM001 now has 200,000 in the 200k xs 100k layer (was 150,000).
        self.assertEqual(self.figure(result["state"], "ceded_incurred"), 400_000.0)
        self.assertEqual(result["state"]["project"]["edits"], 1)
        self.assertEqual(result["state"]["project"]["undo_label"],
                         "CLM001 at 24 months Incurred to 300,000")

    def test_edited_cells_carry_the_original(self):
        self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 300_000)
        rows = {r["key"]: r for r in self.api.grid("claims", "by_row")["rows"]}
        mark = rows["CLM001|24"]["edited"]["cumulative_incurred"]
        self.assertEqual(mark["original"], 250_000.0)
        self.assertIn("by", mark)
        self.assertEqual(rows["CLM001|12"]["edited"], {})

    def test_claim_level_edit_marks_every_row_of_the_claim(self):
        self.api.set_cell("claims", "CLM001|12", "status", "Closed")
        rows = {r["key"]: r for r in self.api.grid("claims", "by_row")["rows"]}
        self.assertIn("status", rows["CLM001|12"]["edited"])
        self.assertIn("status", rows["CLM001|24"]["edited"])
        self.assertNotIn("status", rows["CLM002|12"]["edited"])

    def test_by_claim_view_groups_development(self):
        self.api.set_cell("claims", "CLM001|12", "cumulative_paid", 55_000)
        rows = self.api.grid("claims", "by_claim")["rows"]
        self.assertEqual([r["key"] for r in rows], ["CLM001|24", "CLM002|12", "CLM003|12"])
        first = rows[0]
        grid = self.api.grid("claims", "by_claim")
        month = [c["key"] for c in grid["columns"]].index("development_month")
        self.assertEqual(first["v"][month], 24)
        self.assertEqual([c["key"] for c in first["children"]], ["CLM001|12", "CLM001|24"])
        self.assertEqual(first["history_edited"], ["cumulative_paid"])
        self.assertEqual(first["edited"], {})  # the latest row itself is unchanged

    def test_editing_back_to_the_original_clears_the_mark(self):
        self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 300_000)
        self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 250_000)
        rows = {r["key"]: r for r in self.api.grid("claims", "by_row")["rows"]}
        self.assertEqual(rows["CLM001|24"]["edited"], {})

    def test_undo_redo_and_revert(self):
        self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 300_000)
        undone = self.api.undo()
        self.assertEqual(undone["done"], "Undone: CLM001 at 24 months Incurred to 300,000")
        self.assertEqual(self.figure(undone["state"], "ceded_incurred"), 350_000.0)
        redone = self.api.redo()
        self.assertEqual(self.figure(redone["state"], "ceded_incurred"), 400_000.0)
        reverted = self.api.revert_cell("claims", "CLM001|24", "cumulative_incurred")
        self.assertTrue(reverted["changed"])
        self.assertEqual(self.figure(reverted["state"], "ceded_incurred"), 350_000.0)
        self.assertFalse(self.api.revert_cell("claims", "CLM001|24",
                                              "cumulative_incurred")["changed"])

    def test_revert_all(self):
        self.api.set_cell("exposures", "EXP2022", "exposure_value", 1_100_000)
        self.api.set_cell("claims", "CLM002|12", "status", "Closed")
        self.assertTrue(self.api.revert_all("claims")["changed"])
        self.assertEqual(self.api.snapshot()["data"]["edits"]["exposures"], 1)
        self.api.revert_all()
        self.assertEqual(self.api.snapshot()["project"]["edits"], 0)

    def test_invalid_edits_are_refused_with_a_message(self):
        with self.assertRaises(ApiError) as caught:
            self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", "abc")
        self.assertIn("cumulative_incurred", caught.exception.message)
        with self.assertRaises(ApiError) as caught:
            self.api.set_cell("claims", "CLM001|24", "claim_id", "X")
        self.assertEqual(caught.exception.message, "Claim cannot be edited.")
        with self.assertRaises(ApiError):
            self.api.set_cell("claims", "NOPE|12", "status", "Closed")
        with self.assertRaises(ApiError):
            self.api.set_cell("layers", "1", "occurrence_limit", 1)
        self.assertEqual(self.api.snapshot()["project"]["edits"], 0)

    def test_no_op_edit(self):
        result = self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 250_000)
        self.assertFalse(result["changed"])

    def test_rows_are_columnar_json(self):
        grid = self.api.grid("claims", "by_row")
        keys = [c["key"] for c in grid["columns"]]
        row = next(r for r in grid["rows"] if r["key"] == "CLM001|12")
        values = dict(zip(keys, row["v"], strict=True))
        self.assertEqual(values["loss_date"], "2022-03-01")
        self.assertEqual(values["cumulative_incurred"], 120_000.0)
        self.assertIsNone(values["line_of_business"])
        self.assertIs(values["claim_in_xs_of_deductible"], False)
        json.dumps(grid, allow_nan=False)

    def test_data_keys_move_only_with_the_data(self):
        before = self.api.snapshot()["data"]["keys"]
        self.assertEqual(self.api.grid("claims")["data_key"], before["claims"])
        self.api.set_cell("exposures", "EXP2022", "exposure_value", 1_100_000)
        after = self.api.snapshot()["data"]["keys"]
        self.assertEqual(after["claims"], before["claims"])
        self.assertNotEqual(after["exposures"], before["exposures"])
        self.api.undo()
        self.assertEqual(self.api.snapshot()["data"]["keys"], before)

    def test_paste_is_one_undo_step(self):
        result = self.api.set_cells("claims", [
            {"key": "CLM001|12", "field": "cumulative_paid", "value": 55_000},
            {"key": "CLM001|24", "field": "cumulative_paid", "value": 95_000},
            {"key": "CLM002|12", "field": "status", "value": "Closed"},
        ])
        self.assertEqual(result["changed"], 3)
        self.assertEqual(result["state"]["project"]["undo_label"], "paste of 3 cells")
        self.assertEqual(result["state"]["project"]["edits"], 3)
        undone = self.api.undo()
        self.assertEqual(undone["done"], "Undone: paste of 3 cells")
        self.assertEqual(undone["state"]["project"]["edits"], 0)

    def test_paste_refuses_locked_columns_and_bad_values(self):
        with self.assertRaises(ApiError) as caught:
            self.api.set_cells("claims", [{"key": "CLM001|12", "field": "claim_id", "value": "X"}])
        self.assertIn("Claim", caught.exception.message)
        with self.assertRaises(ApiError):
            self.api.set_cells("claims", [
                {"key": "CLM001|12", "field": "cumulative_paid", "value": 1},
                {"key": "CLM001|24", "field": "cumulative_paid", "value": "lots"},
            ])
        self.assertEqual(self.api.snapshot()["project"]["edits"], 0)
        with self.assertRaises(ApiError):
            self.api.set_cells("claims", [])

    def test_exposure_edit(self):
        result = self.api.set_cell("exposures", "EXP2023", "exposure_value", 2_400_000)
        self.assertTrue(result["changed"])
        rows = {r["key"]: r for r in self.api.grid("exposures")["rows"]}
        self.assertEqual(rows["EXP2023"]["edited"]["exposure_value"]["original"], 1_200_000.0)

    def test_changes_and_cell_history(self):
        self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 300_000)
        changes = self.api.changes()
        self.assertEqual(changes[0]["kind"], "set")
        self.assertEqual(changes[0]["status"], "active")
        history = self.api.cell_history("claims", "CLM001|24", "cumulative_incurred")
        self.assertEqual(history["original"], 250_000.0)
        self.assertEqual(history["current"], 300_000.0)
        self.assertEqual([h["value"] for h in history["history"]], [250_000.0, 300_000.0])
        json.dumps(changes, allow_nan=False)

    def test_tick_notices_changes_made_elsewhere(self):
        self.api.tick()
        rev = self.api.rev
        self.assertFalse(self.api.tick())
        # The classic workbench edits the same state directly.
        session = self.api.state.project
        row = session.row_of("claims", "CLM002|12")
        self.api.state.apply_project(lambda p: p.set_cell("claims", row, "status", "Closed"))
        self.assertTrue(self.api.tick())
        self.assertGreater(self.api.rev, rev)


class TestDescribeChange(unittest.TestCase):
    def test_settings_and_layers(self):
        from app.project.events import Event

        layer = Event(seq=1, kind="set", entity="layers", record_key="2",
                      field="occurrence_limit", new_value=500000.0)
        self.assertEqual(describe_change(layer), "layer 2 limit to 500,000")
        line = Event(seq=3, kind="set", entity="layers", record_key="2", field="signed_line",
                     new_value=0.25)
        self.assertEqual(describe_change(line), "layer 2 signed line to 25%")
        setting = Event(seq=2, kind="setting", entity="settings", record_key="burn_cost",
                        field="tail_factor", new_value=1.05)
        self.assertEqual(describe_change(setting), "Burn cost tail factor to 1.05")


if __name__ == "__main__":
    unittest.main()
