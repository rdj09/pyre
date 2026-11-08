import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.audit import original_vs_current_rows
from app.db import (
    ModelSnapshot,
    edit_log_for,
    init_db,
    list_versions,
    load_original,
    load_version,
    save_version,
)
from app.frames import claims_to_frame
from app.pages import model_library
from app.pages import results as results_page
from app.pages.data_loading import _handle_claims_edit
from app.state import WorkbenchState
from pyre import Claims
from tests.test_results_audit import _find, _state


def _edit(state, row, column, value):
    err = _handle_claims_edit(state, row, column, value)
    assert err is None, err


def _snapshot(state, claims=None):
    return ModelSnapshot(
        claims=claims or state.claims,
        exposures=state.exposures,
        contract_metadata=state.contract_metadata,
        layers=state.layers,
    )


class TestModelLibraryAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "wb.db"
        init_db(self.db)
        for target in ("model_library", "results"):
            p = mock.patch(f"app.pages.{target}.DB_PATH", self.db)
            p.start()
            self.addCleanup(p.stop)
        self.state = _state()
        self.original_claims = self.state.original_claims
        _edit(self.state, 0, "cumulative_incurred", 12345.0)
        _edit(self.state, 0, "line_of_business", "Marine")
        self.v1 = save_version(
            self.db,
            _snapshot(self.state),
            "v1",
            original=_snapshot(self.state, self.original_claims),
            edit_log=self.state.edit_log,
        )

    def test_load_restores_original_and_log(self):
        fresh = WorkbenchState()
        fresh.results_stale = True
        model_library._load_into_state(fresh, self.v1)
        orig = load_original(self.db, self.v1)
        self.assertEqual(fresh.original_claims.to_dict(), orig.claims.to_dict())
        self.assertEqual(fresh.original_exposures.to_dict(), orig.exposures.to_dict())
        self.assertEqual(
            [lyr.to_dict() for lyr in fresh.original_layers], [lyr.to_dict() for lyr in orig.layers]
        )
        self.assertEqual(fresh.edit_log, edit_log_for(self.db, self.v1))
        self.assertEqual(len(fresh.edit_log), 2)
        self.assertEqual(fresh.loaded_version_id, self.v1)
        self.assertFalse(fresh.results_stale)
        self.assertIsNone(fresh.last_run_model_data)
        # Frames reflect the edited working copy, not the original.
        self.assertEqual(fresh.claims_frame.at[0, "cumulative_incurred"], 12345.0)
        self.assertEqual(fresh.claims_frame.at[0, "line_of_business"], "Marine")

    def test_load_contract_only_version_replaces_session_data(self):
        draft = WorkbenchState(contract_metadata=self.state.contract_metadata)
        draft_id = results_page._save_current(draft, "contract-only draft")
        session = _state()  # a demo session with data, a log and a baseline
        _edit(session, 0, "cumulative_incurred", 5.0)
        model_library._load_into_state(session, draft_id)
        self.assertIsNone(session.claims)
        self.assertIsNone(session.exposures)
        self.assertIsNone(session.claims_frame)
        self.assertIsNone(session.exposures_frame)
        self.assertIsNone(session.original_claims)
        self.assertIsNone(session.original_exposures)
        self.assertEqual(session.layers, [])
        self.assertEqual(session.original_layers, [])
        self.assertEqual(session.edit_log, [])
        self.assertIsNone(session.results)
        self.assertEqual(session.loaded_version_id, draft_id)

    def test_empty_original_claims_not_replaced(self):
        state = _state()
        state.original_claims = Claims([])
        vid = results_page._save_current(state, "empty original")
        self.assertIsInstance(vid, int)
        self.assertEqual(len(load_original(self.db, vid).claims), 0)

    def test_catalog_has_edits_column(self):
        save_version(self.db, _snapshot(_state()), "plain")
        page = model_library.build_model_library_page(self.state, on_load=lambda: None)
        table = _find(page, "Tabulator", "Saved versions")
        by_label = dict(zip(table.value["label"], table.value["edits"], strict=True))
        self.assertEqual(by_label["v1"], 2)
        self.assertEqual(by_label["plain"], 0)

    def test_edit_log_table_follows_selection(self):
        page = model_library.build_model_library_page(self.state, on_load=lambda: None)
        select = _find(page, "Select")
        select.value = self.v1
        log_table = _find(page, "Tabulator", "Edit log")
        self.assertEqual(len(log_table.value), 2)
        self.assertEqual(
            list(log_table.value.columns),
            ["entity", "record_key", "field", "old_value", "new_value", "edited_at", "edited_by"],
        )
        self.assertEqual(log_table.value.iloc[0]["new_value"], "12345.0")
        diff = _find(page, "Tabulator", "Original vs edited")
        self.assertEqual(len(diff.value), 2)

    def test_original_vs_edited_rows(self):
        orig = load_original(self.db, self.v1)
        cur, _, _ = load_version(self.db, self.v1)
        rows = original_vs_current_rows(orig, cur, edit_log_for(self.db, self.v1))
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            list(rows[0]),
            ["entity", "record_key", "field", "original_value", "current_value"],
        )
        by_field = {r["field"]: r for r in rows}
        inc = by_field["cumulative_incurred"]
        self.assertEqual(inc["entity"], "claims")
        self.assertEqual(inc["current_value"], "12345.0")
        self.assertEqual(
            inc["original_value"], str(float(self.original_claims_value("cumulative_incurred")))
        )
        self.assertEqual(by_field["line_of_business"]["current_value"], '"Marine"')

    def original_claims_value(self, col):
        return claims_to_frame(self.original_claims).at[0, col]

    def test_resave_inherits_original_and_log(self):
        state = WorkbenchState()
        model_library._load_into_state(state, self.v1)
        # Layers/metadata come from the loaded snapshot; one more edit, then run + save.
        _edit(state, 1, "cumulative_paid", 777.0)
        # v1 was saved without results, so there is nothing to be stale (Ruling K amendment).
        self.assertFalse(state.results_stale)
        page = results_page.build_results_page(state)
        _find(page, "Button", "Run pricing").clicks += 1
        self.assertFalse(state.results_stale)
        v2 = results_page._save_current(state, "v2")
        self.assertIsInstance(v2, int)
        o1, o2 = load_original(self.db, self.v1), load_original(self.db, v2)
        self.assertEqual(o1.claims.to_dict(), o2.claims.to_dict())
        self.assertEqual(o1.exposures.to_dict(), o2.exposures.to_dict())
        self.assertEqual(
            [lyr.to_dict() for lyr in o1.layers], [lyr.to_dict() for lyr in o2.layers]
        )
        log1, log2 = edit_log_for(self.db, self.v1), edit_log_for(self.db, v2)
        self.assertEqual(len(log2), 3)
        self.assertEqual(log2[:2], log1)
        self.assertEqual(log2[2].field, "cumulative_paid")
        parent = {s.id: s.parent_id for s in list_versions(self.db)}
        self.assertEqual(parent[v2], self.v1)


if __name__ == "__main__":
    unittest.main()
