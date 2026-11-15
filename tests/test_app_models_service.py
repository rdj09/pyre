"""Panel-free rating-model runners (app/models_service.py)."""

import json
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from app.models_service import (
    DEFAULT_SETTINGS,
    MODEL_KEYS,
    ModelOutput,
    development_pattern,
    run_model,
)
from app.service import (
    build_contract_metadata,
    build_layer,
    claims_from_frame,
    exposures_from_frame,
    parse_claims_csv,
    parse_exposures_csv,
)
from pyre import ExperienceModelData, RIContract

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
YEARS = [2019, 2020, 2021, 2022, 2023]


def _contract() -> RIContract:
    meta = build_contract_metadata(
        {
            "contract_id": "C-1",
            "trigger_basis": "LOD",
            "indexation_clause": "FULL_INDEXATION",
            "inception_date": date(2024, 1, 1),
            "expiration_date": date(2024, 12, 31),
        }
    )
    layers = [
        build_layer({"layer_id": 1, "layer_name": "XL 1", "layer_type": "EXCESS_OF_LOSS",
                     "occurrence_attachment": 100_000, "occurrence_limit": 400_000}),
        build_layer({"layer_id": 2, "layer_name": "XL 2", "layer_type": "EXCESS_OF_LOSS",
                     "occurrence_attachment": 500_000, "occurrence_limit": 1_000_000}),
    ]
    return RIContract(contract_meta_data=meta, layers=layers)


def _rich_model_data() -> ExperienceModelData:
    """Five accident years, varying claim counts, three development points per claim."""
    rows = []
    counts = {2019: 6, 2020: 2, 2021: 9, 2022: 3, 2023: 7}
    n = 0
    for year, count in counts.items():
        for i in range(count):
            n += 1
            base = 40_000.0 * (1 + (n * 37) % 23)
            ages = [12, 24, 36][: max(1, min(3, 2024 - year))]
            for k, age in enumerate(ages):
                rows.append({
                    "claim_id": f"C{n:03d}", "currency": "USD", "contract_limit": 5_000_000,
                    "loss_date": f"{year}-0{1 + i % 9}-15",
                    "report_date": f"{year}-1{i % 3}-01",
                    "development_month": age,
                    "cumulative_paid": base * (0.3 + 0.3 * k),
                    "cumulative_incurred": base * (1.0 + 0.15 * k),
                })
    claims = claims_from_frame(pd.DataFrame(rows))
    exposures = exposures_from_frame(pd.DataFrame([
        {"exposure_id": f"E{y}", "exposure_name": f"{y} premium",
         "exposure_period_start": f"{y}-01-01", "exposure_period_end": f"{y}-12-31",
         "currency": "USD", "exposure_value": 2_000_000 + 100_000 * (y - 2019)}
        for y in YEARS
    ]))
    return ExperienceModelData(claims=claims, exposures=exposures, ri_contract=_contract())


def _demo_model_data() -> ExperienceModelData:
    return ExperienceModelData(
        claims=parse_claims_csv(DEMO / "claims_demo.csv"),
        exposures=parse_exposures_csv(DEMO / "exposures_demo.csv"),
        ri_contract=_contract(),
    )


class TestRegistry(unittest.TestCase):
    def test_every_model_has_json_round_trippable_default_settings(self):
        self.assertEqual(
            MODEL_KEYS, ("experience", "burn_cost", "freq_sev", "exposure", "aggregate")
        )
        for key in MODEL_KEYS:
            with self.subTest(key=key):
                settings = DEFAULT_SETTINGS[key]()
                self.assertEqual(json.loads(json.dumps(settings)), settings)

    def test_unknown_model_key_raises(self):
        with self.assertRaises(KeyError):
            run_model("nope", {}, _demo_model_data())


class TestAllModelsRun(unittest.TestCase):
    def test_rich_data_runs_every_model_and_output_round_trips(self):
        data = _rich_model_data()
        for key in MODEL_KEYS:
            with self.subTest(key=key):
                out = run_model(key, DEFAULT_SETTINGS[key](), data)
                self.assertIsInstance(out, ModelOutput)
                self.assertTrue(out.headline, f"{key} produced no headline: {out.notes}")
                for name, frame in out.frames.items():
                    self.assertIsInstance(frame, pd.DataFrame, name)
                encoded = json.loads(json.dumps(out.to_dict()))
                back = ModelOutput.from_dict(encoded)
                self.assertEqual(back.headline, out.headline)
                self.assertEqual(back.notes, out.notes)
                for name, frame in out.frames.items():
                    pd.testing.assert_frame_equal(back.frames[name], frame, check_dtype=False)

    def test_thin_demo_data_never_raises(self):
        data = _demo_model_data()
        for key in MODEL_KEYS:
            with self.subTest(key=key):
                out = run_model(key, DEFAULT_SETTINGS[key](), data)
                self.assertIsInstance(out, ModelOutput)

    def test_failure_becomes_a_note(self):
        settings = DEFAULT_SETTINGS["exposure"]()
        settings["curve"] = "NOT_A_CURVE"
        out = run_model("exposure", settings, _rich_model_data())
        self.assertEqual(out.headline, {})
        self.assertTrue(any("NOT_A_CURVE" in n for n in out.notes))


class TestBurnCost(unittest.TestCase):
    def test_weighted_average_matches_hand_calc(self):
        settings = DEFAULT_SETTINGS["burn_cost"]()
        settings.update(layer_id=1, method="CHAINLADDER", weights={"2019": 0.0, "2021": 2.0})
        out = run_model("burn_cost", settings, _rich_model_data())
        by_year = out.frames["by_year"].set_index("modelling_year")
        weights = by_year["weight"]
        self.assertEqual(weights[2019], 0.0)
        self.assertEqual(weights[2021], 2.0)
        expected = (by_year["burn_cost"] * weights).sum() / weights.sum()
        self.assertAlmostEqual(out.headline["weighted_burn_cost"], expected)

    def test_chain_ladder_ultimate_is_latest_times_cdf(self):
        settings = DEFAULT_SETTINGS["burn_cost"]()
        settings.update(layer_id=1, method="CHAINLADDER", dev_source="volume")
        out = run_model("burn_cost", settings, _rich_model_data())
        by_year = out.frames["by_year"]
        for _, row in by_year.iterrows():
            self.assertAlmostEqual(row["ultimate"], row["latest_incurred"] * row["dev_factor"])
            self.assertAlmostEqual(row["burn_cost"], row["ultimate"] / row["earned"])


class TestDevelopmentPattern(unittest.TestCase):
    def test_volume_cdf_is_product_of_remaining_factors(self):
        data = _rich_model_data()
        pattern, notes = development_pattern(data.claims, "volume", tail_factor=1.1)
        self.assertEqual(notes, [])
        from pyre import Triangle

        tri = Triangle.from_claims(data.claims, value_type="incurred")
        factors = tri.get_average_age_to_age_factors(method="volume")
        latest = {o: max(row) for o, row in tri.triangle.items()}
        for origin, cdf in pattern.items():
            expected = 1.1
            for dp, f in factors.items():
                if dp >= latest[origin]:
                    expected *= f
            self.assertAlmostEqual(cdf, expected)

    def test_none_and_manual(self):
        data = _rich_model_data()
        self.assertEqual(set(development_pattern(data.claims, "none")[0].values()), {1.0})
        manual, _ = development_pattern(data.claims, "manual", manual={2023: 1.8})
        self.assertEqual(manual[2023], 1.8)
        self.assertEqual(manual[2019], 1.0)

    def test_failed_curve_falls_back_with_note(self):
        demo = _demo_model_data()
        pattern, notes = development_pattern(demo.claims, "curve:POWER")
        self.assertTrue(notes)
        self.assertTrue(pattern)


class TestFreqSev(unittest.TestCase):
    def test_selected_fits_are_lowest_aic_and_cdf_is_monotone(self):
        out = run_model("freq_sev", DEFAULT_SETTINGS["freq_sev"](), _rich_model_data())
        fits = out.frames["fits"]
        for kind, block in fits.groupby("kind"):
            with self.subTest(kind=kind):
                selected = block[block["selected"]]
                self.assertEqual(len(selected), 1)
                self.assertEqual(selected["aic"].iloc[0], block["aic"].min())
        cdf = out.frames["severity_cdf"]
        for _series, block in cdf.groupby("series"):
            self.assertTrue(block.sort_values("x")["cdf"].is_monotonic_increasing)
        pmf = out.frames["frequency_pmf"]
        observed = pmf[pmf["series"] == "observed"]
        self.assertAlmostEqual(observed["probability"].sum(), 1.0)

    def test_counts_include_claim_free_years(self):
        out = run_model("freq_sev", DEFAULT_SETTINGS["freq_sev"](), _rich_model_data())
        counts = out.frames["claim_counts"].set_index("modelling_year")["claim_count"]
        self.assertEqual(counts.to_dict(), {2019: 6, 2020: 2, 2021: 9, 2022: 3, 2023: 7})


class TestExposure(unittest.TestCase):
    def test_rating_cost_is_share_times_premium_times_elr(self):
        settings = DEFAULT_SETTINGS["exposure"]()
        settings["expected_loss_ratio"] = 0.5
        out = run_model("exposure", settings, _rich_model_data())
        shares = out.frames["shares"]
        for _, row in shares.iterrows():
            self.assertAlmostEqual(row["rating_cost"], row["share"] * row["exposure_value"] * 0.5)
        by_layer = out.frames["by_layer"].set_index("layer_id")
        for layer_id, block in shares.groupby("layer_id"):
            self.assertAlmostEqual(
                by_layer.loc[layer_id, "rating_cost"], block["rating_cost"].sum()
            )
        curve = out.frames["curve"]
        self.assertAlmostEqual(curve["position"].iloc[0], 0.0)
        self.assertAlmostEqual(curve["position"].iloc[-1], 1.0)

    def test_every_curve_type_runs(self):
        for curve in ("MBBEFD", "RIEBESELL", "MIXED_EXPONENTIAL"):
            with self.subTest(curve=curve):
                settings = DEFAULT_SETTINGS["exposure"]()
                settings["curve"] = curve
                out = run_model("exposure", settings, _rich_model_data())
                self.assertIn("total_rating_cost", out.headline, out.notes)


class TestAggregate(unittest.TestCase):
    def test_seeded_run_is_reproducible_and_distribution_is_summarised(self):
        settings = DEFAULT_SETTINGS["aggregate"]()
        settings.update(n_simulations=400, random_seed=11)
        data = _rich_model_data()
        first = run_model("aggregate", settings, data)
        second = run_model("aggregate", settings, data)
        self.assertEqual(first.headline, second.headline)
        hist = first.frames["loss_histogram"]
        for _layer, block in hist.groupby("layer_id"):
            self.assertEqual(int(block["count"].sum()), 400)
        pct = first.frames["percentiles"]
        for _layer, block in pct.groupby("layer_id"):
            self.assertTrue(block.sort_values("percentile")["value"].is_monotonic_increasing)
        settings["random_seed"] = 12
        self.assertNotEqual(run_model("aggregate", settings, data).headline, first.headline)

    def test_reinstatement_premium_factor_is_reported(self):
        settings = DEFAULT_SETTINGS["aggregate"]()
        settings.update(n_simulations=400, random_seed=11)
        data = _rich_model_data()
        plain = run_model("aggregate", settings, data)
        self.assertEqual(list(plain.frames["results"]["reinstatement_premium_factor"]), [0.0, 0.0])
        self.assertEqual(plain.headline["reinstatement_premium_factor[XL 1]"], 0.0)

        layer = data.ri_contract.layers[0]
        layer.number_of_reinstatements = 2
        layer.reinstatement_cost = {1: 1.0, 2: 0.5}
        reinstated = run_model("aggregate", settings, data)
        self.assertEqual(reinstated.notes[-1], plain.notes[-1])  # same fits, no failure
        results = reinstated.frames["results"].set_index("layer_id")
        factor = results.loc[1, "reinstatement_premium_factor"]
        self.assertGreater(factor, 0.0)
        self.assertLessEqual(factor, 1.5)  # at most 1.0 + 0.5
        self.assertEqual(reinstated.headline["reinstatement_premium_factor[XL 1]"], factor)
        self.assertEqual(results.loc[2, "reinstatement_premium_factor"], 0.0)
        # Reinstatement income lowers the deposit premium: P = numerator / (1 + E[f]).
        self.assertLess(results.loc[1, "required_premium"],
                        plain.frames["results"].set_index("layer_id").loc[1, "required_premium"])


if __name__ == "__main__":
    unittest.main()
