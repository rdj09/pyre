"""Independent review: hand-calculated checks of spec section 4.2 (annual contract terms).

Every expected figure below is worked out by hand in the comment beside it, then checked on
all three paths that must agree:

* the Rust kernel through the bindings (``pyre._core.apply_layers``),
* ``Simulation`` (``from_ground_up``: loss cost, ``E[f]``, required premium),
* experience rating (``summarize_by_layer_year``: one claim per loss, one development
  period, so a modelling year's claims are exactly a simulated year's ground-up losses),
* burn cost (``BurnCostModel`` on the same data with no development: ultimate = C).

Notation: ``r`` per-occurrence recovery, ``R`` = sum of r over the year, ``S`` annual
ground-up sum, ``C`` annual ceded loss, ``f`` reinstatement premium factor, ``L`` the
occurrence limit, ``m`` = 1,000,000.
"""

from __future__ import annotations

import math
import unittest
from datetime import date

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
from pyre.models.Experience.burn_cost import BurnCostModel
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

M = 1_000_000.0
FIRST_YEAR = 2020  # within the default trend factors' 10 years


def _layer(kind=ContractType.EXCESS_OF_LOSS, attachment=M, limit=M, *, aad=0.0, al=0.0,
           k=0, rates=None, cession=1.0, layer_id=7):
    return RILayer(
        layer_id=layer_id, layer_name="review", layer_type=kind,
        occurrence_attachment=attachment, occurrence_limit=limit,
        aggregate_attachment=aad, aggregate_limit=al,
        subject_lines_of_business=[], subject_lob_exposure_amounts=[],
        full_subject_premium=0.0, written_line=1.0, signed_line=1.0,
        number_of_reinstatements=k, reinstatement_cost=dict(rates or {}), cession=cession,
    )


def _contract(layers):
    meta = RIContractMetadata(
        contract_id="R", contract_description="review", cedent_name="c",
        trigger_basis=ClaimTriggerBasis.LOD,
        indexation_clause=IndexationClauseType.FULL_INDEXATION, indexation_margin=0.0,
        inception_date=date(2026, 1, 1), expiration_date=date(2026, 12, 31),
        fx_rates={"USD": 1.0},
    )
    return RIContract(meta, list(layers))


def _ground_up(years):
    offsets, losses = [0], []
    for year in years:
        losses.extend(year)
        offsets.append(len(losses))
    return GroundUpLosses(offsets, losses)


def _experience_data(layer, years, exposure=10 * M):
    """Year ``i``'s losses as claims of FIRST_YEAR + i (one development period, 12 months)
    and an exposure of ``exposure`` earned in each year."""
    claims = []
    for i, year in enumerate(years):
        for j, loss in enumerate(year):
            claims.append(Claim(
                ClaimsMetaData(claim_id=f"{i}-{j}", currency="USD", contract_limit=1e12,
                               loss_date=date(FIRST_YEAR + i, 6, 1)),
                ClaimDevelopmentHistory(development_months=[12], cumulative_dev_paid=[loss],
                                        cumulative_dev_incurred=[loss]),
            ))
    exposures = [
        Exposure(
            ExposureMetaData(exposure_id=f"E{i}", exposure_name=str(i),
                             exposure_period_start=date(FIRST_YEAR + i, 1, 1),
                             exposure_period_end=date(FIRST_YEAR + i, 12, 31), currency="USD"),
            ExposureValues(exposure_value=exposure, attachment_point=0.0, limit=1e12),
        )
        for i in range(len(years))
    ]
    return ExperienceModelData(Claims(claims), Exposures(exposures), _contract([layer]))


def _experience_rows(layer, years):
    """``summarize_by_layer_year`` with year ``i``'s losses as claims of FIRST_YEAR + i."""
    data = _experience_data(layer, years)
    return {row["modelling_year"] - FIRST_YEAR: row for row in summarize_by_layer_year(data)}


class _Case(unittest.TestCase):
    def assert_close(self, actual, expected, msg=None):
        self.assertTrue(
            math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-6),
            f"{actual!r} != {expected!r} {msg or ''}",
        )

    def check_all_paths(self, layer, years, expected_ceded, expected_f):
        """The kernel, Simulation and experience rating give the hand-computed C (and f)."""
        out = _core.apply_layers(_ground_up(years), [layer])[layer.layer_id]
        self.assertEqual(len(out["ceded"]), len(expected_ceded))
        for i, (c, f) in enumerate(zip(out["ceded"], out["reinstatement_premium_factor"],
                                       strict=True)):
            self.assert_close(c, expected_ceded[i], f"kernel C, year {i}")
            self.assert_close(f, expected_f[i], f"kernel f, year {i}")
        sim = Simulation.from_ground_up(
            _ground_up(years), _contract([layer]),
            ModellingAssumptions(cost_of_capital=0.0, required_rate_of_return=0.0),
        )
        self.assert_close(sim.loss_cost()[layer.layer_id],
                          sum(expected_ceded) / len(expected_ceded), "loss cost")
        self.assert_close(sim.reinstatement_premium_factor()[layer.layer_id],
                          sum(expected_f) / len(expected_f), "E[f]")
        rows = _experience_rows(layer, years)
        # Burn cost with no development (factor 1.0, default Cape Cod: the BF term is
        # (1 - 1/1) x prior x E = 0), so ultimate = burn x E = the year's post-terms C.
        burn = BurnCostModel(_experience_data(layer, years), layer.layer_id).calculate_burn_cost()
        for i, year in enumerate(years):
            if not year:
                continue  # no claims: experience rating has no row for that year
            self.assert_close(rows[i]["ceded_incurred"], expected_ceded[i], f"exp. year {i}")
            self.assert_close(rows[i]["ceded_paid"], expected_ceded[i], f"exp. paid {i}")
            self.assert_close(burn[FIRST_YEAR + i] * 10 * M, expected_ceded[i], f"burn {i}")
        self.assertEqual(sorted(burn), [FIRST_YEAR + i for i, year in enumerate(years) if year])


class TestXolWithAggregateDeductibleAndLimit(_Case):
    """1m xs 1m, AAD 500k, AL 2m: r = min(max(x - 1m, 0), 1m); C = min(max(R - 0.5m, 0), 2m)."""

    YEARS = (
        [1.2 * M, 3 * M, 0.8 * M],             # r = 0.2m, 1m, 0     R = 1.2m -> C = 0.7m
        [1.3 * M],                             # r = 0.3m            R = 0.3m -> C = 0 (in AAD)
        [2.5 * M, 2.5 * M, 2.5 * M, 1.6 * M],  # r = 1m x3, 0.6m     R = 3.6m -> 3.1m -> AL 2m
        [],                                    # nothing             C = 0
        [1.5 * M, 2.0 * M],                    # r = 0.5m, 1m        R = 1.5m -> C = 1.0m
        [1.5 * M],                             # r = 0.5m            R = 0.5m -> C = 0 exactly
    )
    CEDED = [0.7 * M, 0.0, 2.0 * M, 0.0, 1.0 * M, 0.0]

    def test_capacity_and_every_path(self):
        layer = _layer(aad=0.5 * M, al=2 * M)
        self.assertEqual(layer.aggregate_capacity, 2 * M)
        self.check_all_paths(layer, self.YEARS, self.CEDED, [0.0] * 6)
        # loss cost = (0.7 + 0 + 2 + 0 + 1 + 0) m / 6 = 3.7m / 6
        sim = Simulation.from_ground_up(
            _ground_up(self.YEARS), _contract([layer]),
            ModellingAssumptions(cost_of_capital=0.0, required_rate_of_return=0.0),
        )
        self.assert_close(sim.loss_cost()[7], 3.7 * M / 6)


class TestReinstatementsCapTheAggregateLimit(_Case):
    """1m xs 1m, k = 1 at 100%, AL 5m: the reinstatements bound the capacity,
    capacity = min(AL, L (1 + k)) = min(5m, 2m) = 2m (the AL alone would allow 5m).
    f = 1.0 x min(C, L)/L."""

    YEARS: tuple[list[float], ...] = (
        [3 * M, 3 * M, 3 * M],  # r = 1m x 3          R = 3m   -> C = 2m (AL alone: 3m) f = 1
        [1.5 * M],              # r = 0.5m            R = 0.5m -> C = 0.5m           f = 0.5
        [2 * M, 1.4 * M],       # r = 1m, 0.4m        R = 1.4m -> C = 1.4m           f = 1
        [],                     # nothing             C = 0                          f = 0
        [5 * M] * 5,            # r = 1m x 5          R = 5m   -> C = 2m (AL alone: 5m) f = 1
    )
    CEDED = [2 * M, 0.5 * M, 1.4 * M, 0.0, 2 * M]
    FACTORS = [1.0, 0.5, 1.0, 0.0, 1.0]

    def test_capacity_and_every_path(self):
        layer = _layer(al=5 * M, k=1, rates={1: 1.0})
        self.assertEqual(layer.aggregate_capacity, 2 * M)
        self.check_all_paths(layer, self.YEARS, self.CEDED, self.FACTORS)
        # loss cost = (2 + 0.5 + 1.4 + 0 + 2) m / 5 = 5.9m / 5 = 1.18m; E[f] = 3.5 / 5 = 0.7.
        sim = Simulation.from_ground_up(
            _ground_up(self.YEARS), _contract([layer]),
            ModellingAssumptions(cost_of_capital=0.0, required_rate_of_return=0.0),
        )
        self.assert_close(sim.loss_cost()[7], 1.18 * M)
        self.assert_close(sim.reinstatement_premium_factor()[7], 0.7)

    def test_other_combinations(self):
        # AL below L (1 + k) is unchanged: min(1.5m, 2m) = 1.5m. AL only (k = 0): AL. k only
        # (AL = 0): L (1 + k). Two reinstatements, AL 10m: min(10m, 3m) = 3m.
        self.assertEqual(_layer(al=1.5 * M, k=1).aggregate_capacity, 1.5 * M)
        self.assertEqual(_layer(al=5 * M).aggregate_capacity, 5 * M)
        self.assertEqual(_layer(k=1).aggregate_capacity, 2 * M)
        self.assertEqual(_layer(al=10 * M, k=2).aggregate_capacity, 3 * M)
        # Franchise 1m attachment, 1m limit, k = 1, AL 5m: min(5m, 2m) = 2m.
        self.assertEqual(
            _layer(ContractType.FRANCHISE_DEDUCTIBLE, al=5 * M, k=1).aggregate_capacity, 2 * M
        )
        # Off the XoL family the reinstatements are ignored: the AL alone.
        self.assertEqual(
            _layer(ContractType.AGGREGATE_STOP_LOSS, al=5 * M, k=1).aggregate_capacity, 5 * M
        )
        self.assertEqual(
            _layer(ContractType.QUOTA_SHARE, 0.0, M, al=5 * M, k=1).aggregate_capacity, 5 * M
        )


class TestTwoReinstatements(_Case):
    """1m xs 1m, k = 2, rate_1 = 100%, rate_2 = 50%: capacity = L (1 + 2) = 3m.
    f = 1.0 min(C, L)/L + 0.5 min(max(C - L, 0), L)/L."""

    def layer(self):
        return _layer(k=2, rates={1: 1.0, 2: 0.5})

    def test_factor_for_annual_ceded_of_half_to_three_and_a_half_limits(self):
        layer = self.layer()
        self.assertEqual(layer.aggregate_capacity, 3 * M)
        cases = [
            (0.5 * M, 0.5),            # 1.0 x 0.5            = 0.5
            (1.5 * M, 1.0 + 0.25),     # 1.0 x 1 + 0.5 x 0.5  = 1.25
            (2.5 * M, 1.0 + 0.5),      # 1.0 + 0.5 x 1 (the 3rd limit is the last: no RIP)
            (3.5 * M, 1.0 + 0.5),      # same: only two limits are ever reinstated
        ]
        for annual, f in cases:
            with self.subTest(annual=annual):
                self.assert_close(layer.reinstatement_premium_factor(annual), f)

    def test_through_the_annual_ceded_and_every_path(self):
        years = (
            [1.5 * M],                    # R = 0.5L            C = 0.5m  f = 0.5
            [2.0 * M, 1.5 * M],           # R = 1m + 0.5m       C = 1.5m  f = 1.25
            [2.5 * M, 2.5 * M, 1.5 * M],  # R = 2.5m            C = 2.5m  f = 1.5
            [2 * M, 2 * M, 2 * M, 1.5 * M],  # R = 3.5m -> capacity 3m    f = 1.5
        )
        self.check_all_paths(self.layer(), years, [0.5 * M, 1.5 * M, 2.5 * M, 3 * M],
                             [0.5, 1.25, 1.5, 1.5])

    def test_reinstatements_ignored_off_the_xol_family(self):
        # A quota share with k = 2 and no AL: unlimited, f = 0.
        qs = _layer(ContractType.QUOTA_SHARE, 0.0, 0.0, k=2, rates={1: 1.0, 2: 0.5},
                    cession=0.5)
        self.assertEqual(qs.aggregate_capacity, math.inf)
        self.check_all_paths(qs, ([10 * M],), [5 * M], [0.0])


class TestStopLoss(_Case):
    """Stop loss 5m xs 10m on the annual ground-up sum S; the occurrence terms (1m xs 1m
    here) are ignored: C = min(max(S - 10m, 0), 5m)."""

    YEARS = (
        [4 * M, 3 * M, 2 * M],  # S = 9m  -> 0
        [4 * M, 5 * M, 3 * M],  # S = 12m -> 2m   (an XoL 1m xs 1m would give 3m + 2m...)
        [10 * M, 8 * M],        # S = 18m -> 8m -> capped at 5m
        [],                     # S = 0   -> 0
        [10 * M],               # S = 10m -> 0 exactly at the attachment
    )

    def test_every_path(self):
        layer = _layer(ContractType.AGGREGATE_STOP_LOSS, M, M, aad=10 * M, al=5 * M,
                       k=3, rates={1: 1.0})
        self.assertEqual(layer.aggregate_capacity, 5 * M)
        self.check_all_paths(layer, self.YEARS, [0.0, 2 * M, 5 * M, 0.0, 0.0], [0.0] * 5)

    def test_unlimited_stop_loss(self):
        layer = _layer(ContractType.AGGREGATE_STOP_LOSS, M, M, aad=10 * M)
        self.assertEqual(layer.aggregate_capacity, math.inf)
        self.check_all_paths(layer, self.YEARS, [0.0, 2 * M, 8 * M, 0.0, 0.0], [0.0] * 5)


class TestQuotaShare40(_Case):
    def test_cession_on_each_loss(self):
        layer = _layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.4)
        self.assert_close(layer.loss_to_layer_fn(250.0), 100.0)
        # 40% of 100, 250, 1,000 = 40 + 100 + 400 = 540; 40% of 2,000 = 800.
        self.check_all_paths(layer, ([100.0, 250.0, 1_000.0], [2_000.0]), [540.0, 800.0],
                             [0.0, 0.0])
        # With an aggregate limit of 600: min(540, 600) = 540, min(800, 600) = 600.
        capped = _layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.4, al=600.0)
        self.check_all_paths(capped, ([100.0, 250.0, 1_000.0], [2_000.0]), [540.0, 600.0],
                             [0.0, 0.0])


class TestLegacyZeroZero(_Case):
    def test_zero_aggregate_limit_and_no_reinstatements_is_unlimited(self):
        # 1m xs 1m, AAD 0, AL 0, k = 0: C = R with no cap.
        layer = _layer()
        self.assertEqual(layer.aggregate_capacity, math.inf)
        years = ([5 * M] * 10, [1.25 * M])  # R = 10 x 1m = 10m (no cap); R = 0.25m
        self.check_all_paths(layer, years, [10 * M, 0.25 * M], [0.0, 0.0])
        # Identical to the one-shot legacy kernel on simulated data.
        freq, sev = {"lambda": 3.0}, {"mu": 13.5, "sigma": 1.1}
        legacy = _core.simulate_ceded_losses("POISSON", freq, "LOGNORMAL", sev, [layer],
                                             3_000, 5)[7]
        gu = _core.simulate_ground_up("POISSON", freq, "LOGNORMAL", sev, 3_000, 5)
        self.assertEqual(_core.apply_layers(gu, [layer])[7]["ceded"], legacy)
        recoveries = []
        for i in range(3_000):
            total = 0.0  # left to right, like the kernel (sum() compensates on 3.12+)
            for x in gu.year(i):
                total += layer.loss_to_layer_fn(x)
            recoveries.append(total)
        self.assertEqual(legacy, recoveries)


class TestRequiredPremiumTinySimulation(_Case):
    """100 xs 50, one reinstatement at 100%, four simulated years:

    =========  ===================  =====  =====
    year       losses               C      f
    =========  ===================  =====  =====
    1          none                 0      0
    2          100                  50     0.5
    3          200                  100    1.0
    4          200, 200, 200        200    1.0  (R = 300, capacity 100 x 2 = 200)
    =========  ===================  =====  =====

    loss cost = 350 / 4 = 87.5; E[f] = 2.5 / 4 = 0.625.
    TVaR(0.995): index ceil(3.98) - 1 = 3 -> sorted C [0, 50, 100, 200] -> 200; capital =
    200 - 87.5 = 112.5; capital charge at 10% = 11.25. Investment credit at 5% for 1 year =
    0.05 x 87.5 = 4.375. Profit commission 10% x 87.5 = 8.75. No retro.
    numerator = 87.5 + 11.25 - 4.375 + 8.75 = 103.125. Expenses 15% + 5% = 20%.
    P = 103.125 / (0.8 x 1.625) = 103.125 / 1.3 = 79.326923...
    """

    def test_closed_form(self):
        layer = _layer(attachment=50.0, limit=100.0, k=1, rates={1: 1.0})
        sim = Simulation.from_ground_up(
            _ground_up(([], [100.0], [200.0], [200.0, 200.0, 200.0])),
            _contract([layer]),
            ModellingAssumptions(
                cost_of_capital=0.10, required_rate_of_return=0.0,
                capital_confidence_level=0.995, use_tvar=True, investment_yield=0.05,
                mean_payment_duration_years=1.0, profit_commission_rate=0.10,
                acquisition_cost_ratio=0.15, brokerage_cost_ratio=0.05,
            ),
        )
        self.assertEqual(sim.ceded_losses[7], [0.0, 50.0, 100.0, 200.0])
        self.assertEqual(sim.reinstatement_premium_factors[7], [0.0, 0.5, 1.0, 1.0])
        self.assert_close(sim.loss_cost()[7], 87.5)
        self.assert_close(sim.reinstatement_premium_factor()[7], 0.625)
        self.assert_close(sim.required_capital()[7], 112.5)
        premium = sim.required_premium_layer(7)
        self.assert_close(premium, 103.125 / 1.3)
        # The deposit premium plus the expected reinstatement premium, net of expenses,
        # pays for the cost: P (1 + E[f]) (1 - 20%) = numerator.
        self.assert_close(premium * 1.625 * 0.8, 103.125)
        out = sim.output()
        self.assert_close(out.required_premium_programme, 103.125 / 1.3)
        self.assertEqual(out.reinstatement_premium_factor, {7: 0.625})


class TestChunkedSeeding(_Case):
    FREQ, SEV = {"lambda": 2.5}, {"mu": 11.0, "sigma": 1.3}

    def _run(self, n, seed, chunk):
        return _core.simulate_ground_up("POISSON", self.FREQ, "LOGNORMAL", self.SEV, n, seed,
                                        chunk)

    def _chunk(self, seed, k, size):
        return _core.simulate_ground_up_chunk("POISSON", self.FREQ, "LOGNORMAL", self.SEV,
                                              seed, k, size)

    def test_chunks_concatenate_exactly(self):
        chunks = [self._chunk(123, k, 400) for k in range(5)]
        joined = GroundUpLosses.concat(chunks)
        self.assertEqual(joined, self._run(2_000, 123, 400))
        self.assertEqual(joined.losses, [x for c in chunks for x in c.losses])
        # A run of 1,700 years is the first 1,700 years of the 2,000-year run (the last
        # chunk of 100 years is a prefix of chunk 4).
        short = self._run(1_700, 123, 400)
        self.assertEqual(short.year_offsets, joined.year_offsets[:1_701])
        self.assertEqual(short.losses, joined.losses[:short.n_losses])
        self.assertEqual(self._chunk(123, 4, 100).losses, short.losses[
            joined.year_offsets[1_600]:])

    def test_different_seeds_give_different_years(self):
        # Seeds a user would try one after the other must not reuse each other's chunk
        # streams (with chunk_seed = splitmix64(seed ^ k), seeds 42 and 43 ran the same ten
        # chunks in another order: identical results).
        for seed in (0, 42, 20240101):
            for other in (seed + 1, seed + 2, seed + 8):
                a, b = self._run(10_000, seed, 1_000), self._run(10_000, other, 1_000)
                same = sorted(a.annual_totals()) == sorted(b.annual_totals())
                self.assertFalse(same, f"seeds {seed} and {other} simulate the same years")
                chunks_a = {tuple(self._chunk(seed, k, 50).losses) for k in range(16)}
                chunks_b = {tuple(self._chunk(other, k, 50).losses) for k in range(16)}
                self.assertFalse(chunks_a & chunks_b, f"seeds {seed} and {other} share chunks")


if __name__ == "__main__":
    unittest.main()
