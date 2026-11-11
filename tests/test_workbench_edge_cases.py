"""Edge paths of the panel-free workbench modules not covered by the main test files.

models_service (curve/ibner/empty/zero-weight paths, settings merging), frames codec,
notes.safe_markdown, chart_cache diff descriptions, state.chart_bundle fallback and
persistence of corrupt stored outputs.
"""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from app.chart_cache import ChartBundle, diff_bundles
from app.db import ModelSnapshot, init_db, save_version
from app.frames import frame_from_payload, frame_to_payload
from app.models_service import DEFAULT_SETTINGS, development_pattern, run_model
from app.notes import NOTE_SECTIONS, NoteRecord, safe_markdown
from app.persistence import load_presentation
from app.service import run_pricing
from app.state import WorkbenchState
from pyre import Triangle
from pyre.enums import CurveType
from tests.test_app_models_service import _rich_model_data


class TestDevelopmentCurves(unittest.TestCase):
    def test_fitted_curve_pattern_matches_triangle_and_has_no_notes(self):
        claims = _rich_model_data().claims
        tri = Triangle.from_claims(claims, value_type="incurred")
        for curve in (CurveType.EXPONENTIAL, CurveType.WEIBULL):
            with self.subTest(curve=curve.name):
                pattern, notes = development_pattern(claims, f"curve:{curve.name}", 1.05)
                self.assertEqual(notes, [])
                expected = tri.get_selected_development_pattern_by_origin_year(curve, 1.05)
                self.assertEqual(pattern, {int(o): float(f) for o, f in expected.items()})

    def test_simple_and_volume_cover_the_same_origins(self):
        claims = _rich_model_data().claims
        simple, _ = development_pattern(claims, "simple")
        volume, _ = development_pattern(claims, "volume")
        self.assertEqual(set(simple), set(volume))


class TestBurnCostEdges(unittest.TestCase):
    def test_all_zero_weights_gives_note_and_no_weighted_figure(self):
        data = _rich_model_data()
        settings = DEFAULT_SETTINGS["burn_cost"]()
        settings["weights"] = {str(y): 0.0 for y in data.exposures.modelling_years}
        out = run_model("burn_cost", settings, data)
        self.assertNotIn("weighted_burn_cost", out.headline)
        self.assertIn("All year weights are zero; no weighted burn cost.", out.notes)
        self.assertFalse(out.frames["by_year"].empty)

    def test_unknown_layer_gives_note_and_no_frames(self):
        settings = DEFAULT_SETTINGS["burn_cost"]()
        settings["layer_id"] = 999
        out = run_model("burn_cost", settings, _rich_model_data())
        self.assertEqual(out.frames, {})
        self.assertTrue(any("Layer 999" in note for note in out.notes))

    def test_per_year_method_and_a_priori_overrides(self):
        settings = DEFAULT_SETTINGS["burn_cost"]()
        settings.update(method="CHAINLADDER", method_by_year={"2023": "BF"},
                        a_priori=0.5, a_priori_by_year={"2023": 0.9})
        by_year = run_model("burn_cost", settings, _rich_model_data()).frames["by_year"]
        by_year = by_year.set_index("modelling_year")
        self.assertEqual(by_year.loc[2023, "method"], "BF")
        self.assertEqual(by_year.loc[2022, "method"], "CHAINLADDER")
        self.assertEqual(by_year.loc[2023, "a_priori"], 0.9)
        self.assertEqual(by_year.loc[2022, "a_priori"], 0.5)

    def test_missing_settings_fall_back_to_defaults(self):
        """Settings saved by an older workbench (missing keys) still run."""
        out = run_model("burn_cost", {"tail_factor": 1.1}, _rich_model_data())
        self.assertIn("weighted_burn_cost", out.headline)


class TestIbnerOption(unittest.TestCase):
    def test_ibner_on_runs_freq_sev_and_aggregate(self):
        data = _rich_model_data()
        for key in ("freq_sev", "aggregate"):
            with self.subTest(key=key):
                settings = DEFAULT_SETTINGS[key]()
                settings["use_ibner"] = True
                if key == "aggregate":
                    settings["n_simulations"] = 200
                out = run_model(key, settings, data)
                self.assertTrue(out.headline, out.notes)

    def test_ibner_failure_is_a_note_not_an_error(self):
        from unittest import mock

        settings = DEFAULT_SETTINGS["freq_sev"]()
        settings["use_ibner"] = True
        with mock.patch("app.models_service.IBNERPatternExtractor",
                        side_effect=RuntimeError("boom")):
            out = run_model("freq_sev", settings, _rich_model_data())
        self.assertTrue(any("IBNER pattern unavailable" in n for n in out.notes))
        self.assertTrue(out.headline)

    def test_unknown_distribution_name_is_a_note(self):
        settings = DEFAULT_SETTINGS["freq_sev"]()
        settings["severity"] = ["LOGNORMAL", "NOPE"]
        out = run_model("freq_sev", settings, _rich_model_data())
        self.assertTrue(any("NOPE" in n for n in out.notes))
        self.assertEqual(set(out.frames["fits"]["distribution"]),
                         {"LOGNORMAL", "POISSON", "NEGATIVE_BINOMIAL"})


class TestFrameCodec(unittest.TestCase):
    def test_round_trip_preserves_dtypes_nan_and_dates(self):
        df = pd.DataFrame({
            "year": [2022, 2023],
            "value": [1.5, np.nan],
            "flag": [True, False],
            "name": ["a", "b"],
            "date": pd.to_datetime(["2022-01-01", "2023-05-02"]),
        })
        payload = json.loads(json.dumps(frame_to_payload(df)))
        pd.testing.assert_frame_equal(frame_from_payload(payload), df, check_dtype=False)
        back = frame_from_payload(payload)
        self.assertEqual(str(back["year"].dtype), "int64")
        self.assertTrue(pd.isna(back.loc[1, "value"]))
        self.assertEqual(back.loc[1, "date"], pd.Timestamp("2023-05-02"))

    def test_index_is_dropped_and_empty_frames_keep_columns(self):
        df = pd.DataFrame({"a": [1, 2]}, index=[10, 20])
        self.assertEqual(list(frame_from_payload(frame_to_payload(df)).index), [0, 1])
        empty = frame_from_payload(frame_to_payload(pd.DataFrame(columns=["x", "y"])))
        self.assertEqual(list(empty.columns), ["x", "y"])
        self.assertTrue(empty.empty)

    def test_malformed_payload_raises_value_error(self):
        for bad in ({}, {"columns": ["a"], "dtypes": ["int64"], "data": [["x"]]},
                    {"columns": ["a", "b"], "dtypes": ["int64"], "data": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                frame_from_payload(bad)


class TestNotesModule(unittest.TestCase):
    def test_safe_markdown_escapes_html_but_keeps_markdown(self):
        text = "# Title\n\n> quoted\n\n**bold** <img src=x onerror=alert(1)> & co"
        out = safe_markdown(text)
        self.assertNotIn("<img", out)
        self.assertIn("&lt;img", out)
        self.assertIn("> quoted", out)
        self.assertIn("**bold**", out)
        self.assertIn("&amp; co", out)

    def test_every_model_and_group_has_a_section(self):
        from app.chart_cache import GROUPS
        from app.models_service import MODEL_KEYS

        expected = set(MODEL_KEYS) | {f"diag.{g}" for g in GROUPS}
        self.assertEqual(set(NOTE_SECTIONS), expected)
        for section in NOTE_SECTIONS.values():
            self.assertTrue(section.title and section.placeholder)

    def test_note_record_now_stamps_time_and_user(self):
        record = NoteRecord.now("burn_cost", "x")
        self.assertEqual((record.section_key, record.markdown), ("burn_cost", "x"))
        self.assertTrue(record.edited_at.endswith("+00:00"))
        self.assertTrue(record.edited_by)


class TestChartDiffDescriptions(unittest.TestCase):
    def test_shape_numeric_and_text_changes_are_described(self):
        saved = ChartBundle(frames={
            "shape": pd.DataFrame({"a": [1, 2]}),
            "number": pd.DataFrame({"a": [1.0, 2.0], "b": ["x", "y"]}),
            "text": pd.DataFrame({"b": ["x", "y"]}),
            "same": pd.DataFrame({"a": [1.0]}),
        })
        fresh = ChartBundle(frames={
            "shape": pd.DataFrame({"a": [1, 2, 3]}),
            "number": pd.DataFrame({"a": [1.0, 2.5], "b": ["x", "y"]}),
            "text": pd.DataFrame({"b": ["x", "z"]}),
            "same": pd.DataFrame({"a": [1.0 + 1e-12]}),  # within tolerance
        })
        details = {d.chart_key: d.detail for d in diff_bundles(saved, fresh)}
        self.assertEqual(details["shape"], "shape (2, 1) -> (3, 1)")
        self.assertEqual(details["number"], "max abs change 0.5")
        self.assertEqual(details["text"], "values changed")
        self.assertNotIn("same", details)


class TestStateChartBundleFallback(unittest.TestCase):
    def test_tab3_results_feed_layer_charts_without_an_experience_run(self):
        data = _rich_model_data()
        state = WorkbenchState(contract_metadata=data.ri_contract.contract_meta_data,
                               layers=list(data.ri_contract.layers))
        state.set_loaded_data(claims=data.claims, exposures=data.exposures)
        self.assertNotIn("layer.by_layer_year", state.chart_bundle().frames)
        state.results = run_pricing(data.claims, data.exposures, data.ri_contract)
        bundle = state.chart_bundle()
        pd.testing.assert_frame_equal(bundle.frames["layer.by_layer_year"],
                                      state.results.by_layer_year)
        self.assertIn("layer.erosion", bundle.frames)
        self.assertIn("layer.waterfall", bundle.frames)


class TestPersistenceCorruptOutput(unittest.TestCase):
    def test_unreadable_stored_output_is_reported_and_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wb.db"
            init_db(path)
            runs = {
                "burn_cost": {"settings": {}, "outputs": {"headline": {"x": 1.0}}},
                "exposure": {"settings": {}, "outputs": {"frames": {"curve": {"bad": 1}}}},
            }
            vid = save_version(path, ModelSnapshot(None, None, None, []), "v", model_runs=runs)
            state = WorkbenchState()
            problems = load_presentation(state, path, vid)
        self.assertEqual(problems, ["Saved output of model 'exposure' could not be read."])
        self.assertEqual(set(state.model_outputs), {"burn_cost"})
        self.assertNotIn("exposure", state.model_settings)


if __name__ == "__main__":
    unittest.main()
