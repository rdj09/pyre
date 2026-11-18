"""The workbench's burn cost applies each layer's annual terms before development.

Both workbench paths -- ``run_model("burn_cost", ...)`` and the ``PricingGraph`` node -- give
the same frames, and equal the engine on the same trended data: the post-terms reported
amounts are ``summarize_by_layer_year``'s ``ceded_incurred``, the burn costs are
``BurnCostModel``'s, and ``ultimate = post-terms amount x development factor`` (chain
ladder). The portfolio is synthetic, so the figures are checked against the engine and
against the formulas rather than typed in; hand-computed cases are in
``tests/test_burn_cost_terms.py``.
"""

from __future__ import annotations

import math
import unittest

import pandas as pd

from app.calc.pricing_graph import PricingGraph, PricingInputs, effective_settings
from app.models_service import _trended, run_model
from pyre import ExperienceModelData, RIContract, RILayer
from pyre.models.Experience.burn_cost import BurnCostModel, ProjectionMethods
from pyre.models.Experience.experience_preparer import summarize_by_layer_year
from tests.calc_data import layer, portfolio_inputs

M = 1_000_000.0
AAD, AL = 1.25 * M, 2.5 * M         # layer 1: 750k xs 250k with an AAD and an AL
SL_AAD, SL_AL = 5 * M, 3 * M        # layer 2: stop loss 3m xs 5m (annual ground-up)
BURN = {"method": "CHAINLADDER", "dev_source": "manual", "claim_trend": 0.03,
        "manual_dev": {"2016": 1.2, "2017": 1.5, "2018": 2.0}}


def _with(lyr: RILayer, **fields) -> RILayer:
    d = lyr.to_dict()
    d.update(fields)
    return RILayer.from_dict(d)


def _layers(terms: bool) -> list[RILayer]:
    xl = layer(1, 250e3, 750e3)
    stop = layer(2, 1e6, 4e6, layer_type="AGGREGATE_STOP_LOSS")
    if terms:
        xl = _with(xl, aggregate_attachment=AAD, aggregate_limit=AL)
        stop = _with(stop, aggregate_attachment=SL_AAD, aggregate_limit=SL_AL)
    return [xl, stop, layer(3, 5e6, 10e6)]


class TestWorkbenchBurnCostTerms(unittest.TestCase):
    def setUp(self):
        self.claims, self.exposures, self.meta, _ = portfolio_inputs(
            n_claims=150, n_years=5, n_dev=4
        )

    def _settings(self, layer_id):
        return {"burn_cost": {**BURN, "layer_id": layer_id}}

    def _data(self, layers):
        return ExperienceModelData(claims=self.claims, exposures=self.exposures,
                                   ri_contract=RIContract(contract_meta_data=self.meta,
                                                          layers=layers))

    def _both_paths(self, layers, layer_id):
        """(run_model output, graph output), asserted equal; plus the trended data."""
        settings = effective_settings(self._settings(layer_id))
        data = self._data(layers)
        want = run_model("burn_cost", settings["burn_cost"], data)
        pg = PricingGraph()
        pg.update(PricingInputs(self.claims, self.exposures, self.meta, tuple(layers),
                                self._settings(layer_id)))
        got = pg.model_output("burn_cost")
        self.assertEqual(got.notes, want.notes)
        self.assertEqual(got.headline, want.headline)
        for name, frame in want.frames.items():
            pd.testing.assert_frame_equal(got.frames[name], frame, check_exact=True)
        return want, _trended(settings["burn_cost"], data)[0]

    def assert_equals_engine(self, by_year, trended, layer_id):
        ceded = {row["modelling_year"]: row["ceded_incurred"]
                 for row in summarize_by_layer_year(trended) if row["layer_id"] == layer_id}
        frame = by_year.set_index("modelling_year")
        self.assertEqual(sorted(frame.index), sorted(ceded))
        engine = BurnCostModel(
            trended, layer_id,
            projection_methods={y: ProjectionMethods.CHAINLADDER for y in frame.index},
            development_pattern=dict(frame["dev_factor"]),
        ).calculate_burn_cost()
        for year, row in frame.iterrows():
            with self.subTest(layer=layer_id, year=year):
                self.assertEqual(row["latest_incurred_after_terms"], ceded[year])
                self.assertTrue(math.isclose(
                    row["ultimate"], row["latest_incurred_after_terms"] * row["dev_factor"],
                    rel_tol=1e-12, abs_tol=1e-9))
                self.assertEqual(row["burn_cost"], engine[year])

    def test_xol_with_aad_and_al(self):
        out, trended = self._both_paths(_layers(terms=True), 1)
        by_year = out.frames["by_year"].set_index("modelling_year")
        self.assert_equals_engine(out.frames["by_year"], trended, 1)
        plain, _ = self._both_paths(_layers(terms=False), 1)
        before = plain.frames["by_year"].set_index("modelling_year")
        # The reported per-occurrence sums are the same; the terms then act on them:
        # C = min(max(R - 1.25m, 0), 2.5m), and the development comes after.
        pd.testing.assert_series_equal(by_year["latest_incurred"], before["latest_incurred"])
        for year, r in by_year["latest_incurred"].items():
            c = min(max(r - AAD, 0.0), AL)
            self.assertAlmostEqual(by_year.loc[year, "latest_incurred_after_terms"], c,
                                   places=6)
        self.assertNotEqual(out.headline, plain.headline)
        # The trended synthetic years cover all three regimes: 2015 (R = 1.21m) inside the
        # AAD, 2014/2017/2018 between, and 2016 (R = 4.90m) capped at 2.5m, then developed
        # by 1.2 to 3m > AL.
        after = by_year["latest_incurred_after_terms"]
        self.assertEqual(after[2015], 0.0)
        self.assertEqual(after[2016], AL)
        self.assertAlmostEqual(by_year.loc[2016, "ultimate"], AL * 1.2, places=6)
        self.assertGreater(by_year.loc[2016, "ultimate"], AL)

    def test_stop_loss(self):
        out, trended = self._both_paths(_layers(terms=True), 2)
        self.assert_equals_engine(out.frames["by_year"], trended, 2)
        by_year = out.frames["by_year"].set_index("modelling_year")
        ground_up = trended.aggregate_ground_up_claims
        for year, row in by_year.iterrows():
            s = ground_up[year]["latest_incurred"]
            # latest_incurred is the year's ground-up total S; C = min(max(S - 5m, 0), 3m).
            self.assertEqual(row["latest_incurred"], s)
            self.assertEqual(row["latest_incurred_after_terms"], min(max(s - SL_AAD, 0.0), SL_AL))
        # Before, the burn cost treated the stop loss as a per-claim 4m xs 1m XoL.
        per_claim = trended.aggregate_subject_contract_claims[2]
        self.assertNotEqual(
            list(by_year["latest_incurred_after_terms"]),
            [per_claim[y]["latest_incurred"] for y in by_year.index],
        )

    def test_default_terms_keep_the_per_occurrence_numbers(self):
        out, trended = self._both_paths(_layers(terms=False), 1)
        by_year = out.frames["by_year"]
        self.assert_equals_engine(by_year, trended, 1)
        self.assertEqual(list(by_year["latest_incurred_after_terms"]),
                         list(by_year["latest_incurred"]))

    def test_reinstatements_cap_the_aggregate_limit(self):
        # Review: 750k xs 250k, 1 reinstatement at 100%, AL 5m: capacity = min(5m, 750k x 2)
        # = 1.5m on both workbench paths, then developed (2016: R = 4.90m -> 1.5m, x 1.2).
        cap = 1.5 * M
        xl = _with(layer(1, 250e3, 750e3), aggregate_limit=5 * M, number_of_reinstatements=1,
                   reinstatement_cost={1: 1.0})
        self.assertEqual(xl.aggregate_capacity, cap)
        out, trended = self._both_paths([xl, layer(3, 5e6, 10e6)], 1)
        self.assert_equals_engine(out.frames["by_year"], trended, 1)
        by_year = out.frames["by_year"].set_index("modelling_year")
        for year, r in by_year["latest_incurred"].items():
            self.assertEqual(by_year.loc[year, "latest_incurred_after_terms"], min(r, cap))
        self.assertEqual(by_year.loc[2016, "latest_incurred_after_terms"], cap)
        self.assertAlmostEqual(by_year.loc[2016, "ultimate"], cap * 1.2, places=6)

    def test_graph_recomputes_the_burn_cost_on_an_aggregate_term(self):
        layers = _layers(terms=False)
        pg = PricingGraph()
        pg.update(PricingInputs(self.claims, self.exposures, self.meta, tuple(layers),
                                self._settings(1)))
        before = pg.model_output("burn_cost").headline
        pg.get("burn_cost[2]")
        pg.graph.recompute_log.clear()
        # Only layer 1's aggregate terms change (its per-occurrence ceded amounts do not),
        # yet its burn cost does.
        layers[0] = _with(layers[0], aggregate_attachment=AAD, aggregate_limit=AL)
        pg.update(PricingInputs(self.claims, self.exposures, self.meta, tuple(layers),
                                self._settings(1)))
        after = pg.model_output("burn_cost").headline
        pg.get("burn_cost[2]")
        ran = set(pg.graph.recompute_log)
        self.assertIn("burn_cost[1]", ran)
        self.assertNotIn("burn_cost[2]", ran)
        self.assertNotEqual(after, before)


if __name__ == "__main__":
    unittest.main()
