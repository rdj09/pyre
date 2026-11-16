import unittest
from datetime import date
from pathlib import Path

import panel as pn

from app.pages.diagnostics import build_diagnostics_page
from app.service import (
    build_contract_metadata,
    build_layer,
    parse_claims_csv,
    parse_exposures_csv,
    run_pricing,
)
from app.state import WorkbenchState
from pyre import RIContract

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


def _demo_state(run: bool = True) -> WorkbenchState:
    state = WorkbenchState()
    state.set_loaded_data(
        claims=parse_claims_csv(DEMO / "claims_demo.csv"),
        exposures=parse_exposures_csv(DEMO / "exposures_demo.csv"),
    )
    state.contract_metadata = build_contract_metadata(
        {
            "contract_id": "C-1",
            "trigger_basis": "LOD",
            "indexation_clause": "FULL_INDEXATION",
            "inception_date": date(2023, 1, 1),
            "expiration_date": date(2023, 12, 31),
        }
    )
    state.layers = [
        build_layer(
            {
                "layer_id": 1,
                "layer_name": "XOL Layer",
                "layer_type": "EXCESS_OF_LOSS",
                "occurrence_attachment": 100000,
                "occurrence_limit": 200000,
            }
        )
    ]
    if run:
        state.results = run_pricing(
            state.claims,
            state.exposures,
            RIContract(contract_meta_data=state.contract_metadata, layers=state.layers),
        )
    return state


class TestDiagnosticsPage(unittest.TestCase):
    def test_empty_state_alert(self):
        page = build_diagnostics_page(WorkbenchState())
        alerts = page.select(pn.pane.Alert)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].object, "Load data and run pricing to see diagnostics.")
        self.assertEqual(alerts[0].alert_type, "info")
        self.assertEqual(len(page.select(pn.pane.HoloViews)), 0)

    def test_demo_state_builds_all_charts(self):
        page = build_diagnostics_page(_demo_state())
        self.assertGreaterEqual(len(page.select(pn.pane.HoloViews)), 7)
        self.assertEqual(len(page.select(pn.widgets.RadioButtonGroup)), 1)

    def test_single_period_shows_note(self):
        # The demo triangle has a single age-to-age factor: curve fits degrade to notes.
        page = build_diagnostics_page(_demo_state())
        warnings = [a for a in page.select(pn.pane.Alert) if a.alert_type == "warning"]
        self.assertTrue(any("not enough data" in a.object for a in warnings))

    def test_data_without_run_still_shows_claims_charts(self):
        page = build_diagnostics_page(_demo_state(run=False))
        self.assertGreaterEqual(len(page.select(pn.pane.HoloViews)), 1)

    def test_updating_banner_shown_while_the_simulation_runs(self):
        # Spec 5.3 replaced the "results stale" banner: results are always current, and
        # only a simulation still running in the background shows an "updating" note.
        from unittest import mock

        from app.models_service import ModelOutput

        state = _demo_state()
        page = build_diagnostics_page(state)
        self.assertFalse(page[1].visible)
        state.model_outputs.setdefault("aggregate", ModelOutput())
        with mock.patch.object(state.calc, "stale_models", return_value={"aggregate"}):
            page = build_diagnostics_page(state)
        self.assertTrue(page[1].visible)
        self.assertIn("updating", page[1].object)
