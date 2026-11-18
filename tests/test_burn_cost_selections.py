"""The workbench's two burn-cost year selections: the Cape Cod ELR's years
(``cape_cod_excluded_years``) and the weighted burn cost's (``weighted_excluded_years``).

They are independent: changing the Cape Cod selection changes the ELR and the Cape Cod
years' burn costs, never which years are in the weighted average or their weights;
changing the weighted selection changes only the weighted burn cost.

The hand-computed cases use the demo data, layer 1 (200k xs 100k), simple Cape Cod, a 10%
claim trend to 2023 and the volume-weighted development (as in
``tests/test_cape_cod_stanard_buhlmann.py``)::

    2022: C = 175k, P = 1.0m, LDF = 1     -> q = 1,    P q = 1.0m
    2023: C = 200k, P = 1.2m, LDF = 25/18 -> q = 0.72, P q = 0.864m
    every year:  ELR = 375k / 1.864m = 0.2011802575
                 U_2023 = 200k + ELR x 1.2m x 0.28 = 267,596.57
"""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.calc.pricing_graph import PricingGraph, PricingInputs, effective_settings
from app.models_service import (
    DEFAULT_SETTINGS,
    NO_CAPE_COD_ELR_NOTE,
    burn_cost_selection_summary,
    run_model,
    validate_settings,
    weighted_burn_cost,
    year_list,
    years_text,
)
from app.project.session import EditRejected, ProjectSession
from app.state import WorkbenchState
from pyre import ExperienceModelData, RIContract
from tests.calc_data import demo_inputs
from tests.test_app_models_service import _rich_model_data

ELR_ALL = 375_000 / 1_864_000
U_2023 = 200_000.0 + ELR_ALL * 336_000          # 1.2m x (1 - 0.72) = 336k
DEMO = {"method": "SIMPLE_CAPE_COD", "claim_trend": 0.1, "layer_id": 1}


def _demo(**settings):
    claims, exposures, meta, layers = demo_inputs()
    data = ExperienceModelData(claims, exposures, RIContract(meta, layers))
    merged = effective_settings({"burn_cost": {**DEMO, **settings}})["burn_cost"]
    return run_model("burn_cost", merged, data)


def _rich(**settings):
    return run_model("burn_cost", {**DEFAULT_SETTINGS["burn_cost"](), **settings},
                     _rich_model_data())


def _by_year(out):
    return out.frames["by_year"].set_index("modelling_year")


class _Case(unittest.TestCase):
    def assert_close(self, actual, expected, msg=None):
        self.assertTrue(math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12),
                        f"{actual!r} != {expected!r} {msg or ''}")


class TestOutputs(_Case):
    def test_default_columns_headline_and_notes(self):
        out = _demo()
        by_year = _by_year(out)
        self.assertEqual(list(by_year["in_cape_cod_elr"]), [True, True])
        self.assertEqual(list(by_year["in_weighted_burn_cost"]), [True, True])
        for year in (2022, 2023):
            self.assert_close(by_year.loc[year, "cape_cod_elr"], ELR_ALL)
        self.assert_close(out.headline["cape_cod_elr"], ELR_ALL)
        # weighted = (175k / 1m + 267,596.57 / 1.2m) / 2
        self.assert_close(out.headline["weighted_burn_cost"], (0.175 + U_2023 / 1.2e6) / 2)
        self.assertEqual(out.notes, ["Cape Cod ELR 0.2012 from 2022, 2023.",
                                     "Weighted burn cost over 2022, 2023."])

    def test_chain_ladder_has_no_elr(self):
        out = _demo(method="CHAINLADDER")
        self.assertNotIn("cape_cod_elr", out.headline)
        self.assertTrue(_by_year(out)["cape_cod_elr"].isna().all())
        self.assertEqual(out.notes, ["Weighted burn cost over 2022, 2023."])

    def test_generalised_reports_each_years_elr_in_by_year(self):
        out = _demo(method="GENERALISED_CAPE_COD")
        self.assertNotIn("cape_cod_elr", out.headline)  # the headline is the standard method's
        for year in (2022, 2023):  # decay 0: ELR_i is the standard ELR
            self.assert_close(_by_year(out).loc[year, "cape_cod_elr"], ELR_ALL)
        self.assertIn("Cape Cod ELR (each generalised year's own ELR_i) from 2022, 2023.",
                      out.notes)

    def test_elr_over_a_subset_with_an_excluded_year_still_projected(self):
        # 2023 left out: ELR = 175k / (1.0m x 1) = 0.175, and 2023 is still projected with it:
        #   U_2023 = 200k + 0.175 x 1.2m x 0.28 = 258,800 -> burn cost 0.2156667
        #   U_2022 = 175k (q = 1: no IBNR)
        out = _demo(cape_cod_excluded_years=[2023])
        by_year = _by_year(out)
        self.assert_close(out.headline["cape_cod_elr"], 0.175)
        self.assertEqual(list(by_year["in_cape_cod_elr"]), [True, False])
        self.assert_close(by_year.loc[2023, "cape_cod_elr"], 0.175)
        self.assert_close(by_year.loc[2023, "ultimate"], 258_800.0)
        self.assert_close(by_year.loc[2023, "burn_cost"], 258_800 / 1.2e6)
        self.assert_close(by_year.loc[2022, "burn_cost"], 0.175)
        self.assertIn("Cape Cod ELR 0.175 from 2022 (left out: 2023).", out.notes)
        # The identity holds over the selected years: U_2022 = 0.175 x 1.0m.
        self.assert_close(by_year.loc[2022, "ultimate"], 0.175 * 1e6)

    def test_weighted_burn_cost_over_the_included_years_only(self):
        # 2022 left out of the weighted burn cost, whatever its weight (5): the weighted
        # burn cost is 2023's, 267,596.57 / 1.2m. The ELR and the burn costs do not move.
        out = _demo(weighted_excluded_years=[2022], weights={"2022": 5.0})
        by_year = _by_year(out)
        self.assertEqual(list(by_year["in_weighted_burn_cost"]), [False, True])
        self.assertEqual(by_year.loc[2022, "weight"], 5.0)
        self.assert_close(out.headline["weighted_burn_cost"], U_2023 / 1.2e6)
        self.assert_close(out.headline["cape_cod_elr"], ELR_ALL)
        self.assertIn("Weighted burn cost over 2023 (left out: 2022).", out.notes)

    def test_nothing_left_in_the_weighted_burn_cost(self):
        out = _demo(weighted_excluded_years=[2022, 2023])
        self.assertNotIn("weighted_burn_cost", out.headline)
        self.assertIn("No year is selected for the weighted burn cost.", out.notes)
        self.assert_close(out.headline["cape_cod_elr"], ELR_ALL)

    def test_included_years_with_zero_weights(self):
        out = _demo(weighted_excluded_years=[2022], weights={"2023": 0.0})
        self.assertNotIn("weighted_burn_cost", out.headline)
        self.assertIn("The weights of the years in the weighted burn cost are all zero; "
                      "no weighted burn cost.", out.notes)


class TestEmptyCapeCodSelection(_Case):
    def test_a_note_and_no_cape_cod_burn_costs(self):
        out = _demo(cape_cod_excluded_years=[2022, 2023])
        by_year = _by_year(out)
        self.assertIn(NO_CAPE_COD_ELR_NOTE, out.notes)
        self.assertEqual(NO_CAPE_COD_ELR_NOTE, "Select at least one year with exposure and "
                         "reported losses for the Cape Cod ELR.")
        self.assertNotIn("cape_cod_elr", out.headline)
        # The years stay in the table (so they can be selected again), without burn costs.
        self.assertEqual(sorted(by_year.index), [2022, 2023])
        self.assertTrue(by_year["burn_cost"].isna().all())
        self.assertTrue(by_year["ultimate"].isna().all())
        self.assertEqual(list(by_year["in_cape_cod_elr"]), [False, False])
        self.assertNotIn("weighted_burn_cost", out.headline)
        self.assertIn("No weighted burn cost: 2022, 2023 have no burn cost.", out.notes)

    def test_the_other_methods_still_get_their_burn_costs(self):
        # 2022 chain ladder: 175k x 1 / 1m = 0.175; 2023 Cape Cod has no ELR. With 2023 left
        # out of the weighted burn cost, the weighted burn cost is 2022's.
        out = _demo(cape_cod_excluded_years=[2022, 2023], method_by_year={"2022": "CHAINLADDER"},
                    weighted_excluded_years=[2023])
        by_year = _by_year(out)
        self.assert_close(by_year.loc[2022, "burn_cost"], 0.175)
        self.assertTrue(math.isnan(by_year.loc[2023, "burn_cost"]))
        self.assert_close(out.headline["weighted_burn_cost"], 0.175)
        self.assertIn(NO_CAPE_COD_ELR_NOTE, out.notes)

    def test_years_not_in_the_data_select_nothing(self):
        self.assertIn(NO_CAPE_COD_ELR_NOTE,
                      _demo(cape_cod_excluded_years=[2022, 2023, 2030]).notes)


class TestIndependence(_Case):
    """Five years (2019-2023), development by volume-weighted factors, simple Cape Cod for
    2021-2023, chain ladder for 2019 and BF for 2020; 2020 weighs 2."""

    BASE = {"method": "SIMPLE_CAPE_COD", "method_by_year": {"2019": "CHAINLADDER",
                                                             "2020": "BF"},
            "a_priori": 0.6, "weights": {"2020": 2.0}, "weighted_excluded_years": [2019]}

    def test_changing_the_cape_cod_selection(self):
        base = _rich(**self.BASE)
        changed = _rich(**self.BASE, cape_cod_excluded_years=[2021, 2022])
        before, after = _by_year(base), _by_year(changed)
        self.assertNotEqual(base.headline["cape_cod_elr"], changed.headline["cape_cod_elr"])
        self.assertEqual(list(after["in_cape_cod_elr"]), [True, True, False, False, True])
        # The Cape Cod years still developing get new burn costs, with the new ELR ...
        self.assertEqual(list(after.index[after["method"] == "SIMPLE_CAPE_COD"]),
                         [2021, 2022, 2023])
        for year in (2022, 2023):  # LDF > 1: some IBNR from the ELR
            self.assertNotEqual(after.loc[year, "burn_cost"], before.loc[year, "burn_cost"])
            self.assertEqual(after.loc[year, "cape_cod_elr"], changed.headline["cape_cod_elr"])
        # ... chain ladder and BF do not move ...
        for year in (2019, 2020):
            self.assertEqual(after.loc[year, "burn_cost"], before.loc[year, "burn_cost"])
        # ... and the weighted burn cost keeps its years and weights.
        pd.testing.assert_series_equal(after["in_weighted_burn_cost"],
                                       before["in_weighted_burn_cost"])
        pd.testing.assert_series_equal(after["weight"], before["weight"])
        self.assertEqual(list(after["in_weighted_burn_cost"]), [False, True, True, True, True])
        # It is the same average over 2020-2023 (weights 2, 1, 1, 1) of the new burn costs.
        new = after.loc[[2020, 2021, 2022, 2023], "burn_cost"]
        self.assert_close(changed.headline["weighted_burn_cost"],
                          (2 * new[2020] + new[2021] + new[2022] + new[2023]) / 5)
        self.assertIn("Weighted burn cost over 2020–2023 (left out: 2019).", changed.notes)

    def test_changing_the_weighted_selection(self):
        for cape_cod_out in ([], [2023]):
            with self.subTest(cape_cod_excluded_years=cape_cod_out):
                base = _rich(**self.BASE, cape_cod_excluded_years=cape_cod_out)
                changed = _rich(**{**self.BASE, "weighted_excluded_years": [2021, 2023]},
                                cape_cod_excluded_years=cape_cod_out)
                before, after = _by_year(base), _by_year(changed)
                # Every per-year figure, the ELR and the ultimates are identical ...
                pd.testing.assert_frame_equal(after.drop(columns="in_weighted_burn_cost"),
                                              before.drop(columns="in_weighted_burn_cost"),
                                              check_exact=True)
                pd.testing.assert_frame_equal(changed.frames["ultimates"],
                                              base.frames["ultimates"], check_exact=True)
                self.assertEqual(changed.headline["cape_cod_elr"], base.headline["cape_cod_elr"])
                # ... only the weighted burn cost moves: 2019, 2020, 2022 (weights 1, 2, 1).
                b = after["burn_cost"]
                self.assert_close(changed.headline["weighted_burn_cost"],
                                  (b[2019] + 2 * b[2020] + b[2022]) / 4)
                self.assertNotEqual(changed.headline["weighted_burn_cost"],
                                    base.headline["weighted_burn_cost"])

    def test_the_graph_node_agrees(self):
        claims, exposures, meta, layers = demo_inputs()
        settings = {"burn_cost": {**DEMO, "cape_cod_excluded_years": [2023],
                                  "weighted_excluded_years": [2022]}}
        pg = PricingGraph()
        pg.update(PricingInputs(claims, exposures, meta, tuple(layers), settings))
        node = pg.model_output("burn_cost")
        want = _demo(cape_cod_excluded_years=[2023], weighted_excluded_years=[2022])
        self.assertEqual(node.notes, want.notes)
        self.assertEqual(node.headline, want.headline)
        pd.testing.assert_frame_equal(node.frames["by_year"], want.frames["by_year"],
                                      check_exact=True)
        self.assert_close(node.headline["cape_cod_elr"], 0.175)
        self.assert_close(node.headline["weighted_burn_cost"], 258_800 / 1.2e6)


class TestDefaults(_Case):
    def test_empty_and_unknown_years_are_the_default(self):
        default = _rich(method="SIMPLE_CAPE_COD")
        for lists in ([], [2030], [1990, 2030]):
            with self.subTest(lists=lists):
                out = _rich(method="SIMPLE_CAPE_COD", cape_cod_excluded_years=lists,
                            weighted_excluded_years=lists)
                pd.testing.assert_frame_equal(out.frames["by_year"], default.frames["by_year"],
                                              check_exact=True)
                self.assertEqual(out.headline, default.headline)
                self.assertEqual(out.notes, default.notes)

    def test_defaults_hold_empty_lists(self):
        settings = DEFAULT_SETTINGS["burn_cost"]()
        self.assertEqual(settings["cape_cod_excluded_years"], [])
        self.assertEqual(settings["weighted_excluded_years"], [])

    def test_settings_saved_before_the_selections_still_run(self):
        out = run_model("burn_cost", {"method": "SIMPLE_CAPE_COD"}, _rich_model_data())
        self.assertIn("cape_cod_elr", out.headline)
        self.assertTrue(_by_year(out)["in_weighted_burn_cost"].all())

    def test_a_by_year_frame_saved_before_the_selections(self):
        # weighted_burn_cost (also the diagnostics chart's line) reads such a frame as
        # every year included.
        frame = pd.DataFrame({"modelling_year": [2022, 2023], "weight": [1.0, 3.0],
                              "burn_cost": [0.2, 0.4]})
        self.assert_close(weighted_burn_cost(frame), (0.2 + 3 * 0.4) / 4)
        self.assertEqual(burn_cost_selection_summary(None), "")


class TestHelpers(unittest.TestCase):
    def test_year_list(self):
        self.assertEqual(year_list([2023, 2021, 2023]), [2021, 2023])
        self.assertEqual(year_list(()), [])
        for bad in ("2021", None, ["2021"], [2021.0], [True], [None], 2021):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                year_list(bad)

    def test_validate_settings_touches_only_year_lists(self):
        self.assertEqual(validate_settings("burn_cost", {"cape_cod_excluded_years": [3, 1],
                                                         "weights": {"2021": 2.0}}),
                         {"cape_cod_excluded_years": [1, 3], "weights": {"2021": 2.0}})
        self.assertEqual(validate_settings("aggregate", {"x": ["y"]}), {"x": ["y"]})

    def test_years_text(self):
        self.assertEqual(years_text([]), "none")
        self.assertEqual(years_text([2023, 2022]), "2022, 2023")
        self.assertEqual(years_text([2016, 2017, 2018, 2019, 2021, 2022]),
                         "2016–2019, 2021, 2022")

    def test_summary(self):
        self.assertEqual(
            burn_cost_selection_summary(_demo(cape_cod_excluded_years=[2023],
                                              weighted_excluded_years=[2022])),
            "Cape Cod ELR: **0.175** from 2022 · Weighted burn cost: **0.2157** over 2023")
        self.assertIn("Cape Cod ELR: **undefined**",
                      burn_cost_selection_summary(_demo(cape_cod_excluded_years=[2022, 2023])))
        self.assertIn("not used", burn_cost_selection_summary(_demo(method="CHAINLADDER")))


class TestSettingsAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        claims, exposures, meta, layers = demo_inputs()
        self.session = ProjectSession.create(Path(tmp.name) / "p", "Test")
        self.session.load_many([("claims", claims, "demo"), ("exposures", exposures, "demo")])
        self.session.set_contract(meta)
        for item in layers:
            self.session.add_layer(item)
        self.baseline = DEFAULT_SETTINGS["burn_cost"]()

    def test_selections_are_setting_events(self):
        events = self.session.update_settings(
            "burn_cost", {"cape_cod_excluded_years": [2023, 2022, 2023],
                          "weighted_excluded_years": []}, self.baseline)
        self.assertEqual([(e.kind, e.field, e.old_value, e.new_value) for e in events],
                         [("setting", "cape_cod_excluded_years", [], [2022, 2023])])
        self.assertEqual(self.session.state.settings["burn_cost"],
                         {"cape_cod_excluded_years": [2022, 2023]})
        changes = self.session.changes_frame()
        row = changes[changes["field"] == "cape_cod_excluded_years"].iloc[0]
        self.assertEqual((row["entity"], row["record_key"]), ("settings", "burn_cost"))
        self.assertEqual(row["after"], "[2022, 2023]")  # as the Changes tab shows it
        self.session.undo()
        self.assertNotIn("burn_cost", self.session.state.settings)

    def test_years_must_be_integers(self):
        before = len(self.session.store.events())
        for bad in (["2022"], [2022.5], [True], "2022", None):
            with self.subTest(bad=bad), self.assertRaisesRegex(EditRejected, "years"):
                self.session.update_settings("burn_cost", {"weighted_excluded_years": bad},
                                             self.baseline)
        self.assertEqual(len(self.session.store.events()), before)

    def test_unknown_years_are_kept(self):
        self.session.update_settings("burn_cost", {"cape_cod_excluded_years": [2030]},
                                     self.baseline)
        self.assertEqual(self.session.state.settings["burn_cost"]["cape_cod_excluded_years"],
                         [2030])

    def test_through_the_workbench_state(self):
        state = WorkbenchState()
        state.open_project(self.session)
        self.addCleanup(state.close_project)
        state.update_model_settings("burn_cost", {**DEMO, "cape_cod_excluded_years": [2023]})
        self.assertAlmostEqual(state.model_outputs["burn_cost"].headline["cape_cod_elr"], 0.175)
        fields = set(self.session.changes_frame()["field"])
        self.assertIn("cape_cod_excluded_years", fields)
        state.apply_project(lambda p: p.undo())  # Undo (the project bar's)
        self.assertEqual(state.settings_for("burn_cost")["cape_cod_excluded_years"], [])
        self.assertAlmostEqual(state.model_outputs["burn_cost"].headline["cape_cod_elr"],
                               ELR_ALL)
        with self.assertRaises(EditRejected):
            state.update_model_settings("burn_cost", {"weighted_excluded_years": ["2022"]})

    def test_legacy_state_validates_too(self):
        state = WorkbenchState()
        with self.assertRaises(ValueError):
            state.update_model_settings("burn_cost", {"cape_cod_excluded_years": [2022.5]})
        self.assertEqual(state.settings_for("burn_cost")["cape_cod_excluded_years"], [])


if __name__ == "__main__":
    unittest.main()
