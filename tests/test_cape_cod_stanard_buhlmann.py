"""Cape Cod is the Stanard-Buhlmann method; the generalised one is Gluck's (1997).

Every expected figure is worked out by hand in the comment beside it. Notation, per year j:
``C`` reported layer loss after the annual terms (at the year's own cost level), ``T`` trend
factor to the projection cost level, ``P`` on-level exposure, ``LDF`` cumulative development
factor to ultimate, ``q = 1 / LDF`` reported fraction, ``m`` = 1,000,000::

    ELR      = sum T C / sum P q                           (projection level)
    IBNR_i   = ELR x P_i x (1 - q_i)                       (projection level)
    U_i      = T_i C_i + IBNR_i  (trended), or C_i + IBNR_i / T_i (year i's own level)
    sum_i U_i (trended) = ELR x sum_i P_i                  (the burn-cost rate is the ELR)

The generalised ELR_i weights year j by ``exp(-decay |t_i - t_j|)``.

Before this fix the prior was ``sum T C LDF / P`` (a sum of loss ratios) over ``sum P / LDF``
(an amount): for the example below 1.875 / 28m = 6.7e-8, so the Cape Cod IBNR was nil.
"""

from __future__ import annotations

import math
import unittest
from datetime import date

import pandas as pd

from app.calc.pricing_graph import PricingGraph, PricingInputs, effective_settings
from app.models_service import run_model
from pyre import (
    Claim,
    ClaimDevelopmentHistory,
    Claims,
    ClaimsMetaData,
    Exposure,
    ExposureMetaData,
    Exposures,
    ExposureValues,
    RIContract,
)
from pyre.models.Experience.burn_cost import (
    BurnCostModel,
    ProjectionMethods,
    bf_method,
    cape_cod_method,
    cape_cod_prior_algo,
    chainladder_method,
    generalised_cape_cod_method,
)
from pyre.models.Experience.experience_preparer import ExperienceModelData
from tests.calc_data import demo_inputs
from tests.test_review_hand_checks import _contract, _layer

M = 1_000_000.0
YEARS = [2020, 2021, 2022, 2023]

# The worked example (function level: losses at their own cost level, trended by T).
T = [1.25, 1.2, 1.1, 1.0]
C = [4 * M, 4 * M, 3 * M, 0.9 * M]       # T C = 5m, 4.8m, 3.3m, 0.9m   sum 14m
P = [10 * M, 10 * M, 12 * M, 16 * M]     # sum P = 48m
LDF = [1.0, 1.25, 2.0, 4.0]              # q = 1, 0.8, 0.5, 0.25
#                                          P q = 10m, 8m, 6m, 4m      sum 28m
ELR = 0.5                                # 14m / 28m
IBNR = [0.0, 1 * M, 3 * M, 6 * M]        # 0.5 x P x (1 - q) = 0.5 x (0, 2m, 6m, 12m)
U_TRENDED = [5 * M, 5.8 * M, 6.3 * M, 6.9 * M]   # T C + IBNR; sum 24m = 0.5 x 48m
U_OWN = [4 * M, 4 * M + 1 * M / 1.2, 3 * M + 3 * M / 1.1, 6.9 * M]  # C + IBNR / T
CHAIN_LADDER = [4 * M, 5 * M, 6 * M, 3.6 * M]    # C x LDF


class _Case(unittest.TestCase):
    def assert_close(self, actual, expected, msg=None, rel=1e-12):
        self.assertTrue(math.isclose(actual, expected, rel_tol=rel, abs_tol=1e-9),
                        f"{actual!r} != {expected!r} {msg or ''}")

    def assert_all_close(self, actual, expected, rel=1e-12):
        self.assertEqual(len(actual), len(expected))
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            self.assert_close(a, e, f"[{i}]", rel)


class TestStanardBuhlmannByHand(_Case):
    def test_elr(self):
        self.assertEqual(cape_cod_prior_algo(T, C, LDF, P), ELR)
        # The defective prior (sum T C LDF / P over sum P / LDF) was
        # (0.5 + 0.6 + 0.55 + 0.225) / 28m = 6.7e-8: nothing like 0.5.
        old = sum(t * c * d / p for t, c, d, p in zip(T, C, LDF, P, strict=True)) / 28e6
        self.assert_close(old, 1.875 / 28e6)

    def test_ultimates_at_each_years_own_cost_level(self):
        own = [cape_cod_method(C[i], P[i], LDF[i], T, C, LDF, P, year_index=i)
               for i in range(4)]
        self.assert_all_close(own, U_OWN)
        # IBNR = U - C at the own level, times T, is the projection-level IBNR.
        self.assert_all_close([(u - c) * t for u, c, t in zip(own, C, T, strict=True)], IBNR)
        # BF with the ELR brought to year i's level is the same thing.
        self.assert_all_close(
            [bf_method(C[i], P[i], LDF[i], ELR / T[i]) for i in range(4)], U_OWN)

    def test_ultimates_at_the_projection_level(self):
        # Without year_index the year's loss is taken at the projection level (T_i = 1).
        trended = [cape_cod_method(T[i] * C[i], P[i], LDF[i], T, C, LDF, P) for i in range(4)]
        self.assert_all_close(trended, U_TRENDED)

    def test_identity_sum_of_trended_ultimates_is_elr_times_exposure(self):
        own = [cape_cod_method(C[i], P[i], LDF[i], T, C, LDF, P, year_index=i)
               for i in range(4)]
        total = sum(t * u for t, u in zip(T, own, strict=True))
        self.assert_close(total, 24 * M)                 # 5 + 5.8 + 6.3 + 6.9
        self.assert_close(total, ELR * sum(P))           # 0.5 x 48m
        self.assert_close(total / sum(P), ELR)           # burn-cost rate = ELR

    def test_identity_holds_for_other_data(self):
        # Not a coincidence of the example: any losses, trends, exposures and LDFs.
        t, c, p = [1.3, 1.07, 1.0], [2.5 * M, -0.4 * M, 1.9 * M], [7 * M, 9 * M, 11 * M]
        d = [1.1, 0.9, 3.7]
        elr = cape_cod_prior_algo(t, c, d, p)
        own = [cape_cod_method(c[i], p[i], d[i], t, c, d, p, year_index=i) for i in range(3)]
        self.assert_close(sum(ti * u for ti, u in zip(t, own, strict=True)), elr * sum(p))

    def test_ldf_below_one_gives_a_negative_ibnr(self):
        # Two years: C = 1m, 2m; P = 10m each; LDF = 1.0, 0.8 (q = 1.25: developing down).
        # ELR = 3m / (10m + 12.5m) = 2/15; IBNR_2 = 2/15 x 10m x (1 - 1.25) = -333,333.33.
        c, p, d, t = [1 * M, 2 * M], [10 * M, 10 * M], [1.0, 0.8], [1.0, 1.0]
        self.assert_close(cape_cod_prior_algo(t, c, d, p), 2 / 15)
        self.assert_close(cape_cod_method(2 * M, 10 * M, 0.8, t, c, d, p, year_index=1),
                          2 * M - M / 3)

    def test_a_negative_reported_year_counts_as_it_is(self):
        # C = 1.5m, -1m, 2m (net recoveries in the middle year), P = 10m, LDF 1.5, 1.2, 2
        # -> q = 2/3, 5/6, 1/2: sum P q = 10m x 2 = 20m; ELR = 2.5m / 20m = 0.125.
        c, p, d, t = [1.5 * M, -1 * M, 2 * M], [10 * M] * 3, [1.5, 1.2, 2.0], [1.0] * 3
        self.assert_close(cape_cod_prior_algo(t, c, d, p), 0.125)
        # U_2 = -1m + 0.125 x 10m x (1/6) = -791,666.67: kept negative, not floored.
        self.assert_close(cape_cod_method(-1 * M, 10 * M, 1.2, t, c, d, p, year_index=1),
                          -1 * M + 1.25 * M / 6)


class TestGeneralisedCapeCod(_Case):
    def elrs(self, decay, years=None):
        return [cape_cod_prior_algo(T, C, LDF, P, decay, generalised=True, year_index=i,
                                    years=years) for i in range(4)]

    def test_decay_zero_is_the_standard_method(self):
        self.assert_all_close(self.elrs(0.0), [ELR] * 4)
        for i in range(4):
            with self.subTest(year=i):
                self.assert_close(
                    generalised_cape_cod_method(C[i], P[i], LDF[i], T, C, LDF, P, 0.0,
                                                year_index=i),
                    cape_cod_method(C[i], P[i], LDF[i], T, C, LDF, P, year_index=i))

    def test_weights_are_relative_to_the_target_year(self):
        # decay ln 2: w_ij = 2^-|i - j|.
        # Year 0: w = 1, 1/2, 1/4, 1/8 -> (5 + 2.4 + 0.825 + 0.1125) / (10 + 4 + 1.5 + 0.5)
        #         = 8.3375 / 16 = 0.52109375.
        # Year 3: w = 1/8, 1/4, 1/2, 1 -> (0.625 + 1.2 + 1.65 + 0.9) / (1.25 + 2 + 3 + 4)
        #         = 4.375 / 10.25 = 0.4268292683.
        # (The old weights exp(-decay j) from the first year gave every year year 0's.)
        elrs = self.elrs(math.log(2))
        self.assert_close(elrs[0], 8.3375 / 16)
        self.assert_close(elrs[3], 4.375 / 10.25)
        self.assertNotAlmostEqual(elrs[0], elrs[3])

    def test_distance_is_in_years(self):
        # The same four years with the last one in 2024 (a gap): year 3's weights are
        # 2^-4, 2^-3, 2^-2, 1 -> (0.3125 + 0.6 + 0.825 + 0.9) / (0.625 + 1 + 1.5 + 4)
        #                       = 2.6375 / 7.125.
        self.assert_close(self.elrs(math.log(2), [2020, 2021, 2022, 2024])[3], 2.6375 / 7.125)

    def test_large_decay_tends_to_chain_ladder(self):
        # ELR_i -> T_i C_i / (P_i q_i) = 0.5, 0.6, 0.55, 0.225 and U_i -> C_i x LDF_i.
        self.assert_all_close(self.elrs(math.inf), [0.5, 0.6, 0.55, 0.225])
        chain_ladder = [chainladder_method(C[i], LDF[i]) for i in range(4)]
        self.assert_all_close(chain_ladder, CHAIN_LADDER)

        def gap(decay):  # the largest relative distance from chain ladder
            return max(abs(generalised_cape_cod_method(C[i], P[i], LDF[i], T, C, LDF, P,
                                                       decay, year_index=i) / cl - 1)
                       for i, cl in enumerate(chain_ladder))

        gaps = [gap(decay) for decay in (0.0, 1.0, 5.0, 10.0, 30.0, math.inf)]
        self.assertEqual(gaps, sorted(gaps, reverse=True))  # closer as the decay grows
        self.assertGreater(gaps[0], 0.9)                    # decay 0: 6.9m vs 3.6m
        self.assertLess(gaps[-2], 1e-11)                    # decay 30
        self.assertLess(gaps[-1], 1e-15)                    # decay inf: chain ladder

    def test_year_index_is_required(self):
        with self.assertRaisesRegex(ValueError, "year-specific"):
            generalised_cape_cod_method(C[0], P[0], LDF[0], T, C, LDF, P, 0.5)
        with self.assertRaisesRegex(ValueError, "year-specific"):
            cape_cod_prior_algo(T, C, LDF, P, 0.5, generalised=True)

    def test_negative_decay_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "decay"):
            cape_cod_prior_algo(T, C, LDF, P, -0.1, generalised=True, year_index=0)


class TestGuards(_Case):
    def test_no_used_up_exposure(self):
        for label, p, d in (("no exposure", [0.0, 0.0], [1.0, 2.0]),
                            ("nothing reported", [10 * M, 10 * M], [math.inf, math.inf])):
            with self.subTest(label), self.assertRaisesRegex(ValueError, "used-up exposure"):
                cape_cod_prior_algo([1.0, 1.0], [1 * M, 1 * M], d, p)

    def test_non_positive_ldf(self):
        for ldf in (0.0, -1.5, math.nan):
            with self.subTest(ldf=ldf), self.assertRaisesRegex(ValueError, "positive"):
                cape_cod_prior_algo([1.0, 1.0], [1 * M, 1 * M], [1.0, ldf], [M, M])

    def test_lists_of_different_lengths(self):
        with self.assertRaisesRegex(ValueError, "per year"):
            cape_cod_prior_algo([1.0], [1 * M, 1 * M], [1.0, 1.0], [M, M])
        with self.assertRaises(ValueError):
            cape_cod_method(1 * M, M, 1.0, [], [], [], [])


def _data(layer, losses, exposures, claim_factors=None, exposure_factors=None):
    """One claim of ``losses[i]`` (one development period) and one exposure of
    ``exposures[i]`` in modelling year 2020 + i; ``Trending`` divides by the factors."""
    claims = [
        Claim(ClaimsMetaData(claim_id=f"{i}-{j}", currency="USD", contract_limit=1e12,
                             loss_date=date(2020 + i, 6, 1)),
              ClaimDevelopmentHistory(development_months=[12], cumulative_dev_paid=[x],
                                      cumulative_dev_incurred=[x]))
        for i, year in enumerate(losses) for j, x in enumerate(year)
    ]
    exposure_list = [
        Exposure(ExposureMetaData(exposure_id=f"E{i}", exposure_name=str(i),
                                  exposure_period_start=date(2020 + i, 1, 1),
                                  exposure_period_end=date(2020 + i, 12, 31), currency="USD"),
                 ExposureValues(exposure_value=e, attachment_point=0.0, limit=1e12))
        for i, e in enumerate(exposures)
    ]
    return ExperienceModelData(Claims(claims), Exposures(exposure_list), _contract([layer]),
                               exposure_trend_factors=exposure_factors,
                               claim_trend_factors=claim_factors)


def _burn(data, layer, dev, method=ProjectionMethods.SIMPLE_CAPE_COD):
    years = sorted(dev)
    return BurnCostModel(data, layer.layer_id, projection_methods={y: method for y in years},
                         development_pattern=dev).calculate_burn_cost()


class TestBurnCostModel(_Case):
    """The worked example through ``ExperienceModelData``: ``Trending`` trends the claims (T =
    1.25, 1.2, 1.1, 1: factors 0.8, 1/1.2, 1/1.1, 1) and the exposures (raw 5m, 8m, 12m, 16m,
    factors 0.5, 0.8, 1, 1 -> on-level 10m, 10m, 12m, 16m) once; the burn cost then uses
    trend factors of 1. A ground-up layer (0 xs 1e12) passes the losses through."""

    LAYER = _layer(attachment=0.0, limit=1e12)
    CLAIM_FACTORS = {2020: 0.8, 2021: 1 / 1.2, 2022: 1 / 1.1, 2023: 1.0, 2024: 1.0}
    EXPOSURE_FACTORS = {2020: 0.5, 2021: 0.8, 2022: 1.0, 2023: 1.0, 2024: 1.0}
    DEV = dict(zip(YEARS, LDF, strict=True))
    # Burn cost = trended U / on-level P = 5/10, 5.8/10, 6.3/12, 6.9/16.
    BURN = [0.5, 0.58, 0.525, 0.43125]

    def data(self, extra_year=False):
        losses = [[c] for c in C] + ([[1 * M]] if extra_year else [])
        raw_p = [5 * M, 8 * M, 12 * M, 16 * M] + ([0.0] if extra_year else [])
        return _data(self.LAYER, losses, raw_p, self.CLAIM_FACTORS, self.EXPOSURE_FACTORS)

    def test_the_trend_is_applied_once(self):
        data = self.data()
        model = BurnCostModel(data, self.LAYER.layer_id)
        self.assert_all_close([model.reported_layer_losses()[y] for y in YEARS],
                              [t * c for t, c in zip(T, C, strict=True)])  # 5m, 4.8m, ...
        self.assert_all_close([data.aggregate_exposures[y]["earned"] for y in YEARS], P)
        for method in (ProjectionMethods.SIMPLE_CAPE_COD, ProjectionMethods.GENERALISED_CAPE_COD):
            with self.subTest(method=method.name):
                burn = _burn(data, self.LAYER, self.DEV, method)
                self.assert_all_close([burn[y] for y in YEARS], self.BURN)

    def test_identity_burn_cost_rate_is_the_elr(self):
        burn = _burn(self.data(), self.LAYER, self.DEV)
        ultimates = [burn[y] * p for y, p in zip(YEARS, P, strict=True)]
        self.assert_all_close(ultimates, U_TRENDED)
        self.assert_close(sum(ultimates), ELR * sum(P))          # 24m = 0.5 x 48m
        self.assert_close(sum(ultimates) / sum(P), ELR)

    def test_a_year_without_exposure_has_no_burn_cost_and_no_part_in_the_elr(self):
        # 2024 has a 1m claim and no exposure. Its loss stays out of the ELR (before, its
        # division by zero sent every Cape Cod year to chain ladder).
        burn = _burn(self.data(extra_year=True), self.LAYER, {**self.DEV, 2024: 1.0})
        self.assertEqual(sorted(burn), YEARS)
        self.assert_all_close([burn[y] for y in YEARS], self.BURN)

    def test_chain_ladder_and_bf_are_unchanged(self):
        data = self.data()
        cl = _burn(data, self.LAYER, self.DEV, ProjectionMethods.CHAINLADDER)
        self.assert_all_close([cl[y] for y in YEARS], [5 / 10, 6 / 10, 6.6 / 12, 3.6 / 16])
        bf = BurnCostModel(data, self.LAYER.layer_id,
                           projection_methods={y: ProjectionMethods.BF for y in YEARS},
                           development_pattern=self.DEV,
                           a_priori_assumption={y: 0.4 for y in YEARS}).calculate_burn_cost()
        # U = T C + 0.4 x P x (1 - q) = 5m, 4.8m + 0.8m, 3.3m + 2.4m, 0.9m + 4.8m.
        self.assert_all_close([bf[y] for y in YEARS], [0.5, 0.56, 5.7 / 12, 5.7 / 16])


class TestTermsBeforeDevelopment(_Case):
    """1m xs 1m with a 0.5m AAD, E = 10m a year, no trend. The AAD acts on each year's
    reported total R before the Cape Cod ELR and the development:

        R = 1.5m (r = 1m, 0.5m), 1.5m (r = 0.6m, 0.9m), 0.8m   -> C = 1.0m, 1.0m, 0.3m
        LDF = 1, 1.25, 2 -> q = 1, 0.8, 0.5; sum E q = 10m + 8m + 5m = 23m
        ELR = 2.3m / 23m = 0.1
        U   = 1.0m, 1.0m + 0.1 x 10m x 0.2 = 1.2m, 0.3m + 0.1 x 10m x 0.5 = 0.8m
        burn cost = 0.1, 0.12, 0.08; sum U = 3m = 0.1 x 30m
    """

    def test_aad_then_cape_cod(self):
        layer = _layer(aad=0.5 * M)
        data = _data(layer, [[2 * M, 1.5 * M], [1.6 * M, 1.9 * M], [1.8 * M]], [10 * M] * 3)
        model = BurnCostModel(data, layer.layer_id)
        self.assert_all_close([model.reported_layer_losses()[y] for y in YEARS[:3]],
                              [1 * M, 1 * M, 0.3 * M])
        burn = _burn(data, layer, {2020: 1.0, 2021: 1.25, 2022: 2.0})
        self.assert_all_close([burn[y] for y in YEARS[:3]], [0.1, 0.12, 0.08])
        self.assert_close(sum(burn.values()) * 10 * M, 0.1 * 30 * M)
        # Ignoring the AAD (R = 1.5m, 1.5m, 0.8m) the ELR would be 3.8m / 23m, and
        # 2022's U = 0.8m + 3.8/23 x 5m = 1.626m.
        self.assertNotAlmostEqual(burn[2022], (0.8 * M + 3.8 / 23 * 5 * M) / (10 * M))


class TestWorkbenchUsesTheElr(_Case):
    """The demo data, layer 1 (200k xs 100k), simple Cape Cod with a 10% claim trend to 2023
    (no exposure trend) and the volume-weighted development:

        2022: CLM001 250k x 1.1 = 275k -> 175k; CLM002 60k x 1.1 = 66k -> 0     C = 175k
        2023: CLM003 350k -> 200k (the limit)                                    C = 200k
        LDF 2022 = 1 (age 24), 2023 = 250k / 180k = 25/18 -> q = 1, 0.72
        P = 1.0m, 1.2m -> sum P q = 1m + 0.864m = 1.864m
        ELR = 375k / 1.864m = 0.2011802575
        U_2023 = 200k + ELR x 1.2m x 0.28 = 200k + 67,596.57 = 267,596.57
        sum U = 442,596.57 = ELR x 2.2m
    (The old prior gave U_2023 = 200,000.07.)
    """

    ELR = 375_000 / 1_864_000
    U = {2022: 175_000.0, 2023: 200_000.0 + 375_000 / 1_864_000 * 336_000}
    SETTINGS = {"burn_cost": {"method": "SIMPLE_CAPE_COD", "claim_trend": 0.1, "layer_id": 1}}

    def check(self, by_year):
        by_year = by_year.set_index("modelling_year")
        self.assertEqual(sorted(by_year.index), [2022, 2023])
        self.assert_close(by_year.loc[2023, "dev_factor"], 25 / 18)
        for year, u in self.U.items():
            self.assert_close(by_year.loc[year, "ultimate"], u, f"ultimate {year}")
        self.assert_close(by_year["ultimate"].sum(), self.ELR * by_year["earned"].sum())

    def test_run_model_and_the_graph_node(self):
        claims, exposures, meta, layers = demo_inputs()
        settings = effective_settings(self.SETTINGS)["burn_cost"]
        data = ExperienceModelData(claims, exposures, RIContract(meta, layers))
        out = run_model("burn_cost", settings, data)
        # The notes name the years each figure uses (every year by default).
        self.assertEqual(out.notes, ["Cape Cod ELR 0.2012 from 2022, 2023.",
                                     "Weighted burn cost over 2022, 2023."])
        self.assert_close(out.headline["cape_cod_elr"], self.ELR)
        self.check(out.frames["by_year"])
        # weighted burn cost = (0.175 + 267,596.57 / 1.2m) / 2 = (0.175 + 0.2229971) / 2.
        self.assert_close(out.headline["weighted_burn_cost"],
                          (0.175 + self.U[2023] / 1.2e6) / 2)

        pg = PricingGraph()
        pg.update(PricingInputs(claims, exposures, meta, tuple(layers), self.SETTINGS))
        node = pg.get("burn_cost[1]")
        self.check(node.frames["by_year"])
        pd.testing.assert_frame_equal(node.frames["by_year"], out.frames["by_year"],
                                      check_exact=True)
        self.assertEqual(pg.model_output("burn_cost").headline, out.headline)
        # Version 3: cached results of the old Cape Cod formula are not reused; version 4:
        # nor those from before the Cape Cod / weighted year selections.
        self.assertEqual(pg.graph.spec("burn_cost[1]").version, "4")


if __name__ == "__main__":
    unittest.main()
