"""app.calc.pricing_graph: node values equal run_model, and the spec §5.2 invalidation table.

| Change | Must recompute | Must NOT recompute |
|---|---|---|
| One claim cell | trended/ceded claims, aggregates, triangles, fits, sims | exposures nodes |
| Layer 2 attachment | ceded_claims[2], by_layer_year[2], burn_cost[2], ceded_sims[2],
                       sim_results[2], programme | anything for layer 1, fits, ground_up_sims |
| Trend rate | trended claims and below | triangle_* of untrended claims |
| Seed / n simulations | ground_up_sims and below | fits, experience nodes |
"""

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.audit import apply_claims_edit
from app.calc.cache import DiskCache
from app.calc.graph import Memo
from app.calc.pricing_graph import (
    EXPERIENCE_COLUMNS,
    MODEL_NODES,
    NotReady,
    PricingGraph,
    PricingInputs,
    effective_settings,
    headline_metrics,
)
from app.frames import claims_to_frame, exposures_to_frame
from app.models_service import (
    DEFAULT_SETTINGS,
    MODEL_KEYS,
    _trended,
    experience_output,
    run_model,
)
from app.service import PricingResults, exposures_from_frame
from pyre import ExperienceModelData, RIContract
from pyre.models.Experience.experience_preparer import (
    summarize_by_layer_year,
    summarize_exposures_by_year,
)
from tests.calc_data import demo_inputs, layer, portfolio_inputs, with_attachment

EVERYTHING = (*MODEL_NODES.values(), "chart_bundle", "report")
EXPOSURE_NODES = ("trended_exposures", "exposure_aggregates", "exposures_by_year")


def _inputs(claims, exposures, meta, layers, settings=None) -> PricingInputs:
    return PricingInputs(claims, exposures, meta, tuple(layers), settings or {})


def _compute_all(pg: PricingGraph) -> None:
    for name in EVERYTHING:
        pg.get(name)


class _Case(unittest.TestCase):
    data = staticmethod(lambda: portfolio_inputs(n_claims=200, n_years=6, n_dev=4))

    def setUp(self):
        self.claims, self.exposures, self.meta, self.layers = self.data()
        self.settings = {"aggregate": {"n_simulations": 2000}}
        self.pg = PricingGraph()
        self.pg.update(self._inputs())
        _compute_all(self.pg)
        self.pg.graph.recompute_log.clear()

    def _inputs(self, **changes) -> PricingInputs:
        values = {"claims": self.claims, "exposures": self.exposures, "meta": self.meta,
                  "layers": self.layers, "settings": self.settings, **changes}
        return _inputs(values["claims"], values["exposures"], values["meta"], values["layers"],
                       values["settings"])

    def _rerun(self, inputs: PricingInputs) -> set[str]:
        self.pg.update(inputs)
        _compute_all(self.pg)
        return set(self.pg.graph.recompute_log)

    def assert_ran(self, ran: set[str], names) -> None:
        missing = set(names) - ran
        self.assertFalse(missing, f"expected to recompute {sorted(missing)}; ran {sorted(ran)}")

    def assert_not_ran(self, ran: set[str], names) -> None:
        extra = set(names) & ran
        self.assertFalse(extra, f"must not recompute {sorted(extra)}")


class TestInvalidationTable(_Case):
    def test_one_claim_cell(self):
        frame = claims_to_frame(self.claims)
        _, edited, rec = apply_claims_edit(
            frame, 3, "cumulative_incurred", float(frame.at[3, "cumulative_incurred"]) * 1.5,
            self.claims,
        )
        self.assertIsNotNone(rec)
        ran = self._rerun(self._inputs(claims=edited))
        self.assert_ran(ran, [
            "trended_claims", "ceded_claims[1]", "ceded_claims[2]", "ceded_claims[3]",
            "ground_up_aggregates", "layer_aggregates[1]", "layer_aggregates[2]",
            "layer_aggregates[3]", "by_layer_year[1]", "triangle_incurred", "triangle_paid",
            "freq_sev_fits", "ground_up_sims", "ceded_sims[1]", "sim_results[1]",
            "programme_results",
        ])
        self.assert_not_ran(ran, [*EXPOSURE_NODES, "exposure_rating[1]", "exposure_rating[2]",
                                  "exposure_rating[3]", "model[exposure]"])

    def test_layer_2_attachment(self):
        layers = [self.layers[0], with_attachment(self.layers[1], 1.5e6), self.layers[2]]
        ran = self._rerun(self._inputs(layers=layers))
        self.assert_ran(ran, [
            "ceded_claims[2]", "by_layer_year[2]", "burn_cost[2]", "ceded_sims[2]",
            "sim_results[2]", "programme_results",
        ])
        self.assert_not_ran(ran, [
            *(f"{kind}[1]" for kind in ("ceded_claims", "layer_aggregates", "by_layer_year",
                                         "burn_cost", "ceded_sims", "sim_results",
                                         "exposure_rating")),
            *(f"{kind}[3]" for kind in ("ceded_claims", "by_layer_year", "ceded_sims",
                                         "sim_results")),
            "freq_sev_fits", "ground_up_sims", "trended_claims",
        ])

    def test_trend_rate(self):
        settings = {**self.settings, "burn_cost": {"claim_trend": 0.05}}
        ran = self._rerun(self._inputs(settings=settings))
        self.assert_ran(ran, [
            "trend", "trended_claims", "ceded_claims[1]", "layer_aggregates[1]",
            "by_layer_year[1]", "burn_cost[1]", "freq_sev_fits", "ground_up_sims",
            "sim_results[1]", "programme_results", "experience",
        ])
        self.assert_not_ran(ran, ["triangle_incurred", "triangle_paid", "dev_pattern",
                                  "charts.claims"])

    def test_seed_and_n_simulations(self):
        for change in ({"random_seed": 7}, {"n_simulations": 1500}):
            with self.subTest(change=change):
                self.pg.graph.recompute_log.clear()
                settings = {**self.settings, "aggregate": {**self.settings["aggregate"],
                                                           **change}}
                ran = self._rerun(self._inputs(settings=settings))
                self.assert_ran(ran, ["ground_up_sims", "ceded_sims[1]", "sim_results[1]",
                                      "ceded_sims[2]", "programme_results"])
                self.assert_not_ran(ran, [
                    "freq_sev_fits", "trended_claims", "ceded_claims[1]", "by_layer_year[1]",
                    "experience", "model[experience]", "burn_cost[1]", "model[burn_cost]",
                    "triangle_incurred", "model[freq_sev]",
                ])
                self.settings = settings


class TestFinerInvalidation(_Case):
    def test_unrelated_setting_is_cut_off(self):
        ran = self._rerun(self._inputs(settings={**self.settings,
                                                 "burn_cost": {"method": "BF"}}))
        self.assert_ran(ran, ["burn_cost[1]", "model[burn_cost]"])
        self.assert_not_ran(ran, ["trended_claims", "dev_pattern", "by_layer_year[1]"])

    def test_burn_cost_layer_choice_reuses_every_layer(self):
        ran = self._rerun(self._inputs(settings={**self.settings,
                                                 "burn_cost": {"layer_id": 2}}))
        self.assertEqual(ran & {"burn_cost[1]", "burn_cost[2]", "burn_cost[3]"}, set())
        self.assertEqual(self.pg.get("model[burn_cost]"), self.pg.get("burn_cost[2]"))

    def test_cost_of_capital_reprices_without_resampling(self):
        ran = self._rerun(self._inputs(settings={
            "aggregate": {**self.settings["aggregate"], "cost_of_capital": 0.2}}))
        self.assert_ran(ran, ["sim_results[1]", "programme_results"])
        self.assert_not_ran(ran, ["ground_up_sims", "freq_sev_fits"])

    def test_exposure_cell_leaves_claims_alone(self):
        claims, exposures, meta, layers = self.data()
        frame = exposures_to_frame(exposures)
        frame.loc[0, "exposure_value"] *= 1.1
        ran = self._rerun(self._inputs(exposures=exposures_from_frame(frame)))
        self.assert_ran(ran, [*EXPOSURE_NODES, "exposure_rating[1]", "by_layer_year[1]"])
        self.assert_not_ran(ran, ["trended_claims", "ceded_claims[1]", "freq_sev_fits",
                                  "ground_up_sims", "triangle_incurred"])

    def test_adding_and_removing_a_layer(self):
        layers = [*self.layers, layer(4, 2e7, 1e7)]
        ran = self._rerun(self._inputs(layers=layers))
        self.assert_ran(ran, ["ceded_claims[4]", "sim_results[4]", "programme_results"])
        self.assert_not_ran(ran, ["ceded_claims[1]", "sim_results[1]", "ground_up_sims"])
        self.assertEqual(set(self.pg.get("sim_results")), {1, 2, 3, 4})
        self.pg.graph.recompute_log.clear()
        ran = self._rerun(self._inputs(layers=self.layers[:2]))
        self.assertNotIn("ceded_claims[3]", self.pg.graph)
        self.assertEqual(set(self.pg.get("sim_results")), {1, 2})
        self.assert_not_ran(ran, ["sim_results[1]", "ground_up_sims"])


class TestValuesEqualRunModel(unittest.TestCase):
    def _check(self, claims, exposures, meta, layers, settings):
        """Every model node equals ``run_model`` on the data trended as the burn-cost
        settings say (the pricing trend; burn cost trends its own copy)."""
        pg = PricingGraph()
        pg.update(_inputs(claims, exposures, meta, layers, settings))
        effective = effective_settings(settings)
        for key in MODEL_KEYS:
            data = ExperienceModelData(claims=claims, exposures=exposures,
                                       ri_contract=RIContract(contract_meta_data=meta,
                                                              layers=layers))
            if key != "burn_cost":
                data = _trended(effective["burn_cost"], data)[0]
            if key == "experience":  # run_pricing re-reads the untrended claims
                want = experience_output(PricingResults(
                    pd.DataFrame(summarize_by_layer_year(data), columns=EXPERIENCE_COLUMNS),
                    pd.DataFrame(summarize_exposures_by_year(data),
                                 columns=["modelling_year", "written", "earned"]),
                ))
            else:
                want = run_model(key, effective[key], data)
            got = pg.model_output(key)
            with self.subTest(model=key):
                self.assertEqual(got.headline, want.headline)
                self.assertEqual(got.notes, want.notes)
                self.assertEqual(set(got.frames), set(want.frames))
                for name, frame in want.frames.items():
                    pd.testing.assert_frame_equal(got.frames[name], frame, check_exact=True)

    def test_demo_defaults(self):
        self._check(*demo_inputs(), {})

    def test_portfolio_with_settings(self):
        claims, exposures, meta, layers = portfolio_inputs(n_claims=150, n_years=5, n_dev=4)
        self._check(claims, exposures, meta, layers, {
            "burn_cost": {"layer_id": 2, "dev_source": "simple"},
            "freq_sev": {"use_ibner": True},
            "exposure": {"curve": "RIEBESELL"},
            "aggregate": {"n_simulations": 1500, "use_ibner": True, "cost_of_capital": 0.15},
        })

    def test_trend_is_the_pricing_trend(self):
        claims, exposures, meta, layers = portfolio_inputs(n_claims=150, n_years=5, n_dev=4)
        self._check(claims, exposures, meta, layers, {
            "burn_cost": {"claim_trend": 0.04, "exposure_trend": 0.01, "layer_id": 2,
                          "dev_source": "simple"},
            "freq_sev": {"use_ibner": True},
            "exposure": {"curve": "RIEBESELL"},
            "aggregate": {"n_simulations": 1500, "use_ibner": True, "cost_of_capital": 0.15},
        })

    def test_experience_results_equal_run_pricing(self):
        from app.service import run_pricing

        claims, exposures, meta, layers = demo_inputs()
        pg = PricingGraph()
        pg.update(_inputs(claims, exposures, meta, layers))
        want = run_pricing(claims, exposures, RIContract(contract_meta_data=meta, layers=layers))
        got = pg.results()
        pd.testing.assert_frame_equal(got.by_layer_year, want.by_layer_year, check_exact=True)
        pd.testing.assert_frame_equal(got.exposures_by_year, want.exposures_by_year,
                                      check_exact=True)

    def test_not_ready_and_failures(self):
        claims, exposures, meta, layers = demo_inputs()
        pg = PricingGraph()
        pg.update(_inputs(claims, None, meta, layers))
        with self.assertRaises(NotReady):
            pg.model_output("burn_cost")
        surplus = layer(3, 0.0, 1e6, layer_type="SURPLUS_SHARE")  # needs a sum insured
        pg.update(_inputs(claims, exposures, meta, [*layers, surplus]))
        out = pg.model_output("aggregate")
        self.assertFalse(out.headline)
        self.assertTrue(out.notes[0].startswith("Aggregate / simulation failed"))
        self.assertEqual(pg.chart_frames()[0].keys() >= {"claims.triangle_incurred"}, True)


class TestSharedMemoAndDisk(unittest.TestCase):
    def test_original_graph_shares_identical_work(self):
        claims, exposures, meta, layers = demo_inputs()
        memo = Memo()
        current, original = PricingGraph(memo, name="current"), PricingGraph(memo, name="original")
        current.update(_inputs(claims, exposures, meta, layers))
        _compute_all(current)
        original.update(_inputs(claims, exposures, meta, layers))
        _compute_all(original)
        self.assertEqual(original.graph.recompute_log, [])
        edited = [layers[0], with_attachment(layers[1], 350_000.0)]
        current.update(_inputs(claims, exposures, meta, edited))
        _compute_all(current)
        self.assertNotEqual(headline_metrics({"aggregate": current.model_output("aggregate")}),
                            headline_metrics({"aggregate": original.model_output("aggregate")}))

    def test_fits_and_ground_up_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            claims, exposures, meta, layers = demo_inputs()
            first = PricingGraph(disk=DiskCache(Path(tmp)))
            first.update(_inputs(claims, exposures, meta, layers))
            want = first.model_output("aggregate")
            second = PricingGraph(disk=DiskCache(Path(tmp)))
            second.update(_inputs(claims, exposures, meta, layers))
            self.assertEqual(second.model_output("aggregate").headline, want.headline)
            self.assertEqual(sorted(second.graph.disk_log), ["freq_sev_fits", "ground_up_sims"])
            self.assertNotIn("ground_up_sims", second.graph.recompute_log)

    def test_identity_keys_skip_hashing(self):
        claims, exposures, meta, layers = demo_inputs()
        pg = PricingGraph()
        keys = {"claims": "ds1+", "exposures": "ds2+"}
        pg.update(PricingInputs(claims, exposures, meta, tuple(layers), {}, keys))
        pg.get("model[experience]")
        pg.graph.recompute_log.clear()
        affected = pg.update(PricingInputs(claims, exposures, meta, tuple(layers), {}, keys))
        self.assertEqual(affected, set())

    def test_report_is_json(self):
        import json

        claims, exposures, meta, layers = demo_inputs()
        pg = PricingGraph()
        pg.update(_inputs(claims, exposures, meta, layers))
        report = json.loads(json.dumps(pg.get("report")))
        self.assertEqual(set(report["models"]), set(MODEL_KEYS))
        self.assertIn("required_premium_programme", report["models"]["aggregate"]["headline"])
        self.assertEqual(report["simulation"]["chunk_size"], 1000)
        self.assertEqual(report["settings"]["aggregate"]["n_simulations"],
                         DEFAULT_SETTINGS["aggregate"]()["n_simulations"])
        self.assertEqual(report["triangles"]["incurred"]["2022"], {"12": 180000.0,
                                                                    "24": 250000.0})


if __name__ == "__main__":
    unittest.main()
