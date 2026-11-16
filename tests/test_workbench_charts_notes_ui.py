"""Panel pages: rating models tab, notes editors, frozen charts, refresh and recompute.

Every page that touches the DB is pointed at a temp file.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
import panel as pn

from app.db import init_db, load_model_runs, load_notes, load_view_state, notes_history
from app.models_service import MODEL_KEYS, MODEL_TITLES
from app.pages import model_library
from app.pages import results as results_page
from app.pages.diagnostics import build_diagnostics_page
from app.pages.models import build_models_page
from app.state import WorkbenchState
from tests.test_app_models_service import _rich_model_data

PAGES = ("compare", "diagnostics", "model_library", "models", "results")


def _find(page, cls_name, name=None):
    stack = [page]
    while stack:
        obj = stack.pop()
        if type(obj).__name__ == cls_name and (name is None or getattr(obj, "name", None) == name):
            return obj
        if hasattr(obj, "objects"):
            stack.extend(obj.objects)
    raise AssertionError(f"{cls_name} {name!r} not found")


def _state() -> WorkbenchState:
    data = _rich_model_data()
    state = WorkbenchState(
        contract_metadata=data.ri_contract.contract_meta_data,
        layers=list(data.ri_contract.layers),
    )
    state.set_loaded_data(claims=data.claims, exposures=data.exposures)
    return state


class _UiCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "wb.db"
        init_db(self.db)
        for target in PAGES:
            patcher = mock.patch(f"app.pages.{target}.DB_PATH", self.db)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run_models(self, state, keys=("burn_cost", "aggregate")):
        state.settings_for("aggregate").update(n_simulations=300, random_seed=3)
        page = build_models_page(state)
        for key in keys:
            title = {"burn_cost": "Run burn cost", "freq_sev": "Run frequency / severity",
                     "exposure": "Run exposure rating", "aggregate": "Run aggregate / simulation"}
            _find(page, "Button", title[key]).clicks += 1
        return page

    def _priced_and_saved(self, label="v1"):
        state = _state()
        results = results_page.build_results_page(state)
        _find(results, "Button", "Recalculate now").clicks += 1
        self._run_models(state)
        state.set_view("claims.triangle", value_type="paid")
        state.notes["burn_cost"] = "Chain ladder on volume-weighted factors."
        _find(results, "TextInput", "Version label").value = label
        _find(results, "Button", "Save Version").clicks += 1
        self.assertIsNotNone(state.loaded_version_id)
        return state


class TestModelsTab(_UiCase):
    def test_running_every_model_records_outputs_and_calls_on_run(self):
        state = _state()
        calls = []
        page = build_models_page(state, on_run=lambda: calls.append(1))
        self.assertEqual(len(page), 4)
        for title in ("Run burn cost", "Run frequency / severity", "Run exposure rating"):
            _find(page, "Button", title).clicks += 1
        self.assertEqual(set(state.model_outputs), set(MODEL_KEYS))  # all kept current
        self.assertEqual(len(calls), 3)
        self.assertTrue(state.model_outputs["exposure"].headline)

    def test_form_values_and_year_table_feed_the_settings(self):
        state = _state()
        page = build_models_page(state)
        _find(page, "FloatInput", "Tail factor").value = 1.15
        table = _find(page, "Tabulator", "Per-year settings")
        df = table.value.copy()
        df.loc[df["modelling_year"] == 2019, "weight"] = 0.0
        table.value = df
        _find(page, "Button", "Run burn cost").clicks += 1
        settings = state.settings_for("burn_cost")
        self.assertEqual(settings["tail_factor"], 1.15)
        self.assertEqual(settings["weights"], {"2019": 0.0})
        by_year = state.model_outputs["burn_cost"].frames["by_year"].set_index("modelling_year")
        self.assertEqual(by_year.loc[2019, "weight"], 0.0)

    def test_not_ready_shows_error_and_runs_nothing(self):
        page = build_models_page(WorkbenchState())
        _find(page, "Button", "Run burn cost").clicks += 1
        danger = [a for a in page[0].select(pn.pane.Alert) if a.alert_type == "danger"]
        self.assertEqual(len(danger), 1)
        self.assertIn("Load claims", danger[0].object)


class TestSaveLoadRestoresView(_UiCase):
    def test_save_stores_runs_charts_views_and_notes(self):
        state = self._priced_and_saved()
        vid = state.loaded_version_id
        self.assertEqual(set(load_model_runs(self.db, vid)), set(MODEL_KEYS))
        self.assertEqual(load_view_state(self.db, vid)["claims.triangle"], {"value_type": "paid"})
        self.assertEqual(load_notes(self.db, vid)["burn_cost"].markdown,
                         "Chain ladder on volume-weighted factors.")
        self.assertEqual(state.changed_note_sections(), [])

    def test_save_right_after_an_input_change_saves_current_runs(self):
        # Spec 5.3: an input change recalculates every model, so nothing blocks the save.
        state = self._priced_and_saved()
        state.settings_for("burn_cost")["tail_factor"] = 1.3
        state.mark_inputs_changed()
        vid = results_page._save_current(state, "v2")
        self.assertIsInstance(vid, int)
        self.assertEqual(load_model_runs(self.db, vid)["burn_cost"]["outputs"]["headline"],
                         state.model_outputs["burn_cost"].headline)

    def test_loading_into_a_fresh_session_shows_the_saved_charts_and_widgets(self):
        saved = self._priced_and_saved()
        saved_frames = saved.chart_bundle().frames
        fresh = WorkbenchState()
        model_library._load_into_state(fresh, saved.loaded_version_id)
        self.assertEqual(fresh.chart_bundle().source, f"version:{saved.loaded_version_id}")
        for key, frame in saved_frames.items():
            with self.subTest(chart=key):
                pd.testing.assert_frame_equal(
                    fresh.chart_bundle().frames[key], frame, check_dtype=False
                )
        page = build_diagnostics_page(fresh)
        self.assertEqual(_find(page, "RadioButtonGroup").value, "paid")
        badge = page[0][0].object
        self.assertIn(f"Saved charts from version #{saved.loaded_version_id}", badge)
        editor = _find(page, "TextAreaInput", "Development & projection notes (Markdown)")
        self.assertEqual(editor.value, "")
        models = build_models_page(fresh)
        self.assertEqual(_find(models, "Button", "Run burn cost").name, "Run burn cost")
        notes = _find(models, "TextAreaInput", "Burn cost notes (Markdown)")
        self.assertEqual(notes.value, "Chain ladder on volume-weighted factors.")


class TestDiagnosticsRefreshRecompute(_UiCase):
    def _loaded(self):
        saved = self._priced_and_saved()
        state = WorkbenchState()
        model_library._load_into_state(state, saved.loaded_version_id)
        return state

    def test_widget_change_is_kept_in_view_state(self):
        state = self._loaded()
        page = build_diagnostics_page(state)
        _find(page, "RadioButtonGroup").value = "incurred"
        self.assertEqual(state.get_view("claims.triangle", "value_type", None), "incurred")

    def test_refresh_restores_saved_view_and_notes(self):
        state = self._loaded()
        refreshed = []
        page = build_diagnostics_page(state, on_refresh=lambda: refreshed.append(1))
        _find(page, "RadioButtonGroup").value = "incurred"
        _find(page, "Button", "Refresh from database").clicks += 1
        self.assertEqual(state.get_view("claims.triangle", "value_type", None), "paid")
        self.assertEqual(refreshed, [1])
        self.assertEqual(_find(page, "RadioButtonGroup").value, "paid")  # re-rendered body

    def test_refresh_with_unsaved_notes_asks_first(self):
        state = self._loaded()
        page = build_diagnostics_page(state)
        state.notes["burn_cost"] = "unsaved"
        _find(page, "Button", "Refresh from database").clicks += 1
        self.assertEqual(state.notes["burn_cost"], "unsaved")
        confirm = _find(page, "Button", "Yes, discard")
        confirm.clicks += 1
        self.assertEqual(state.notes["burn_cost"], "Chain ladder on volume-weighted factors.")

    def test_recompute_unchanged_version_reports_identical(self):
        state = self._loaded()
        page = build_diagnostics_page(state)
        _find(page, "Button", "Recompute from saved inputs").clicks += 1
        alerts = [a for a in page.select(pn.pane.Alert) if a.visible and a.object]
        self.assertTrue(any("identical to the saved charts" in a.object for a in alerts))
        self.assertFalse(_find(page, "Button", "Update saved charts").visible)


class TestExport(_UiCase):
    def test_export_has_model_headlines_and_notes_sheets(self):
        import openpyxl

        state = _state()
        results = results_page.build_results_page(state)
        _find(results, "Button", "Recalculate now").clicks += 1
        self._run_models(state, keys=("burn_cost",))
        state.notes["burn_cost"] = "unsaved commentary"
        buffer = _find(results, "FileDownload").callback()
        book = openpyxl.load_workbook(buffer)
        self.assertIn("ModelHeadlines", book.sheetnames)
        models = {row[0] for row in book["ModelHeadlines"].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(models, {MODEL_TITLES[k] for k in MODEL_KEYS})
        notes = list(book["Notes"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(notes, [("burn_cost", "unsaved commentary", "(unsaved)", None)])

class TestNotesEditor(_UiCase):
    def test_save_notes_to_loaded_version_appends_a_revision(self):
        state = self._priced_and_saved()
        vid = state.loaded_version_id
        models = build_models_page(state)
        editor = _find(models, "TextAreaInput", "Burn cost notes (Markdown)")
        editor.value = "Revised: Cape Cod for the immature years."
        cards = [c for c in models.select(pn.Card) if c.title == "Notes — Burn cost"]
        _find(cards[0], "Button", "Save notes to version").clicks += 1
        history = notes_history(self.db, vid, "burn_cost")
        self.assertEqual([n.markdown for n in history],
                         ["Revised: Cape Cod for the immature years.",
                          "Chain ladder on volume-weighted factors."])
        self.assertEqual(state.changed_note_sections(), [])

    def test_editing_a_note_never_marks_results_stale(self):
        state = self._priced_and_saved()
        models = build_models_page(state)
        count = state.calc.refresh_count
        _find(models, "TextAreaInput", "Aggregate / simulation notes (Markdown)").value = "x"
        self.assertEqual(state.calc.refresh_count, count)  # commentary is not an input
        self.assertEqual(state.stale_models, set())


if __name__ == "__main__":
    unittest.main()
