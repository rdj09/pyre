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
        # A prior run, so an edit has something to make stale (Ruling K amendment).
        self.state.last_run_model_data = object()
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
        self.assertTrue(self.state.results_stale)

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
