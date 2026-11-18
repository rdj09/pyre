"""Validated project commands (app/project/session.py): validate, commit, then update."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.project.bundle import read_version_export
from app.project.session import EditRejected, ProjectSession
from app.project.store import ProjectError
from app.service import build_contract_metadata, build_layer, parse_claims_csv, parse_exposures_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


def _contract(**overrides):
    form = {
        "contract_id": "C-1", "cedent_name": "Acme", "trigger_basis": "LOD",
        "indexation_clause": "FULL_INDEXATION", "inception_date": "2023-01-01",
        "expiration_date": "2023-12-31",
    }
    form.update(overrides)
    return build_contract_metadata(form)


def _layer(layer_id, limit=1_000_000.0):
    return build_layer({"layer_id": layer_id, "layer_type": "EXCESS_OF_LOSS",
                        "occurrence_limit": limit})


class _SessionCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.session = ProjectSession.create(self.tmp / "p", "Test")
        self.addCleanup(self.session.close)
        self.session.load_many([
            ("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo"),
            ("exposures", parse_exposures_csv(DEMO / "exposures_demo.csv"), "demo"),
        ])

    def n_events(self):
        return len(self.session.store.events())


class TestCellEdits(_SessionCase):
    def test_valid_edit_is_committed_and_replayed(self):
        event = self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        self.assertEqual((event.kind, event.record_key, event.old_value, event.new_value),
                         ("set", "CLM001|12", 50_000.0, 10.0))
        self.assertEqual(event.dataset_id, self.session.state.datasets["claims"].id)
        self.assertEqual(self.session.store.events()[-1], event)
        self.assertEqual(self.session.state.claims_frame.at[0, "cumulative_paid"], 10.0)

    def test_invalid_values_and_key_columns_store_nothing(self):
        before = self.n_events()
        with self.assertRaises(ValueError):
            self.session.set_cell("claims", 0, "contract_limit", -1.0)
        with self.assertRaises(KeyError):
            self.session.set_cell("claims", 0, "claim_id", "X")
        with self.assertRaises(IndexError):
            self.session.set_cell("exposures", 99, "exposure_value", 1.0)
        with self.assertRaises(EditRejected):
            self.session.set_cell("layers", 0, "x", 1)
        self.assertEqual(self.n_events(), before)

    def test_noop_edit_stores_nothing(self):
        before = self.n_events()
        self.assertIsNone(self.session.set_cell("claims", 0, "cumulative_paid", 50_000.0))
        self.assertEqual(self.n_events(), before)

    def test_a_failed_commit_leaves_the_state_unchanged(self):
        state = self.session.state
        with mock.patch.object(self.session.store, "commit", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        self.assertIs(self.session.state, state)
        self.assertEqual(self.session.state.claims_frame.at[0, "cumulative_paid"], 50_000.0)

    def test_row_of(self):
        self.assertEqual(self.session.row_of("claims", "CLM001|24"), 1)
        self.assertEqual(self.session.row_of("exposures", "EXP2023"), 1)
        with self.assertRaises(EditRejected):
            self.session.row_of("claims", "NOPE|12")


class TestUndoRevertRestore(_SessionCase):
    def test_undo_redo_and_their_descriptions(self):
        self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        self.assertIn("cumulative_paid", self.session.undo_description())
        self.assertIsNone(self.session.redo_description())
        self.session.undo()
        self.assertEqual(self.session.state.claims_frame.at[0, "cumulative_paid"], 50_000.0)
        self.assertIn("cumulative_paid", self.session.redo_description())
        self.session.redo()
        self.assertEqual(self.session.state.claims_frame.at[0, "cumulative_paid"], 10.0)
        with self.assertRaisesRegex(EditRejected, "Nothing to redo"):
            self.session.redo()

    def test_nothing_to_undo(self):
        fresh = ProjectSession.create(self.tmp / "empty")
        self.addCleanup(fresh.close)
        with self.assertRaisesRegex(EditRejected, "Nothing to undo"):
            fresh.undo()

    def test_revert_cell_records_before_and_original(self):
        self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        event = self.session.revert_cell("claims", "CLM001|12", "cumulative_paid")
        self.assertEqual((event.old_value, event.new_value), (10.0, 50_000.0))
        self.assertIsNone(self.session.revert_cell("claims", "CLM001|12", "cumulative_paid"))

    def test_revert_that_would_make_the_data_invalid_is_rejected(self):
        self.session.set_cell("exposures", 0, "exposure_period_end", "2030-12-31")
        self.session.set_cell("exposures", 0, "exposure_period_start", "2030-06-01")
        before = self.n_events()
        with self.assertRaises(EditRejected):
            self.session.revert_cell("exposures", "EXP2022", "exposure_period_end")
        self.assertEqual(self.n_events(), before)

    def test_revert_all(self):
        self.assertIsNone(self.session.revert_all())
        self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        self.session.set_cell("exposures", 0, "exposure_value", 5.0)
        self.session.revert_all("claims")
        self.assertEqual([e.entity for e in self.session.state.active], ["exposures"])
        self.session.revert_all()
        self.assertEqual(self.session.state.active, [])

    def test_restore_version(self):
        self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        vid = self.session.save_version("v1")
        self.session.set_cell("claims", 0, "cumulative_paid", 20.0)
        event = self.session.restore_version(vid)
        self.assertEqual((event.kind, event.version_id), ("restore_version", vid))
        self.assertEqual(self.session.state.claims_frame.at[0, "cumulative_paid"], 10.0)
        self.session.undo()
        self.assertEqual(self.session.state.claims_frame.at[0, "cumulative_paid"], 20.0)


class TestLayersContractSettings(_SessionCase):
    def test_layers_during_setup_replace_the_original(self):
        self.session.add_layer(_layer(1))
        self.session.add_layer(_layer(2))
        self.assertEqual(self.session.state.active, [])
        self.assertEqual([lyr.layer_id for lyr in self.session.state.original_layers], [1, 2])
        self.session.remove_layer(2)
        self.assertEqual([lyr.layer_id for lyr in self.session.state.original_layers], [1])
        self.session.undo()
        self.assertEqual(len(self.session.state.layers), 2)

    def test_after_a_layer_edit_adds_and_removes_are_edits(self):
        self.session.add_layer(_layer(1))
        self.session.set_layer_field(1, "occurrence_limit", 5.0)
        self.assertFalse(self.session.layers_setup_phase())
        add = self.session.add_layer(_layer(2))
        remove = self.session.remove_layer(1)
        self.assertEqual((add.kind, remove.kind), ("add_layer", "remove_layer"))
        self.session.revert_all()
        self.assertEqual([lyr.layer_id for lyr in self.session.state.layers], [1])
        self.assertEqual(self.session.state.layers[0].occurrence_limit, 1_000_000.0)

    def test_after_a_saved_version_adds_are_edits(self):
        self.session.add_layer(_layer(1))
        self.session.save_version("v")
        self.assertEqual(self.session.add_layer(_layer(2)).kind, "add_layer")

    def test_layer_validation(self):
        self.session.add_layer(_layer(1))
        with self.assertRaises(EditRejected):
            self.session.add_layer(_layer(1))
        with self.assertRaises(EditRejected):
            self.session.remove_layer(9)
        with self.assertRaises((TypeError, ValueError)):
            self.session.set_layer_field(1, "layer_type", "NOT_A_TYPE")
        self.assertIsNone(self.session.set_layer_field(1, "occurrence_limit", 1_000_000.0))

    def test_contract_first_save_is_the_original_then_field_edits(self):
        (first,) = self.session.set_contract(_contract())
        self.assertEqual(first.kind, "load_dataset")
        self.assertEqual(self.session.set_contract(_contract()), [])
        edits = self.session.set_contract(_contract(cedent_name="Beta", indexation_margin=0.1))
        self.assertEqual(sorted(e.field for e in edits), ["cedent_name", "indexation_margin"])
        self.assertEqual(self.session.state.contract_metadata.cedent_name, "Beta")
        self.assertEqual(self.session.state.original_contract.cedent_name, "Acme")
        self.session.undo()
        self.session.undo()
        self.assertEqual(self.session.state.contract_metadata.cedent_name, "Acme")

    def test_settings_only_store_differences(self):
        baseline = {"random_seed": 1, "n_simulations": 1000}
        events = self.session.update_settings(
            "aggregate", {"random_seed": 1, "n_simulations": 500}, baseline
        )
        self.assertEqual([(e.field, e.old_value, e.new_value) for e in events],
                         [("n_simulations", 1000, 500)])
        self.assertEqual(self.session.update_settings("aggregate", {"random_seed": 1}, baseline),
                         [])
        self.assertEqual(self.session.state.settings, {"aggregate": {"n_simulations": 500}})

    def test_load_of_identical_data_reuses_the_dataset_row(self):
        first = self.session.state.datasets["claims"].id
        self.session.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "again")
        self.assertEqual(self.session.state.datasets["claims"].id, first)
        self.assertEqual(len(self.session.store.datasets()), 2)

    def test_an_unreadable_dataset_is_rejected(self):
        before = self.n_events()
        with self.assertRaises(EditRejected):
            self.session.load("claims", {"claims": [{"nonsense": 1}]}, "bad")
        self.assertEqual(self.n_events(), before)


class TestSubscriptionAndKeys(_SessionCase):
    def test_listeners_see_each_committed_change_after_the_state_updates(self):
        seen = []

        def listener(state, events):
            seen.append(([e.kind for e in events],
                         float(state.claims_frame.at[0, "cumulative_paid"])))
            self.assertIs(state, self.session.state)

        unsubscribe = self.session.subscribe(listener)
        self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        self.session.undo()
        self.assertIsNone(self.session.set_cell("claims", 0, "cumulative_paid", 50_000.0))
        self.session.refresh()
        unsubscribe()
        unsubscribe()  # idempotent
        self.session.redo()
        self.assertEqual(seen, [(["set"], 10.0), (["undo"], 50_000.0), ([], 50_000.0)])

    def test_input_keys_change_only_for_the_input_that_changed(self):
        start = self.session.state.input_keys()
        self.session.set_cell("exposures", 0, "exposure_value", 5.0)
        after = self.session.state.input_keys()
        self.assertEqual(after["claims"], start["claims"])
        self.assertNotEqual(after["exposures"], start["exposures"])
        self.session.update_settings("aggregate", {"random_seed": 3}, {"random_seed": 1})
        self.assertIn("settings.aggregate", self.session.state.input_keys())
        self.session.revert_all()
        self.assertEqual(self.session.state.input_keys(), start)


class TestVersionsAndNotes(_SessionCase):
    def test_save_version_writes_the_export_folder(self):
        self.session.set_contract(_contract())
        self.session.add_layer(_layer(1))
        self.session.set_cell("claims", 0, "cumulative_paid", 10.0)
        self.session.update_settings("aggregate", {"random_seed": 7}, {"random_seed": 1})
        self.session.save_note("experience", "**why**")
        runs = {"burn_cost": {"settings": {"layer_id": 1}, "outputs": {"headline": {"bc": 0.1}}}}
        vid = self.session.save_version("Final renewal!", results=runs)
        info = self.session.store.version(vid)
        self.assertEqual(info.export_dir, f"versions/{vid:04d}-final-renewal")
        folder = self.session.path / info.export_dir
        self.assertEqual(
            sorted(p.name for p in folder.iterdir()),
            ["edits.jsonl", "inputs.json", "manifest.json", "notes.json", "original_inputs.json",
             "results.json", "results_manifest.json", "settings.json"],
        )
        self.assertEqual([p.name for p in self.session.store.versions_dir.iterdir()],
                         [folder.name])  # no temp folders left behind
        data = read_version_export(folder)
        self.assertEqual(data["inputs"], self.session.state.inputs_payload())
        self.assertEqual(data["original_inputs"], self.session.state.original_inputs_payload())
        self.assertEqual([e["seq"] for e in data["edits"]],
                         [e.seq for e in self.session.state.active])
        self.assertEqual(data["settings"]["aggregate"]["random_seed"], 7)
        self.assertIn("n_simulations", data["settings"]["aggregate"])  # defaults included
        self.assertEqual(data["results"]["burn_cost"]["outputs"]["headline"], {"bc": 0.1})
        self.assertTrue(data["results"]["burn_cost"]["inputs_hash"])
        self.assertEqual(data["notes"]["experience"]["markdown"], "**why**")
        manifest = data["manifest"]
        self.assertEqual(manifest["seeds"], {"aggregate.random_seed": 7})
        self.assertEqual(set(manifest["inputs_sha256"]), {"claims", "exposures", "contract",
                                                          "layers"})
        self.assertEqual(manifest["version"]["label"], "Final renewal!")
        # results.json is covered by the results manifest, which names these inputs
        self.assertNotIn("results.json", manifest["files_sha256"])
        late = data["results_manifest"]
        self.assertEqual((late["status"], late["pending_models"]), ("final", []))
        self.assertEqual(late["inputs_sha256"], manifest["inputs_sha256"])
        self.assertEqual(set(late["files_sha256"]), {"results.json"})
        text = (folder / "inputs.json").read_text(encoding="utf-8")
        self.assertTrue(text.startswith('{\n  "claims"'))  # indent=2, sorted keys
        self.assertEqual(json.loads(text), data["inputs"])

    def test_tampered_export_is_detected(self):
        vid = self.session.save_version("v")
        folder = self.session.path / self.session.store.version(vid).export_dir
        (folder / "inputs.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ProjectError):
            read_version_export(folder)

    def test_export_failure_keeps_the_version(self):
        with mock.patch("app.project.bundle.write_dir_atomic", side_effect=OSError("no space")):
            vid = self.session.save_version("v")
        self.assertIn("no space", self.session.last_export_error)
        self.assertIsNone(self.session.store.version(vid).export_dir)

    def test_copy_version(self):
        vid = self.session.save_version("v", results={"x": {"settings": {}, "outputs": {}}})
        copy_id = self.session.copy_version(vid, "copy")
        copy = self.session.store.version(copy_id)
        self.assertEqual((copy.parent_id, copy.label), (vid, "copy"))
        self.assertTrue((self.session.path / copy.export_dir / "manifest.json").exists())

    def test_notes(self):
        self.assertIsNone(self.session.save_note("experience", ""))
        first = self.session.save_note("experience", "a")
        self.assertIsNone(self.session.save_note("experience", "a"))
        self.session.save_note("experience", "b")
        self.assertEqual(self.session.working_notes()["experience"].markdown, "b")
        self.assertEqual(first.markdown, "a")


if __name__ == "__main__":
    unittest.main()
