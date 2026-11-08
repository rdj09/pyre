import io
import unittest
from pathlib import Path

from app.frames import (
    CLAIMS_FRAME_COLUMNS,
    EXPOSURES_FRAME_COLUMNS,
    claims_to_frame,
    exposures_to_frame,
    layers_to_frame,
)
from app.service import (
    build_layer,
    claims_from_frame,
    exposures_from_frame,
    parse_claims_csv,
    parse_exposures_csv,
)

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


class TestFrames(unittest.TestCase):
    def setUp(self):
        self.claims = parse_claims_csv(DEMO / "claims_demo.csv")
        self.exposures = parse_exposures_csv(DEMO / "exposures_demo.csv")

    def test_claims_round_trip_identical(self):
        rebuilt = claims_from_frame(claims_to_frame(self.claims))
        self.assertEqual(len(rebuilt), len(self.claims))
        for a, b in zip(self.claims, rebuilt, strict=True):
            self.assertEqual(a.claims_meta_data, b.claims_meta_data)
            self.assertEqual(
                a.to_dict()["claims_development_history"],
                b.to_dict()["claims_development_history"],
            )

    def test_claims_round_trip_with_deductible(self):
        for in_xs in (False, True):
            with self.subTest(claim_in_xs_of_deductible=in_xs):
                csv = (
                    "claim_id,currency,contract_limit,contract_deductible,"
                    "claim_in_xs_of_deductible,development_month,cumulative_paid,"
                    "cumulative_incurred\n"
                    f"C1,USD,1000,100,{in_xs},12,500,600\n"
                    f"C1,USD,1000,100,{in_xs},24,700,800\n"
                )
                claims = parse_claims_csv(io.StringIO(csv))
                df = claims_to_frame(claims)
                self.assertEqual(df["cumulative_paid"].tolist(), [500.0, 700.0])
                self.assertEqual(df["cumulative_incurred"].tolist(), [600.0, 800.0])
                rebuilt = claims_from_frame(df)
                self.assertEqual(claims[0].claims_meta_data, rebuilt[0].claims_meta_data)
                self.assertEqual(
                    claims[0].to_dict()["claims_development_history"],
                    rebuilt[0].to_dict()["claims_development_history"],
                )

    def test_exposures_round_trip_identical(self):
        rebuilt = exposures_from_frame(exposures_to_frame(self.exposures))
        self.assertEqual(len(rebuilt), len(self.exposures))
        for a, b in zip(self.exposures, rebuilt, strict=True):
            self.assertEqual(a.exposure_meta, b.exposure_meta)
            self.assertEqual(a.exposure_values, b.exposure_values)

    def test_frame_columns_order(self):
        self.assertEqual(list(claims_to_frame(self.claims).columns), CLAIMS_FRAME_COLUMNS)
        self.assertEqual(list(exposures_to_frame(self.exposures).columns), EXPOSURES_FRAME_COLUMNS)

    def test_layers_to_frame_types(self):
        df = layers_to_frame([build_layer({"layer_id": 1, "layer_type": "EXCESS_OF_LOSS"})])
        self.assertEqual(df.loc[0, "layer_type"], "EXCESS_OF_LOSS")
        self.assertEqual(df.loc[0, "reinstatement_cost"], "{}")

    def test_parse_csv_errors_unchanged(self):
        with self.assertRaisesRegex(ValueError, "claims CSV is missing required column"):
            parse_claims_csv(io.StringIO("claim_id\nA\n"))
        with self.assertRaisesRegex(ValueError, "exposures CSV is missing required column"):
            parse_exposures_csv(io.StringIO("exposure_id\nA\n"))

    def test_blank_optional_fields_become_none(self):
        df = claims_to_frame(self.claims)
        df["line_of_business"] = float("nan")
        df["status"] = None
        rebuilt = claims_from_frame(df)
        self.assertIsNone(rebuilt[0].claims_meta_data.line_of_business)
        self.assertEqual(rebuilt[0].claims_meta_data.status, "Open")


if __name__ == "__main__":
    unittest.main()
