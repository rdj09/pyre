import unittest

import pandas as pd

from app.frames import claims_to_frame, exposures_to_frame, layers_to_frame
from app.pages.contract_config import (
    LAYER_COLUMNS,
    _handle_layer_edit,
    build_contract_config_page,
)
from app.pages.data_loading import (
    DEMO_CLAIMS_CSV,
    DEMO_EXPOSURES_CSV,
    _handle_claims_edit,
    _handle_exposures_edit,
    build_data_loading_page,
)
from app.service import PricingResults, parse_claims_csv, parse_exposures_csv
from app.state import WorkbenchState
from app.tables import edited_cell_styles
from pyre import RILayer
from pyre.treaty import ContractType
from tests.tabulator_edit import browser_edit


def _find(page, attr, value):
    for obj in page:
        if getattr(obj, attr, None) == value:
            return obj
    raise AssertionError(f"{attr}={value!r} not found")


# Prior results: an accepted input change recalculates them (R5), a rejected one not.
_PRIOR_RESULTS = PricingResults(by_layer_year=pd.DataFrame(), exposures_by_year=pd.DataFrame())


def _loaded_state() -> WorkbenchState:
    state = WorkbenchState()
    state.set_loaded_data(
        claims=parse_claims_csv(DEMO_CLAIMS_CSV),
        exposures=parse_exposures_csv(DEMO_EXPOSURES_CSV),
    )
    state.results = _PRIOR_RESULTS
    return state


def _layer(layer_id=1) -> RILayer:
    return RILayer(
        layer_id=layer_id, layer_name=f"L{layer_id}", layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=100_000.0, occurrence_limit=200_000.0, aggregate_attachment=0.0,
        aggregate_limit=0.0, subject_lines_of_business=[], subject_lob_exposure_amounts=[],
        full_subject_premium=0.0, written_line=1.0, signed_line=1.0,
        number_of_reinstatements=0, reinstatement_cost={},
    )


class TestDataPage(unittest.TestCase):
    def test_tables_appear_after_demo_load(self):
        state = WorkbenchState()
        page = build_data_loading_page(state)
        _find(page, "name", "Load demo data").clicks += 1
        claims_table = _find(page, "name", "Claims data")
        exposures_table = _find(page, "name", "Exposures data")
        pd.testing.assert_frame_equal(claims_table.value, claims_to_frame(state.claims))
        pd.testing.assert_frame_equal(exposures_table.value, exposures_to_frame(state.exposures))
        self.assertIsNotNone(state.original_claims)

    def test_tables_never_share_state_frames(self):
        state = _loaded_state()
        page = build_data_loading_page(state)
        self.assertIsNot(_find(page, "name", "Claims data").value, state.claims_frame)
        self.assertIsNot(_find(page, "name", "Exposures data").value, state.exposures_frame)
        _find(page, "name", "Load demo data").clicks += 1
        self.assertIsNot(_find(page, "name", "Claims data").value, state.claims_frame)
        self.assertIsNot(_find(page, "name", "Exposures data").value, state.exposures_frame)

    def test_browser_claims_edit_logged_and_applied(self):
        state = _loaded_state()
        page = build_data_loading_page(state)
        table = _find(page, "name", "Claims data")
        browser_edit(table, 0, "cumulative_incurred", 777.0)
        self.assertEqual(len(state.edit_log), 1)
        rec = state.edit_log[0]
        self.assertEqual(
            (rec.entity, rec.field, rec.new_value), ("claims", "cumulative_incurred", 777.0)
        )
        self.assertEqual(claims_to_frame(state.claims).at[0, "cumulative_incurred"], 777.0)
        self.assertEqual(state.claims_frame.at[0, "cumulative_incurred"], 777.0)
        self.assertNotEqual(
            claims_to_frame(state.original_claims).at[0, "cumulative_incurred"], 777.0
        )
        self.assertGreater(state.calc.refresh_count, 0)  # recalculated (R5)
        self.assertIsNot(table.value, state.claims_frame)
        browser_edit(table, 1, "cumulative_paid", 5.0)
        self.assertEqual(len(state.edit_log), 2)
        self.assertEqual(claims_to_frame(state.claims).at[1, "cumulative_paid"], 5.0)

    def test_browser_claims_edit_rejected_leaves_state_and_restores_cell(self):
        state = _loaded_state()
        page = build_data_loading_page(state)
        table = _find(page, "name", "Claims data")
        before = state.claims_frame.copy(deep=True)
        browser_edit(table, 0, "contract_limit", -1.0)
        pd.testing.assert_frame_equal(state.claims_frame, before)
        pd.testing.assert_frame_equal(table.value, before)
        self.assertEqual(state.edit_log, [])
        self.assertEqual(state.calc.refresh_count, 0)  # nothing to recalculate

    def test_browser_exposures_edit_logged_and_applied(self):
        state = _loaded_state()
        page = build_data_loading_page(state)
        table = _find(page, "name", "Exposures data")
        browser_edit(table, 0, "exposure_value", 4321.0)
        self.assertEqual(len(state.edit_log), 1)
        self.assertEqual(state.edit_log[0].entity, "exposures")
        self.assertEqual(exposures_to_frame(state.exposures).at[0, "exposure_value"], 4321.0)
        self.assertNotEqual(
            exposures_to_frame(state.original_exposures).at[0, "exposure_value"], 4321.0
        )
        self.assertGreater(state.calc.refresh_count, 0)  # recalculated (R5)
        self.assertIsNot(table.value, state.exposures_frame)

    def test_browser_exposures_edit_rejected_leaves_state_and_restores_cell(self):
        state = _loaded_state()
        page = build_data_loading_page(state)
        table = _find(page, "name", "Exposures data")
        before = state.exposures_frame.copy(deep=True)
        browser_edit(table, 0, "limit", -5.0)
        pd.testing.assert_frame_equal(state.exposures_frame, before)
        pd.testing.assert_frame_equal(table.value, before)
        self.assertEqual(state.edit_log, [])
        self.assertEqual(state.calc.refresh_count, 0)  # nothing to recalculate

    def test_edit_with_mismatched_old_rejected(self):
        state = _loaded_state()
        current = float(state.claims_frame.at[0, "cumulative_paid"])
        err = _handle_claims_edit(state, 0, "cumulative_paid", 5.0, old=current + 1)
        self.assertIn("out of date", err)
        self.assertEqual(state.edit_log, [])
        self.assertIsNone(_handle_claims_edit(state, 0, "cumulative_paid", 5.0, old=current))
        self.assertEqual(len(state.edit_log), 1)

    def test_valid_edit_updates_state(self):
        state = _loaded_state()
        err = _handle_claims_edit(state, 0, "cumulative_paid", 12345.0)
        self.assertIsNone(err)
        self.assertEqual(state.claims_frame.at[0, "cumulative_paid"], 12345.0)
        self.assertEqual(claims_to_frame(state.claims).at[0, "cumulative_paid"], 12345.0)
        self.assertGreater(state.calc.refresh_count, 0)  # recalculated (R5)
        self.assertEqual(len(state.edit_log), 1)
        self.assertIsNot(state.claims, state.original_claims)

    def test_rejected_edit_message(self):
        state = _loaded_state()
        err = _handle_exposures_edit(state, 0, "limit", -5.0)
        self.assertIn("limit cannot be negative", err)
        self.assertEqual(state.edit_log, [])
        self.assertEqual(state.calc.refresh_count, 0)  # nothing to recalculate

    def test_key_column_and_bad_row_rejected(self):
        state = _loaded_state()
        self.assertIn("Edit rejected", _handle_claims_edit(state, 0, "claim_id", "X"))
        self.assertIn("Edit rejected", _handle_claims_edit(state, 9999, "cumulative_paid", 1.0))
        self.assertEqual(state.edit_log, [])

    def test_noop_edit_not_logged(self):
        state = _loaded_state()
        same = state.claims_frame.at[0, "cumulative_paid"]
        self.assertIsNone(_handle_claims_edit(state, 0, "cumulative_paid", same))
        self.assertEqual(state.edit_log, [])
        self.assertEqual(state.calc.refresh_count, 0)  # nothing to recalculate

    def test_revert_restores_original(self):
        state = _loaded_state()
        calls = []
        page = build_data_loading_page(state, on_edit=lambda reverted=False: calls.append(reverted))
        revert = _find(page, "name", "Revert all edits")
        table = _find(page, "name", "Claims data")
        original = state.claims_frame.copy()
        self.assertFalse(revert.visible)
        browser_edit(table, 1, "cumulative_paid", 2.0)
        self.assertTrue(revert.visible)
        self.assertEqual(calls, [False])
        revert.clicks += 1
        self.assertFalse(state.has_edits())
        self.assertFalse(revert.visible)
        self.assertEqual(calls, [False, True])
        pd.testing.assert_frame_equal(state.claims_frame, original)
        pd.testing.assert_frame_equal(table.value, original)

    def test_rejection_restores_cell_and_shows_alert(self):
        state = _loaded_state()
        calls = []
        page = build_data_loading_page(state, on_edit=lambda reverted=False: calls.append(reverted))
        table = _find(page, "name", "Exposures data")
        alert = next(o for o in page if hasattr(o, "alert_type"))
        browser_edit(table, 0, "limit", -1.0)
        self.assertEqual(alert.alert_type, "danger")
        self.assertIn("limit cannot be negative", alert.object)
        self.assertEqual(calls, [])
        pd.testing.assert_frame_equal(table.value, state.exposures_frame)
        browser_edit(table, 0, "limit", 7.0)
        self.assertEqual(calls, [False])
        self.assertEqual(table.value.at[0, "limit"], 7.0)
        self.assertEqual(len(state.edit_log), 1)


class TestStyles(unittest.TestCase):
    def test_claim_level_edit_highlights_all_rows_of_claim(self):
        state = _loaded_state()
        _handle_claims_edit(state, 0, "contract_limit", 4_000_000.0)
        _handle_claims_edit(state, 0, "cumulative_paid", 5.0)
        df = state.claims_frame
        styles = edited_cell_styles("claims", state.edit_log, df)
        cid = df.at[0, "claim_id"]
        for r in df.index[df["claim_id"] == cid]:
            self.assertIn("201, 160, 118", styles.at[r, "contract_limit"])
        self.assertIn("201, 160, 118", styles.at[0, "cumulative_paid"])
        self.assertEqual((styles["cumulative_paid"] != "").sum(), 1)

    def test_table_has_style_registered(self):
        state = _loaded_state()
        page = build_data_loading_page(state)
        _handle_claims_edit(state, 0, "cumulative_paid", 5.0)
        table = _find(page, "name", "Claims data")
        self.assertTrue(table.style._todo)


class TestLayers(unittest.TestCase):
    def test_columns_and_table(self):
        self.assertEqual(LAYER_COLUMNS, list(RILayer.field_names()))
        state = WorkbenchState(layers=[_layer()])
        page = build_contract_config_page(state)
        table = _find(page, "name", "Layers")
        pd.testing.assert_frame_equal(table.value, layers_to_frame(state.layers))

    def test_layer_edit_sets_original_layers(self):
        state = WorkbenchState(layers=[_layer()], results=_PRIOR_RESULTS)
        self.assertIsNone(_handle_layer_edit(state, 0, "occurrence_limit", 300_000.0))
        self.assertEqual(state.layers[0].occurrence_limit, 300_000.0)
        self.assertEqual(state.original_layers[0].occurrence_limit, 200_000.0)
        self.assertGreater(state.calc.refresh_count, 0)  # recalculated (R5)
        self.assertEqual(len(state.edit_log), 1)
        _handle_layer_edit(state, 0, "occurrence_limit", 400_000.0)
        self.assertEqual(state.original_layers[0].occurrence_limit, 200_000.0)

    def test_layer_edit_rejected(self):
        state = WorkbenchState(layers=[_layer()])
        self.assertIn("Edit rejected", _handle_layer_edit(state, 0, "layer_id", 9))
        self.assertIn("Edit rejected", _handle_layer_edit(state, 5, "layer_name", "x"))
        self.assertIsNone(state.original_layers)
        self.assertEqual(state.edit_log, [])

    def test_table_edit_updates_and_calls_back(self):
        state = WorkbenchState(layers=[_layer()])
        calls = []
        page = build_contract_config_page(state, on_edit=lambda reverted=False: calls.append(reverted))
        table = _find(page, "name", "Layers")
        browser_edit(table, 0, "layer_name", "Renamed")
        self.assertEqual(state.layers[0].layer_name, "Renamed")
        self.assertEqual(table.value.at[0, "layer_name"], "Renamed")
        self.assertEqual(calls, [False])

    def test_setup_phase_added_layer_kept_through_revert(self):
        # No layer baseline yet: an added layer is setup, not an edit.
        state = WorkbenchState(layers=[_layer()])
        page = build_contract_config_page(state)
        _find(page, "name", "Add layer").clicks += 1
        self.assertEqual(len(state.layers), 2)
        self.assertIsNone(state.original_layers)
        self.assertEqual(state.edit_log, [])
        state.revert_all_edits()
        self.assertEqual(len(state.layers), 2)

    def test_post_baseline_added_layer_logged_and_reverted(self):
        state = WorkbenchState(layers=[_layer()])
        page = build_contract_config_page(state)
        table = _find(page, "name", "Layers")
        browser_edit(table, 0, "occurrence_limit", 300_000.0)
        _find(page, "name", "Add layer").clicks += 1
        self.assertEqual(len(state.layers), 2)
        self.assertEqual(len(state.original_layers), 1)
        rec = state.edit_log[-1]
        self.assertEqual(
            (rec.entity, rec.record_key, rec.field, rec.old_value),
            ("layers", str(state.layers[1].layer_id), "__added__", None),
        )
        self.assertEqual(rec.new_value, state.layers[1].to_dict())
        self.assertEqual(len(table.value), 2)
        state.revert_all_edits()
        self.assertEqual(len(state.layers), 1)
        self.assertEqual(state.layers[0].occurrence_limit, 200_000.0)
        self.assertEqual(state.edit_log, [])

    def test_added_layer_on_loaded_version_snapshots_baseline(self):
        state = WorkbenchState(layers=[_layer()], loaded_version_id=7)
        page = build_contract_config_page(state)
        _find(page, "name", "Add layer").clicks += 1
        self.assertEqual([lyr.layer_id for lyr in state.original_layers], [1])
        self.assertEqual([r.field for r in state.edit_log], ["__added__"])

    def test_duplicate_layer_id_rejected(self):
        state = WorkbenchState(layers=[_layer()])
        calls = []
        page = build_contract_config_page(
            state, on_edit=lambda reverted=False: calls.append(reverted)
        )
        next(o for o in page.select() if getattr(o, "name", None) == "Layer ID").value = 1
        _find(page, "name", "Add layer").clicks += 1
        alert = next(o for o in page if hasattr(o, "alert_type"))
        self.assertEqual(alert.alert_type, "danger")
        self.assertIn("1", alert.object)
        self.assertEqual(len(state.layers), 1)
        self.assertEqual(state.edit_log, [])
        self.assertEqual(state.calc.refresh_count, 0)  # nothing to recalculate
        self.assertEqual(calls, [])

    def test_successful_edit_resets_danger_alert(self):
        state = WorkbenchState(layers=[_layer()])
        page = build_contract_config_page(state)
        table = _find(page, "name", "Layers")
        alert = next(o for o in page if hasattr(o, "alert_type"))
        browser_edit(table, 0, "layer_id", 9)
        self.assertEqual(alert.alert_type, "danger")
        browser_edit(table, 0, "occurrence_limit", 250_000.0)
        self.assertEqual(alert.alert_type, "success")

    def test_add_layer_not_logged_and_table_refreshes(self):
        state = WorkbenchState(layers=[_layer()])
        page = build_contract_config_page(state)
        table = _find(page, "name", "Layers")
        _find(page, "name", "Add layer").clicks += 1
        self.assertEqual(len(state.layers), 2)
        self.assertEqual(len(table.value), 2)
        self.assertEqual(state.edit_log, [])


if __name__ == "__main__":
    unittest.main()
