"""UI flows for the rating-models / saved-charts / notes work not covered elsewhere.

Recompute write-back, chart widgets, Recalculate, Saved Models and Compare pages,
notes-editor details and the tab rebuild wiring for tabs 6 and 7. Uses the
temp-DB fixture from test_workbench_charts_notes_ui.
"""

import unittest
from unittest import mock

import panel as pn

from app.db import (
    ModelSnapshot,
    _connect,
    append_notes,
    load_model_runs,
    save_model_runs,
    save_version,
)
from app.notes import NoteRecord
from app.pages import model_library
from app.pages import results as results_page
from app.pages.compare import build_compare_page
from app.pages.diagnostics import build_diagnostics_page
from app.pages.models import build_models_page
from app.persistence import recompute_saved
from app.state import WorkbenchState
from tests.test_workbench_charts_notes_ui import _find, _state, _UiCase


def _visible_alerts(page):
    return [a for a in page.select(pn.pane.Alert) if a.visible and a.object]


def _card(page, title):
    return next(c for c in page.select(pn.Card) if c.title == title)


class TestDiagnosticsRecomputeWriteBack(_UiCase):
    def _loaded_with_changed_setting(self):
        saved = self._priced_and_saved()
        vid = saved.loaded_version_id
        runs = load_model_runs(self.db, vid)
        runs["burn_cost"]["settings"]["tail_factor"] = 1.4
        save_model_runs(self.db, vid, runs)
        state = WorkbenchState()
        model_library._load_into_state(state, vid)
        return state, vid

    def test_recompute_lists_diffs_and_update_writes_them_back(self):
        state, vid = self._loaded_with_changed_setting()
        refreshed = []
        page = build_diagnostics_page(state, on_refresh=lambda: refreshed.append(1))
        _find(page, "Button", "Recompute from saved inputs").clicks += 1
        update = _find(page, "Button", "Update saved charts")
        self.assertTrue(update.visible)
        diff_table = next(
            o for o in page.select(pn.pane.DataFrame) if "chart_key" in o.object.columns
        )
        self.assertIn("layer.burn_cost", set(diff_table.object["chart_key"]))
        self.assertTrue(any("would change" in a.object for a in _visible_alerts(page)))

        update.clicks += 1
        self.assertFalse(update.visible)
        self.assertEqual(refreshed, [1])
        self.assertEqual(recompute_saved(self.db, vid).diffs, [])
        self.assertEqual(state.settings_for("burn_cost")["tail_factor"], 1.4)
        self.assertEqual(state.frozen_bundle.source, f"version:{vid}")
        self.assertTrue(any("updated" in a.object for a in _visible_alerts(page)))

    def test_recompute_of_a_draft_version_reports_the_error(self):
        state = _state()
        state.loaded_version_id = save_version(self.db, ModelSnapshot(None, None, None, []), "d")
        page = build_diagnostics_page(state)
        _find(page, "Button", "Recompute from saved inputs").clicks += 1
        danger = [a for a in _visible_alerts(page) if a.alert_type == "danger"]
        self.assertTrue(danger)
        self.assertIn("no complete", danger[0].object)

    def test_cancel_keeps_unsaved_notes(self):
        saved = self._priced_and_saved()
        state = WorkbenchState()
        model_library._load_into_state(state, saved.loaded_version_id)
        page = build_diagnostics_page(state)
        state.notes["burn_cost"] = "unsaved"
        _find(page, "Button", "Refresh from database").clicks += 1
        confirm = _find(page, "Button", "Yes, discard")
        _find(page, "Button", "Cancel").clicks += 1
        self.assertEqual(state.notes["burn_cost"], "unsaved")
        row = next(r for r in page.select(pn.Row) if confirm in r.objects)
        self.assertFalse(row.visible)

    def test_buttons_hidden_and_badge_live_without_a_loaded_version(self):
        page = build_diagnostics_page(_state())
        self.assertFalse(_find(page, "Button", "Refresh from database").visible)
        self.assertFalse(_find(page, "Button", "Recompute from saved inputs").visible)
        self.assertIn("Live charts", page[0][0].object)

    def test_card_collapse_is_kept_in_view_state(self):
        state = _state()
        page = build_diagnostics_page(state)
        _card(page, "Fits & simulation").collapsed = True
        self.assertTrue(state.get_view("diagnostics", "collapsed.fits", False))
        self.assertTrue(_card(build_diagnostics_page(state), "Fits & simulation").collapsed)


class TestChartWidgets(_UiCase):
    def _page(self):
        state = _state()
        results = results_page.build_results_page(state)
        _find(results, "Button", "Recalculate now").clicks += 1
        self._run_models(state, keys=("burn_cost", "aggregate"))
        return state, build_diagnostics_page(state)

    def test_each_widget_persists_its_value_and_redraws(self):
        state, page = self._page()
        cases = [
            ("IntSlider", "Largest losses shown", 40, ("claims", "top_n")),
            ("IntSlider", "Histogram bins", 12, ("claims", "bins")),
            ("Checkbox", "Log claim size", False, ("claims", "log_x")),
            ("MultiChoice", "Fitted curves shown", ["POWER"], ("development", "curves")),
            ("Select", "Layer", "XL 2", ("layer", "layer")),
            ("Select", "Simulated layer", 2, ("fits", "sim_layer")),
        ]
        for cls, name, value, (view, key) in cases:
            with self.subTest(widget=name):
                before = [p.object for p in page.select(pn.pane.HoloViews)]
                _find(page, cls, name).value = value
                self.assertEqual(state.get_view(view, key, None), value)
                after = [p.object for p in page.select(pn.pane.HoloViews)]
                self.assertTrue(any(a is not b for a, b in zip(before, after, strict=True)))

    def test_saved_widget_values_seed_the_widgets(self):
        state, _page = self._page()
        state.set_view("claims", top_n=35, bins=9, log_x=False)
        state.set_view("layer", layer="XL 2")
        state.set_view("fits", sim_layer=2)
        page = build_diagnostics_page(state)
        self.assertEqual(_find(page, "IntSlider", "Largest losses shown").value, 35)
        self.assertEqual(_find(page, "IntSlider", "Histogram bins").value, 9)
        self.assertFalse(_find(page, "Checkbox", "Log claim size").value)
        self.assertEqual(_find(page, "Select", "Layer").value, "XL 2")
        self.assertEqual(_find(page, "Select", "Simulated layer").value, 2)

    def test_stale_saved_choice_falls_back_to_a_valid_option(self):
        state, _page = self._page()
        state.set_view("layer", layer="Gone layer")
        state.set_view("fits", sim_layer=99)
        page = build_diagnostics_page(state)
        self.assertEqual(_find(page, "Select", "Layer").value, "All layers")
        self.assertEqual(_find(page, "Select", "Simulated layer").value, 1)


class TestResultsPageModels(_UiCase):
    def test_save_click_never_refuses_or_waits(self):
        # Saving never waits for (or refuses over) a simulation still updating: the version
        # is saved at once and its simulated results follow (tests/test_nonblocking.py).
        state = self._priced_and_saved()
        results = results_page.build_results_page(state)
        with mock.patch.object(state.calc, "stale_models", return_value={"aggregate"}), \
                mock.patch.object(state.calc, "settle", side_effect=AssertionError("waited")):
            _find(results, "Button", "Save Version").clicks += 1
        alerts = [a.object for a in results.select(pn.pane.Alert)]
        self.assertTrue(any(text.startswith("Saved version #") for text in alerts), alerts)

    def test_run_pricing_records_the_experience_model(self):
        state = _state()
        results = results_page.build_results_page(state)
        _find(results, "Button", "Recalculate now").clicks += 1
        self.assertIn("experience", state.model_outputs)
        self.assertIn("total_ceded_incurred", state.model_outputs["experience"].headline)

    def test_recalculate_reruns_saved_models_and_refreezes_charts(self):
        saved = self._priced_and_saved()
        vid = saved.loaded_version_id
        runs = load_model_runs(self.db, vid)
        runs["burn_cost"]["settings"]["tail_factor"] = 1.5
        save_model_runs(self.db, vid, runs)
        state = WorkbenchState()
        model_library._load_into_state(state, vid)
        old_headline = dict(state.model_outputs["burn_cost"].headline)
        results = results_page.build_results_page(state)
        _find(results, "Button", "Recalculate saved version").clicks += 1
        self.assertNotEqual(state.model_outputs["burn_cost"].headline, old_headline)
        self.assertEqual(
            load_model_runs(self.db, vid)["burn_cost"]["outputs"]["headline"],
            state.model_outputs["burn_cost"].headline,
        )
        self.assertEqual(state.frozen_bundle.source, f"version:{vid}")
        self.assertEqual(recompute_saved(self.db, vid).diffs, [])


class TestModelLibraryPage(_UiCase):
    def test_catalog_shows_models_run_and_notes(self):
        self._priced_and_saved()
        page = model_library.build_model_library_page(WorkbenchState(), on_load=lambda: None)
        catalog = _find(page, "Tabulator", "Saved versions").value
        # Every model is kept current, so every model's run is saved (spec 5.3).
        self.assertEqual(catalog.loc[0, "models"],
                         "aggregate, burn_cost, experience, exposure, freq_sev")
        self.assertTrue(catalog.loc[0, "notes"])

    def test_load_button_restores_presentation(self):
        saved = self._priced_and_saved()
        state = WorkbenchState()
        loads = []
        page = model_library.build_model_library_page(state, on_load=lambda: loads.append(1))
        _find(page, "Select", "Version").value = saved.loaded_version_id
        _find(page, "Button", "Load").clicks += 1
        self.assertEqual(loads, [1])
        self.assertIsNotNone(state.frozen_bundle)
        self.assertEqual(state.notes, saved.notes)

    def test_load_with_unreadable_saved_piece_warns(self):
        saved = self._priced_and_saved()
        with _connect(self.db) as conn:
            conn.execute(
                "UPDATE pricing_chart_cache SET data_json = ? WHERE chart_key = ?",
                ('{"x": 1}', "claims.detail"),
            )
            conn.commit()
        state = WorkbenchState()
        page = model_library.build_model_library_page(state, on_load=lambda: None)
        _find(page, "Select", "Version").value = saved.loaded_version_id
        _find(page, "Button", "Load").clicks += 1
        warnings = [
            a for a in page.select(pn.pane.Alert)
            if a.alert_type == "warning" and "could not be read" in a.object
        ]
        self.assertTrue(warnings)
        self.assertNotIn("claims.detail", state.frozen_bundle.frames)

    def test_deleting_the_last_remaining_version_does_not_crash(self):
        """Regression: with no options left the Select kept the deleted id."""
        vid = save_version(self.db, ModelSnapshot(None, None, None, []), "only")
        page = model_library.build_model_library_page(WorkbenchState(), on_load=lambda: None)
        select = _find(page, "Select", "Version")
        select.value = vid
        _find(page, "Button", "Delete").clicks += 1
        self.assertIsNone(select.value)
        self.assertTrue(_find(page, "Tabulator", "Edit log").value.empty)

    def test_deleting_the_loaded_version_drops_its_frozen_charts(self):
        saved = self._priced_and_saved()
        state = WorkbenchState()
        model_library._load_into_state(state, saved.loaded_version_id)
        page = model_library.build_model_library_page(state, on_load=lambda: None)
        _find(page, "Select", "Version").value = saved.loaded_version_id
        _find(page, "Button", "Delete").clicks += 1
        self.assertIsNone(state.loaded_version_id)
        self.assertIsNone(state.frozen_bundle)
        self.assertEqual(state.notes_baseline, {})
        self.assertEqual(state.chart_bundle().source, "live")


class TestComparePage(_UiCase):
    def test_shows_model_headline_changes_and_changed_notes(self):
        first = self._priced_and_saved("v1")
        second = self._priced_and_saved("v2")
        runs = load_model_runs(self.db, second.loaded_version_id)
        runs["burn_cost"]["outputs"]["headline"]["weighted_burn_cost"] = 9.9
        save_model_runs(self.db, second.loaded_version_id, runs)
        append_notes(self.db, second.loaded_version_id,
                     [NoteRecord.now("aggregate", "Seed changed")])
        page = build_compare_page(WorkbenchState())
        _find(page, "MultiChoice").value = [first.loaded_version_id, second.loaded_version_id]
        _find(page, "Button", "Compare").clicks += 1
        changes = _find(page, "Tabulator", "Model headline changes").value
        row = changes[
            (changes["model_key"] == "burn_cost") & (changes["metric"] == "weighted_burn_cost")
        ]
        self.assertEqual(row["new_value"].iloc[0], 9.9)
        summary = next(m for m in page.select(pn.pane.Markdown) if "Claims:" in str(m.object))
        self.assertIn("**Notes changed:** Aggregate / simulation", summary.object)


class TestNotesEditorDetails(_UiCase):
    def test_save_button_only_when_a_version_is_loaded(self):
        card = _card(build_models_page(_state()), "Notes — Burn cost")
        self.assertFalse(_find(card, "Button", "Save notes to version").visible)
        self.assertIn("Not saved yet.", [m.object for m in card.select(pn.pane.Markdown)])

    def test_nothing_to_save_and_history_lists_earlier_revisions(self):
        state = self._priced_and_saved()
        card = _card(build_models_page(state), "Notes — Burn cost")
        save = _find(card, "Button", "Save notes to version")
        save.clicks += 1
        self.assertIn("*Nothing to save.*", [m.object for m in card.select(pn.pane.Markdown)])
        _find(card, "TextAreaInput").value = "Second thoughts"
        save.clicks += 1
        history = _card(card, "Earlier revisions")
        rendered = " ".join(m.object for m in history.select(pn.pane.Markdown))
        self.assertIn("Chain ladder on volume-weighted factors.", rendered)
        self.assertNotIn("Second thoughts", rendered)  # the newest is in the editor

    def test_typing_updates_preview_with_html_escaped(self):
        card = _card(build_models_page(_state()), "Notes — Exposure rating")
        _find(card, "TextAreaInput").value_input = "**MBBEFD** <b>c=3</b>"
        texts = [m.object for m in card.select(pn.pane.Markdown)]
        self.assertIn("**MBBEFD** &lt;b>c=3&lt;/b>", texts)

    def test_unsaved_marker_shown_after_edit(self):
        state = self._priced_and_saved()
        card = _card(build_models_page(state), "Notes — Burn cost")
        _find(card, "TextAreaInput").value = "edited"
        self.assertIn("*Unsaved changes.*", [m.object for m in card.select(pn.pane.Markdown)])
        self.assertEqual(state.notes["burn_cost"], "edited")


class TestTabWiringForNewTabs(_UiCase):
    def _tabs(self):
        from app.main import build_tabs

        state = _state()
        return state, build_tabs(state)

    def test_model_run_rebuilds_diagnostics_but_not_models_tab(self):
        _state_, tabs = self._tabs()
        before = list(tabs)
        _find(before[6], "Button", "Run exposure rating").clicks += 1
        after = list(tabs)
        self.assertIsNot(after[5], before[5])
        self.assertIs(after[6], before[6])

    def test_diagnostics_refresh_rebuilds_results_and_models_not_itself(self):
        state, tabs = self._tabs()
        _find(tabs[2], "Button", "Recalculate now").clicks += 1
        _find(tabs[2], "TextInput", "Version label").value = "v"
        _find(tabs[2], "Button", "Save Version").clicks += 1
        _find(tabs[3], "Select", "Version").value = state.loaded_version_id
        _find(tabs[3], "Button", "Load").clicks += 1
        before = list(tabs)
        _find(before[5], "Button", "Refresh from database").clicks += 1
        after = list(tabs)
        self.assertIsNot(after[2], before[2])
        self.assertIsNot(after[6], before[6])
        self.assertIs(after[5], before[5])

    def test_input_edit_rebuilds_models_tab_with_recalculated_outputs(self):
        # Spec 5.3 replaced the "inputs changed" banner: the edit recalculates the models.
        from tests.tabulator_edit import browser_edit

        state, tabs = self._tabs()
        _find(tabs[6], "Button", "Run burn cost").clicks += 1
        before_tab, before_output = tabs[6], state.model_outputs["burn_cost"]
        browser_edit(_find(tabs[0], "Tabulator", "Claims data"), 1, "cumulative_paid", 2.0)
        self.assertEqual(state.stale_models, set())
        self.assertIsNot(tabs[6], before_tab)
        self.assertIsNot(state.model_outputs["burn_cost"], before_output)
        banners = [a for a in tabs[6].select(pn.pane.Alert) if "Inputs changed" in a.object]
        self.assertFalse(banners)


if __name__ == "__main__":
    unittest.main()
