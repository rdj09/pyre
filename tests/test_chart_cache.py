"""Chart datasets (app/diagnostics.py additions) and the ChartBundle (app/chart_cache.py)."""

import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.chart_cache import (
    CHART_REGISTRY,
    GROUPS,
    NOTES_KEY,
    build_bundle,
    bundle_from_payloads,
    bundle_to_payloads,
    diff_bundles,
)
from app.db import ModelSnapshot, init_db, load_chart_cache, save_version
from app.diagnostics import (
    cdf_frame,
    claims_detail_frame,
    layer_capacity,
    layer_erosion_frame,
    waterfall_frame,
)
from app.models_service import DEFAULT_SETTINGS, MODEL_KEYS, run_model
from app.service import build_layer
from pyre import Triangle
from tests.test_app_models_service import _demo_model_data, _rich_model_data


def _outputs(data):
    return {key: run_model(key, DEFAULT_SETTINGS[key](), data) for key in MODEL_KEYS}


class TestChartData(unittest.TestCase):
    def setUp(self):
        self.data = _rich_model_data()
        self.byly = _outputs(self.data)["experience"].frames["by_layer_year"]

    def test_claims_detail_has_one_row_per_claim_and_report_lags(self):
        df = claims_detail_frame(self.data.claims)
        self.assertEqual(len(df), len(self.data.claims.claims))
        self.assertTrue((df["report_lag_days"].dropna() >= 0).all())

    def test_missing_dates_give_nan_lag(self):
        df = claims_detail_frame(_demo_model_data().claims)  # demo CSV has no report_date
        self.assertTrue(df["report_lag_days"].isna().all())

    def test_cdf_is_cumulative_product_from_the_tail(self):
        df = cdf_frame(self.data.claims)
        tri = Triangle.from_claims(self.data.claims, value_type="incurred")
        for method in ("simple", "volume"):
            factors = tri.get_average_age_to_age_factors(method=method)
            block = df[df["method"] == method].set_index("dev_period")["cdf"]
            for dp in factors:
                expected = 1.0
                for later, f in factors.items():
                    if later >= dp:
                        expected *= f
                self.assertAlmostEqual(block[dp], expected)

    def test_erosion_uses_aggregate_limit_else_reinstated_occurrence_limit(self):
        layers = list(self.data.ri_contract.layers)
        self.assertEqual(layer_capacity(layers[0]), 400_000.0)
        df = layer_erosion_frame(self.byly, layers)
        row = df.iloc[0]
        self.assertAlmostEqual(row["utilisation"], row["ceded_incurred"] / row["capacity"])

    def test_erosion_capacity_is_the_engine_capacity(self):
        # 400k xs 100k with 1 reinstatement and AL 5m: min(5m, 400k x (1 + 1)) = 800k --
        # the engine's capacity, not the AL (diagnostics and pricing cap at the same place).
        layer = build_layer({"layer_id": 1, "layer_name": "XL 1", "layer_type": "EXCESS_OF_LOSS",
                             "occurrence_attachment": 100_000, "occurrence_limit": 400_000,
                             "aggregate_limit": 5_000_000, "number_of_reinstatements": 1})
        self.assertEqual(layer.aggregate_capacity, 800_000.0)
        self.assertEqual(layer_capacity(layer), 800_000.0)
        layer.aggregate_limit = 600_000.0  # below 800k: the AL
        self.assertEqual(layer_capacity(layer), 600_000.0)
        layer.aggregate_limit = 0.0  # reinstatements only: 400k x 2
        self.assertEqual(layer_capacity(layer), 800_000.0)
        # Unlimited (0/0, or reinstatements on a quota share, which are ignored): drawn
        # against one occurrence limit.
        layer.number_of_reinstatements = 0
        self.assertEqual(layer_capacity(layer), 400_000.0)
        qs = build_layer({"layer_id": 2, "layer_name": "QS", "layer_type": "QUOTA_SHARE",
                          "occurrence_limit": 1_000_000, "number_of_reinstatements": 2})
        self.assertEqual(layer_capacity(qs), 1_000_000.0)

    def test_waterfall_stages_per_layer(self):
        df = waterfall_frame(self.data.claims, self.byly, list(self.data.ri_contract.layers))
        for _layer, block in df.groupby("layer_name"):
            self.assertEqual(block.sort_values("order")["stage"].tolist(),
                             ["Ground-up incurred", "Ceded to layer (100%)", "Signed share"])


class TestBundle(unittest.TestCase):
    def setUp(self):
        self.data = _rich_model_data()
        self.layers = list(self.data.ri_contract.layers)

    def test_full_bundle_has_every_registered_chart(self):
        bundle = build_bundle(self.data.claims, self.layers, _outputs(self.data))
        # The empirical exposure curve only exists when its parameters are fitted.
        self.assertEqual(set(bundle.frames), set(CHART_REGISTRY) - {"fits.exposure_empirical"})
        self.assertLessEqual({spec.group for spec in CHART_REGISTRY.values()}, set(GROUPS))

    def test_no_models_means_no_model_charts(self):
        bundle = build_bundle(self.data.claims, self.layers, {})
        model_keys = {k for k, spec in CHART_REGISTRY.items() if spec.model}
        self.assertFalse(model_keys & set(bundle.frames))
        self.assertIn("claims.detail", bundle.frames)
        self.assertTrue(bundle.get("layer.burn_cost").empty)

    def test_no_claims_is_an_empty_bundle(self):
        self.assertEqual(build_bundle(None, [], {}).frames, {})

    def test_payload_round_trip_through_json_and_the_db(self):
        bundle = build_bundle(self.data.claims, self.layers, _outputs(self.data))
        payloads = json.loads(json.dumps(bundle_to_payloads(bundle)))
        self.assertIn(NOTES_KEY, payloads)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wb.db"
            init_db(path)
            vid = save_version(path, ModelSnapshot(None, None, None, []), "v", charts=payloads)
            stored, computed_at = load_chart_cache(path, vid)
        back, problems = bundle_from_payloads(stored, computed_at, f"version:{vid}")
        self.assertEqual(problems, [])
        self.assertEqual(back.notes, bundle.notes)
        self.assertEqual(set(back.frames), set(bundle.frames))
        for key, frame in bundle.frames.items():
            with self.subTest(chart=key):
                pd.testing.assert_frame_equal(back.frames[key], frame, check_dtype=False)
        self.assertEqual(diff_bundles(back, bundle), [])

    def test_bad_payload_is_reported_not_fatal(self):
        bundle, problems = bundle_from_payloads({"claims.detail": {"oops": 1}}, None, "x")
        self.assertEqual(bundle.frames, {})
        self.assertEqual(len(problems), 1)

    def test_diff_reports_changed_added_removed(self):
        outputs = _outputs(self.data)
        saved = build_bundle(self.data.claims, self.layers, outputs)
        settings = DEFAULT_SETTINGS["burn_cost"]()
        settings["tail_factor"] = 1.25
        outputs["burn_cost"] = run_model("burn_cost", settings, self.data)
        del outputs["aggregate"]
        outputs["exposure"].frames["by_layer"] = outputs["exposure"].frames["by_layer"].copy()
        fresh = build_bundle(self.data.claims, self.layers, outputs)
        fresh.frames["extra"] = pd.DataFrame({"a": [1]})
        by_key = {d.chart_key: d.status for d in diff_bundles(saved, fresh)}
        self.assertEqual(by_key["layer.burn_cost"], "changed")
        self.assertEqual(by_key["development.ultimates"], "changed")
        self.assertEqual(by_key["fits.sim_histogram"], "removed")
        self.assertEqual(by_key["extra"], "added")
        self.assertNotIn("fits.exposure_by_layer", by_key)  # equal copy is unchanged


if __name__ == "__main__":
    unittest.main()
