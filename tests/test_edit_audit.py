import copy
import json
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from app.audit import (
    CLAIMS_EDITABLE,
    EXPOSURES_EDITABLE,
    LAYERS_EDITABLE,
    EditRecord,
    apply_claims_edit,
    apply_exposures_edit,
    apply_layer_edit,
    original_vs_current_rows,
)
from app.service import PricingResults, build_layer, parse_claims_csv, parse_exposures_csv
from app.state import WorkbenchState
from pyre.enums import ContractType

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


def _loaded_state():
    state = WorkbenchState()
    state.set_loaded_data(
        claims=parse_claims_csv(DEMO / "claims_demo.csv"),
        exposures=parse_exposures_csv(DEMO / "exposures_demo.csv"),
    )
    return state


class TestEditAudit(unittest.TestCase):
    def setUp(self):
        self.state = _loaded_state()
        self.frame = self.state.claims_frame
        self.layer = build_layer({"layer_id": 1, "layer_type": "EXCESS_OF_LOSS"})

    def test_valid_claims_edit_logs_and_rebuilds(self):
        old = float(self.frame.at[0, "cumulative_incurred"])
        key = f"{self.frame.at[0, 'claim_id']}|{int(self.frame.at[0, 'development_month'])}"
        new_frame, claims, rec = apply_claims_edit(self.frame, 0, "cumulative_incurred", old + 5)
        self.assertEqual(rec.entity, "claims")
        self.assertEqual(rec.record_key, key)
        self.assertEqual(rec.old_value, old)
        self.assertEqual(rec.new_value, old + 5)
        h = claims[0].to_dict()["claims_development_history"]
        self.assertIn(old + 5, h["cumulative_dev_incurred"])
        self.assertEqual(new_frame.at[0, "cumulative_incurred"], old + 5)

    def test_claim_level_edit_written_to_all_rows(self):
        cid = self.frame.at[0, "claim_id"]
        n = int((self.frame["claim_id"] == cid).sum())
        self.assertGreater(n, 1)
        new_frame, claims, rec = apply_claims_edit(self.frame, 0, "status", "Closed")
        self.assertTrue((new_frame.loc[new_frame["claim_id"] == cid, "status"] == "Closed").all())
        self.assertEqual(claims[0].claims_meta_data.status, "Closed")
        self.assertEqual(rec.new_value, "Closed")

    def test_original_untouched(self):
        from app.frames import claims_to_frame
        from app.pages.data_loading import _handle_claims_edit

        s = self.state
        orig_dict = copy.deepcopy([c.to_dict() for c in s.original_claims])
        orig_frame = claims_to_frame(s.original_claims)
        self.assertIsNone(_handle_claims_edit(s, 0, "cumulative_paid", 123.0))
        self.assertIsNone(_handle_claims_edit(s, 0, "status", "Closed"))
        self.assertIsNot(s.claims, s.original_claims)
        self.assertEqual(claims_to_frame(s.claims).at[0, "cumulative_paid"], 123.0)
        self.assertEqual([c.to_dict() for c in s.original_claims], orig_dict)
        self.assertTrue(claims_to_frame(s.original_claims).equals(orig_frame))

    def test_original_exposures_untouched(self):
        from app.frames import exposures_to_frame
        from app.pages.data_loading import _handle_exposures_edit

        s = self.state
        orig_frame = exposures_to_frame(s.original_exposures)
        self.assertIsNone(_handle_exposures_edit(s, 0, "exposure_value", 4321.0))
        self.assertIsNot(s.exposures, s.original_exposures)
        self.assertEqual(exposures_to_frame(s.exposures).at[0, "exposure_value"], 4321.0)
        self.assertTrue(exposures_to_frame(s.original_exposures).equals(orig_frame))

    def test_edit_after_revert_does_not_mutate_original(self):
        from app.frames import claims_to_frame, exposures_to_frame
        from app.pages.data_loading import _handle_claims_edit, _handle_exposures_edit

        s = self.state
        orig_claims = claims_to_frame(s.original_claims)
        orig_exposures = exposures_to_frame(s.original_exposures)
        _handle_claims_edit(s, 0, "cumulative_paid", 1.0)
        _handle_exposures_edit(s, 0, "exposure_value", 2.0)
        s.revert_all_edits()
        self.assertIsNone(_handle_claims_edit(s, 0, "cumulative_paid", 3.0))
        self.assertIsNone(_handle_exposures_edit(s, 0, "exposure_value", 4.0))
        self.assertEqual(len(s.edit_log), 2)
        self.assertTrue(claims_to_frame(s.original_claims).equals(orig_claims))
        self.assertTrue(exposures_to_frame(s.original_exposures).equals(orig_exposures))
        self.assertEqual(claims_to_frame(s.claims).at[0, "cumulative_paid"], 3.0)

    def test_bad_date_rejected_frame_unchanged(self):
        before = self.frame.copy(deep=True)
        with self.assertRaisesRegex(ValueError, "loss_date"):
            apply_claims_edit(self.frame, 0, "loss_date", "2021-13-01")
        self.assertTrue(self.frame.equals(before))

    def test_date_edit_accepts_iso(self):
        _, claims, rec = apply_claims_edit(self.frame, 0, "report_date", "2030-02-03")
        self.assertEqual(rec.new_value, date(2030, 2, 3))
        self.assertEqual(claims[0].claims_meta_data.report_date, date(2030, 2, 3))

    def test_key_columns_rejected(self):
        for col in ("claim_id", "development_month", "currency"):
            with self.subTest(col=col), self.assertRaises(KeyError):
                apply_claims_edit(self.frame, 0, col, "x")
        with self.assertRaises(KeyError):
            apply_exposures_edit(self.state.exposures_frame, 0, "exposure_id", "x")
        with self.assertRaises(KeyError):
            apply_layer_edit([self.layer], 1, "layer_id", 2)
        self.assertNotIn("layer_id", LAYERS_EDITABLE)
        self.assertFalse({"claim_id", "development_month", "currency"} & CLAIMS_EDITABLE)
        self.assertFalse({"exposure_id", "currency"} & EXPOSURES_EDITABLE)

    def test_noop_edit_returns_none(self):
        v = self.frame.at[0, "cumulative_paid"]
        new_frame, _, rec = apply_claims_edit(self.frame, 0, "cumulative_paid", float(v))
        self.assertIsNone(rec)
        self.assertTrue(new_frame.equals(self.frame))
        d = self.frame.at[0, "loss_date"]
        self.assertIsNone(apply_claims_edit(self.frame, 0, "loss_date", d.isoformat())[2])

    def test_negative_exposure_limit_rejected(self):
        with self.assertRaisesRegex(ValueError, "limit cannot be negative"):
            apply_exposures_edit(self.state.exposures_frame, 0, "limit", -1)

    def test_exposure_edit_logs(self):
        f = self.state.exposures_frame
        new_frame, exps, rec = apply_exposures_edit(f, 0, "exposure_value", 777.0)
        self.assertEqual(rec.entity, "exposures")
        self.assertEqual(rec.record_key, f.at[0, "exposure_id"])
        self.assertEqual(exps[0].exposure_values.exposure_value, 777.0)

    def test_layer_edit_validates_and_copies(self):
        with self.assertRaises(TypeError):
            apply_layer_edit([self.layer], 1, "layer_type", "NOT_A_TYPE")
        before = self.layer.to_dict()
        layers, rec = apply_layer_edit([self.layer], 1, "occurrence_limit", 500.0)
        self.assertEqual(layers[0].occurrence_limit, 500.0)
        self.assertEqual(self.layer.to_dict(), before)
        self.assertEqual(
            (rec.entity, rec.record_key, rec.field), ("layers", "1", "occurrence_limit")
        )
        layers, rec = apply_layer_edit([self.layer], 1, "layer_type", "QUOTA_SHARE")
        self.assertEqual(layers[0].layer_type, ContractType.QUOTA_SHARE)
        self.assertEqual(rec.new_value, ContractType.QUOTA_SHARE)

    def test_layer_json_field_and_bad_json(self):
        layers, _ = apply_layer_edit([self.layer], 1, "subject_lines_of_business", '["A","B"]')
        self.assertEqual(layers[0].subject_lines_of_business, ["A", "B"])
        with self.assertRaises(ValueError):
            apply_layer_edit([self.layer], 1, "subject_lines_of_business", "[oops")
        same = self.layer.occurrence_limit
        self.assertIsNone(apply_layer_edit([self.layer], 1, "occurrence_limit", same)[1])

    def test_edit_record_row_round_trip(self):
        rec = EditRecord(
            "claims",
            "C|12",
            "loss_date",
            date(2020, 1, 2),
            date(2021, 3, 4),
            "2026-01-01T00:00:00+00:00",
            "me",
        )
        row = rec.to_row()
        self.assertEqual(row["old_value"], '"2020-01-02"')
        back = EditRecord.from_row(row)
        self.assertEqual(back.old_value, "2020-01-02")
        self.assertEqual(back.new_value, "2021-03-04")
        rec2 = EditRecord(
            "layers", "1", "layer_type", ContractType.QUOTA_SHARE, float("nan"), "t", "u"
        )
        back2 = EditRecord.from_row(rec2.to_row())
        self.assertEqual(back2.old_value, "QUOTA_SHARE")
        self.assertIsNone(back2.new_value)

    def test_revert_all_edits(self):
        s = self.state
        s.original_layers = [self.layer]
        s.layers = [self.layer]
        s.claims_frame, s.claims, rec = apply_claims_edit(s.claims_frame, 0, "status", "Closed")
        s.edit_log.append(rec)
        s.layers, lrec = apply_layer_edit(s.layers, 1, "occurrence_limit", 9.0)
        s.edit_log.append(lrec)
        self.assertTrue(s.has_edits())
        s.revert_all_edits()
        self.assertFalse(s.has_edits())
        self.assertGreater(s.calc.refresh_count, 0)  # the revert recalculated (R5)
        self.assertIs(s.claims, s.original_claims)
        self.assertNotEqual(s.claims_frame.at[0, "status"], "Closed")
        self.assertEqual(s.layers[0].occurrence_limit, self.layer.occurrence_limit)

    def test_added_layer_row_in_original_vs_current(self):
        from types import SimpleNamespace

        added = build_layer({"layer_id": 2, "layer_type": "EXCESS_OF_LOSS"})
        rec = EditRecord("layers", "2", "__added__", None, added.to_dict(), "t", "u")
        original = SimpleNamespace(claims=None, exposures=None, layers=[self.layer])
        current = SimpleNamespace(claims=None, exposures=None, layers=[self.layer, added])
        (row,) = original_vs_current_rows(original, current, [rec])
        self.assertEqual(row["field"], "__added__")
        self.assertEqual(row["original_value"], "null")
        self.assertEqual(json.loads(row["current_value"])["layer_id"], 2)
        self.assertEqual(json.loads(row["current_value"])["layer_type"], "EXCESS_OF_LOSS")

    def test_revert_keeps_log_of_entity_without_original(self):
        s = WorkbenchState(layers=[self.layer], original_layers=[self.layer])
        s.edit_log.append(EditRecord("claims", "C|12", "status", "a", "b", "t", "u"))
        s.layers, lrec = apply_layer_edit(s.layers, 1, "occurrence_limit", 9.0)
        s.edit_log.append(lrec)
        s.revert_all_edits()
        self.assertEqual([r.entity for r in s.edit_log], ["claims"])
        self.assertEqual(s.layers[0].occurrence_limit, self.layer.occurrence_limit)

    def test_nat_encodes_as_null(self):
        import pandas as pd

        rec = EditRecord("claims", "C|12", "loss_date", pd.NaT, date(2021, 1, 1), "t", "u")
        self.assertEqual(rec.to_row()["old_value"], "null")
        self.assertIsNone(EditRecord.from_row(rec.to_row()).old_value)

    def test_non_finite_and_bool_numbers_rejected(self):
        import numpy as np

        for bad in (float("nan"), float("inf"), "-inf", True, np.bool_(False)):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "cumulative_paid"):
                    apply_claims_edit(self.frame, 0, "cumulative_paid", bad)
                with self.assertRaisesRegex(ValueError, "occurrence_limit"):
                    apply_layer_edit([self.layer], 1, "occurrence_limit", bad)
        # A numpy bool (what Panel converts a bool-column edit to) is still a valid boolean.
        current = bool(self.frame.at[0, "claim_in_xs_of_deductible"])
        flipped = np.bool_(not current)
        _, _, rec = apply_claims_edit(self.frame, 0, "claim_in_xs_of_deductible", flipped)
        self.assertIs(rec.new_value, not current)

    def test_mark_inputs_changed_recalculates(self):
        # Spec 5.3: results are always current (no results_stale flag); with nothing to
        # price the recalculation leaves no results.
        s = WorkbenchState()
        s.results = PricingResults(pd.DataFrame(), pd.DataFrame())
        s.mark_inputs_changed()
        self.assertIsNone(s.results)
        self.assertEqual(s.stale_models, set())

    def test_set_loaded_data_clears_entity_log(self):
        s = self.state
        s.edit_log.append(EditRecord("claims", "k", "status", "a", "b", "t", "u"))
        s.edit_log.append(EditRecord("exposures", "k", "limit", 1, 2, "t", "u"))
        s.set_loaded_data(claims=s.claims)
        self.assertEqual([r.entity for r in s.edit_log], ["exposures"])


if __name__ == "__main__":
    unittest.main()
