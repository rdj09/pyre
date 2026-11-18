"""Workbench pages with a project open: every accepted change is committed to project.db
before the UI state changes; project bar (picker, Undo/Redo), Changes tab, versions."""

import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
import panel as pn

from app import db
from app.audit import apply_claims_edit
from app.frames import claims_to_frame
from app.main import TAB_TITLES, build_tabs, build_workbench
from app.pages.changes import build_changes_page
from app.pages.compare import build_compare_page
from app.pages.contract_config import build_contract_config_page
from app.pages.data_loading import build_data_loading_page
from app.pages.model_library import build_model_library_page
from app.pages.models import build_models_page
from app.pages.project import build_project_bar, open_startup_project
from app.pages.results import build_results_page
from app.persistence import save_project_version
from app.project import recent
from app.project.session import ProjectSession
from app.project.store import LOCK_NAME, ProjectError, ProjectStore
from app.service import PricingResults, build_layer, parse_claims_csv
from app.state import WorkbenchState
from tests.tabulator_edit import browser_edit
from tests.test_workbench_charts_notes_ui import PAGES, _find

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
REPO = Path(__file__).resolve().parent.parent


def _buttons(page, name):
    return next(b for b in page.select(pn.widgets.Button) if b.name == name)


def _contract_form(page, cedent="Acme"):
    _find(page, "TextInput", "Cedent").value = cedent
    _find(page, "Button", "Save contract metadata").clicks += 1


class _ProjectCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = mock.patch.dict(os.environ, {
            recent.CONFIG_ENV: str(self.tmp / "config"),
            recent.PROJECTS_ENV: str(self.tmp / "projects"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.legacy = self.tmp / "wb.db"
        db.init_db(self.legacy)
        for target in PAGES:
            patcher = mock.patch(f"app.pages.{target}.DB_PATH", self.legacy)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = WorkbenchState()
        self.state.open_project(ProjectSession.create(self.tmp / "ui", "UI"))
        self.addCleanup(self.state.close_project)

    @property
    def store(self):
        return self.state.project.store

    def kinds(self):
        return [e.kind for e in self.store.events()]

    def _demo(self):
        page = build_data_loading_page(self.state)
        _find(page, "Button", "Load demo data").clicks += 1
        return page

    def _priceable(self):
        self._demo()
        contract = build_contract_config_page(self.state)
        _find(contract, "Button", "Add layer").clicks += 1
        _find(contract, "FloatInput", "Occurrence limit").value = 1_000_000.0
        _contract_form(contract)
        return contract


class TestDataPage(_ProjectCase):
    def test_demo_load_stores_two_originals(self):
        page = self._demo()
        self.assertEqual(self.kinds(), ["load_dataset", "load_dataset"])
        datasets = self.state.project.state.datasets
        self.assertIs(self.state.claims, datasets["claims"].obj())
        self.assertIs(self.state.original_claims, self.state.claims)
        self.assertEqual(datasets["claims"].source, "demo data")
        table = _find(page, "Tabulator", "Claims data")
        pd.testing.assert_frame_equal(table.value, claims_to_frame(self.state.claims))
        self.assertIsNot(table.value, self.state.claims_frame)

    def test_cell_edit_is_committed_before_the_state_changes(self):
        page = self._demo()
        seen = []
        real_commit = self.store.commit

        def spy(*args, **kwargs):
            seen.append(float(self.state.claims_frame.at[0, "cumulative_paid"]))
            result = real_commit(*args, **kwargs)
            seen.append(self.store.events()[-1].new_value)
            return result

        self.state.results = PricingResults(pd.DataFrame(), pd.DataFrame())
        with mock.patch.object(self.store, "commit", side_effect=spy):
            browser_edit(_find(page, "Tabulator", "Claims data"), 0, "cumulative_paid", 777.0)
        self.assertEqual(seen, [50_000.0, 777.0])  # stored while the UI still showed 50,000
        self.assertEqual(float(self.state.claims_frame.at[0, "cumulative_paid"]), 777.0)
        self.assertEqual([(r.entity, r.field) for r in self.state.edit_log],
                         [("claims", "cumulative_paid")])
        self.assertGreater(self.state.calc.refresh_count, 0)  # recalculated (R5)

    def test_a_commit_that_fails_leaves_the_ui_unchanged(self):
        page = self._demo()
        table = _find(page, "Tabulator", "Claims data")
        with mock.patch.object(self.store, "commit", side_effect=ProjectError("locked")):
            browser_edit(table, 0, "cumulative_paid", 777.0)
        alert = next(o for o in page if hasattr(o, "alert_type"))
        self.assertEqual(alert.alert_type, "danger")
        self.assertEqual(float(self.state.claims_frame.at[0, "cumulative_paid"]), 50_000.0)
        self.assertEqual(float(table.value.at[0, "cumulative_paid"]), 50_000.0)
        self.assertEqual(self.state.edit_log, [])

    def test_rejected_edit_stores_nothing(self):
        page = self._demo()
        before = len(self.store.events())
        browser_edit(_find(page, "Tabulator", "Exposures data"), 0, "limit", -1.0)
        self.assertEqual(len(self.store.events()), before)
        alert = next(o for o in page if hasattr(o, "alert_type"))
        self.assertIn("limit cannot be negative", alert.object)

    def test_revert_all_is_a_new_event_that_undo_takes_back(self):
        page = self._demo()
        browser_edit(_find(page, "Tabulator", "Claims data"), 0, "cumulative_paid", 1.0)
        _find(page, "Button", "Revert all edits").clicks += 1
        self.assertEqual(self.kinds()[-1], "revert_all")
        self.assertIs(self.state.claims, self.state.original_claims)
        self.assertFalse(self.state.has_edits())
        self.state.apply_project(lambda p: p.undo())
        self.assertEqual(float(self.state.claims_frame.at[0, "cumulative_paid"]), 1.0)

    def test_csv_upload_records_the_file_name(self):
        page = build_data_loading_page(self.state)
        upload = next(o for o in page.select(pn.widgets.FileInput) if o.name == "Claims CSV")
        upload.filename = "renewal.csv"
        upload.value = (DEMO / "claims_demo.csv").read_bytes()
        self.assertEqual(self.state.project.state.datasets["claims"].source, "upload: renewal.csv")


class TestContractPage(_ProjectCase):
    def test_setup_then_edits(self):
        contract = self._priceable()
        self.assertEqual(self.kinds()[-2:], ["load_dataset", "load_dataset"])  # layers, contract
        self.assertEqual(self.state.edit_log, [])
        self.assertEqual(self.state.contract_metadata.cedent_name, "Acme")
        browser_edit(_find(contract, "Tabulator", "Layers"), 0, "occurrence_limit", 2_000_000.0)
        self.assertEqual(self.kinds()[-1], "set")
        _contract_form(contract, cedent="Beta")
        self.assertEqual(self.store.events()[-1].field, "cedent_name")
        self.assertEqual(self.state.project.state.original_contract.cedent_name, "Acme")
        _find(contract, "Button", "Add layer").clicks += 1
        self.assertEqual(self.kinds()[-1], "add_layer")
        _find(contract, "Select", "Layer to remove").value = 1
        _find(contract, "Button", "Remove layer").clicks += 1
        self.assertEqual(self.kinds()[-1], "remove_layer")
        self.assertEqual([lyr.layer_id for lyr in self.state.layers], [2])
        self.assertEqual(len(_find(contract, "Tabulator", "Layers").value), 1)
        self.assertEqual(
            [r.field for r in self.state.edit_log],
            ["occurrence_limit", "cedent_name", "__added__", "__removed__"],
        )

    def test_remove_layer_without_a_project_follows_ruling_l(self):
        state = WorkbenchState(layers=[build_layer({"layer_id": 1, "layer_type": "QUOTA_SHARE"}),
                                       build_layer({"layer_id": 2, "layer_type": "QUOTA_SHARE"})])
        page = build_contract_config_page(state)
        _find(page, "Select", "Layer to remove").value = 2
        _find(page, "Button", "Remove layer").clicks += 1
        self.assertEqual([lyr.layer_id for lyr in state.layers], [1])
        self.assertEqual(state.edit_log, [])  # setup: not an edit
        browser_edit(_find(page, "Tabulator", "Layers"), 0, "cession", 0.5)
        state.layers.append(build_layer({"layer_id": 3, "layer_type": "QUOTA_SHARE"}))
        _find(page, "Select", "Layer to remove").options = {"1": 1, "3": 3}
        _find(page, "Select", "Layer to remove").value = 1
        _find(page, "Button", "Remove layer").clicks += 1
        self.assertEqual(state.edit_log[-1].field, "__removed__")
        state.revert_all_edits()
        self.assertEqual([lyr.layer_id for lyr in state.layers], [1])
        self.assertEqual(state.layers[0].cession, 1.0)


class TestProjectBar(_ProjectCase):
    def test_undo_and_redo_rebuild_every_tab(self):
        view = build_workbench(self.state)
        bar_row, tabs = view[0][0], view[1]
        undo, redo = _buttons(bar_row, "Undo"), _buttons(bar_row, "Redo")
        self.assertTrue(undo.disabled and redo.disabled)
        _find(tabs[0], "Button", "Load demo data").clicks += 1
        self.assertFalse(undo.disabled)  # refreshed after the tab's change
        before = list(tabs)
        undo.clicks += 1
        self.assertIsNone(self.state.exposures)
        self.assertTrue(all(a is not b for a, b in zip(before, list(tabs), strict=True)))
        self.assertFalse(redo.disabled)
        self.assertIn("load exposures", redo.description)
        redo.clicks += 1
        self.assertIsNotNone(self.state.exposures)
        self.assertEqual(list(tabs._names), TAB_TITLES)

    def test_status_text_names_the_project(self):
        bar = build_project_bar(self.state)
        texts = [m.object for m in bar.view.select(pn.pane.Markdown)]
        self.assertTrue(any("UI" in t and "edit(s) in effect" in t for t in texts))


class TestProjectPicker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = mock.patch.dict(os.environ, {
            recent.CONFIG_ENV: str(self.tmp / "config"),
            recent.PROJECTS_ENV: str(self.tmp / "projects"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.state = WorkbenchState()
        self.addCleanup(self.state.close_project)
        self.changes = []
        self.bar = build_project_bar(self.state, on_change=lambda: self.changes.append(1))

    def _alert(self):
        return next(a for a in self.bar.view.select(pn.pane.Alert))

    def test_no_project_open_says_so(self):
        texts = [m.object for m in self.bar.view.select(pn.pane.Markdown)]
        self.assertTrue(any("No project open" in t for t in texts))
        self.assertTrue(_buttons(self.bar.view, "Undo").disabled)

    def test_create_open_and_recent(self):
        _find(self.bar.view, "TextInput", "New project name").value = "Acme 2027"
        _find(self.bar.view, "Button", "Create project").clicks += 1
        path = self.tmp / "projects" / "Acme 2027.freyja"
        self.assertEqual(self.state.project.path, path.resolve())
        self.assertEqual(self.changes, [1])
        self.assertEqual(recent.recent_projects(), [path.resolve()])
        self.state.project.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo")
        self.state.close_project()
        _find(self.bar.view, "TextInput", "Project folder (.freyja)").value = str(path)
        _find(self.bar.view, "Button", "Open project").clicks += 1
        self.assertIsNotNone(self.state.claims)
        self.state.close_project()
        self.bar.refresh()
        recent_select = _find(self.bar.view, "Select", "Recent projects")
        self.assertEqual(list(recent_select.options), [str(path.resolve())])
        recent_select.value = str(path.resolve())
        _find(self.bar.view, "Button", "Open recent").clicks += 1
        self.assertEqual(self.state.project.name, "Acme 2027")

    def test_errors_are_shown_not_raised(self):
        _find(self.bar.view, "TextInput", "Project folder (.freyja)").value = str(self.tmp)
        _find(self.bar.view, "Button", "Open project").clicks += 1
        self.assertEqual(self._alert().alert_type, "danger")
        _find(self.bar.view, "TextInput", "New project name").value = "x"
        _find(self.bar.view, "TextInput", "In folder").value = str(REPO / "data")
        _find(self.bar.view, "Button", "Create project").clicks += 1
        self.assertIn("code repository", self._alert().object)
        self.assertIsNone(self.state.project)

    def test_second_open_warns(self):
        first = ProjectSession.create(self.tmp / "shared")
        self.addCleanup(first.close)
        _find(self.bar.view, "TextInput", "Project folder (.freyja)").value = str(first.path)
        _find(self.bar.view, "Button", "Open project").clicks += 1
        self.assertIn("already open", self._alert().object)
        self.assertEqual(self._alert().alert_type, "warning")

    def _foreign(self, name="away"):
        session = ProjectSession.create(self.tmp / name)
        session.close()
        (session.path / LOCK_NAME).write_text(json.dumps(
            {"pid": 1, "host": "laptop-7", "user": "carol", "opened_at": "2026-11-17T08:05:00Z"}))
        return session.path

    def test_a_project_open_on_another_computer_is_refused_until_open_anyway(self):
        path = self._foreign()
        anyway = _find(self.bar.view, "Button", "Open anyway")
        self.assertFalse(anyway.visible)
        _find(self.bar.view, "TextInput", "Project folder (.freyja)").value = str(path)
        _find(self.bar.view, "Button", "Open project").clicks += 1
        self.assertIsNone(self.state.project)
        for text in ("laptop-7", "carol", "2026-11-17 08:05 UTC"):
            self.assertIn(text, self._alert().object)
        self.assertEqual(self._alert().alert_type, "warning")
        self.assertTrue(anyway.visible)
        anyway.clicks += 1
        self.assertEqual(self.state.project.path, path)
        self.assertIn("anyway", self._alert().object)  # opened, with the warning shown
        self.assertFalse(anyway.visible)
        self.assertEqual(json.loads((path / LOCK_NAME).read_text())["host"],
                         socket.gethostname())

    def test_startup_offers_open_anyway_for_a_foreign_lock(self):
        path = self._foreign()
        recent.remember(path)
        state = WorkbenchState()
        self.addCleanup(state.close_project)
        message = open_startup_project(state)
        self.assertIsNone(state.project)
        self.assertIn("laptop-7", message)
        bar = build_project_bar(state, startup_message=message)
        anyway = _find(bar.view, "Button", "Open anyway")
        self.assertTrue(anyway.visible)
        anyway.clicks += 1
        self.assertEqual(state.project.path, path)
        # the desktop launcher's --force: the startup open itself forces
        state.close_project()
        (path / LOCK_NAME).write_text(json.dumps({"pid": 1, "host": "laptop-7"}))
        other = WorkbenchState()
        self.addCleanup(other.close_project)
        self.assertIn("anyway", open_startup_project(other, force_path=path))
        self.assertEqual(other.project.path, path)

    def test_import_legacy_database(self):
        legacy = self.tmp / "workbench.db"
        db.init_db(legacy)
        frame, claims, rec = apply_claims_edit(
            claims_to_frame(parse_claims_csv(DEMO / "claims_demo.csv")), 0, "cumulative_paid", 5.0
        )
        db.save_version(legacy, db.ModelSnapshot(claims, None, None, []), "legacy v1",
                        original=db.ModelSnapshot(parse_claims_csv(DEMO / "claims_demo.csv"),
                                                  None, None, []), edit_log=[rec])
        _find(self.bar.view, "TextInput", "Legacy database").value = str(legacy)
        _find(self.bar.view, "TextInput", "Imported project name").value = "From legacy"
        _find(self.bar.view, "Button", "Import legacy database").clicks += 1
        self.assertEqual(self.state.project.name, "From legacy")
        self.assertIn("Imported 1 version", self._alert().object)
        self.assertEqual(float(self.state.claims_frame.at[0, "cumulative_paid"]), 5.0)
        self.assertEqual([v.label for v in self.state.project.store.list_versions()],
                         ["legacy v1"])

    def test_startup_reopens_the_most_recent_project(self):
        self.assertIsNone(open_startup_project(self.state))
        self.assertIsNone(self.state.project)
        session = ProjectSession.create(self.tmp / "last")
        session.close()
        recent.remember(session.path)
        self.assertIsNone(open_startup_project(self.state))
        self.assertEqual(self.state.project.path, session.path)


class TestChangesPage(_ProjectCase):
    def test_rows_history_and_revert_selected(self):
        page = self._demo()
        table = _find(page, "Tabulator", "Claims data")
        browser_edit(table, 0, "cumulative_paid", 1.0)
        browser_edit(_find(page, "Tabulator", "Claims data"), 0, "cumulative_paid", 2.0)
        browser_edit(_find(page, "Tabulator", "Claims data"), 2, "status", "Closed")
        calls = []
        changes = build_changes_page(self.state, on_change=lambda: calls.append(1))
        rows = _find(changes, "Tabulator", "Changes")
        self.assertEqual(list(rows.value["kind"]),
                         ["set", "set", "set", "load_dataset", "load_dataset"])  # newest first
        self.assertEqual(rows.value.at[1, "original"], "50000.0")
        rows.selection = [1]
        history = _find(changes, "Tabulator", "Cell history")
        self.assertEqual(list(history.value["value"]), [50_000.0, 1.0, 2.0])
        _find(changes, "Button", "Revert selected").clicks += 1
        self.assertEqual(self.kinds()[-1], "revert_cell")
        self.assertEqual(float(self.state.claims_frame.at[0, "cumulative_paid"]), 50_000.0)
        self.assertEqual(calls, [1])
        refreshed = _find(changes, "Tabulator", "Changes").value
        self.assertEqual(refreshed.at[0, "kind"], "revert_cell")
        self.assertEqual(list(refreshed["status"][1:4]), ["active", "reverted", "reverted"])
        _find(changes, "Button", "Revert all").clicks += 1
        self.assertEqual(self.kinds()[-1], "revert_all")
        self.assertEqual(self.state.edit_log, [])

    def test_revert_selected_of_an_inactive_row_explains(self):
        self._demo()
        changes = build_changes_page(self.state)
        rows = _find(changes, "Tabulator", "Changes")
        rows.selection = [0]
        _find(changes, "Button", "Revert selected").clicks += 1
        alert = next(a for a in changes.select(pn.pane.Alert) if a.visible)
        self.assertIn("nothing to revert", alert.object)

    def test_without_a_project_the_session_log_is_shown(self):
        state = WorkbenchState()
        page = build_changes_page(state)
        self.assertTrue(any("No project is open" in a.object for a in page.select(pn.pane.Alert)))
        _find(page, "Tabulator", "Edit log")

    def test_tabs_include_changes(self):
        self._demo()
        tabs = build_tabs(self.state)
        self.assertEqual(list(tabs._names), TAB_TITLES)
        before = tabs[7]
        browser_edit(_find(tabs[0], "Tabulator", "Claims data"), 0, "cumulative_paid", 1.0)
        self.assertIsNot(tabs[7], before)  # the Changes tab follows every edit
        self.assertEqual(_find(tabs[7], "Tabulator", "Changes").value.at[0, "kind"], "set")


class TestVersionsAndModels(_ProjectCase):
    def test_save_load_copy_and_final(self):
        self._priceable()
        results = build_results_page(self.state)
        _find(results, "Button", "Recalculate now").clicks += 1
        _find(results, "TextInput", "Version label").value = "first"
        _find(results, "Button", "Save Version").clicks += 1
        (info,) = self.store.list_versions()
        self.assertEqual(info.label, "first")
        self.assertIsNone(self.state.loaded_version_id)  # legacy id untouched
        self.assertEqual(self.state.project_version_id, info.id)
        self.assertIn("experience", self.store.version_results(info.id))
        self.assertTrue((self.store.path / info.export_dir / "results.json").exists())
        self.assertEqual(db.list_versions(self.legacy), [])  # nothing went to the legacy DB

        # Spec 5.3: an edit recalculates at once, so saving right after it is allowed and
        # pairs the edited inputs with their results.
        data = build_data_loading_page(self.state)
        browser_edit(_find(data, "Tabulator", "Claims data"), 0, "cumulative_paid", 3.0)
        results = build_results_page(self.state)
        _find(results, "Button", "Save Version").clicks += 1
        alert = next(o for o in results if hasattr(o, "alert_type"))
        self.assertTrue(alert.object.startswith("Saved version #"), alert.object)
        edited = self.store.list_versions()[0]
        self.assertEqual(len(self.store.list_versions()), 2)
        saved = self.store.version_results(edited.id)["experience"]["outputs"]["headline"]
        self.assertEqual(saved, self.state.model_outputs["experience"].headline)

        loads = []
        library = build_model_library_page(self.state, on_load=lambda: loads.append(1))
        self.assertNotIn("Delete", [b.name for b in library.select(pn.widgets.Button)])
        catalog = _find(library, "Tabulator", "Saved versions").value
        self.assertEqual(list(catalog["label"]), ["Untitled", "first"])
        self.assertEqual([int(n) for n in catalog["edits"]], [1, 0])
        _find(library, "Select", "Version").value = info.id
        _find(library, "Button", "Load").clicks += 1
        self.assertEqual(loads, [1])
        self.assertEqual(self.kinds()[-1], "restore_version")
        self.assertEqual(float(self.state.claims_frame.at[0, "cumulative_paid"]), 50_000.0)
        self.assertIsNotNone(self.state.results)
        self.assertEqual(self.state.stale_models, set())
        self.assertIn("experience", self.state.model_outputs)

        _find(library, "TextInput", "New label (for Copy)").value = "second"
        _find(library, "Button", "Copy").clicks += 1
        copy = self.store.list_versions()[0]
        self.assertEqual((copy.label, copy.parent_id), ("second", info.id))
        _find(library, "Select", "Version").value = copy.id
        _find(library, "Checkbox", "Mark as final").value = True
        _find(library, "Button", "Apply final status").clicks += 1
        self.assertTrue(self.store.version(copy.id).is_final)
        manifest = (self.store.path / copy.export_dir / "manifest.json").read_text()
        self.assertIn('"is_final": true', manifest)

    def test_compare_two_project_versions(self):
        contract = self._priceable()
        results = build_results_page(self.state)
        _find(results, "Button", "Recalculate now").clicks += 1
        first = save_project_version(self.state, "first")
        browser_edit(_find(contract, "Tabulator", "Layers"), 0, "occurrence_limit", 50_000.0)
        _find(contract, "Button", "Add layer").clicks += 1
        _contract_form(contract, cedent="Beta")
        _find(build_results_page(self.state), "Button", "Recalculate now").clicks += 1
        second = save_project_version(self.state, "second")
        self.assertIsInstance(first, int)
        self.assertIsInstance(second, int)
        page = build_compare_page(self.state)
        picker = _find(page, "MultiChoice")
        self.assertEqual(sorted(picker.options.values()), [first, second])
        picker.value = [second, first]
        _find(page, "Button", "Compare").clicks += 1
        layer_changes = _find(page, "Tabulator", "Layer changes").value
        self.assertEqual(list(layer_changes["field"]), ["occurrence_limit"])
        self.assertFalse(_find(page, "Tabulator", "Results changes").value.empty)
        summary = next(m.object for m in page.select(pn.pane.Markdown) if "Layers added" in
                       str(m.object))
        self.assertIn("2", summary)
        self.assertFalse(_find(page, "Tabulator", "Model headline changes").value.empty)

    def test_library_shows_a_versions_edits(self):
        page = self._demo()
        browser_edit(_find(page, "Tabulator", "Claims data"), 0, "cumulative_paid", 3.0)
        vid = self.state.project.save_version("edited")
        library = build_model_library_page(self.state, on_load=lambda: None)
        _find(library, "Select", "Version").value = vid
        log = _find(library, "Tabulator", "Edit log").value
        self.assertEqual(list(log["field"]), ["cumulative_paid"])
        diff = _find(library, "Tabulator", "Original vs edited").value
        self.assertEqual((diff.at[0, "original_value"], diff.at[0, "current_value"]),
                         ("50000.0", "3.0"))

    def test_notes_are_committed_as_working_note_revisions(self):
        self._priceable()
        page = build_models_page(self.state)
        card = next(c for c in page.select(pn.Card) if c.title == "Notes — Burn cost")
        _find(card, "TextAreaInput").value = "Chain ladder"
        self.assertEqual(self.store.notes()["burn_cost"].markdown, "Chain ladder")
        self.assertEqual(self.state.changed_note_sections(), [])
        texts = [m.object for m in card.select(pn.pane.Markdown)]
        self.assertTrue(any("saved to the project" in t for t in texts))
        reopened = WorkbenchState()
        reopened.open_project(ProjectSession.open(self.store.path))
        self.addCleanup(reopened.close_project)
        self.assertEqual(reopened.notes["burn_cost"], "Chain ladder")

    def test_model_run_records_changed_settings_as_undoable_events(self):
        self._priceable()
        page = build_models_page(self.state)
        aggregate = next(p for p in page if getattr(p, "name", None) == "Aggregate / simulation")
        _find(aggregate, "IntInput", "N simulations").value = 200
        _find(aggregate, "Button", "Run aggregate / simulation").clicks += 1
        event = self.store.events()[-1]
        self.assertEqual((event.kind, event.record_key, event.field, event.new_value),
                         ("setting", "aggregate", "n_simulations", 200))
        self.assertEqual(self.state.settings_for("aggregate")["n_simulations"], 200)
        self.assertIn("aggregate", self.state.model_outputs)
        self.state.apply_project(lambda p: p.undo())
        n = self.state.settings_for("aggregate")["n_simulations"]
        self.assertNotEqual(n, 200)
        # The undo recalculated the simulation (inline here: no worker in tests).
        self.assertEqual(self.state.stale_models, set())
        self.assertIn(f"{n} simulations", self.state.model_outputs["aggregate"].notes[-1])

    def test_open_project_replaces_the_session(self):
        state = WorkbenchState(results=PricingResults(pd.DataFrame(), pd.DataFrame()))
        state.notes["x"] = "old"
        state.loaded_version_id = 5
        state.open_project(ProjectSession.open(self.store.path))
        self.addCleanup(state.close_project)
        self.assertIsNone(state.results)
        self.assertIsNone(state.loaded_version_id)
        self.assertEqual(state.notes, {})


class TestRecentAndLocations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = mock.patch.dict(os.environ, {recent.CONFIG_ENV: str(self.tmp / "cfg"),
                                           recent.PROJECTS_ENV: str(self.tmp / "projects")})
        env.start()
        self.addCleanup(env.stop)

    def test_recent_is_newest_first_and_skips_missing(self):
        paths = []
        for name in ("a", "b"):
            store = ProjectStore.create(self.tmp / name)
            store.close()
            paths.append(store.path)
            recent.remember(store.path)
        recent.remember(self.tmp / "gone.freyja")
        self.assertEqual(recent.recent_projects(), [paths[1], paths[0]])
        recent.remember(paths[0])
        self.assertEqual(recent.recent_projects(), [paths[0], paths[1]])

    def test_default_folder_and_locations(self):
        self.assertEqual(recent.default_projects_dir(), self.tmp / "projects")
        with mock.patch.dict(os.environ, {recent.PROJECTS_ENV: ""}):
            self.assertEqual(recent.default_projects_dir(),
                             Path.home() / "Documents" / "Freyja Projects")
        self.assertEqual(recent.project_path("Acme").name, "Acme.freyja")
        for bad in ("", "a/b"):
            with self.assertRaises(ProjectError):
                recent.project_path(bad)
        with self.assertRaises(ProjectError):
            recent.check_location(REPO / "projects" / "x")


if __name__ == "__main__":
    unittest.main()
