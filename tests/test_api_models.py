"""The model screens and charts of the new front end (app/api/models.py, charts.py)."""

from __future__ import annotations

import json

from app.api.charts import BUILDERS, PAGE_CHARTS, page_charts
from app.api.models import PAGES, humanise
from app.api.service import ApiError
from app.chart_cache import CHART_REGISTRY
from tests.test_api_service import ApiTestCase


class ModelTestCase(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.demo()
        self.settle()

    def settle(self) -> None:
        self.api.state.calc.settle(180)
        self.api.tick()

    def settings(self, model: str) -> dict:
        return {f["key"]: f for f in self.api.model_page(model)["settings"]}


class TestPages(ModelTestCase):
    def test_every_page_is_plain_json_with_its_charts(self):
        for model in PAGES:
            with self.subTest(model=model):
                page = self.api.model_page(model)
                json.dumps(page, allow_nan=False)
                self.assertEqual([c["key"] for c in page["charts"]], list(PAGE_CHARTS[model]))
                self.assertTrue(page["headline"], model)
                for chart in page["charts"]:
                    self.assertTrue(chart["table"]["columns"] or chart.get("empty"), chart["key"])

    def test_every_chart_reads_a_registered_frame(self):
        for key, (frame_key, _build) in BUILDERS.items():
            self.assertIn(frame_key, CHART_REGISTRY, key)

    def test_claims_charts(self):
        charts = page_charts("claims", self.api.state.chart_bundle())
        triangle = charts[0]
        self.assertEqual(triangle["kind"], "heatmap")
        self.assertEqual(triangle["grid"]["rows"], [2022, 2023])
        self.assertEqual(triangle["grid"]["values"][0][0], 180_000.0)

    def test_headline_and_notes_in_words(self):
        page = self.api.model_page("freq_sev")
        labels = {h["label"]: h["value"] for h in page["headline"]}
        self.assertEqual(labels["Claim counts"], "Poisson")
        self.assertEqual(labels["Claim sizes"], "Pareto")
        self.assertNotIn("NEGATIVE_BINOMIAL", " ".join(page["notes"]))
        self.assertEqual(humanise("Frequency NEGATIVE_BINOMIAL"), "Frequency negative binomial")

    def test_unknown_model(self):
        with self.assertRaises(ApiError) as caught:
            self.api.model_page("pricing")
        self.assertEqual(caught.exception.status, 404)


class TestSettings(ModelTestCase):
    def test_a_setting_is_saved_marked_and_recalculated(self):
        before = self.api.model_page("burn_cost")["headline"][0]["value"]
        self.api.set_setting("burn_cost", "claim_trend", "5%")
        self.settle()
        field = self.settings("burn_cost")["claim_trend"]
        self.assertAlmostEqual(field["value"], 0.05)
        self.assertEqual(field["edited"], {"original": 0.0})
        self.assertTrue(self.settings("burn_cost")["trend_base_year"]["applies"])
        after = self.api.model_page("burn_cost")["headline"][0]["value"]
        self.assertGreater(after, before)
        self.assertEqual(self.api.snapshot()["project"]["undo_label"],
                         "Burn cost claim trend a year to 5%")

    def test_settings_that_do_not_apply(self):
        fields = self.settings("burn_cost")
        self.assertFalse(fields["a_priori"]["applies"])
        self.assertIn("Bornhuetter", fields["a_priori"]["reason"])
        exposure = self.settings("exposure")
        self.assertIn("mbbefd_c", exposure)
        self.assertNotIn("riebesell_z", exposure)  # another curve's parameter: hidden

    def test_refusals_say_why(self):
        for model, key, value, message in [
            ("aggregate", "random_seed", "", "Enter a number"),
            ("aggregate", "n_simulations", 5, "at least 100"),
            ("aggregate", "capital_confidence_level", "120%", "at most"),
            ("freq_sev", "severity", [], "at least one"),
            ("exposure", "curve", "CUBIC", "Choose one"),
            ("burn_cost", "layer_id", 7, "Choose one"),
            ("burn_cost", "weights", {}, "not a setting"),
        ]:
            with self.subTest(key=key), self.assertRaisesRegex(ApiError, message):
                self.api.set_setting(model, key, value)

    def test_reset(self):
        self.api.set_setting("aggregate", "cost_of_capital", "12%")
        self.api.set_setting("aggregate", "use_tvar", False)
        self.api.reset_setting("aggregate", "use_tvar")
        self.assertIsNone(self.settings("aggregate")["use_tvar"]["edited"])
        self.assertIsNotNone(self.settings("aggregate")["cost_of_capital"]["edited"])
        self.api.reset_setting("aggregate")
        self.assertFalse(any(f["edited"] for f in self.settings("aggregate").values()))

    def test_changes_read_in_words(self):
        self.api.set_setting("burn_cost", "method", "BF")
        change = self.api.changes()[0]
        self.assertEqual(change["record_label"], "Burn cost")
        self.assertEqual(change["field_label"], "Projection method")
        self.assertEqual((change["before"], change["after"]),
                         ("Chain ladder", "Bornhuetter–Ferguson"))


class TestYears(ModelTestCase):
    def rows(self) -> dict:
        return {r["year"]: r for r in self.api.model_page("burn_cost")["years"]["rows"]}

    def test_a_year_method_follows_the_default_until_set(self):
        self.api.set_year(2023, "method", "BF")
        self.assertEqual(self.rows()[2023]["own"], ["method"])
        self.api.set_setting("burn_cost", "method", "BF")
        self.api.set_year(2023, "method", "BF")  # the default again: no override
        self.assertEqual(self.rows()[2023]["own"], [])
        self.api.set_setting("burn_cost", "method", "CHAINLADDER")
        self.assertEqual(self.rows()[2023]["values"]["method"], "CHAINLADDER")

    def test_selections_and_values(self):
        self.api.set_year(2022, "in_weighted_burn_cost", False)
        self.api.set_year(2023, "weight", "2")
        self.settle()
        rows = self.rows()
        self.assertFalse(rows[2022]["values"]["in_weighted_burn_cost"])
        self.assertEqual(rows[2023]["values"]["weight"], 2.0)
        page = self.api.model_page("burn_cost")
        self.assertAlmostEqual(page["headline"][0]["value"], rows[2023]["results"]["burn_cost"])
        self.api.set_year(2023, "weight", None)
        self.assertEqual(self.rows()[2023]["own"], [])

    def test_refusals(self):
        with self.assertRaisesRegex(ApiError, "not a year"):
            self.api.set_year(1999, "weight", 1)
        with self.assertRaisesRegex(ApiError, "above 0"):
            self.api.set_year(2022, "manual_dev", 0)
        with self.assertRaisesRegex(ApiError, "not set by year"):
            self.api.set_year(2022, "ultimate", 1)
