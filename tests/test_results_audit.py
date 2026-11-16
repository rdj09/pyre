import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import openpyxl
import pandas as pd

from app.audit import apply_claims_edit
from app.db import edit_log_for, init_db, load_original, load_version
from app.pages import model_library
from app.pages import results as results_page
from app.pages.contract_config import build_contract_config_page
from app.pages.data_loading import build_data_loading_page
from app.service import parse_claims_csv, parse_exposures_csv, run_pricing
from app.state import WorkbenchState
from pyre import RIContractMetadata, RILayer
from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


def _state() -> WorkbenchState:
    state = WorkbenchState()
    state.set_loaded_data(
        claims=parse_claims_csv(DEMO / "claims_demo.csv"),
        exposures=parse_exposures_csv(DEMO / "exposures_demo.csv"),
    )
    state.contract_metadata = RIContractMetadata(
        contract_id="C-1", contract_description="d", cedent_name="Acme",
        trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
        indexation_margin=0.0, inception_date=date(2023, 1, 1), expiration_date=date(2023, 12, 31),
        fx_rates={"USD": 1.0},
    )
    state.layers = [
        RILayer(
            layer_id=1, layer_name="L1", layer_type=ContractType.EXCESS_OF_LOSS,
            occurrence_attachment=100_000.0, occurrence_limit=200_000.0, aggregate_attachment=0.0,
            aggregate_limit=0.0, subject_lines_of_business=[], subject_lob_exposure_amounts=[],
            full_subject_premium=0.0, written_line=1.0, signed_line=1.0,
            number_of_reinstatements=0, reinstatement_cost={},
        )
    ]
    state.original_layers = list(state.layers)
    return state


def _find(page, cls_name, name=None):
    stack = [page]
    while stack:
        obj = stack.pop()
        if type(obj).__name__ == cls_name and (name is None or getattr(obj, "name", None) == name):
            return obj
        if hasattr(obj, "objects"):
            stack.extend(obj.objects)
    raise AssertionError(f"{cls_name} {name} not found")


class TestResultsAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "wb.db"
        init_db(self.db)
        patcher = mock.patch("app.pages.results.DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = _state()

    def _edit(self):
        frame = self.state.claims_frame
        self.old = float(frame.at[0, "cumulative_incurred"])
        new_frame, claims, rec = apply_claims_edit(
            frame, 0, "cumulative_incurred", self.old + 1000
        )
        self.state.claims_frame, self.state.claims = new_frame, claims
        self.state.edit_log.append(rec)
        self.state.mark_inputs_changed()

    def _recalculate_now(self):
        page = results_page.build_results_page(self.state)
        _find(page, "Button", "Recalculate now").clicks += 1
        return page

    def _expected_rows(self):
        return run_pricing(self.state.claims, self.state.exposures, self.state.build_contract())

    def test_an_edit_recalculates_and_save_pairs_the_new_results(self):
        # Spec 5.3: no "re-run pricing before saving" -- results are always current.
        self._edit()
        page = results_page.build_results_page(self.state)
        self.assertEqual(_find(page, "Alert").object, results_page.CURRENT_TEXT)
        want = self._expected_rows().by_layer_year
        pd.testing.assert_frame_equal(self.state.results.by_layer_year, want)
        vid = results_page._save_current(self.state, "x")
        self.assertIsInstance(vid, int)
        _snap, rows, _ = load_version(self.db, vid)
        self.assertEqual([r["ceded_incurred"] for r in rows], want["ceded_incurred"].tolist())

    def test_save_persists_original_and_log(self):
        self._edit()
        vid = results_page._save_current(self.state, "v1")
        self.assertIsInstance(vid, int)
        original = load_original(self.db, vid)
        orig_val = original.claims[0].to_dict()["claims_development_history"][
            "cumulative_dev_incurred"
        ]
        self.assertIn(self.old, orig_val)
        self.assertNotIn(self.old + 1000, orig_val)
        self.assertEqual(len(edit_log_for(self.db, vid)), 1)

    def test_export_has_editlog_sheet(self):
        self._edit()
        page = self._recalculate_now()
        export = _find(page, "FileDownload")
        data = export.callback()
        wb = openpyxl.load_workbook(io.BytesIO(data.getvalue()))
        self.assertIn("EditLog", wb.sheetnames)
        rows = list(wb["EditLog"].iter_rows(values_only=True))
        self.assertEqual(list(rows[0]), results_page.EDIT_LOG_HEADERS)
        self.assertEqual(len(rows), 2)
        got = dict(zip(rows[0], rows[1], strict=True))
        expected = self.state.edit_log[0].to_row()
        self.assertEqual(got["entity"], "claims")
        self.assertEqual(got["field"], "cumulative_incurred")
        self.assertEqual(got["record_key"], expected["record_key"])
        self.assertEqual(got["new_value"], expected["new_value"])
        self.assertEqual(got["edited_by"], expected["edited_by"])

    def test_loading_a_cached_version_shows_its_results(self):
        self.state.recalculate()
        b_id = results_page._save_current(self.state, "B")
        _snap_b, rows_b, _ = load_version(self.db, b_id)
        self._edit()  # the live results now differ from saved B
        with mock.patch("app.pages.model_library.DB_PATH", self.db):
            lib = model_library.build_model_library_page(self.state, on_load=lambda: None)
            _find(lib, "Select").value = b_id
            _find(lib, "Button", "Load").clicks += 1
        page = results_page.build_results_page(self.state)
        wb = openpyxl.load_workbook(io.BytesIO(_find(page, "FileDownload").callback().getvalue()))
        sheet = wb["ByLayerYear"]
        header = [c.value for c in sheet[1]]
        got = [
            dict(zip(header, [c.value for c in r], strict=True))
            for r in sheet.iter_rows(min_row=2)
        ]
        self.assertEqual(len(got), len(rows_b))
        for g, r in zip(got, rows_b, strict=True):
            for k in ("layer_id", "modelling_year", "ceded_incurred"):
                self.assertEqual(g[k], r[k])
        new_id = results_page._save_current(self.state, "child")
        _snap_new, rows_new, _ = load_version(self.db, new_id)
        self.assertEqual(rows_new, rows_b)  # same inputs, same (current) results

    def test_export_reflects_an_edit_at_once(self):
        self._edit()
        page = results_page.build_results_page(self.state)
        export = _find(page, "FileDownload")
        self.assertTrue(export.visible)
        wb = openpyxl.load_workbook(io.BytesIO(export.callback().getvalue()))
        incurred = [r[4] for r in wb["ByLayerYear"].iter_rows(min_row=2, values_only=True)]
        self.assertEqual(incurred, self._expected_rows().by_layer_year["ceded_incurred"].tolist())


class TestInputsChangedRecalculate(unittest.TestCase):
    """Spec 5.3 (replacing Ruling K): any input change recalculates every result, so a save
    right after it pairs the new inputs with their results."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "wb.db"
        init_db(self.db)
        patcher = mock.patch("app.pages.results.DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = _state()
        page = results_page.build_results_page(self.state)
        _find(page, "Button", "Recalculate now").clicks += 1
        self.assertIsNotNone(self.state.results)
        self.before = self.state.calc.refresh_count
        self.calls = []

    def _on_edit(self, reverted=False):
        self.calls.append(reverted)

    def _assert_recalculated(self):
        self.assertGreater(self.state.calc.refresh_count, self.before)
        self.assertEqual(self.state.stale_models, set())
        want = run_pricing(self.state.claims, self.state.exposures, self.state.build_contract())
        pd.testing.assert_frame_equal(self.state.results.by_layer_year, want.by_layer_year)
        self.assertIsInstance(results_page._save_current(self.state, "x"), int)

    def test_mark_inputs_changed(self):
        self.state.mark_inputs_changed()
        self._assert_recalculated()

    def test_claims_upload_recalculates(self):
        page = build_data_loading_page(self.state, on_edit=self._on_edit)
        _find(page, "FileInput", "Claims CSV").value = (DEMO / "claims_demo.csv").read_bytes()
        self._assert_recalculated()
        self.assertEqual(self.calls, [True])

    def test_exposures_upload_recalculates(self):
        page = build_data_loading_page(self.state, on_edit=self._on_edit)
        data = (DEMO / "exposures_demo.csv").read_bytes()
        _find(page, "FileInput", "Exposures CSV").value = data
        self._assert_recalculated()
        self.assertEqual(self.calls, [True])

    def test_load_demo_recalculates(self):
        page = build_data_loading_page(self.state, on_edit=self._on_edit)
        _find(page, "Button", "Load demo data").clicks += 1
        self._assert_recalculated()
        self.assertEqual(self.calls, [True])

    def test_add_layer_recalculates(self):
        page = build_contract_config_page(self.state, on_edit=self._on_edit)
        _find(page, "Button", "Add layer").clicks += 1
        self._assert_recalculated()
        self.assertEqual(len(self.state.results.by_layer_year["layer_id"].unique()), 2)
        self.assertEqual(self.calls, [False])

    def test_save_contract_metadata_recalculates(self):
        page = build_contract_config_page(self.state, on_edit=self._on_edit)
        _find(page, "Button", "Save contract metadata").clicks += 1
        self._assert_recalculated()
        self.assertEqual(self.calls, [False])

    def test_revert_recalculates(self):
        self.state.revert_all_edits()
        self._assert_recalculated()


class TestSaveRightAfterSetup(unittest.TestCase):
    """With the inputs complete, a save always pairs them with their (current) results."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "wb.db"
        init_db(self.db)
        patcher = mock.patch("app.pages.results.DB_PATH", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_demo_add_layer_save_metadata_then_save(self):
        state = WorkbenchState()
        data = build_data_loading_page(state)
        _find(data, "Button", "Load demo data").clicks += 1
        self.assertIsNone(state.results)  # no contract yet: nothing to price
        draft = results_page._save_current(state, "draft")
        _snap, by_layer_year, exposures_by_year = load_version(self.db, draft)
        self.assertEqual((by_layer_year, exposures_by_year), ([], []))
        contract = build_contract_config_page(state)
        _find(contract, "Button", "Add layer").clicks += 1
        _find(contract, "Button", "Save contract metadata").clicks += 1
        vid = results_page._save_current(state, "priced")
        self.assertIsInstance(vid, int)
        snap, by_layer_year, exposures_by_year = load_version(self.db, vid)
        self.assertTrue(by_layer_year and exposures_by_year)
        self.assertEqual(len(snap.layers), 1)
        self.assertIsNotNone(snap.claims)


if __name__ == "__main__":
    unittest.main()
