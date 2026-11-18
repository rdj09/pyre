"""The burn-cost page's two tick columns ("In Cape Cod ELR", "In weighted burn cost") and
the report's burn-cost section; the figures are those of ``tests/test_burn_cost_selections.py``.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from app import report as rp
from app.models_service import BY_YEAR_COLUMNS, burn_cost_selection_summary
from app.pages.models import build_models_page
from app.project.session import ProjectSession
from app.state import WorkbenchState
from tests.calc_data import demo_inputs
from tests.tabulator_edit import browser_edit
from tests.test_burn_cost_selections import DEMO
from tests.test_workbench_charts_notes_ui import _find, _state, _UiCase

COLUMNS = ("in_cape_cod_elr", "in_weighted_burn_cost")


def _row(table, year):
    return list(table.value["modelling_year"]).index(year)


class TestTickColumns(_UiCase):
    def test_both_columns_start_ticked(self):
        page = build_models_page(_state())
        table = _find(page, "Tabulator", "Per-year settings")
        for column in COLUMNS:
            self.assertEqual(list(table.value[column]), [True] * 5)
            self.assertEqual(table.editors[column], {"type": "tickCross"})
            self.assertEqual(table.formatters[column], {"type": "tickCross"})
        self.assertEqual(table.titles, {"in_cape_cod_elr": "In Cape Cod ELR",
                                        "in_weighted_burn_cost": "In weighted burn cost"})
        # The selections are table columns, not form widgets.
        names = {w.name for w in page.select(lambda o: hasattr(o, "value") and hasattr(o, "name"))}
        self.assertFalse({"Cape cod excluded years", "Weighted excluded years"} & names)

    def test_unticking_feeds_two_independent_settings_and_the_summary(self):
        state = _state()
        state.update_model_settings("burn_cost", {"method": "SIMPLE_CAPE_COD"})
        page = build_models_page(state)
        table = _find(page, "Tabulator", "Per-year settings")
        browser_edit(table, _row(table, 2021), "in_cape_cod_elr", False)
        browser_edit(table, _row(table, 2019), "in_weighted_burn_cost", False)
        _find(page, "Button", "Run burn cost").clicks += 1
        settings = state.settings_for("burn_cost")
        self.assertEqual(settings["cape_cod_excluded_years"], [2021])
        self.assertEqual(settings["weighted_excluded_years"], [2019])
        output = state.model_outputs["burn_cost"]
        by_year = output.frames["by_year"].set_index("modelling_year")
        self.assertEqual(list(by_year["in_cape_cod_elr"]), [True, True, False, True, True])
        self.assertEqual(list(by_year["in_weighted_burn_cost"]),
                         [False, True, True, True, True])
        # Above the table: the resulting ELR and each selection's years.
        summary = _find(page, "Markdown", "Burn cost selections")
        self.assertEqual(summary.object, burn_cost_selection_summary(output))
        self.assertIn(f"**{output.headline['cape_cod_elr']:.4g}** from 2019, 2020, 2022, 2023",
                      summary.object)
        self.assertIn("over 2020–2023", summary.object)

    def test_ticking_again_restores_the_default(self):
        state = _state()
        state.update_model_settings("burn_cost", {"cape_cod_excluded_years": [2021],
                                                  "weighted_excluded_years": [2019]})
        page = build_models_page(state)
        table = _find(page, "Tabulator", "Per-year settings")
        self.assertFalse(table.value.loc[_row(table, 2021), "in_cape_cod_elr"])
        browser_edit(table, _row(table, 2021), "in_cape_cod_elr", True)
        browser_edit(table, _row(table, 2019), "in_weighted_burn_cost", True)
        _find(page, "Button", "Run burn cost").clicks += 1
        settings = state.settings_for("burn_cost")
        self.assertEqual((settings["cape_cod_excluded_years"],
                          settings["weighted_excluded_years"]), ([], []))

    def test_excluded_years_not_in_the_data_are_kept(self):
        state = _state()
        state.update_model_settings("burn_cost", {"cape_cod_excluded_years": [2030]})
        page = build_models_page(state)
        table = _find(page, "Tabulator", "Per-year settings")
        self.assertTrue(table.value["in_cape_cod_elr"].all())  # 2030 is not a row
        browser_edit(table, _row(table, 2022), "in_cape_cod_elr", False)
        _find(page, "Button", "Run burn cost").clicks += 1
        self.assertEqual(state.settings_for("burn_cost")["cape_cod_excluded_years"],
                         [2022, 2030])


class TestTickColumnsInAProject(_UiCase):
    def test_a_tick_is_an_undoable_setting_change(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        claims, exposures, meta, layers = demo_inputs()
        session = ProjectSession.create(Path(tmp.name) / "p", "Test")
        session.load_many([("claims", claims, "demo"), ("exposures", exposures, "demo")])
        session.set_contract(meta)
        for item in layers:
            session.add_layer(item)
        state = WorkbenchState()
        state.open_project(session)
        self.addCleanup(state.close_project)
        state.update_model_settings("burn_cost", DEMO)
        page = build_models_page(state)
        table = _find(page, "Tabulator", "Per-year settings")
        browser_edit(table, _row(table, 2023), "in_cape_cod_elr", False)
        _find(page, "Button", "Run burn cost").clicks += 1
        changes = session.changes_frame()
        self.assertEqual(list(changes.loc[changes["field"] == "cape_cod_excluded_years",
                                          "after"]), ["[2023]"])
        self.assertNotIn("weighted_excluded_years", set(changes["field"]))  # unchanged
        self.assertAlmostEqual(state.model_outputs["burn_cost"].headline["cape_cod_elr"], 0.175)
        state.apply_project(lambda p: p.undo())
        self.assertEqual(state.settings_for("burn_cost")["cape_cod_excluded_years"], [])


class TestReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        claims, exposures, meta, layers = demo_inputs()
        state = WorkbenchState()
        state.contract_metadata = meta
        state.layers = list(layers)
        state.set_loaded_data(claims=claims, exposures=exposures)
        state.update_model_settings("aggregate", {"n_simulations": 200, "random_seed": 1})
        state.update_model_settings("burn_cost", {**DEMO, "cape_cod_excluded_years": [2023],
                                                  "weighted_excluded_years": [2022]})
        cls.report = rp.build_report(state)
        cls.html = rp.render_html(cls.report)

    def test_html_burn_cost_section(self):
        section = self.html[self.html.index('id="results"'):self.html.index('id="simulation"')]
        self.assertIn("<h3>Burn cost by modelling year</h3>", section)
        # ELR 0.175 from 2022 (2023 left out); weighted burn cost 258,800 / 1.2m over 2023.
        self.assertIn("Cape Cod ELR: <strong>0.175</strong> from 2022", section)
        self.assertIn("Weighted burn cost: <strong>0.2157</strong> over 2023", section)
        for header in ("In Cape Cod ELR", "In weighted burn cost", "Cape Cod ELR", "Burn cost"):
            self.assertIn(f">{header}</th>", section)
        table = section[section.index("Burn cost by modelling year"):]
        self.assertIn("<td>yes</td>", table)
        self.assertIn("<td>no</td>", table)

    def test_excel_burn_cost_sheet_and_headline(self):
        book = load_workbook(io.BytesIO(rp.excel_bytes(self.report).getvalue()))
        rows = list(book["BurnCostByYear"].values)
        self.assertEqual(list(rows[0]), BY_YEAR_COLUMNS)
        records = [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]
        self.assertEqual([(r["modelling_year"], r["in_cape_cod_elr"], r["in_weighted_burn_cost"])
                          for r in records], [(2022, True, False), (2023, False, True)])
        for record in records:
            self.assertAlmostEqual(record["cape_cod_elr"], 0.175)
        headlines = {(m, k): v for m, k, v in list(book["ModelHeadlines"].values)[1:]}
        self.assertAlmostEqual(headlines[("Burn cost", "cape_cod_elr")], 0.175)
        self.assertAlmostEqual(headlines[("Burn cost", "weighted_burn_cost")], 258_800 / 1.2e6)
        assumptions = {(m, s): v for m, s, v in list(book["Assumptions"].values)[1:]}
        self.assertEqual(assumptions[("Burn cost", "cape_cod_excluded_years")], "[2023]")
        self.assertEqual(assumptions[("Burn cost", "weighted_excluded_years")], "[2022]")


if __name__ == "__main__":
    unittest.main()
