"""Save -> load -> refresh -> recompute of model runs, charts, views and notes (app/persistence)."""

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.db import (
    ModelSnapshot,
    init_db,
    load_chart_cache,
    load_model_runs,
    load_notes,
    save_version,
)
from app.models_service import DEFAULT_SETTINGS, run_model
from app.notes import NoteRecord
from app.persistence import (
    load_presentation,
    notes_for_new_version,
    recompute_saved,
    save_kwargs,
    write_recompute,
)
from app.state import WorkbenchState
from tests.test_app_models_service import _rich_model_data


def _priced_state() -> WorkbenchState:
    data = _rich_model_data()
    state = WorkbenchState(
        contract_metadata=data.ri_contract.contract_meta_data,
        layers=list(data.ri_contract.layers),
    )
    state.set_loaded_data(claims=data.claims, exposures=data.exposures)
    for key in ("experience", "burn_cost", "aggregate"):
        settings = state.settings_for(key)
        if key == "aggregate":
            settings.update(n_simulations=300, random_seed=5)
        state.record_model_run(key, run_model(key, settings, data))
    state.set_view("claims.triangle", value_type="paid")
    state.notes = {"burn_cost": "Chain ladder, volume weighted", "aggregate": "Seed 5"}
    return state


def _save(path: Path, state: WorkbenchState) -> int:
    snapshot = ModelSnapshot(state.claims, state.exposures, state.contract_metadata, state.layers)
    return save_version(path, snapshot, "v1", **save_kwargs(state))


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "wb.db"
        init_db(self.path)


class TestSaveAndLoad(_Case):
    def test_loaded_state_draws_exactly_the_saved_charts(self):
        state = _priced_state()
        saved_bundle = state.chart_bundle()
        vid = _save(self.path, state)

        fresh = WorkbenchState()
        self.assertEqual(load_presentation(fresh, self.path, vid), [])
        self.assertEqual(fresh.chart_bundle().source, f"version:{vid}")
        self.assertEqual(set(fresh.chart_bundle().frames), set(saved_bundle.frames))
        for key, frame in saved_bundle.frames.items():
            with self.subTest(chart=key):
                pd.testing.assert_frame_equal(
                    fresh.chart_bundle().frames[key], frame, check_dtype=False
                )
        self.assertEqual(fresh.view_state, {"claims.triangle": {"value_type": "paid"}})
        self.assertEqual(fresh.notes, state.notes)
        self.assertEqual(fresh.changed_note_sections(), [])
        self.assertEqual(set(fresh.model_outputs), {"experience", "burn_cost", "aggregate"})
        self.assertEqual(fresh.settings_for("aggregate")["random_seed"], 5)
        self.assertEqual(
            fresh.model_outputs["burn_cost"].headline, state.model_outputs["burn_cost"].headline
        )

    def test_version_without_saved_charts_draws_live(self):
        vid = save_version(self.path, ModelSnapshot(None, None, None, []), "old")
        state = WorkbenchState()
        load_presentation(state, self.path, vid)
        self.assertIsNone(state.frozen_bundle)
        self.assertEqual(state.notes, {})

    def test_refresh_discards_unsaved_session_changes(self):
        state = _priced_state()
        vid = _save(self.path, state)
        load_presentation(state, self.path, vid)
        state.notes["burn_cost"] = "unsaved edit"
        state.set_view("claims.triangle", value_type="incurred")
        state.mark_inputs_changed()  # drops the frozen charts
        load_presentation(state, self.path, vid)
        self.assertEqual(state.notes["burn_cost"], "Chain ladder, volume weighted")
        self.assertEqual(state.get_view("claims.triangle", "value_type", None), "paid")
        self.assertIsNotNone(state.frozen_bundle)
        self.assertEqual(state.stale_models, set())


class TestNotesForNewVersion(_Case):
    def test_unchanged_notes_keep_authorship_and_cleared_ones_are_dropped(self):
        state = WorkbenchState()
        kept = NoteRecord("burn_cost", "kept", "2026-01-01T00:00:00+00:00", "bob")
        state.notes_baseline = {"burn_cost": kept,
                                "exposure": NoteRecord("exposure", "x", "t", "bob")}
        state.notes = {"burn_cost": "kept", "exposure": "", "aggregate": "new"}
        records = {r.section_key: r for r in notes_for_new_version(state)}
        self.assertIs(records["burn_cost"], kept)
        self.assertNotIn("exposure", records)
        self.assertEqual(records["aggregate"].markdown, "new")

    def test_saved_notes_round_trip(self):
        state = _priced_state()
        vid = _save(self.path, state)
        self.assertEqual({k: n.markdown for k, n in load_notes(self.path, vid).items()},
                         state.notes)


class TestRecompute(_Case):
    def test_unchanged_version_recomputes_identically(self):
        vid = _save(self.path, _priced_state())
        result = recompute_saved(self.path, vid)
        self.assertEqual(result.diffs, [])
        self.assertEqual(result.problems, [])

    def test_changed_saved_setting_shows_diffs_and_write_back_clears_them(self):
        state = _priced_state()
        vid = _save(self.path, state)
        runs = load_model_runs(self.path, vid)
        runs["burn_cost"]["settings"]["tail_factor"] = 1.3
        from app.db import save_model_runs

        save_model_runs(self.path, vid, runs)
        result = recompute_saved(self.path, vid)
        self.assertIn("layer.burn_cost", {d.chart_key for d in result.diffs})
        write_recompute(self.path, vid, result)
        self.assertEqual(recompute_saved(self.path, vid).diffs, [])
        stored, _ = load_chart_cache(self.path, vid)
        self.assertIn("layer.burn_cost", stored)

    def test_incomplete_inputs_raise_value_error(self):
        vid = save_version(self.path, ModelSnapshot(None, None, None, []), "draft")
        with self.assertRaises(ValueError):
            recompute_saved(self.path, vid)

    def test_version_without_model_runs_still_recomputes_experience(self):
        state = _priced_state()
        snapshot = ModelSnapshot(state.claims, state.exposures, state.contract_metadata,
                                 state.layers)
        vid = save_version(self.path, snapshot, "pre-feature")
        result = recompute_saved(self.path, vid)
        self.assertEqual(set(result.outputs), {"experience"})
        self.assertTrue(all(d.status == "added" for d in result.diffs))
        self.assertEqual(DEFAULT_SETTINGS["experience"](), result.settings["experience"])


if __name__ == "__main__":
    unittest.main()
