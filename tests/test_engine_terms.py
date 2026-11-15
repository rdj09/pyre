"""Spec section 4.2: contract terms applied per year, through the Python bindings.

Every expected number is computed by hand in the comment next to it. Notation:
``r_i`` per-occurrence recovery, ``R = sum r_i``, ``S`` annual ground-up sum,
``AAD`` aggregate deductible, ``AL`` aggregate limit, ``L`` occurrence limit, ``k``
reinstatements, ``C`` annual ceded loss, ``f`` reinstatement premium factor.
"""

import json
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path

from pyre import (
    Claim,
    ClaimDevelopmentHistory,
    Claims,
    ClaimsMetaData,
    Exposure,
    ExposureMetaData,
    Exposures,
    ExposureValues,
    _core,
)
from pyre.enums import ContractType
from pyre.models.AggregateFeatures import GroundUpLosses, Simulation
from pyre.models.AggregateFeatures.aggregate_features import ModellingAssumptions
from pyre.models.Experience.experience_preparer import (
    ExperienceModelData,
    summarize_by_layer_year,
)
from pyre.treaty import (
    ClaimTriggerBasis,
    IndexationClauseType,
    RIContract,
    RIContractMetadata,
    RILayer,
)
from tests.golden.cases import make_contract
from tests.test_golden_parity import EXPECTED, assert_close


def layer(layer_type=ContractType.EXCESS_OF_LOSS, attachment=50.0, limit=100.0, *,
          layer_id=1, aad=0.0, al=0.0, k=0, rates=None, **kw):
    return RILayer(
        layer_id=layer_id, layer_name=f"L{layer_id}", layer_type=layer_type,
        occurrence_attachment=attachment, occurrence_limit=limit,
        aggregate_attachment=aad, aggregate_limit=al,
        subject_lines_of_business=[], subject_lob_exposure_amounts=[],
        full_subject_premium=0.0, written_line=1.0, signed_line=1.0,
        number_of_reinstatements=k, reinstatement_cost=rates or {}, **kw,
    )


def years(*per_year):
    """GroundUpLosses from one list of ground-up losses per year."""
    offsets, losses = [0], []
    for year in per_year:
        losses.extend(year)
        offsets.append(len(losses))
    return GroundUpLosses(offsets, losses)


def apply(lay, *per_year):
    out = _core.apply_layers(years(*per_year), [lay])[lay.layer_id]
    return out["ceded"], out["reinstatement_premium_factor"]


class TestAnnualTermsBindings(unittest.TestCase):
    def assert_list_close(self, actual, expected):
        self.assertEqual(len(actual), len(expected))
        for a, e in zip(actual, expected, strict=True):
            self.assertTrue(math.isclose(a, e, rel_tol=1e-12, abs_tol=1e-12), (actual, expected))

    def test_xol_with_aggregate_deductible_and_limit(self):
        lay = layer(aad=30.0, al=120.0)  # 100 xs 50, AAD 30, AL 120
        self.assertEqual(lay.aggregate_capacity, 120.0)
        ceded, f = apply(
            lay,
            [80.0, 200.0, 40.0, 170.0],  # r = 30, 100, 0, 100 -> R = 230 -> min(230-30, 120) = 120
            [80.0],                      # R = 30 -> max(30 - 30, 0) = 0
            [80.0, 110.0],               # R = 30 + 60 = 90 -> 90 - 30 = 60
            [],                          # no losses -> 0
        )
        self.assertEqual(ceded, [120.0, 0.0, 60.0, 0.0])
        self.assertEqual(f, [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(lay.annual_ceded(230.0, 0.0), 120.0)

    def test_one_reinstatement_at_100_percent(self):
        lay = layer(k=1, rates={1: 1.0})  # 100 xs 50: capacity 100 * (1 + 1) = 200
        self.assertEqual(lay.aggregate_capacity, 200.0)
        ceded, f = apply(
            lay,
            [110.0, 90.0],          # R = 60 + 40 = 100 -> C = 100; f = 1.0 * 100/100 = 1.0
            [120.0],                # C = 70; f = 1.0 * 70/100 = 0.7 (pro rata as to amount)
            [500.0, 500.0, 500.0],  # R = 300 -> C = 200; f = 1.0 * min(200, 100)/100 = 1.0
        )
        self.assertEqual(ceded, [100.0, 70.0, 200.0])
        self.assert_list_close(f, [1.0, 0.7, 1.0])

    def test_one_reinstatement_at_50_percent(self):
        lay = layer(k=1, rates={1: 0.5})
        ceded, f = apply(
            lay,
            [120.0],                # C = 70; f = 0.5 * 70/100 = 0.35
            [200.0, 200.0, 200.0],  # R = 300 -> C = 200; f = 0.5 * 100/100 = 0.5
        )
        self.assertEqual(ceded, [70.0, 200.0])
        self.assert_list_close(f, [0.35, 0.5])

    def test_two_reinstatements_at_100_and_50_percent(self):
        lay = layer(k=2, rates={1: 1.0, 2: 0.5})  # capacity 100 * 3 = 300
        self.assertEqual(lay.aggregate_capacity, 300.0)
        ceded, f = apply(
            lay,
            [200.0, 130.0],                # R = 100 + 80 = 180 -> C = 180;
                                           # f = 1.0*100/100 + 0.5*min(80, 100)/100 = 1.4
            [150.0, 150.0, 150.0, 150.0],  # R = 400 -> C = 300; f = 1.0 + 0.5 = 1.5
            [90.0],                        # C = 40; f = 1.0 * 40/100 = 0.4
        )
        self.assertEqual(ceded, [180.0, 300.0, 40.0])
        self.assert_list_close(f, [1.4, 1.5, 0.4])
        # Missing j -> free reinstatement: {1: 0.5}, k = 2, C = 180 -> f = 0.5 * 1 + 0 = 0.5.
        self.assertAlmostEqual(layer(k=2, rates={1: 0.5}).reinstatement_premium_factor(180.0), 0.5)

    def test_two_reinstatements_at_50_percent_each(self):
        lay = layer(k=2, rates={1: 0.5, 2: 0.5})
        # C = 250: f = 0.5*100/100 + 0.5*100/100 = 1.0 (third limit is the free original)
        self.assertAlmostEqual(lay.reinstatement_premium_factor(250.0), 1.0)
        # C = 150: f = 0.5*100/100 + 0.5*50/100 = 0.75
        self.assertAlmostEqual(lay.reinstatement_premium_factor(150.0), 0.75)

    def test_aggregate_limit_overrides_reinstatement_capacity(self):
        # 100 xs 0, k = 2 at 100%, AL 150: R = 250 -> C = 150; f = 1.0 + 1.0 * 50/100 = 1.5
        lay = layer(attachment=0.0, al=150.0, k=2, rates={1: 1.0, 2: 1.0})
        self.assertEqual(lay.aggregate_capacity, 150.0)
        ceded, f = apply(lay, [100.0, 100.0, 50.0])
        self.assertEqual(ceded, [150.0])
        self.assert_list_close(f, [1.5])

    def test_stop_loss_on_the_annual_ground_up_sum(self):
        # Stop loss 500 xs 1,000 annual; occurrence terms (10 xs 20) are ignored.
        lay = layer(ContractType.AGGREGATE_STOP_LOSS, 20.0, 10.0, aad=1_000.0, al=500.0,
                    k=3, rates={1: 1.0})
        ceded, f = apply(
            lay,
            [300.0, 400.0, 600.0],  # S = 1,300 -> min(1,300 - 1,000, 500) = 300
            [1_000.0, 1_000.0],     # S = 2,000 -> capped at 500
            [900.0],                # S = 900 < 1,000 -> 0
        )
        self.assertEqual(ceded, [300.0, 500.0, 0.0])
        self.assertEqual(f, [0.0, 0.0, 0.0])  # no reinstatements on a stop loss
        self.assertEqual(lay.annual_ceded(9_999.0, 1_300.0), 300.0)  # uses ground_up_total
        # AL 0 -> unlimited: S = 5,000 -> 4,000.
        unlimited = layer(ContractType.AGGREGATE_STOP_LOSS, aad=1_000.0, k=3)
        self.assertEqual(unlimited.aggregate_capacity, math.inf)
        self.assertEqual(apply(unlimited, [5_000.0])[0], [4_000.0])

    def test_quota_share_with_cession_0_4(self):
        qs = layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.4)
        self.assertEqual(qs.loss_to_layer_fn(250.0), 100.0)  # 0.4 * 250
        ceded, f = apply(qs, [100.0, 250.0])  # 40 + 100 = 140
        self.assert_list_close(ceded, [140.0])
        # AL 120 caps it; reinstatements are ignored on a proportional layer.
        capped = layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.4, al=120.0, k=2,
                       rates={1: 1.0})
        self.assertEqual(capped.aggregate_capacity, 120.0)
        self.assertEqual(apply(capped, [100.0, 250.0]), ([120.0], [0.0]))
        # Default cession 1.0 keeps the old QS number: the whole gross loss.
        self.assertEqual(layer(ContractType.QUOTA_SHARE).loss_to_layer_fn(123456.0), 123456.0)

    def test_franchise(self):
        # Franchise: attachment 200, limit 300, k = 1 at 50% -> capacity 600.
        lay = layer(ContractType.FRANCHISE_DEDUCTIBLE, 200.0, 300.0, k=1, rates={1: 0.5})
        self.assertEqual(lay.aggregate_capacity, 600.0)
        ceded, f = apply(
            lay,
            [150.0, 250.0, 400.0],  # r = 0, 250, min(400, 300) = 300 -> C = 550;
                                    # f = 0.5 * min(550, 300)/300 = 0.5
            [250.0],                # C = 250; f = 0.5 * 250/300 = 0.41666...
        )
        self.assertEqual(ceded, [550.0, 250.0])
        self.assert_list_close(f, [0.5, 0.5 * 250.0 / 300.0])

    def test_surplus_share(self):
        # SI 1,000, retained line 400, surplus limit 300 -> 300/1,000 = 30% of each loss.
        lay = layer(ContractType.SURPLUS_SHARE, 400.0, 300.0, aad=20.0, sum_insured=1_000.0)
        ceded, f = apply(lay, [100.0, 200.0])  # R = 30 + 60 = 90 -> 90 - 20 = 70
        self.assert_list_close(ceded, [70.0])
        self.assertEqual(f, [0.0])

    def test_legacy_zero_zero_is_unlimited(self):
        lay = layer()  # AAD 0, AL 0, k = 0
        self.assertEqual(lay.aggregate_capacity, math.inf)
        # Ten full-limit losses: R = 1,000, nothing caps it.
        self.assertEqual(apply(lay, [1e9] * 10), ([1_000.0], [0.0]))
        self.assertEqual(lay.annual_ceded(1_000.0, 0.0), 1_000.0)
        self.assertEqual(lay.reinstatement_premium_factor(1_000.0), 0.0)
        # Negative k counts as none; a zero limit never divides by zero.
        self.assertEqual(layer(k=-1).aggregate_capacity, math.inf)
        zero_limit = layer(limit=0.0, k=2, rates={1: 1.0})
        self.assertEqual(zero_limit.reinstatement_premium_factor(5.0), 0.0)
        # k = 10^9 but rates only for j = 1, 2: C = 250 -> f = 1.0 + 0.5 + 0 = 1.5, no blow-up.
        many = layer(attachment=0.0, k=10**9, rates={1: 1.0, 2: 0.5})
        self.assertAlmostEqual(many.reinstatement_premium_factor(250.0), 1.5)


def _sim_assumptions(**kw):
    return ModellingAssumptions(cost_of_capital=kw.pop("cost_of_capital", 0.0),
                                required_rate_of_return=0.1, **kw)


def _contract(layers):
    meta = RIContractMetadata(
        contract_id="C1", contract_description="d", cedent_name="c",
        trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
        indexation_margin=0.0, inception_date=date(2022, 1, 1),
        expiration_date=date(2022, 12, 31), fx_rates={"USD": 1.0},
    )
    return RIContract(meta, layers)


class TestRequiredPremiumClosedForm(unittest.TestCase):
    # 100 xs 50 with one reinstatement at 100%, four simulated years:
    #   [150]      -> C = 100, f = 1.0
    #   [100]      -> C = 50,  f = 0.5
    #   []         -> C = 0,   f = 0
    #   [80, 300]  -> R = 30 + 100 = 130 -> C = 130 (capacity 200), f = min(130, 100)/100 = 1.0
    # loss cost = (100 + 50 + 0 + 130) / 4 = 70; E[f] = (1 + 0.5 + 0 + 1) / 4 = 0.625
    GROUND_UP: tuple[list[float], ...] = ([150.0], [100.0], [], [80.0, 300.0])

    def _sim(self, **assumptions):
        return Simulation.from_ground_up(
            years(*self.GROUND_UP),
            _contract([layer(k=1, rates={1: 1.0})]),
            _sim_assumptions(**assumptions),
        )

    def test_reinstatement_premium_factor(self):
        sim = self._sim()
        self.assertEqual(sim.ceded_losses, {1: [100.0, 50.0, 0.0, 130.0]})
        self.assertEqual(sim.reinstatement_premium_factors, {1: [1.0, 0.5, 0.0, 1.0]})
        self.assertEqual(sim.loss_cost(), {1: 70.0})
        self.assertEqual(sim.reinstatement_premium_factor(), {1: 0.625})

    def test_premium_solves_the_reinstatement_circularity(self):
        # Expenses 0.1 + 0.1 = 0.2, no capital charge:
        # P = 70 / ((1 - 0.2) * (1 + 0.625)) = 70 / 1.3 = 53.846153...
        sim = self._sim(acquisition_cost_ratio=0.1, brokerage_cost_ratio=0.1)
        p = sim.required_premium_layer(1)
        self.assertAlmostEqual(p, 70.0 / 1.3, places=10)
        # Income P (1 + E[f]) net of expenses pays the cost: 53.846 * 1.625 * 0.8 = 70.
        self.assertAlmostEqual(p * 1.625 * 0.8, 70.0, places=10)

    def test_premium_with_capital_charge_on_the_ceded_distribution(self):
        # TVaR(0.995) of [0, 50, 100, 130]: index ceil(0.995 * 4) - 1 = 3 -> 130;
        # capital = 130 - 70 = 60; charge 0.1 * 60 = 6 -> numerator 76;
        # P = 76 / ((1 - 0) * 1.625) = 46.769230...
        sim = self._sim(cost_of_capital=0.1)
        self.assertEqual(sim.required_capital(), {1: 60.0})
        self.assertAlmostEqual(sim.required_premium_layer(1), 76.0 / 1.625, places=10)

    def test_results_and_json_carry_the_factor(self):
        sim = self._sim()
        out = sim.output()
        self.assertEqual(out.reinstatement_premium_factor, {1: 0.625})
        self.assertAlmostEqual(out.required_premium_programme, 70.0 / 1.625, places=10)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sim.json"
            sim.save(str(path))
            self.assertEqual(json.loads(path.read_text())["reinstatement_premium_factor"],
                             {"1": 0.625})

    def test_no_reinstatements_keeps_the_old_formula(self):
        sim = Simulation.from_ground_up(
            years(*self.GROUND_UP), _contract([layer()]),
            _sim_assumptions(acquisition_cost_ratio=0.2),
        )
        # Unlimited: C = 100, 50, 0, 130 (same years), E[f] = 0 -> P = 70 / 0.8 = 87.5
        self.assertEqual(sim.reinstatement_premium_factor(), {1: 0.0})
        self.assertEqual(sim.required_premium_layer(1), 70.0 / 0.8)


def _claim(claim_id, year, paid, incurred):
    return Claim(
        ClaimsMetaData(claim_id=claim_id, currency="USD", contract_limit=2_000_000.0,
                       loss_date=date(year, 3, 1)),
        ClaimDevelopmentHistory(development_months=[12], cumulative_dev_paid=[paid],
                                cumulative_dev_incurred=[incurred]),
    )


def _exposure(year, value=1_000_000.0):
    return Exposure(
        ExposureMetaData(exposure_id=f"E{year}", exposure_name=str(year),
                         exposure_period_start=date(year, 1, 1),
                         exposure_period_end=date(year, 12, 31), currency="USD"),
        ExposureValues(exposure_value=value, attachment_point=0.0, limit=1_000_000.0),
    )


class TestSummarizeByLayerYearAnnualTerms(unittest.TestCase):
    """2021: claims (paid, incurred) = (150k, 250k) and (90k, 180k): S_paid = 240k,
    S_incurred = 430k. 2022: one claim (0, 50k). Earned premium 1m a year."""

    def _rows(self, *layers):
        claims = Claims([_claim("A", 2021, 150_000.0, 250_000.0),
                         _claim("B", 2021, 90_000.0, 180_000.0),
                         _claim("C", 2022, 0.0, 50_000.0)])
        data = ExperienceModelData(claims, Exposures([_exposure(2021), _exposure(2022)]),
                                   _contract(list(layers)))
        return {(r["layer_id"], r["modelling_year"]): r for r in summarize_by_layer_year(data)}

    def test_xol_with_aad_and_al(self):
        rows = self._rows(layer(attachment=100_000.0, limit=100_000.0, aad=50_000.0,
                                al=120_000.0))
        r = rows[(1, 2021)]
        # incurred: r = min(150k, 100k) = 100k, 80k -> R = 180k -> min(180k - 50k, 120k) = 120k
        self.assertEqual(r["ceded_incurred"], 120_000.0)
        # paid: r = 50k, 0 -> R = 50k -> max(50k - 50k, 0) = 0
        self.assertEqual(r["ceded_paid"], 0.0)
        self.assertAlmostEqual(r["loss_ratio"], 0.12)  # 120k / 1m
        self.assertEqual(r["claim_count"], 2)
        self.assertEqual(rows[(1, 2022)]["ceded_incurred"], 0.0)  # 50k below the attachment

    def test_reinstatement_capacity(self):
        # 50k xs 100k, k = 1 -> capacity 100k. incurred r = 50k, 50k -> R = 100k -> 100k;
        # k = 0 and AL 0 would leave it unlimited (same 100k); AL 60k caps it at 60k.
        rows = self._rows(
            layer(attachment=100_000.0, limit=50_000.0, k=1, layer_id=1),
            layer(attachment=100_000.0, limit=50_000.0, al=60_000.0, layer_id=2),
        )
        self.assertEqual(rows[(1, 2021)]["ceded_incurred"], 100_000.0)
        self.assertEqual(rows[(2, 2021)]["ceded_incurred"], 60_000.0)
        # paid: r = 50k, 0 -> 50k under both caps
        self.assertEqual(rows[(2, 2021)]["ceded_paid"], 50_000.0)

    def test_stop_loss(self):
        rows = self._rows(layer(ContractType.AGGREGATE_STOP_LOSS, 0.0, 0.0, aad=300_000.0,
                                al=100_000.0))
        r = rows[(1, 2021)]
        self.assertEqual(r["ceded_incurred"], 100_000.0)  # min(430k - 300k, 100k)
        self.assertEqual(r["ceded_paid"], 0.0)            # max(240k - 300k, 0)
        self.assertEqual(rows[(1, 2022)]["ceded_incurred"], 0.0)  # 50k < 300k

    def test_quota_share_with_cession_0_4(self):
        rows = self._rows(layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.4))
        self.assertAlmostEqual(rows[(1, 2021)]["ceded_incurred"], 172_000.0)  # 0.4 * 430k
        self.assertAlmostEqual(rows[(1, 2021)]["ceded_paid"], 96_000.0)       # 0.4 * 240k
        self.assertAlmostEqual(rows[(1, 2022)]["ceded_incurred"], 20_000.0)   # 0.4 * 50k

    def test_legacy_defaults_leave_the_sums_unchanged(self):
        rows = self._rows(layer(attachment=100_000.0, limit=100_000.0))
        # 100k + 80k, no annual terms
        self.assertEqual(rows[(1, 2021)]["ceded_incurred"], 180_000.0)
        self.assertEqual(rows[(1, 2021)]["ceded_paid"], 50_000.0)
        self.assertEqual(set(rows[(1, 2021)]), {
            "layer_id", "layer_name", "modelling_year", "ceded_paid", "ceded_incurred",
            "claim_count", "earned_premium", "loss_ratio",
        })


class TestQuotaShareCessionAgainstFrozenBaseline(unittest.TestCase):
    """The golden baseline was frozen when QUOTA_SHARE ignored its cession (it ceded 100%);
    ``tests/golden/cases.py`` now builds that layer with cession 1.0. With the original
    cession 0.5 every QS number must be exactly half the frozen one."""

    def _half(self, value):
        return value * 0.5

    def test_loss_to_layer_grid(self):
        qs = make_contract().layers[1]
        qs.cession = 0.5
        frozen = EXPECTED["layer_functions_grid"]["loss_to_layer_fn"]["QS 50%"]
        grid = [0.0, 5e5, 1e6, 1.5e6, 3e6, 1e7]
        assert_close([qs.loss_to_layer_fn(g) for g in grid], [self._half(v) for v in frozen])

    def test_subject_contract_claims_and_pricing(self):
        from app.service import run_pricing
        from tests.golden.cases import demo_claims, demo_exposures

        contract = make_contract()
        contract.layers[1].cession = 0.5
        data = ExperienceModelData(demo_claims(), demo_exposures(), contract)
        frozen = EXPECTED["subject_contract_claims"]["default_trend"][
            "aggregate_subject_contract_claims"]["2"]
        actual = json.loads(json.dumps(data.aggregate_subject_contract_claims))["2"]
        for year, values in frozen.items():
            for key in ("latest_paid", "latest_incurred"):
                assert_close(actual[year][key], self._half(values[key]), f"{year}.{key}")
            self.assertEqual(actual[year]["total_count"], values["total_count"])

        rows = run_pricing(demo_claims(), demo_exposures(), contract).by_layer_year
        frozen_rows = [r for r in EXPECTED["pricing"]["by_layer_year"] if r["layer_id"] == 2]
        qs_rows = rows[rows["layer_id"] == 2].to_dict("records")
        self.assertEqual(len(qs_rows), len(frozen_rows))
        for row, old in zip(qs_rows, frozen_rows, strict=True):
            for key in ("ceded_paid", "ceded_incurred", "loss_ratio"):
                assert_close(row[key], self._half(old[key]), key)


if __name__ == "__main__":
    unittest.main()
