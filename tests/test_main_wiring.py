import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.db import init_db
from app.main import build_tabs
from app.service import parse_claims_csv, parse_exposures_csv
from app.state import WorkbenchState
from tests.tabulator_edit import browser_edit

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
TITLES = [
    "1. Load data", "2. Configure contract", "3. Run pricing",
    "4. Saved Models", "5. Compare", "6. Diagnostics", "7. Rating models", "8. Changes",
]


def _find(page, name):
    return next(o for o in page.select() if getattr(o, "name", None) == name)


class TestTabWiring(unittest.TestCase):
    def setUp(self):
        # Never touch the real data/workbench.db: every page that reads the DB gets a temp one.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "wb.db"
        init_db(db)
        for target in ("compare", "diagnostics", "model_library", "models", "results"):
            patcher = mock.patch(f"app.pages.{target}.DB_PATH", db)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = WorkbenchState()
        self.state.set_loaded_data(
            claims=parse_claims_csv(DEMO / "claims_demo.csv"),
            exposures=parse_exposures_csv(DEMO / "exposures_demo.csv"),
        )
        self.tabs = build_tabs(self.state)

    def test_initial_tabs(self):
        self.assertEqual(len(self.tabs), 8)
        self.assertEqual(list(self.tabs._names), TITLES)

    def test_cell_edit_rebuilds_results_and_diagnostics_not_contract(self):
        before = list(self.tabs)
        browser_edit(_find(before[0], "Claims data"), 1, "cumulative_paid", 2.0)
        after = list(self.tabs)
        self.assertEqual(len(after), 8)
        self.assertEqual(list(self.tabs._names), TITLES)
        self.assertIs(after[0], before[0])
        self.assertIs(after[1], before[1])
        self.assertIsNot(after[2], before[2])
        self.assertIsNot(after[5], before[5])
        self.assertIs(after[3], before[3])
        self.assertEqual(len(self.state.edit_log), 1)
        self.assertGreater(self.state.calc.refresh_count, 0)  # recalculated, never stale

    def test_revert_also_rebuilds_contract(self):
        browser_edit(_find(self.tabs[0], "Claims data"), 1, "cumulative_paid", 2.0)
        before = list(self.tabs)
        _find(before[0], "Revert all edits").clicks += 1
        after = list(self.tabs)
        self.assertEqual(list(self.tabs._names), TITLES)
        self.assertIs(after[0], before[0])
        self.assertIsNot(after[1], before[1])
        self.assertIsNot(after[2], before[2])
        self.assertIsNot(after[5], before[5])


class TestServedSession(unittest.TestCase):
    """In a served session the chart-heavy tabs are rebuilt when next shown, and the
    session polls the shared background worker."""

    def setUp(self):
        import panel as pn
        from bokeh.document import Document

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "wb.db"
        init_db(db)
        for target in ("compare", "diagnostics", "model_library", "models", "results"):
            patcher = mock.patch(f"app.pages.{target}.DB_PATH", db)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = WorkbenchState()
        self.state.set_loaded_data(
            claims=parse_claims_csv(DEMO / "claims_demo.csv"),
            exposures=parse_exposures_csv(DEMO / "exposures_demo.csv"),
        )
        self.tabs = build_tabs(self.state)
        token = pn.state._curdoc.set(Document())  # as if served by `panel serve`
        self.addCleanup(pn.state._curdoc.reset, token)

    def test_hidden_chart_tabs_rebuild_when_shown(self):
        before = list(self.tabs)
        browser_edit(_find(before[0], "Claims data"), 1, "cumulative_paid", 2.0)
        after = list(self.tabs)
        self.assertIsNot(after[2], before[2])  # results: rebuilt at once
        self.assertIs(after[5], before[5])  # diagnostics: when next shown
        self.assertIs(after[6], before[6])  # rating models: when next shown
        self.tabs.active = 5
        self.assertIsNot(self.tabs[5], before[5])
        self.assertIs(self.tabs[6], before[6])
        self.tabs.active = 6
        self.assertIsNot(self.tabs[6], before[6])

    def test_the_session_polls_the_shared_worker(self):
        from app import main

        sentinel = object()
        with mock.patch.object(main, "shared_worker", return_value=sentinel), \
                mock.patch.object(main.pn.state, "add_periodic_callback") as periodic:
            main.start_live_calculation(self.state)
        self.assertIs(self.state.calc.worker, sentinel)
        periodic.assert_called_once_with(self.state.calc.tick, period=main.CALC_POLL_MS)
        self.state.calc.worker = None
