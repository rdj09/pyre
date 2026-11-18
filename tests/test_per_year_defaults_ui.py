"""Per-year burn-cost cells follow the page-level Method and A-priori settings.

Before this fix the per-year table was filled with the page-level values when the page was
built, and Run compared each cell with the *new* page-level value: after changing the Method
dropdown, every year was stored as an override of the old method, so the change had no
effect. Now a cell showing the default follows it (live, and on Run); a cell holding another
value is a per-year override and keeps it.
"""

from __future__ import annotations

import unittest

import pandas as pd

from app.pages.models import _read_year_table, build_models_page
from tests.tabulator_edit import browser_edit
from tests.test_workbench_charts_notes_ui import _find, _state, _UiCase

YEARS = [2019, 2020, 2021, 2022, 2023]


def _row(table, year):
    return list(table.value["modelling_year"]).index(year)


def _page(state):
    page = build_models_page(state)
    return (page, _find(page, "Tabulator", "Per-year settings"),
            _find(page, "Select", "Method"), _find(page, "FloatInput", "A priori"))


def _run(page):
    _find(page, "Button", "Run burn cost").clicks += 1


class TestMethodFollowsDropdown(_UiCase):
    def test_changing_the_dropdown_moves_every_following_year_and_runs_it(self):
        state = _state()
        page, table, method, _ = _page(state)
        self.assertEqual(list(table.value["method"]), ["CHAINLADDER"] * 5)
        method.value = "SIMPLE_CAPE_COD"
        # Live: the table shows what Run will use.
        self.assertEqual(list(table.value["method"]), ["SIMPLE_CAPE_COD"] * 5)
        _run(page)
        settings = state.settings_for("burn_cost")
        self.assertEqual(settings["method"], "SIMPLE_CAPE_COD")
        self.assertEqual(settings["method_by_year"], {})  # no stale per-year overrides
        by_year = state.model_outputs["burn_cost"].frames["by_year"]
        self.assertEqual(set(by_year["method"]), {"SIMPLE_CAPE_COD"})

    def test_a_per_year_override_survives_a_dropdown_change(self):
        state = _state()
        page, table, method, _ = _page(state)
        browser_edit(table, _row(table, 2021), "method", "BF")
        method.value = "SIMPLE_CAPE_COD"
        expected = ["SIMPLE_CAPE_COD", "SIMPLE_CAPE_COD", "BF", "SIMPLE_CAPE_COD",
                    "SIMPLE_CAPE_COD"]
        self.assertEqual(list(table.value["method"]), expected)
        _run(page)
        settings = state.settings_for("burn_cost")
        self.assertEqual(settings["method_by_year"], {"2021": "BF"})
        by_year = state.model_outputs["burn_cost"].frames["by_year"].set_index("modelling_year")
        self.assertEqual(list(by_year.loc[YEARS, "method"]), expected)

    def test_a_stored_override_survives_a_dropdown_change(self):
        state = _state()
        state.update_model_settings("burn_cost", {"method_by_year": {"2019": "BF"}})
        page, table, method, _ = _page(state)
        method.value = "GENERALISED_CAPE_COD"
        _run(page)
        self.assertEqual(state.settings_for("burn_cost")["method_by_year"], {"2019": "BF"})

    def test_changing_the_dropdown_twice_before_run(self):
        state = _state()
        page, table, method, _ = _page(state)
        method.value = "BF"
        method.value = "SIMPLE_CAPE_COD"
        self.assertEqual(list(table.value["method"]), ["SIMPLE_CAPE_COD"] * 5)
        _run(page)
        self.assertEqual(state.settings_for("burn_cost")["method_by_year"], {})

    def test_setting_a_year_to_the_new_default_is_not_an_override(self):
        state = _state()
        page, table, method, _ = _page(state)
        browser_edit(table, _row(table, 2020), "method", "SIMPLE_CAPE_COD")
        method.value = "SIMPLE_CAPE_COD"
        _run(page)
        self.assertEqual(state.settings_for("burn_cost")["method_by_year"], {})


class TestAPrioriFollowsInput(_UiCase):
    def test_changing_the_a_priori_moves_following_years_and_keeps_overrides(self):
        state = _state()
        page, table, _, a_priori = _page(state)
        browser_edit(table, _row(table, 2020), "a_priori", 0.4)
        a_priori.value = 0.65
        self.assertEqual(list(table.value["a_priori"]), [0.65, 0.4, 0.65, 0.65, 0.65])
        _run(page)
        settings = state.settings_for("burn_cost")
        self.assertEqual(settings["a_priori"], 0.65)
        self.assertEqual(settings["a_priori_by_year"], {"2020": 0.4})

    def test_a_cleared_a_priori_input_leaves_the_table_alone(self):
        state = _state()
        page, table, _, a_priori = _page(state)
        before = list(table.value["a_priori"])
        a_priori.value = None
        self.assertEqual(list(table.value["a_priori"]), before)


class TestReadYearTable(unittest.TestCase):
    """The rule itself, without Panel."""

    def _df(self, methods, a_priori):
        return pd.DataFrame({
            "modelling_year": [2021, 2022, 2023], "weight": [1.0] * 3, "method": methods,
            "a_priori": a_priori, "manual_dev": [1.0] * 3,
            "in_cape_cod_elr": [True] * 3, "in_weighted_burn_cost": [True] * 3,
        })

    def test_cells_showing_the_old_default_follow_the_new_one(self):
        settings = {"method": "BF", "a_priori": 0.7}
        df = self._df(["CHAINLADDER", "CHAINLADDER", "SIMPLE_CAPE_COD"], [0.5, 0.5, 0.3])
        _read_year_table(df, settings, {"method": "CHAINLADDER", "a_priori": 0.5})
        self.assertEqual(settings["method_by_year"], {"2023": "SIMPLE_CAPE_COD"})
        self.assertEqual(settings["a_priori_by_year"], {"2023": 0.3})

    def test_without_shown_defaults_the_current_setting_is_the_default(self):
        settings = {"method": "CHAINLADDER", "a_priori": 0.5}
        df = self._df(["CHAINLADDER", "BF", "CHAINLADDER"], [0.5, 0.5, 0.6])
        _read_year_table(df, settings)
        self.assertEqual(settings["method_by_year"], {"2022": "BF"})
        self.assertEqual(settings["a_priori_by_year"], {"2023": 0.6})


if __name__ == "__main__":
    unittest.main()
