import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from app.diagnostics import (
    PALETTE,
    claims_summary,
    curve_fit_frame,
    ibner_frame,
    results_summary,
    triangle_frames,
)
from app.service import (
    PricingResults,
    build_contract_metadata,
    build_layer,
    parse_claims_csv,
    parse_exposures_csv,
    run_pricing,
)
from pyre import Triangle
from pyre.enums import CurveType

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


class TestDiagnostics(unittest.TestCase):
    def setUp(self):
        self.claims = parse_claims_csv(DEMO / "claims_demo.csv")
        self.exposures = parse_exposures_csv(DEMO / "exposures_demo.csv")

    def test_palette(self):
        self.assertEqual(
            PALETTE,
            ["#0A2E50", "#C9A076", "#8EBED5", "#8C98A6", "#4F7F5A", "#A94438"],
        )

    def test_triangle_frames_columns(self):
        for value_type in ("incurred", "paid"):
            frames = triangle_frames(self.claims, value_type)
            self.assertEqual(
                list(frames["cumulative"].columns), ["origin_year", "dev_period", "value"]
            )
            self.assertEqual(
                list(frames["age_to_age"].columns), ["origin_year", "dev_period", "factor"]
            )
            self.assertEqual(
                list(frames["average_factors"].columns), ["dev_period", "simple", "volume"]
            )
            self.assertEqual(list(frames["latest_diagonal"].columns), ["origin_year", "value"])
            for name, df in frames.items():
                self.assertFalse(df.empty, f"{value_type}/{name}")

    def test_latest_diagonal_matches_triangle(self):
        frames = triangle_frames(self.claims, "incurred")
        expected = Triangle.from_claims(self.claims, value_type="incurred").get_latest_diagonal()
        got = dict(
            zip(
                frames["latest_diagonal"]["origin_year"],
                frames["latest_diagonal"]["value"],
                strict=True,
            )
        )
        self.assertEqual(got, expected)

    def test_curve_fit_frame_insufficient_data_note(self):
        tri = Triangle.from_claims(self.claims, value_type="incurred")
        df, notes = curve_fit_frame(tri)
        self.assertEqual(
            list(df.columns), ["dev_period", "curve", "observed", "fitted", "r_squared"]
        )
        # The demo triangle is the 1-factor case: every fit degrades to a note.
        self.assertTrue(df.empty)
        self.assertEqual(len(notes), 4)
        self.assertIn("POWER: not enough data (", " ".join(notes))

    def test_curve_fit_frame_with_enough_data(self):
        class Fake:
            def get_average_age_to_age_factors(self, method="simple"):
                return {1: 2.0, 2: 1.5, 3: 1.2, 4: 1.1}

            def fit_curve(self, curve_type, c_values=None):
                if curve_type == CurveType.POWER:
                    raise ZeroDivisionError("x")
                params = {"a": 0.5, "b": 0.8}
                if curve_type == CurveType.INVERSE_POWER:
                    params["c"] = 1.0
                return params, {"r_squared": 0.9}

        df, notes = curve_fit_frame(Fake())
        self.assertEqual(notes, ["POWER: not enough data (ZeroDivisionError)"])
        self.assertEqual(set(df["curve"]), {"EXPONENTIAL", "WEIBULL", "INVERSE_POWER"})
        exp_rows = df[df["curve"] == "EXPONENTIAL"].set_index("dev_period")
        import math

        self.assertAlmostEqual(exp_rows.loc[2, "fitted"], 1 + math.exp(0.5 + 0.8 * 2))
        self.assertEqual(exp_rows.loc[2, "observed"], 1.5)
        self.assertEqual(exp_rows.loc[2, "r_squared"], 0.9)
        ip = df[df["curve"] == "INVERSE_POWER"].set_index("dev_period")
        self.assertAlmostEqual(ip.loc[3, "fitted"], 1 + 0.5 * (3 + 1.0) ** 0.8)

    def test_curve_fit_frame_real_triangle(self):
        from tests.golden.cases import _synthetic_triangle

        tri = _synthetic_triangle()
        df, notes = curve_fit_frame(tri)
        self.assertEqual(notes, [])
        self.assertEqual(
            set(df["curve"]), {"EXPONENTIAL", "POWER", "WEIBULL", "INVERSE_POWER"}
        )
        self.assertEqual(len(df), 16)  # 4 curves x 4 development periods
        simple = tri.get_average_age_to_age_factors(method="simple")
        for curve, block in df.groupby("curve"):
            with self.subTest(curve=curve):
                block = block.set_index("dev_period")
                self.assertEqual(sorted(block.index), sorted(simple))
                for dp, factor in simple.items():
                    self.assertEqual(block.loc[dp, "observed"], factor)
        r2 = df.loc[df["curve"] == "EXPONENTIAL", "r_squared"].unique()
        self.assertEqual(len(r2), 1)
        self.assertAlmostEqual(r2[0], 0.996, places=3)

    def test_ibner_frame(self):
        tri = Triangle.from_claims(self.claims, value_type="incurred")
        df, notes = ibner_frame(tri)
        self.assertEqual(list(df.columns), ["origin_year", "ibner_factor"])
        self.assertTrue(len(df) > 0 or any(n.startswith("IBNER: not enough data (") for n in notes))

    def test_ibner_frame_failure_is_note(self):
        class Boom:
            pass

        df, notes = ibner_frame(Boom())
        self.assertTrue(df.empty)
        self.assertEqual(list(df.columns), ["origin_year", "ibner_factor"])
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("IBNER: not enough data ("))

    def test_claims_summary(self):
        s = claims_summary(self.claims)
        self.assertEqual(
            list(s["by_year"].columns), ["modelling_year", "claim_count", "capped_incurred"]
        )
        self.assertEqual(
            list(s["top_claims"].columns),
            ["claim_id", "modelling_year", "capped_incurred", "status"],
        )
        self.assertEqual(list(s["status_counts"].columns), ["status", "count"])
        for df in s.values():
            self.assertFalse(df.empty)
        self.assertLessEqual(len(s["top_claims"]), 10)
        self.assertTrue(s["top_claims"]["capped_incurred"].is_monotonic_decreasing)
        self.assertEqual(int(s["by_year"]["claim_count"].sum()), len(self.claims))
        self.assertEqual(int(s["status_counts"]["count"].sum()), len(self.claims))

    def test_results_summary_matches_hand_sum(self):
        meta = build_contract_metadata(
            {
                "contract_id": "C-1",
                "trigger_basis": "LOD",
                "indexation_clause": "FULL_INDEXATION",
                "inception_date": date(2023, 1, 1),
                "expiration_date": date(2023, 12, 31),
            }
        )
        layer = build_layer(
            {
                "layer_id": 1,
                "layer_name": "XOL Layer",
                "layer_type": "EXCESS_OF_LOSS",
                "occurrence_attachment": 100000,
                "occurrence_limit": 200000,
            }
        )
        from pyre import RIContract

        results = run_pricing(
            self.claims, self.exposures, RIContract(contract_meta_data=meta, layers=[layer])
        )
        summary = results_summary(results)
        byly = results.by_layer_year
        self.assertAlmostEqual(
            summary["total_ceded_incurred_by_layer"]["XOL Layer"],
            float(byly["ceded_incurred"].sum()),
        )
        lr = byly["loss_ratio"].dropna()
        self.assertAlmostEqual(summary["mean_loss_ratio"], float(lr.mean()))
        self.assertEqual(
            summary["year_range"],
            (int(byly["modelling_year"].min()), int(byly["modelling_year"].max())),
        )

    def test_results_summary_empty(self):
        empty = PricingResults(
            by_layer_year=pd.DataFrame(
                columns=[
                    "layer_id",
                    "layer_name",
                    "modelling_year",
                    "ceded_paid",
                    "ceded_incurred",
                    "claim_count",
                    "earned_premium",
                    "loss_ratio",
                ]
            ),
            exposures_by_year=pd.DataFrame(columns=["modelling_year", "written", "earned"]),
        )
        s = results_summary(empty)
        self.assertEqual(s["total_ceded_incurred_by_layer"], {})
        self.assertIsNone(s["mean_loss_ratio"])
        self.assertIsNone(s["year_range"])


if __name__ == "__main__":
    unittest.main()
