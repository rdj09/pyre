"""WorkbenchState: model settings/outputs, chart bundle choice, view state and notes."""

import unittest

from app.chart_cache import ChartBundle
from app.models_service import DEFAULT_SETTINGS, MODEL_KEYS, ModelOutput
from app.notes import NoteRecord
from app.state import WorkbenchState
from tests.test_app_models_service import _rich_model_data


def _state() -> WorkbenchState:
    data = _rich_model_data()
    state = WorkbenchState(
        contract_metadata=data.ri_contract.contract_meta_data,
        layers=list(data.ri_contract.layers),
    )
    state.set_loaded_data(claims=data.claims, exposures=data.exposures)
    return state


class TestModels(unittest.TestCase):
    def test_settings_default_then_persist_mutation(self):
        state = _state()
        settings = state.settings_for("burn_cost")
        self.assertEqual(settings, DEFAULT_SETTINGS["burn_cost"]())
        settings["tail_factor"] = 1.2
        self.assertEqual(state.settings_for("burn_cost")["tail_factor"], 1.2)

    def test_input_change_recalculates_every_model(self):
        # Spec 5.3: outputs are recalculated on every input change, never left stale.
        state = _state()
        state.record_model_run("burn_cost", ModelOutput(headline={"x": 1.0}))
        state.mark_inputs_changed()
        self.assertEqual(state.stale_models, set())
        self.assertEqual(set(state.model_outputs), set(MODEL_KEYS))
        self.assertIn("weighted_burn_cost", state.model_outputs["burn_cost"].headline)

    def test_payload_carries_settings_and_encoded_outputs(self):
        state = _state()
        state.record_model_run("exposure", ModelOutput(headline={"total": 3.0}))
        payload = state.model_runs_payload()
        self.assertEqual(payload["exposure"]["settings"], DEFAULT_SETTINGS["exposure"]())
        self.assertEqual(payload["exposure"]["outputs"]["headline"], {"total": 3.0})


class TestCharts(unittest.TestCase):
    def test_live_bundle_until_frozen_and_input_change_unfreezes(self):
        state = _state()
        self.assertEqual(state.chart_bundle().source, "live")
        frozen = ChartBundle(source="version:7")
        state.frozen_bundle = frozen
        self.assertIs(state.chart_bundle(), frozen)
        state.mark_inputs_changed()
        self.assertEqual(state.chart_bundle().source, "live")

    def test_a_model_run_unfreezes(self):
        state = _state()
        state.frozen_bundle = ChartBundle(source="version:7")
        state.record_model_run("burn_cost", ModelOutput())
        self.assertIsNone(state.frozen_bundle)

    def test_view_state_survives_input_change(self):
        state = _state()
        self.assertEqual(state.get_view("claims.triangle", "value_type", "incurred"), "incurred")
        state.set_view("claims.triangle", value_type="paid")
        state.mark_inputs_changed()
        self.assertEqual(state.get_view("claims.triangle", "value_type", "incurred"), "paid")


class TestNotes(unittest.TestCase):
    def test_changed_sections_against_baseline(self):
        state = _state()
        state.notes_baseline = {"burn_cost": NoteRecord("burn_cost", "a", "t", "u")}
        state.notes = {"burn_cost": "a", "exposure": "new"}
        self.assertEqual(state.changed_note_sections(), ["exposure"])
        state.notes["burn_cost"] = "edited"
        self.assertEqual(state.changed_note_sections(), ["burn_cost", "exposure"])

    def test_clearing_a_saved_note_counts_as_a_change(self):
        state = _state()
        state.notes_baseline = {"burn_cost": NoteRecord("burn_cost", "a", "t", "u")}
        self.assertEqual(state.changed_note_sections(), ["burn_cost"])
        self.assertEqual(state.pending_notes()[0].markdown, "")

    def test_mark_saved_clears_pending_and_notes_survive_input_change(self):
        state = _state()
        state.notes["aggregate"] = "seed fixed"
        records = state.pending_notes()
        state.mark_notes_saved(records)
        self.assertEqual(state.changed_note_sections(), [])
        state.mark_inputs_changed()
        self.assertEqual(state.notes, {"aggregate": "seed fixed"})


if __name__ == "__main__":
    unittest.main()
