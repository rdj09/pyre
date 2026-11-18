"""Burn cost applies a layer's annual terms (spec section 4.2 steps 2-4) to each modelling
year's REPORTED layer loss, then develops the post-terms amount.

Every expected figure is worked out by hand in the comment beside it. One claim per loss and
one development period, so a modelling year's reported total is exactly the sum of its
losses; the exposure is 10m earned per year unless a test says otherwise. Notation: ``r``
per-occurrence recovery, ``R`` = sum of r over the year, ``S`` annual ground-up sum, ``C``
post-terms reported layer loss, ``d`` development factor, ``U`` developed (ultimate) layer
loss, ``E`` earned exposure, burn cost = U / E, ``m`` = 1,000,000.
"""

from __future__ import annotations

import math
import unittest
from types import SimpleNamespace

from pyre.enums import ContractType
from pyre.models.Experience.burn_cost import BurnCostModel, ProjectionMethods
from pyre.models.Experience.experience_preparer import summarize_by_layer_year
from tests.test_review_hand_checks import FIRST_YEAR, M, _experience_data, _layer

E = 10 * M


def _years(n):
    return [FIRST_YEAR + i for i in range(n)]


def _by_year(values):
    return dict(zip(_years(len(values)), values, strict=True))


class _Case(unittest.TestCase):
    def assert_close(self, actual, expected, msg=None):
        self.assertTrue(
            math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12),
            f"{actual!r} != {expected!r} {msg or ''}",
        )

    def assert_by_year(self, actual, expected):
        self.assertEqual(sorted(actual), sorted(expected))
        for year, value in expected.items():
            self.assert_close(actual[year], value, f"year {year}")

    def burn(self, data, layer, method, dev, a_priori=None):
        years = _years(len(dev))
        return BurnCostModel(
            data, layer.layer_id,
            projection_methods={y: method for y in years},
            development_pattern=_by_year(dev),
            a_priori_assumption={y: a_priori for y in years} if a_priori is not None else None,
        ).calculate_burn_cost()

    def assert_reported_matches_experience_rating(self, data, layer, expected_c):
        """The post-terms reported losses are summarize_by_layer_year's ceded_incurred."""
        reported = BurnCostModel(data, layer.layer_id).reported_layer_losses()
        self.assert_by_year(reported, _by_year(expected_c))
        rows = {row["modelling_year"]: row["ceded_incurred"]
                for row in summarize_by_layer_year(data)}
        self.assert_by_year(rows, _by_year(expected_c))


class TestXolWithAggregateDeductibleAndLimit(_Case):
    """1m xs 1m, AAD 0.5m, AL 2m (k = 0: capacity 2m): C = min(max(R - 0.5m, 0), 2m), then
    U = C x d (chain ladder). Development is applied after the terms, so it can lift a year
    above the aggregate limit, and cannot lift a year out of the aggregate deductible."""

    YEARS = (
        [1.2 * M, 3 * M, 0.8 * M],             # r = 0.2m, 1m, 0     R = 1.2m -> C = 0.7m
        [2.5 * M, 2.5 * M, 2.5 * M, 1.6 * M],  # r = 1m x 3, 0.6m    R = 3.6m -> 3.1m -> 2m
        [1.3 * M],                             # r = 0.3m            R = 0.3m -> C = 0
        [2.8 * M, 1.9 * M],                    # r = 1m, 0.9m        R = 1.9m -> C = 1.4m
        [1.5 * M, 2.0 * M],                    # r = 0.5m, 1m        R = 1.5m -> C = 1.0m
    )
    C = [0.7 * M, 2 * M, 0.0, 1.4 * M, 1.0 * M]
    DEV = [1.5, 1.25, 2.0, 1.6, 1.0]

    def setUp(self):
        self.layer = _layer(aad=0.5 * M, al=2 * M)
        self.data = _experience_data(self.layer, self.YEARS)

    def test_terms_then_chain_ladder(self):
        self.assert_reported_matches_experience_rating(self.data, self.layer, self.C)
        burn = self.burn(self.data, self.layer, ProjectionMethods.CHAINLADDER, self.DEV)
        self.assert_by_year(burn, _by_year([
            0.7 * M * 1.5 / E,   # U = 1.05m                      -> 0.105
            2 * M * 1.25 / E,    # U = 2.5m: ABOVE the 2m AL       -> 0.25
            0.0,                 # U = 0 x 2 = 0: stays in the AAD -> 0
            1.4 * M * 1.6 / E,   # C = 1.4m < AL, U = 2.24m > AL   -> 0.224
            1.0 * M / E,         # U = 1m                         -> 0.1
        ]))
        # Before (terms ignored): U = R x d = 1.8m, 4.5m, 0.6m, 3.04m, 1.5m. Developing
        # first and applying the terms after would give min(max(R d - 0.5m, 0), 2m) =
        # 1.3m, 2m, 0.1m, 2m, 1m -- neither is the chosen convention.
        self.assertAlmostEqual(burn[FIRST_YEAR + 1], 0.25)
        self.assertGreater(burn[FIRST_YEAR + 1] * E, self.layer.aggregate_limit)
        self.assertGreater(burn[FIRST_YEAR + 3] * E, self.layer.aggregate_limit)

    def test_terms_then_bornhuetter_ferguson(self):
        # BF: U = C + (1 - 1/d) x a_priori x E with a_priori 0.1, so (1 - 1/d) x 1m:
        burn = self.burn(self.data, self.layer, ProjectionMethods.BF, self.DEV, a_priori=0.1)
        self.assert_by_year(burn, _by_year([
            (0.7 * M + (1 - 1 / 1.5) * M) / E,   # 0.7m + 0.3333m = 1.0333m
            (2.0 * M + 0.2 * M) / E,             # 2m + (1 - 0.8) x 1m = 2.2m (above the AL)
            (0.0 + 0.5 * M) / E,                 # 0 + (1 - 0.5) x 1m = 0.5m (IBNR on top)
            (1.4 * M + 0.375 * M) / E,           # 1.4m + (1 - 0.625) x 1m = 1.775m
            1.0 * M / E,                         # d = 1: no IBNR
        ]))


class TestStopLoss(_Case):
    """Stop loss 5m xs 10m: C = min(max(S - 10m, 0), 5m) on the year's ground-up reported
    total S; the occurrence terms (1m xs 1m) are ignored. Then U = C x d."""

    YEARS = (
        [4 * M, 3 * M, 2 * M],  # S = 9m  -> C = 0
        [4 * M, 5 * M, 3 * M],  # S = 12m -> C = 2m
        [10 * M, 8 * M],        # S = 18m -> 8m -> capped at C = 5m
        [10 * M],               # S = 10m -> C = 0 exactly at the attachment
    )
    C = [0.0, 2 * M, 5 * M, 0.0]
    DEV = [1.5, 1.5, 1.2, 3.0]

    def test_terms_on_the_ground_up_total_then_development(self):
        layer = _layer(ContractType.AGGREGATE_STOP_LOSS, M, M, aad=10 * M, al=5 * M)
        data = _experience_data(layer, self.YEARS)
        self.assert_reported_matches_experience_rating(data, layer, self.C)
        burn = self.burn(data, layer, ProjectionMethods.CHAINLADDER, self.DEV)
        self.assert_by_year(burn, _by_year([
            0.0,                 # U = 0
            2 * M * 1.5 / E,     # U = 3m  -> 0.3 (as a per-claim 1m xs 1m before: 4.5m)
            5 * M * 1.2 / E,     # U = 6m  -> 0.6, above the 5m aggregate limit
            0.0,                 # U = 0 x 3 = 0
        ]))


class TestCapeCodWithAggregateDeductible(_Case):
    """1m xs 1m, AAD 0.5m, no aggregate limit, simple Cape Cod. E = 1 per year keeps the
    prior readable (burn cost = U). The prior is the Stanard-Buhlmann ELR (trend factors 1:
    the data is already trended), fed the POST-terms losses:

        ELR = sum(C_i) / sum(E_i / d_i)
        U_i = C_i + (1 - 1/d_i) x ELR x E_i

    (Until the Stanard-Buhlmann fix this pinned the old prior sum(C_i d_i / E_i) /
    sum(E_i / d_i), which mixed units: see tests/test_cape_cod_stanard_buhlmann.py.)
    """

    YEARS = (
        [3 * M],             # r = 1m           R = 1m   -> C = 0.5m
        [1.8 * M, 2.0 * M],  # r = 0.8m, 1m     R = 1.8m -> C = 1.3m
        [1.4 * M],           # r = 0.4m         R = 0.4m -> C = 0 (in the AAD)
    )
    C = [0.5 * M, 1.3 * M, 0.0]
    DEV = [1.0, 1.25, 2.0]

    def test_prior_and_projection_use_the_post_terms_losses(self):
        layer = _layer(aad=0.5 * M)
        data = _experience_data(layer, self.YEARS, exposure=1.0)
        self.assert_reported_matches_experience_rating(data, layer, self.C)
        # ELR = (0.5m + 1.3m + 0) / (1/1 + 1/1.25 + 1/2)
        #     = 1.8m / 2.3 = 782,608.695...
        elr = 1.8 * M / 2.3
        expected = [
            0.5 * M,                      # d = 1: U = C = 0.5m
            1.3 * M + 0.2 * elr,          # 1.3m + (1 - 0.8) x ELR = 1,456,521.74
            0.0 + 0.5 * elr,              # 0 + (1 - 0.5) x ELR = 391,304.35
        ]
        # The ultimates add up to ELR x sum(E) = 3 x ELR = 2,347,826.09.
        self.assert_close(sum(expected), 3 * elr)
        for method in (ProjectionMethods.SIMPLE_CAPE_COD,
                       ProjectionMethods.GENERALISED_CAPE_COD):  # decay 0: same weights
            with self.subTest(method=method.name):
                self.assert_by_year(self.burn(data, layer, method, self.DEV),
                                    _by_year(expected))
        # The same is the default method.
        default = BurnCostModel(data, layer.layer_id,
                                development_pattern=_by_year(self.DEV)).calculate_burn_cost()
        self.assert_by_year(default, _by_year(expected))
        # Ignoring the AAD (R = 1m, 1.8m, 0.4m) the ELR would be 3.2m / 2.3.
        self.assertNotAlmostEqual(default[FIRST_YEAR + 2], 0.5 * 3.2 * M / 2.3)


class TestDefaultTermsUnchanged(_Case):
    """AAD 0, AL 0, no reinstatements: C = R exactly, so every projection method gives the
    per-occurrence numbers of before."""

    YEARS = (
        [1.2 * M, 3 * M],   # r = 0.2m, 1m   R = 1.2m
        [5 * M] * 4,        # r = 1m x 4     R = 4m (no cap)
        [0.9 * M],          # r = 0          R = 0
    )
    R = [1.2 * M, 4 * M, 0.0]
    DEV = [1.5, 1.25, 2.0]

    def test_chain_ladder_by_hand(self):
        layer = _layer()
        data = _experience_data(layer, self.YEARS)
        self.assert_reported_matches_experience_rating(data, layer, self.R)
        burn = self.burn(data, layer, ProjectionMethods.CHAINLADDER, self.DEV)
        # U = R x d = 1.8m, 5m, 0 -> 0.18, 0.5, 0
        self.assert_by_year(burn, _by_year([0.18, 0.5, 0.0]))

    def test_every_method_equals_the_per_occurrence_sums(self):
        # A view without a contract applies no annual terms: the per-occurrence sums, as the
        # burn cost always read them.
        layer = _layer()
        data = _experience_data(layer, self.YEARS)
        legacy = SimpleNamespace(
            exposures=data.exposures,
            aggregate_subject_contract_claims=data.aggregate_subject_contract_claims,
            aggregate_exposures=data.aggregate_exposures,
        )
        for method in ProjectionMethods:
            with self.subTest(method=method.name):
                self.assertEqual(self.burn(data, layer, method, self.DEV, a_priori=0.2),
                                 self.burn(legacy, layer, method, self.DEV, a_priori=0.2))

    def test_view_without_a_contract_applies_no_terms(self):
        # The same claims with AAD 0.5m and AL 2m: a contract-less view ignores them.
        layer = _layer(aad=0.5 * M, al=2 * M)
        data = _experience_data(layer, self.YEARS)
        legacy = SimpleNamespace(
            exposures=data.exposures,
            aggregate_subject_contract_claims=data.aggregate_subject_contract_claims,
            aggregate_exposures=data.aggregate_exposures,
        )
        cl = ProjectionMethods.CHAINLADDER
        self.assert_by_year(self.burn(legacy, layer, cl, self.DEV), _by_year([0.18, 0.5, 0.0]))
        # With the contract: C = 0.7m, 2m, 0 -> U = 1.05m, 2.5m, 0.
        self.assert_by_year(self.burn(data, layer, cl, self.DEV),
                            _by_year([0.105, 0.25, 0.0]))


class TestReinstatementCapThenDevelopment(_Case):
    """Review: 1m xs 1m, k = 1 at 100%, AL 5m -> capacity min(5m, 1m x 2) = 2m (decision 2)
    applied to the reported loss, then developed (decision 1)."""

    YEARS = (
        [3 * M, 3 * M, 3 * M],  # r = 1m x 3   R = 3m   -> C = 2m (the AL alone: 3m)
        [1.5 * M, 2.5 * M],     # r = 0.5m, 1m R = 1.5m -> C = 1.5m
    )
    DEV = [1.5, 2.0]

    def test_cap_binds_then_development_lifts_above_it(self):
        layer = _layer(al=5 * M, k=1, rates={1: 1.0})
        data = _experience_data(layer, self.YEARS)
        self.assert_reported_matches_experience_rating(data, layer, [2 * M, 1.5 * M])
        burn = self.burn(data, layer, ProjectionMethods.CHAINLADDER, self.DEV)
        self.assert_by_year(burn, _by_year([2 * M * 1.5 / E,     # U = 3m  -> 0.3
                                            1.5 * M * 2.0 / E]))  # U = 3m  -> 0.3
        # BF, a priori 0.1: U = C + (1 - 1/d) x 1m = 2m + 1/3 m; 1.5m + 0.5m.
        self.assert_by_year(
            self.burn(data, layer, ProjectionMethods.BF, self.DEV, a_priori=0.1),
            _by_year([(2 * M + M / 3) / E, 2 * M / E]))


class TestDefaultTermsKeepANegativeYear(_Case):
    """Review: a quota share (50%) of claims already in excess of their deductible may report
    a negative year (net recoveries). Default terms must give the burn cost of d593910 --
    the raw per-occurrence sum, negative included -- for every method, Cape Cod prior too.
    Active terms floor it at 0 as ``summarize_by_layer_year`` does."""

    YEARS = (
        [2 * M, 1 * M],    # r = 1m, 0.5m      R = 1.5m
        [-3 * M, 1 * M],   # r = -1.5m, 0.5m   R = -1m (negative)
        [4 * M],           # r = 2m            R = 2m
    )
    DEV = [1.5, 1.2, 2.0]

    def _data(self, layer):
        from datetime import date

        from pyre import Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData
        from pyre.models.Experience.experience_preparer import ExperienceModelData
        from tests.test_review_hand_checks import _contract

        base = _experience_data(layer, self.YEARS)
        claims = [
            Claim(
                ClaimsMetaData(claim_id=f"{i}-{j}", currency="USD", contract_limit=1e12,
                               loss_date=date(FIRST_YEAR + i, 6, 1),
                               claim_in_xs_of_deductible=True),
                ClaimDevelopmentHistory(development_months=[12], cumulative_dev_paid=[x],
                                        cumulative_dev_incurred=[x]),
            )
            for i, year in enumerate(self.YEARS) for j, x in enumerate(year)
        ]
        return ExperienceModelData(Claims(claims), base.exposures, _contract([layer]))

    def test_default_terms_keep_the_negative_year(self):
        layer = _layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.5)
        data = self._data(layer)
        self.assert_by_year(BurnCostModel(data, layer.layer_id).reported_layer_losses(),
                            _by_year([1.5 * M, -1 * M, 2 * M]))
        self.assert_by_year(self.burn(data, layer, ProjectionMethods.CHAINLADDER, self.DEV),
                            _by_year([0.225,     # 1.5m x 1.5 / 10m
                                      -0.12,     # -1m x 1.2 / 10m
                                      0.4]))     # 2m x 2 / 10m
        self.assert_by_year(
            self.burn(data, layer, ProjectionMethods.BF, self.DEV, a_priori=0.1),
            _by_year([(1.5 * M + (1 - 1 / 1.5) * M) / E,    # 1.8333m
                      (-1 * M + (1 - 1 / 1.2) * M) / E,     # -0.8333m
                      (2 * M + 0.5 * M) / E]))              # 2.5m
        # Every method equals the contract-less view (the pre-terms code path).
        legacy = SimpleNamespace(
            exposures=data.exposures,
            aggregate_subject_contract_claims=data.aggregate_subject_contract_claims,
            aggregate_exposures=data.aggregate_exposures,
        )
        for method in ProjectionMethods:
            with self.subTest(method=method.name):
                self.assertEqual(self.burn(data, layer, method, self.DEV, a_priori=0.1),
                                 self.burn(legacy, layer, method, self.DEV, a_priori=0.1))

    def test_active_terms_floor_the_negative_year(self):
        # An aggregate limit of 100m never binds here, but the terms are active: C =
        # min(max(R, 0), 100m) = 1.5m, 0, 2m -- summarize_by_layer_year's ceded_incurred.
        layer = _layer(ContractType.QUOTA_SHARE, 0.0, 0.0, cession=0.5, al=100 * M)
        data = self._data(layer)
        self.assert_reported_matches_experience_rating(data, layer, [1.5 * M, 0.0, 2 * M])
        self.assert_by_year(self.burn(data, layer, ProjectionMethods.CHAINLADDER, self.DEV),
                            _by_year([0.225, 0.0, 0.4]))


if __name__ == "__main__":
    unittest.main()
