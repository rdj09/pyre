"""Pure event replay (app/project/events.py): spec section 3.3 rules, one test per rule."""

import json
import random
import unittest
from pathlib import Path

from app.frames import claims_to_frame, exposures_to_frame
from app.project.events import (
    ACTIVE,
    REVERTED,
    SUPERSEDED,
    UNDONE,
    Dataset,
    Event,
    MaterialCache,
    ReplayError,
    cell_history,
    change_rows,
    describe,
    replay,
)
from app.project.store import sha256_json
from app.service import build_contract_metadata, build_layer, parse_claims_csv, parse_exposures_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
CLAIMS = parse_claims_csv(DEMO / "claims_demo.csv")
EXPOSURES = parse_exposures_csv(DEMO / "exposures_demo.csv")
PAID = "cumulative_paid"
ROW0 = "CLM001|12"  # first claim, first development row (paid 50,000; status Open)


def _dataset(dataset_id, entity, obj):
    if entity == "layers":
        payload = [layer.to_dict() for layer in obj]
    else:
        payload = obj.to_dict()
    payload = json.loads(json.dumps(payload))
    return Dataset(dataset_id, entity, payload, sha256_json(payload), source="test")


def _layer(layer_id, limit=1_000_000.0):
    return build_layer(
        {"layer_id": layer_id, "layer_type": "EXCESS_OF_LOSS", "occurrence_limit": limit}
    )


def _contract(cedent="Acme"):
    return build_contract_metadata(
        {
            "contract_id": "C-1", "cedent_name": cedent, "trigger_basis": "LOD",
            "indexation_clause": "FULL_INDEXATION", "inception_date": "2023-01-01",
            "expiration_date": "2023-12-31",
        }
    )


class _Log:
    """Builds an event log the way ProjectSession would (seq 1, 2, ...)."""

    def __init__(self, datasets):
        self.datasets = {d.id: d for d in datasets}
        self.events = []

    def add(self, kind, **kw):
        seq = len(self.events) + 1
        self.events.append(Event(seq=seq, kind=kind, ts=f"t{seq:03d}", user="u", **kw))
        return seq

    def load(self, entity, dataset_id):
        return self.add("load_dataset", entity=entity, dataset_id=dataset_id)

    def set(self, entity, key, field, new, dataset_id=None):
        return self.add("set", entity=entity, record_key=key, field=field, new_value=new,
                        dataset_id=dataset_id)

    def state(self, **kw):
        return replay(self.datasets, self.events, **kw)

    def undo(self):
        return self.add("undo", target_seq=self.state().undo_stack[-1])

    def redo(self):
        return self.add("redo", target_seq=self.state().redo_stack[-1])


def _paid(state, row=0):
    return float(state.claims_frame.at[row, PAID])


class _Base(unittest.TestCase):
    def setUp(self):
        self.claims_ds = _dataset(1, "claims", CLAIMS)
        self.exposures_ds = _dataset(2, "exposures", EXPOSURES)
        self.log = _Log([self.claims_ds, self.exposures_ds])
        self.load_claims = self.log.load("claims", 1)


class TestLoadAndSet(_Base):
    def test_empty_log(self):
        state = replay({}, [])
        self.assertIsNone(state.claims)
        self.assertEqual(state.layers, [])
        self.assertFalse(state.can_undo or state.can_redo)
        self.assertEqual(state.cursor, 0)

    def test_load_dataset_makes_the_original_active(self):
        state = self.log.state()
        self.assertIs(state.claims, self.claims_ds.obj())
        self.assertIs(state.original_claims, state.claims)
        self.assertTrue(state.claims_frame.equals(claims_to_frame(CLAIMS)))
        self.assertEqual(state.status, {self.load_claims: ACTIVE})
        self.assertEqual(state.dataset_ids, {"claims": 1})

    def test_set_changes_current_never_the_original(self):
        seq = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        state = self.log.state()
        self.assertEqual(_paid(state), 1.0)
        self.assertEqual(float(claims_to_frame(state.original_claims).at[0, PAID]), 50_000.0)
        self.assertEqual(float(self.claims_ds.frame().at[0, PAID]), 50_000.0)
        self.assertEqual([e.seq for e in state.active], [seq])
        self.assertEqual(state.status[seq], ACTIVE)
        (rec,) = state.edit_records()
        self.assertEqual((rec.entity, rec.record_key, rec.field, rec.new_value),
                         ("claims", ROW0, PAID, 1.0))
        self.assertEqual(state.claims.to_dict()["claims"][0]["claims_development_history"][
            "cumulative_dev_paid"][0], 1.0)

    def test_claim_level_set_applies_to_every_row_of_the_claim(self):
        self.log.set("claims", ROW0, "status", "Closed", dataset_id=1)
        frame = self.log.state().claims_frame
        self.assertEqual(list(frame.loc[frame["claim_id"] == "CLM001", "status"]),
                         ["Closed", "Closed"])
        self.assertEqual(frame.at[2, "status"], "Open")

    def test_dates_are_stored_as_iso_text_and_replayed_as_dates(self):
        self.log.set("claims", ROW0, "report_date", "2023-02-03", dataset_id=1)
        state = self.log.state()
        self.assertEqual(state.claims[0].claims_meta_data.report_date.isoformat(), "2023-02-03")

    def test_an_edit_that_no_longer_fits_raises(self):
        self.log.set("claims", ROW0, "contract_limit", -5.0, dataset_id=1)
        with self.assertRaises(ReplayError):
            self.log.state()

    def test_edits_without_a_dataset_raise(self):
        log = _Log([])
        log.set("claims", ROW0, PAID, 1.0)
        with self.assertRaises(ReplayError):
            log.state()

    def test_unknown_record_raises(self):
        self.log.set("claims", "NOPE|12", PAID, 1.0, dataset_id=1)
        with self.assertRaises(ReplayError):
            self.log.state()


class TestUndoRedo(_Base):
    def test_undo_pops_the_latest_change_and_redo_reapplies_it(self):
        first = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        second = self.log.set("claims", ROW0, PAID, 2.0, dataset_id=1)
        undo = self.log.undo()
        state = self.log.state()
        self.assertEqual(_paid(state), 1.0)
        self.assertEqual(state.status[second], UNDONE)
        self.assertEqual(state.status[first], ACTIVE)
        self.assertEqual(state.redo_stack, [second])
        self.assertNotIn(undo, state.status)  # undo/redo are not change events
        self.log.redo()
        state = self.log.state()
        self.assertEqual(_paid(state), 2.0)
        self.assertEqual(state.status[second], ACTIVE)
        self.assertFalse(state.can_redo)

    def test_undo_twice_and_redo_in_reverse_order(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        b = self.log.set("claims", "CLM002|12", PAID, 2.0, dataset_id=1)
        self.log.undo()
        self.log.undo()
        state = self.log.state()
        self.assertEqual(state.redo_stack, [b, a])
        self.assertEqual(state.claims_frame.at[0, PAID], 50_000.0)
        self.log.redo()
        state = self.log.state()
        self.assertEqual([e.seq for e in state.active], [a])

    def test_undo_back_to_nothing_is_the_original_object(self):
        self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.undo()
        self.log.undo()  # the load itself
        state = self.log.state()
        self.assertIsNone(state.claims)
        self.assertEqual(state.status[self.load_claims], UNDONE)

    def test_a_new_change_clears_the_redo_stack(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.undo()
        b = self.log.set("claims", ROW0, PAID, 3.0, dataset_id=1)
        state = self.log.state()
        self.assertEqual(state.redo_stack, [])
        self.assertEqual(state.status[a], UNDONE)
        self.assertEqual(state.status[b], ACTIVE)
        self.log.add("redo", target_seq=a)
        with self.assertRaises(ReplayError):
            self.log.state()

    def test_undo_must_name_the_latest_change(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.set("claims", ROW0, PAID, 2.0, dataset_id=1)
        self.log.add("undo", target_seq=a)
        with self.assertRaisesRegex(ReplayError, "latest change"):
            self.log.state()

    def test_nothing_to_undo_or_redo_raises(self):
        log = _Log([])
        log.add("undo")
        with self.assertRaisesRegex(ReplayError, "nothing to undo"):
            log.state()
        log = _Log([])
        log.add("redo")
        with self.assertRaisesRegex(ReplayError, "nothing to redo"):
            log.state()

    def test_every_change_kind_is_undoable(self):
        self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        for kind, kw in [
            ("revert_cell", {"entity": "claims", "record_key": ROW0, "field": PAID}),
            ("revert_all", {}),
            ("setting", {"entity": "settings", "record_key": "aggregate",
                         "field": "random_seed", "new_value": 7}),
        ]:
            with self.subTest(kind=kind):
                before = self.log.state()
                self.log.add(kind, **kw)
                self.log.undo()
                after = self.log.state()
                self.assertEqual(_paid(after), _paid(before))
                self.assertEqual(after.settings, before.settings)


class TestReverts(_Base):
    def test_revert_cell_goes_back_to_the_original_value(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        b = self.log.set("claims", ROW0, PAID, 2.0, dataset_id=1)
        other = self.log.set("claims", "CLM002|12", PAID, 9.0, dataset_id=1)
        rev = self.log.add("revert_cell", entity="claims", record_key=ROW0, field=PAID)
        state = self.log.state()
        self.assertEqual(_paid(state), 50_000.0)
        self.assertEqual((state.status[a], state.status[b]), (REVERTED, REVERTED))
        self.assertEqual(state.status[other], ACTIVE)
        self.assertEqual(state.status[rev], ACTIVE)
        self.log.undo()
        state = self.log.state()
        self.assertEqual(_paid(state), 2.0)
        self.assertEqual(state.status[b], ACTIVE)
        self.assertEqual(state.status[rev], UNDONE)

    def test_revert_cell_of_a_claim_level_field_matches_any_row_of_the_claim(self):
        a = self.log.set("claims", ROW0, "status", "Closed", dataset_id=1)
        self.log.add("revert_cell", entity="claims", record_key="CLM001|24", field="status")
        state = self.log.state()
        self.assertEqual(state.status[a], REVERTED)
        self.assertIs(state.claims, state.original_claims)

    def test_revert_all_per_entity_and_for_everything(self):
        self.log.load("exposures", 2)
        c = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        x = self.log.set("exposures", "EXP2022", "exposure_value", 5.0, dataset_id=2)
        s = self.log.add("setting", entity="settings", record_key="aggregate",
                         field="random_seed", new_value=7)
        self.log.add("revert_all", entity="claims")
        state = self.log.state()
        self.assertEqual(state.status[c], REVERTED)
        self.assertEqual((state.status[x], state.status[s]), (ACTIVE, ACTIVE))
        self.assertIs(state.claims, state.original_claims)
        self.log.add("revert_all")
        state = self.log.state()
        self.assertEqual(state.active, [])
        self.assertEqual(state.settings, {})
        self.assertIs(state.exposures, state.original_exposures)
        self.assertEqual({state.status[x], state.status[s]}, {REVERTED})

    def test_edits_after_a_revert_apply_on_top(self):
        self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.add("revert_all")
        later = self.log.set("claims", ROW0, PAID, 4.0, dataset_id=1)
        state = self.log.state()
        self.assertEqual(_paid(state), 4.0)
        self.assertEqual([e.seq for e in state.active], [later])


class TestLoadDatasetSupersedes(_Base):
    def test_new_original_supersedes_edits_of_that_entity_only(self):
        self.log.datasets[3] = _dataset(3, "claims", CLAIMS[:2])
        self.log.load("exposures", 2)
        c = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        x = self.log.set("exposures", "EXP2022", "exposure_value", 5.0, dataset_id=2)
        reload = self.log.load("claims", 3)
        state = self.log.state()
        self.assertEqual(state.status[c], SUPERSEDED)
        self.assertEqual(state.status[self.load_claims], SUPERSEDED)
        self.assertEqual(state.status[reload], ACTIVE)
        self.assertEqual(state.status[x], ACTIVE)
        self.assertEqual(len(state.claims), 2)
        self.assertIs(state.original_claims, self.log.datasets[3].obj())
        self.log.undo()
        state = self.log.state()
        self.assertEqual(state.status[c], ACTIVE)
        self.assertEqual(state.dataset_ids["claims"], 1)
        self.assertEqual(_paid(state), 1.0)


class TestRestoreVersion(_Base):
    def test_restore_resets_to_the_version_and_later_events_apply_on_top(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        cursor = a  # Save Version here
        b = self.log.set("claims", "CLM002|12", PAID, 2.0, dataset_id=1)
        self.log.add("revert_all")
        restore = self.log.add("restore_version", target_seq=cursor, version_id=1)
        state = self.log.state()
        self.assertEqual([e.seq for e in state.active], [a])
        self.assertEqual(state.status[b], REVERTED)
        self.assertEqual(state.status[restore], ACTIVE)
        c = self.log.set("claims", "CLM003|12", PAID, 3.0, dataset_id=1)
        self.assertEqual([e.seq for e in self.log.state().active], [a, c])
        self.log.undo()
        self.log.undo()  # the restore
        self.assertEqual(self.log.state().active, [])

    def test_restore_reactivates_edits_undone_after_the_version(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.undo()
        self.log.set("claims", ROW0, PAID, 5.0, dataset_id=1)  # a is now undone for good
        self.log.add("restore_version", target_seq=a, version_id=1)
        state = self.log.state()
        self.assertEqual(_paid(state), 1.0)
        self.assertEqual(state.status[a], ACTIVE)

    def test_restore_brings_back_the_version_originals(self):
        self.log.datasets[3] = _dataset(3, "claims", CLAIMS[:1])
        cursor = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.load("claims", 3)
        self.log.add("restore_version", target_seq=cursor, version_id=1)
        state = self.log.state()
        self.assertEqual(state.dataset_ids["claims"], 1)
        self.assertEqual(len(state.claims), 3)
        self.assertEqual(_paid(state), 1.0)

    def test_restore_to_cursor_zero_is_the_empty_state(self):
        self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.add("restore_version", target_seq=0)
        state = self.log.state()
        self.assertIsNone(state.claims)
        self.assertEqual(state.active, [])

    def test_restore_of_a_restored_version_nests(self):
        a = self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.add("revert_all")
        r1 = self.log.add("restore_version", target_seq=a, version_id=1)
        cursor2 = self.log.set("claims", "CLM002|12", PAID, 2.0, dataset_id=1)
        self.log.add("revert_all")
        self.log.add("restore_version", target_seq=cursor2, version_id=2)
        state = self.log.state()
        self.assertEqual([e.seq for e in state.active], [a, cursor2])
        self.assertGreater(cursor2, r1)

    def test_restore_cursor_must_be_in_the_past(self):
        self.log.add("restore_version", target_seq=99)
        with self.assertRaises(ReplayError):
            self.log.state()


class TestSettingsLayersContract(unittest.TestCase):
    def test_setting_changes_fold_latest_wins_and_undo(self):
        log = _Log([])
        log.add("setting", entity="settings", record_key="aggregate", field="random_seed",
                new_value=1)
        log.add("setting", entity="settings", record_key="aggregate", field="random_seed",
                new_value=2)
        log.add("setting", entity="settings", record_key="burn_cost", field="weights",
                new_value={"2022": 0.5})
        self.assertEqual(log.state().settings, {
            "aggregate": {"random_seed": 2}, "burn_cost": {"weights": {"2022": 0.5}},
        })
        log.undo()
        log.undo()
        self.assertEqual(log.state().settings, {"aggregate": {"random_seed": 1}})

    def test_layers_add_set_remove_and_cell_reverts(self):
        log = _Log([_dataset(1, "layers", [_layer(1)])])
        log.load("layers", 1)
        add = log.add("add_layer", entity="layers", record_key="2", field="__added__",
                      new_value=json.loads(json.dumps(_layer(2).to_dict())))
        set2 = log.set("layers", "2", "occurrence_limit", 5.0)
        set1 = log.set("layers", "1", "layer_type", "QUOTA_SHARE")
        state = log.state()
        self.assertEqual([lyr.layer_id for lyr in state.layers], [1, 2])
        self.assertEqual(state.layers[1].occurrence_limit, 5.0)
        self.assertEqual(state.layers[0].layer_type.name, "QUOTA_SHARE")
        self.assertEqual(state.original_layers[0].layer_type.name, "EXCESS_OF_LOSS")
        self.assertEqual([r.field for r in state.edit_records()],
                         ["__added__", "occurrence_limit", "layer_type"])
        log.add("revert_cell", entity="layers", record_key="2", field="__added__")
        state = log.state()
        self.assertEqual([lyr.layer_id for lyr in state.layers], [1])
        self.assertEqual((state.status[add], state.status[set2], state.status[set1]),
                         (REVERTED, REVERTED, ACTIVE))
        remove = log.add("remove_layer", entity="layers", record_key="1", field="__removed__",
                         old_value=state.layers[0].to_dict())
        self.assertEqual(log.state().layers, [])
        self.assertEqual(log.state().edit_records()[-1].field, "__removed__")
        log.add("revert_cell", entity="layers", record_key="1", field="__removed__")
        state = log.state()
        self.assertEqual(state.layers[0].layer_type.name, "QUOTA_SHARE")  # set1 still active
        self.assertEqual(state.status[remove], REVERTED)

    def test_adding_an_existing_layer_raises(self):
        log = _Log([_dataset(1, "layers", [_layer(1)])])
        log.load("layers", 1)
        log.add("add_layer", entity="layers", record_key="1",
                new_value=json.loads(json.dumps(_layer(1).to_dict())))
        with self.assertRaises(ReplayError):
            log.state()

    def test_contract_field_edits(self):
        log = _Log([_dataset(1, "contract", _contract())])
        log.load("contract", 1)
        log.set("contract", "contract", "cedent_name", "Beta")
        state = log.state()
        self.assertEqual(state.contract_metadata.cedent_name, "Beta")
        self.assertEqual(state.original_contract.cedent_name, "Acme")
        log.set("contract", "contract", "no_such_field", 1)
        with self.assertRaises(ReplayError):
            log.state()


class TestPurity(_Base):
    def test_order_independent_and_repeatable(self):
        self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.undo()
        self.log.set("claims", ROW0, "status", "Closed", dataset_id=1)
        expected = self.log.state()
        shuffled = list(self.log.events)
        random.Random(4).shuffle(shuffled)
        again = replay(self.log.datasets, shuffled)
        self.assertTrue(again.claims_frame.equals(expected.claims_frame))
        self.assertEqual(again.status, expected.status)
        self.assertEqual(again.undo_stack, expected.undo_stack)

    def test_duplicate_seq_raises(self):
        events = self.log.events + [self.log.events[0]]
        with self.assertRaises(ReplayError):
            replay(self.log.datasets, events)

    def test_cache_never_changes_the_result(self):
        cache = MaterialCache(size=2)
        for i in range(5):
            self.log.set("claims", ROW0, PAID, float(i), dataset_id=1)
            cached = self.log.state(cache=cache)
            fresh = self.log.state()
            self.assertTrue(cached.claims_frame.equals(fresh.claims_frame))
            self.assertEqual(cached.claims.to_dict(), fresh.claims.to_dict())
        self.log.undo()
        self.assertEqual(_paid(self.log.state(cache=cache)), 3.0)

    def test_exposure_frame_round_trip(self):
        self.log.load("exposures", 2)
        self.log.set("exposures", "EXP2023", "exposure_type", "WRITTEN", dataset_id=2)
        state = self.log.state()
        self.assertEqual(state.exposures_frame.at[1, "exposure_type"], "WRITTEN")
        self.assertTrue(exposures_to_frame(state.original_exposures).equals(
            exposures_to_frame(EXPOSURES)))


class TestPartialRebuild(unittest.TestCase):
    """audit.rebuild_records: rebuilding only the edited records equals a full rebuild."""

    def test_claims_and_exposures_match_a_full_rebuild(self):
        from app.audit import apply_claims_edit, apply_exposures_edit, rebuild_records
        from app.service import claims_from_frame, exposures_from_frame

        frame = claims_to_frame(CLAIMS)
        for row, column, value in ((1, "cumulative_paid", 3.0), (0, "status", "Closed"),
                                   (3, "loss_date", "2021-05-05")):
            with self.subTest(column=column):
                new_frame, fast, _ = apply_claims_edit(frame, row, column, value, CLAIMS)
                self.assertEqual(fast.to_dict(), claims_from_frame(new_frame).to_dict())
        exposures = exposures_to_frame(EXPOSURES)
        new_frame, fast, _ = apply_exposures_edit(exposures, 1, "exposure_value", 9.0, EXPOSURES)
        self.assertEqual(fast.to_dict(), exposures_from_frame(new_frame).to_dict())
        # A base that does not line up with the frame falls back to a full rebuild.
        rebuilt = rebuild_records("claims", frame, CLAIMS[:1], ["CLM001"])
        self.assertEqual(rebuilt.to_dict(), CLAIMS.to_dict())

    def test_invalid_edit_still_raises(self):
        from app.audit import apply_claims_edit

        with self.assertRaises(ValueError):
            apply_claims_edit(claims_to_frame(CLAIMS), 0, "contract_limit", -1.0, CLAIMS)


class TestViews(_Base):
    def test_cell_history_lists_every_value_including_undo(self):
        self.log.set("claims", ROW0, PAID, 1.0, dataset_id=1)
        self.log.set("claims", "CLM002|12", PAID, 7.0, dataset_id=1)  # another cell
        self.log.set("claims", ROW0, PAID, 2.0, dataset_id=1)
        self.log.undo()
        self.log.add("revert_cell", entity="claims", record_key=ROW0, field=PAID)
        rows = cell_history(self.log.datasets, self.log.events, "claims", ROW0, PAID)
        self.assertEqual([r["value"] for r in rows], [50_000.0, 1.0, 2.0, 1.0, 50_000.0])
        self.assertEqual([r["kind"] for r in rows],
                         ["load_dataset", "set", "set", "undo", "revert_cell"])

    def test_change_rows_have_original_before_after_and_status(self):
        seq = self.log.add("set", entity="claims", record_key=ROW0, field="status",
                           old_value="Open", new_value="Closed", dataset_id=1)
        self.log.undo()
        state = self.log.state()
        rows = change_rows(self.log.datasets, self.log.events, state)
        self.assertEqual([r["seq"] for r in rows], [self.load_claims, seq])
        row = rows[1]
        self.assertEqual((row["original"], row["before"], row["after"], row["status"]),
                         ("Open", "Open", "Closed", UNDONE))
        self.assertIn("3 claim(s)", rows[0]["after"])

    def test_describe(self):
        e = Event(seq=1, kind="set", entity="claims", record_key=ROW0, field=PAID, new_value=1)
        self.assertIn("cumulative_paid", describe(e))
        self.assertEqual(describe(Event(seq=1, kind="revert_all")), "revert all edits")


if __name__ == "__main__":
    unittest.main()
