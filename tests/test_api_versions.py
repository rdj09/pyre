"""Versions, Compare, the report and notes in the new front end's service and server."""

from __future__ import annotations

import json

from app.api.service import ApiError, render_note
from tests.test_api_service import ApiTestCase


class VersionTestCase(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.demo()
        self.settle()

    def settle(self) -> None:
        self.api.state.calc.settle(180)
        self.api.tick()


class TestVersions(VersionTestCase):
    def test_save_list_restore_copy_and_final(self):
        first = self.api.save_version("Expiring terms")
        self.assertEqual(first["id"], 1)
        self.api.set_layer_field(1, "occurrence_limit", 300_000)
        self.settle()
        second = self.api.save_version("Higher limit", final=True)
        self.settle()
        listed = self.api.versions()
        json.dumps(listed, allow_nan=False)
        rows = {v["id"]: v for v in listed["versions"]}
        self.assertEqual([v["id"] for v in listed["versions"]], [2, 1])  # newest first
        self.assertTrue(rows[2]["final"] and rows[2]["current"])
        self.assertEqual(rows[2]["parent"], {"id": 1, "label": "Expiring terms"})
        self.assertEqual(rows[2]["edits"], 1)
        self.assertIn("Simulation", rows[2]["models"])
        premium = {h["key"]: h["value"] for h in rows[2]["headline"]}
        self.assertIn("aggregate.required_premium_programme", premium)
        changes = self.api.version_detail(second["id"])["changes"]
        self.assertEqual((changes[0]["record"], changes[0]["field"], changes[0]["after"]),
                         ("Layer 1", "Limit", "300,000"))

        self.api.restore_version(1)
        self.assertEqual(self.api.snapshot()["layers"][0]["shorthand"], "200k xs 100k")
        self.assertEqual(self.api.snapshot()["project"]["undo_label"],
                         "restore of version #1, Expiring terms")
        self.api.undo()
        self.assertEqual(self.api.snapshot()["layers"][0]["shorthand"], "300k xs 100k")

        copied = self.api.copy_version(1)
        self.api.mark_final(1, True)
        rows = {v["id"]: v for v in self.api.versions()["versions"]}
        self.assertEqual(rows[copied["id"]]["label"], "Copy of #1")
        self.assertTrue(rows[1]["final"])

    def test_refusals(self):
        with self.assertRaisesRegex(ApiError, "name"):
            self.api.save_version("  ")
        with self.assertRaises(ApiError) as caught:
            self.api.restore_version(42)
        self.assertEqual(caught.exception.status, 404)

    def test_a_project_without_a_contract_cannot_save(self):
        self.api.create_project("Empty")
        with self.assertRaises(ApiError) as caught:
            self.api.save_version("Nothing")
        self.assertEqual(caught.exception.status, 409)


class TestCompare(VersionTestCase):
    def test_versions_and_the_working_copy(self):
        self.api.save_version("Base")
        self.api.set_layer_field(1, "occurrence_limit", 300_000)
        self.api.set_cell("claims", "CLM001|24", "cumulative_incurred", 300_000)
        self.settle()
        view = self.api.compare("1", "current")
        json.dumps(view, allow_nan=False)
        self.assertEqual((view["a"]["label"], view["b"]["label"]), ("#1 Base", "Working copy"))
        self.assertEqual(view["layers"], [{"layer": "Layer 1", "field": "Limit",
                                           "a": "200,000", "b": "300,000"}])
        incurred = next(i for i in view["inputs"] if i["label"] == "Claims incurred")
        self.assertEqual(incurred["b"] - incurred["a"], 50_000)
        figures = {f["key"]: f for f in view["figures"]}
        premium = figures["aggregate.required_premium_programme"]
        self.assertGreater(premium["change"], 0)
        self.assertEqual(premium["label"], "Required premium, programme")
        models = [f["model"] for f in view["figures"]]
        self.assertEqual(models[0], "Experience")
        self.assertEqual(models[-1], "Simulation")
        options = [o["value"] for o in view["options"]]
        self.assertEqual(options, ["original", "current", "1"])

    def test_as_loaded_against_the_working_copy(self):
        self.api.set_layer_field(1, "occurrence_limit", 300_000)
        self.settle()
        view = self.api.compare("original", "current")
        self.assertEqual(view["a"]["label"], "As loaded")
        self.assertEqual(len(view["layers"]), 1)
        same = self.api.compare("current", "current")
        self.assertFalse(any(f["change"] for f in same["figures"]))

    def test_unknown_side(self):
        with self.assertRaises(ApiError) as caught:
            self.api.compare("99", "current")
        self.assertEqual(caught.exception.status, 404)


class TestReportAndNotes(VersionTestCase):
    def test_report(self):
        info = self.api.report_info()
        self.assertFalse(info["provisional"])
        self.assertEqual(info["html"], "Demo-Insurance-plc-DEMO-2024-pricing-report.html")
        report, name = self.api.report()
        self.assertEqual(name, "Demo-Insurance-plc-DEMO-2024-pricing-report")

    def test_notes_are_saved_and_rendered_safely(self):
        saved = self.api.save_note("burn_cost", "**Volume** factors <script>x</script>")
        note = saved["note"]
        self.assertEqual(note["markdown"], "**Volume** factors <script>x</script>")
        self.assertIn("<strong>Volume</strong>", note["html"])
        self.assertNotIn("<script>", note["html"])
        sections = {s["key"]: s for s in self.api.notes()["sections"]}
        self.assertEqual(sections["burn_cost"]["edited_by"], note["edited_by"])
        self.api.save_version("With a note")
        self.assertTrue(self.api.versions()["versions"][0]["notes"])
        with self.assertRaises(ApiError):
            self.api.save_note("nowhere", "x")

    def test_note_links_and_images(self):
        html = render_note("[ok](https://x.org) [bad](javascript:alert(1)) ![pic](http://x/p.png)")
        self.assertIn('href="https://x.org"', html)
        self.assertNotIn("javascript", html)
        self.assertNotIn("<img", html)
