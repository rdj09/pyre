"""Spec section 4.3: ExperienceModelData caches its derived values and BurnCostModel reads
each aggregate once, so trending runs once per burn-cost call -- not O(years^2)."""

import unittest
from datetime import date
from unittest import mock

from pyre import (
    Claim,
    ClaimDevelopmentHistory,
    Claims,
    ClaimsMetaData,
    Exposure,
    ExposureMetaData,
    Exposures,
    ExposureValues,
)
from pyre.enums import ContractType
from pyre.models.Experience import experience_preparer
from pyre.models.Experience.burn_cost import BurnCostModel, ProjectionMethods
from pyre.models.Experience.experience_preparer import ExperienceModelData
from pyre.models.trending import Trending
from pyre.treaty import (
    ClaimTriggerBasis,
    IndexationClauseType,
    RIContract,
    RIContractMetadata,
    RILayer,
)

YEARS = list(range(2014, 2024))  # ten modelling years


class CountingTrending(Trending):
    """A real ``Trending`` that counts how often claims and exposures are trended."""

    calls = {"claims": 0, "exposures": 0}

    def trend_claims(self, claims):
        CountingTrending.calls["claims"] += 1
        return super().trend_claims(claims)

    def trend_exposures(self, exposures):
        CountingTrending.calls["exposures"] += 1
        return super().trend_exposures(exposures)


def _layer(layer_id, attachment):
    return RILayer(
        layer_id=layer_id, layer_name=f"L{layer_id}", layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=attachment, occurrence_limit=500_000.0,
        aggregate_attachment=0.0, aggregate_limit=0.0, subject_lines_of_business=[],
        subject_lob_exposure_amounts=[], full_subject_premium=0.0, written_line=1.0,
        signed_line=1.0, number_of_reinstatements=0, reinstatement_cost={},
    )


def _claims(scale=1.0):
    return Claims([
        Claim(
            ClaimsMetaData(claim_id=f"C{y}-{i}", currency="USD", contract_limit=5e6,
                           loss_date=date(y, 3, 1 + i)),
            ClaimDevelopmentHistory(
                [12, 24],
                [scale * 50_000.0 * (i + 1), scale * 90_000.0 * (i + 1)],
                [scale * 120_000.0 * (i + 1), scale * 250_000.0 * (i + 1)],
            ),
        )
        for y in YEARS for i in range(3)
    ])


def _exposures():
    return Exposures([
        Exposure(
            ExposureMetaData(exposure_id=f"E{y}", exposure_name=str(y),
                             exposure_period_start=date(y, 1, 1),
                             exposure_period_end=date(y, 12, 31), currency="USD"),
            ExposureValues(exposure_value=1_000_000.0, attachment_point=0.0, limit=1e6),
        )
        for y in YEARS
    ])


def _contract(layers):
    meta = RIContractMetadata(
        contract_id="C1", contract_description="d", cedent_name="c",
        trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
        indexation_margin=0.0, inception_date=date(2024, 1, 1),
        expiration_date=date(2024, 12, 31), fx_rates={"USD": 1.0},
    )
    return RIContract(meta, layers)


class TestTrendingRunsOncePerBurnCost(unittest.TestCase):
    def setUp(self):
        CountingTrending.calls = {"claims": 0, "exposures": 0}
        patcher = mock.patch.object(experience_preparer, "Trending", CountingTrending)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.contract = _contract([_layer(1, 100_000.0), _layer(2, 300_000.0)])
        self.data = ExperienceModelData(_claims(), _exposures(), self.contract)

    def test_burn_cost_trends_once_not_per_year(self):
        methods = {y: ProjectionMethods.SIMPLE_CAPE_COD for y in YEARS}
        burn = BurnCostModel(self.data, 1, projection_methods=methods).calculate_burn_cost()
        self.assertEqual(sorted(burn), YEARS)
        # Before caching: every year read aggregate_subject_contract_claims twice and the
        # Cape Cod prior re-read it per year -- O(years^2) trends of all claims, per layer.
        self.assertEqual(CountingTrending.calls, {"claims": 1, "exposures": 1})
        # A second layer and a second call reuse the cached trended data.
        BurnCostModel(self.data, 2).calculate_burn_cost()
        BurnCostModel(self.data, 1, projection_methods=methods).calculate_burn_cost()
        self.assertEqual(CountingTrending.calls, {"claims": 1, "exposures": 1})

    def test_numbers_match_a_fresh_uncached_computation(self):
        burn = BurnCostModel(self.data, 1).calculate_burn_cost()
        fresh = ExperienceModelData(_claims(), _exposures(), self.contract)
        self.assertEqual(BurnCostModel(fresh, 1).calculate_burn_cost(), burn)
        for method in ProjectionMethods:
            with self.subTest(method=method):
                kw = dict(projection_methods={y: method for y in YEARS},
                          a_priori_assumption={y: 0.3 for y in YEARS},
                          development_pattern={y: 1.0 + 0.1 * (2023 - y) for y in YEARS})
                self.assertEqual(
                    BurnCostModel(self.data, 2, **kw).calculate_burn_cost(),
                    BurnCostModel(ExperienceModelData(_claims(), _exposures(), self.contract),
                                  2, **kw).calculate_burn_cost(),
                )

    def test_unknown_layer_yields_no_years(self):
        self.assertEqual(BurnCostModel(self.data, 99).calculate_burn_cost(), {})

    def test_setters_and_trend_update_invalidate(self):
        before = self.data.aggregate_subject_contract_claims[1][2020]["latest_incurred"]
        self.data.claims = _claims(scale=2.0)
        self.assertEqual(CountingTrending.calls["claims"], 1)  # lazy: nothing reran yet
        after = self.data.aggregate_subject_contract_claims[1][2020]["latest_incurred"]
        self.assertGreater(after, before)
        self.assertEqual(CountingTrending.calls["claims"], 2)  # re-trended once on read
        self.assertEqual(CountingTrending.calls["exposures"], 0)  # exposures untouched

        _ = self.data.aggregate_exposures
        self.data.exposures = _exposures()
        _ = self.data.aggregate_exposures
        self.assertEqual(CountingTrending.calls["exposures"], 2)
        self.assertEqual(CountingTrending.calls["claims"], 2)  # claims untouched

        factors = {y: 0.5 for y in range(2010, 2024)} | {2024: 1.0}
        self.data.update_trend_factors(claim_trend_factors=factors)
        trended = self.data.aggregate_ground_up_claims[2020]["latest_incurred"]
        self.assertEqual(CountingTrending.calls["claims"], 3)
        # scale-2 claims at 24m: 500k + 1m + 1.5m = 3m, trended by index 0.5 -> 6m
        self.assertEqual(trended, 6_000_000.0)

        self.data.ri_contract = _contract([_layer(7, 0.0)])
        self.assertEqual(list(self.data.aggregate_subject_contract_claims), [7])
        self.assertEqual(CountingTrending.calls["claims"], 3)  # contract change: no re-trend

        self.data.invalidate_cache()
        _ = self.data.trended_claims
        self.assertEqual(CountingTrending.calls["claims"], 4)

    def test_in_place_layer_edit_is_detected(self):
        first = self.data.aggregate_subject_contract_claims[1][2020]["latest_incurred"]
        self.assertIs(self.data.subject_contract_claims, self.data.subject_contract_claims)
        self.contract.layers[0].occurrence_attachment = 0.0  # live layer edited in place
        second = self.data.aggregate_subject_contract_claims[1][2020]["latest_incurred"]
        self.assertGreater(second, first)
        self.assertEqual(CountingTrending.calls["claims"], 1)  # only the layering reran

    def test_ground_up_aggregate(self):
        gu = self.data.aggregate_ground_up_claims
        # 2020: three claims at 24m incurred 250k, 500k, 750k; paid 90k, 180k, 270k
        self.assertEqual(gu[2020]["latest_incurred"], 1_500_000.0)
        self.assertEqual(gu[2020]["latest_paid"], 540_000.0)
        self.assertEqual(gu[2020]["total_count"], 3)
        self.assertEqual(sorted(gu), YEARS)


if __name__ == "__main__":
    unittest.main()
