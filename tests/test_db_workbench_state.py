"""DB persistence of notes, model runs, frozen chart data and view state (app/db.py)."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db import ModelSnapshot, init_db, save_version
from app.notes import NoteRecord


def _note(section: str, markdown: str, at: str = "2026-11-10T10:00:00+00:00") -> NoteRecord:
    return NoteRecord(section_key=section, markdown=markdown, edited_at=at, edited_by="alice")


def _empty() -> ModelSnapshot:
    return ModelSnapshot(None, None, None, [])


RUNS = {
    "burn_cost": {"settings": {"layer_id": 1}, "outputs": {"headline": {"burn_cost": 0.12}}},
    "freq_sev": {"settings": {"ibner": False}, "outputs": {"headline": {"aic": 10.5}}},
}
CHARTS = {
    "claims.large_losses": {"columns": ["a"], "index": [0], "data": [[1]]},
    "dev.cdf": {"columns": ["b"], "index": [0, 1], "data": [[1.5], [1.2]]},
}
VIEW = {"diagnostics.triangle": {"value_type": "paid"}, "dev.curves": {"selected": ["POWER"]}}


class _DbCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()


class TestSchema(_DbCase):
    def test_new_tables_exist(self):
        conn = sqlite3.connect(self.path)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        self.assertLessEqual(
            {"pricing_model_runs", "pricing_chart_cache", "pricing_view_state", "pricing_notes"},
            names,
        )

    def test_pre_existing_db_without_new_tables_loads_empty_state(self):
        from app.db import (
            _connect,
            load_chart_cache,
            load_model_runs,
            load_notes,
            load_view_state,
        )

        vid = save_version(self.path, _empty(), "v1")
        with _connect(self.path) as conn:
            for table in ("pricing_model_runs", "pricing_chart_cache", "pricing_view_state",
                          "pricing_notes"):
                conn.execute(f"DROP TABLE {table}")
            conn.commit()
        init_db(self.path)  # migrates the old file in place
        self.assertEqual(load_notes(self.path, vid), {})
        self.assertEqual(load_model_runs(self.path, vid), {})
        self.assertEqual(load_chart_cache(self.path, vid), ({}, None))
        self.assertEqual(load_view_state(self.path, vid), {})


class TestSaveAndLoad(_DbCase):
    def test_round_trips_everything_saved_with_the_version(self):
        from app.db import load_chart_cache, load_model_runs, load_notes, load_view_state

        notes = [_note("burn_cost", "Used **Cape Cod**"), _note("freq_sev", "Poisson only")]
        vid = save_version(
            self.path, _empty(), "v1", model_runs=RUNS, charts=CHARTS, view_state=VIEW,
            notes=notes,
        )
        self.assertEqual(load_model_runs(self.path, vid), RUNS)
        charts, computed_at = load_chart_cache(self.path, vid)
        self.assertEqual(charts, CHARTS)
        self.assertIsNotNone(computed_at)
        self.assertEqual(load_view_state(self.path, vid), VIEW)
        self.assertEqual(load_notes(self.path, vid), {n.section_key: n for n in notes})

    def test_defaults_save_nothing_extra(self):
        from app.db import load_chart_cache, load_model_runs, load_notes, load_view_state

        vid = save_version(self.path, _empty(), "v1")
        self.assertEqual(load_model_runs(self.path, vid), {})
        self.assertEqual(load_chart_cache(self.path, vid), ({}, None))
        self.assertEqual(load_view_state(self.path, vid), {})
        self.assertEqual(load_notes(self.path, vid), {})

    def test_unencodable_payload_persists_nothing(self):
        from app.db import _connect

        with self.assertRaises(TypeError):
            save_version(self.path, _empty(), "v1", view_state={"k": {"bad": object()}})
        with _connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pricing_versions").fetchone()[0], 0)

    def test_corrupt_json_row_is_skipped_not_fatal(self):
        from app.db import _connect, load_chart_cache, load_model_runs, load_view_state

        vid = save_version(self.path, _empty(), "v1", model_runs=RUNS, charts=CHARTS,
                           view_state=VIEW)
        with _connect(self.path) as conn:
            conn.execute("UPDATE pricing_model_runs SET outputs_json = '{' "
                         "WHERE model_key = 'burn_cost'")
            conn.execute("UPDATE pricing_chart_cache SET data_json = 'nope' "
                         "WHERE chart_key = 'dev.cdf'")
            conn.execute("UPDATE pricing_view_state SET state_json = '[' "
                         "WHERE view_key = 'dev.curves'")
            conn.commit()
        self.assertEqual(set(load_model_runs(self.path, vid)), {"freq_sev"})
        self.assertEqual(set(load_chart_cache(self.path, vid)[0]), {"claims.large_losses"})
        self.assertEqual(set(load_view_state(self.path, vid)), {"diagnostics.triangle"})


class TestReplaceInPlace(_DbCase):
    def test_save_model_runs_chart_cache_and_view_state_replace(self):
        from app.db import (
            load_chart_cache,
            load_model_runs,
            load_view_state,
            save_chart_cache,
            save_model_runs,
            save_view_state,
        )

        vid = save_version(self.path, _empty(), "v1", model_runs=RUNS, charts=CHARTS,
                           view_state=VIEW)
        save_model_runs(self.path, vid, {"aggregate": {"settings": {"seed": 1}, "outputs": {}}})
        save_chart_cache(self.path, vid, {"fits.severity": {"data": []}})
        save_view_state(self.path, vid, {"only": {"x": 1}})
        self.assertEqual(set(load_model_runs(self.path, vid)), {"aggregate"})
        self.assertEqual(load_chart_cache(self.path, vid)[0], {"fits.severity": {"data": []}})
        self.assertEqual(load_view_state(self.path, vid), {"only": {"x": 1}})


class TestNotes(_DbCase):
    def test_append_keeps_history_and_latest_wins(self):
        from app.db import append_notes, load_notes, notes_history

        vid = save_version(self.path, _empty(), "v1", notes=[_note("burn_cost", "first")])
        second = _note("burn_cost", "second", at="2026-11-10T11:00:00+00:00")
        append_notes(self.path, vid, [second])
        self.assertEqual(load_notes(self.path, vid)["burn_cost"], second)
        self.assertEqual(
            [n.markdown for n in notes_history(self.path, vid, "burn_cost")], ["second", "first"]
        )

    def test_append_bumps_updated_at(self):
        from app.db import append_notes, list_versions

        vid = save_version(self.path, _empty(), "v1")
        before = list_versions(self.path)[0].updated_at
        append_notes(self.path, vid, [_note("aggregate", "x")])
        self.assertGreaterEqual(list_versions(self.path)[0].updated_at, before)
        self.assertTrue(list_versions(self.path)[0].has_notes)

    def test_append_nothing_is_a_no_op(self):
        from app.db import append_notes, notes_history

        vid = save_version(self.path, _empty(), "v1")
        append_notes(self.path, vid, [])
        self.assertEqual(notes_history(self.path, vid, "burn_cost"), [])


class TestCopyDeleteSummary(_DbCase):
    def test_copy_carries_runs_charts_view_and_full_note_history(self):
        from app.db import (
            append_notes,
            copy_version,
            load_chart_cache,
            load_model_runs,
            load_view_state,
            notes_history,
        )

        vid = save_version(self.path, _empty(), "v1", model_runs=RUNS, charts=CHARTS,
                           view_state=VIEW, notes=[_note("burn_cost", "first")])
        append_notes(self.path, vid, [_note("burn_cost", "second", "2026-11-10T12:00:00+00:00")])
        new_id = copy_version(self.path, vid, "copy")
        self.assertEqual(load_model_runs(self.path, new_id), RUNS)
        self.assertEqual(load_chart_cache(self.path, new_id)[0], CHARTS)
        self.assertEqual(load_view_state(self.path, new_id), VIEW)
        self.assertEqual(notes_history(self.path, new_id, "burn_cost"),
                         notes_history(self.path, vid, "burn_cost"))

    def test_delete_cascades_new_tables(self):
        from app.db import _connect, delete_version

        vid = save_version(self.path, _empty(), "v1", model_runs=RUNS, charts=CHARTS,
                           view_state=VIEW, notes=[_note("burn_cost", "x")])
        delete_version(self.path, vid)
        with _connect(self.path) as conn:
            for table in ("pricing_model_runs", "pricing_chart_cache", "pricing_view_state",
                          "pricing_notes"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_summary_reports_notes_and_models_run(self):
        from app.db import list_versions

        save_version(self.path, _empty(), "plain")
        save_version(self.path, _empty(), "rich", model_runs=RUNS, notes=[_note("burn_cost", "x")])
        by_label = {s.label: s for s in list_versions(self.path)}
        self.assertFalse(by_label["plain"].has_notes)
        self.assertEqual(by_label["plain"].models_run, [])
        self.assertTrue(by_label["rich"].has_notes)
        self.assertEqual(by_label["rich"].models_run, ["burn_cost", "freq_sev"])


class TestDiff(_DbCase):
    def test_reports_changed_notes_and_model_headlines(self):
        from app.db import diff_versions

        old_runs = {"burn_cost": {"settings": {}, "outputs": {"headline": {"burn_cost": 0.10}}}}
        new_runs = {
            "burn_cost": {"settings": {}, "outputs": {"headline": {"burn_cost": 0.12}}},
            "aggregate": {"settings": {}, "outputs": {"headline": {"premium": 5.0}}},
        }
        v1 = save_version(self.path, _empty(), "v1", model_runs=old_runs,
                          notes=[_note("burn_cost", "a"), _note("freq_sev", "same")])
        v2 = save_version(self.path, _empty(), "v2", model_runs=new_runs,
                          notes=[_note("burn_cost", "b"), _note("freq_sev", "same"),
                                 _note("aggregate", "new")])
        diff = diff_versions(self.path, v1, v2)
        self.assertEqual(diff.notes_changed, ["aggregate", "burn_cost"])
        changes = {(c.model_key, c.metric): (c.old_value, c.new_value)
                   for c in diff.model_output_changes}
        self.assertEqual(changes, {("burn_cost", "burn_cost"): (0.10, 0.12),
                                   ("aggregate", "premium"): (None, 5.0)})


if __name__ == "__main__":
    unittest.main()
