"""Starting a project from a previous one (app/api/service.py, ReadOnlyStore)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from app.api.service import ApiError, next_name, roll_year
from app.project.store import LOCK_NAME, ProjectError, ReadOnlyStore
from tests.test_api_service import ApiTestCase


class TestHelpers(ApiTestCase):
    def test_roll_year(self):
        self.assertEqual(roll_year(date(2024, 1, 1)), date(2025, 1, 1))
        self.assertEqual(roll_year(date(2024, 2, 29)), date(2025, 2, 28))

    def test_next_name(self):
        self.assertEqual(next_name("Acme XoL 2026", 2026), "Acme XoL 2027")
        self.assertEqual(next_name("Acme 2025 Q1", None), "Acme 2026 Q1")
        self.assertEqual(next_name("Acme XoL", 2026), "Acme XoL renewal")


class TestFromPrevious(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        snap = self.demo()
        self.source = snap["project"]["path"]
        self.api.state.calc.settle(120)
        self.api.set_setting("burn_cost", "claim_trend", "5%")
        self.api.set_layer_field(1, "occurrence_limit", 250_000)
        self.api.save_note("burn_cost", "Trend agreed at 5%.")
        self.api.save_version("Quoted")
        self.api.set_layer_field(1, "occurrence_limit", 300_000)  # after the version

    def test_reading_a_project_leaves_it_alone(self):
        store = ReadOnlyStore.read(self.source)  # while it is open here
        try:
            self.assertEqual(store.name, "Demo XoL")
            with self.assertRaises(ProjectError):
                store.set_final(1, True)
        finally:
            store.close()
        self.assertTrue((Path(self.source) / LOCK_NAME).exists())  # its lock untouched
        summary = self.api.previous_project(self.source)
        self.assertEqual(summary["contract"]["next_inception"], "2025-01-01")
        self.assertEqual(summary["layers"][0]["shorthand"], "300k xs 100k")
        self.assertEqual(summary["settings"], ["Burn cost"])
        self.assertEqual(summary["notes"], ["Burn cost"])
        self.assertEqual([v["label"] for v in summary["versions"]], ["Quoted"])

    def test_the_working_copy_carried_and_moved_on_a_year(self):
        snap = self.api.create_from_previous("Demo XoL 2025", self.source)
        self.assertEqual(snap["project"]["name"], "Demo XoL 2025")
        self.assertEqual(snap["contract"]["id"], "DEMO-2025")
        self.assertEqual(snap["contract"]["inception"], "2025-01-01")
        self.assertEqual(snap["layers"][0]["shorthand"], "300k xs 100k")
        self.assertEqual(snap["data"]["claims"]["count"], 3)
        # what was carried is the new project's starting point, not edits to it
        detail = self.api.contract_detail()
        self.assertFalse(detail["layers"][0]["added"])
        self.assertIsNone(detail["layers"][0]["fields"][2]["edited"])
        trend = next(f for f in self.api.model_page("burn_cost")["settings"]
                     if f["key"] == "claim_trend")
        self.assertAlmostEqual(trend["value"], 0.05)
        notes = {n["key"]: n["markdown"] for n in self.api.notes()["sections"]}
        self.assertEqual(notes["burn_cost"], "Trend agreed at 5%.")
        self.assertNotEqual(snap["project"]["path"], self.source)
        # the previous project is unchanged
        self.assertEqual(self.api.previous_project(self.source)["contract"]["id"], "DEMO-2024")

    def test_a_saved_version_with_less_carried(self):
        snap = self.api.create_from_previous("From quote", self.source, version_id=1,
                                             claims=False, exposures=False, notes=False,
                                             settings=False, roll_forward=False)
        self.assertEqual(snap["contract"]["id"], "DEMO-2024")
        self.assertEqual(snap["layers"][0]["shorthand"], "250k xs 100k")  # as quoted
        self.assertIsNone(snap["data"]["claims"])
        self.assertEqual(snap["project"]["edits"], 0)

    def test_refusals(self):
        with self.assertRaisesRegex(ApiError, "Name the new project"):
            self.api.create_from_previous("  ", self.source)
        with self.assertRaisesRegex(ApiError, "not a Freyja project"):
            self.api.previous_project(str(Path(self.source).parent / "nothing-here"))
