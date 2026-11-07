import unittest
from datetime import date

from pyre import (
    Exposure,
    ExposureMetaData,
    Exposures,
    ExposureValues,
    RIContract,
    RIContractMetadata,
    RILayer,
)
from pyre.models.Exposure.exposure_curve_functions import (
    ExposureCurveType,
    mbbefd_curve,
    swissRe_c_values,
)
from pyre.models.Exposure.exposure_rating_cost import ExposureModel
from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType


def _build_contract(layers):
    metadata = RIContractMetadata(
        contract_id="C-0001",
        contract_description="Test",
        cedent_name="Acme Re",
        trigger_basis=ClaimTriggerBasis.LOD,
        indexation_clause=IndexationClauseType.FULL_INDEXATION,
        indexation_margin=0.0,
        inception_date=date(2023, 1, 1),
        expiration_date=date(2023, 12, 31),
        fx_rates={"USD": 1.0},
    )
    return RIContract(contract_meta_data=metadata, layers=layers)


def _build_layer(layer_id, occurrence_attachment, occurrence_limit):
    return RILayer(
        layer_id=layer_id,
        layer_name=f"Layer {layer_id}",
        layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=occurrence_attachment,
        occurrence_limit=occurrence_limit,
        aggregate_attachment=0.0,
        aggregate_limit=0.0,
        subject_lines_of_business=[],
        subject_lob_exposure_amounts=[],
        full_subject_premium=0.0,
        written_line=1.0,
        signed_line=1.0,
        number_of_reinstatements=0,
        reinstatement_cost={},
    )


def _build_exposure(exposure_id, attachment_point, limit):
    meta = ExposureMetaData(
        exposure_id=exposure_id,
        exposure_name=exposure_id,
        exposure_period_start=date(2023, 1, 1),
        exposure_period_end=date(2023, 12, 31),
        currency="USD",
    )
    values = ExposureValues(
        exposure_value=attachment_point + limit,
        attachment_point=attachment_point,
        limit=limit,
    )
    return Exposure(exposure_meta=meta, exposure_values=values)


class TestCalculateAllShares(unittest.TestCase):
    def setUp(self):
        # Policy: attachment 0, limit 1,000,000 -> total_insured_value 1,000,000.
        self.exposure = _build_exposure("EXP001", attachment_point=0.0, limit=1_000_000.0)
        self.exposures = Exposures([self.exposure])
        self.curve_param = 3.0

    def test_layer_fitting_inside_policy_limit_is_included(self):
        # 400,000 + 100,000 = 500,000 < 1,000,000 policy limit -> "if" branch,
        # previously never added to shares_by_layer at all.
        layer = _build_layer(
            layer_id=1, occurrence_attachment=100_000.0, occurrence_limit=400_000.0
        )
        contract = _build_contract([layer])
        model = ExposureModel(
            exposures=self.exposures,
            ri_contract=contract,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": self.curve_param},
        )

        shares = model.calculate_all_shares()

        self.assertIn("EXP001", shares)
        self.assertIn(1, shares["EXP001"])

        expected = (
            mbbefd_curve(self.curve_param, 500_000.0 / 1_000_000.0)
            - mbbefd_curve(self.curve_param, 100_000.0 / 1_000_000.0)
        ) / (
            mbbefd_curve(self.curve_param, 1.0) - mbbefd_curve(self.curve_param, 0.0)
        )
        self.assertAlmostEqual(shares["EXP001"][1], expected)

    def test_layer_exceeding_policy_limit_is_included(self):
        # 600,000 + 500,000 = 1,100,000 >= 1,000,000 policy limit -> "else" branch.
        layer = _build_layer(
            layer_id=2, occurrence_attachment=500_000.0, occurrence_limit=600_000.0
        )
        contract = _build_contract([layer])
        model = ExposureModel(
            exposures=self.exposures,
            ri_contract=contract,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": self.curve_param},
        )

        shares = model.calculate_all_shares()

        expected = (
            mbbefd_curve(self.curve_param, 1.0)
            - mbbefd_curve(self.curve_param, 500_000.0 / 1_000_000.0)
        ) / (
            mbbefd_curve(self.curve_param, 1.0) - mbbefd_curve(self.curve_param, 0.0)
        )
        self.assertAlmostEqual(shares["EXP001"][2], expected)

    def test_both_layer_types_present_simultaneously(self):
        layer_inside = _build_layer(
            layer_id=1, occurrence_attachment=100_000.0, occurrence_limit=400_000.0
        )
        layer_outside = _build_layer(
            layer_id=2, occurrence_attachment=500_000.0, occurrence_limit=600_000.0
        )
        contract = _build_contract([layer_inside, layer_outside])
        model = ExposureModel(
            exposures=self.exposures,
            ri_contract=contract,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": self.curve_param},
        )

        shares = model.calculate_all_shares()

        self.assertEqual(set(shares["EXP001"].keys()), {1, 2})

    def test_empty_exposures_returns_empty_dict(self):
        layer = _build_layer(
            layer_id=1, occurrence_attachment=100_000.0, occurrence_limit=400_000.0
        )
        contract = _build_contract([layer])
        model = ExposureModel(
            exposures=Exposures([]),
            ri_contract=contract,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": self.curve_param},
        )

        self.assertEqual(model.calculate_all_shares(), {})

    def test_zero_layers_gives_empty_share_dict_per_exposure(self):
        contract = _build_contract([])
        model = ExposureModel(
            exposures=self.exposures,
            ri_contract=contract,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": self.curve_param},
        )

        self.assertEqual(model.calculate_all_shares(), {"EXP001": {}})

    def test_duplicate_exposure_id_raises_instead_of_silently_dropping(self):
        duplicate_a = _build_exposure("E1", attachment_point=0.0, limit=500_000.0)
        duplicate_b = _build_exposure("E1", attachment_point=0.0, limit=500_000.0)
        contract = _build_contract(
            [_build_layer(layer_id=1, occurrence_attachment=0.0, occurrence_limit=500_000.0)]
        )
        model = ExposureModel(
            exposures=Exposures([duplicate_a, duplicate_b]),
            ri_contract=contract,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": self.curve_param},
        )

        with self.assertRaises(ValueError):
            model.calculate_all_shares()


class TestCalculateExposureCurveAdapter(unittest.TestCase):
    """Covers the calculate_curve adapter (task 13): ExposureModel.calculate_exposure_curve
    must work uniformly for every ExposureCurveType member, not just MBBEFD."""

    def test_calculate_exposure_curve_works_for_all_curve_types_without_typeerror(self):
        cases = [
            (ExposureCurveType.MBBEFD, {"curve": swissRe_c_values.COMMERCIAL_LINES_MEDIUM}),
            (
                ExposureCurveType.RIEBESELL,
                {
                    "attachment": 100_000,
                    "limit": 400_000,
                    "z_value": 0.1,
                    "base_limit": 1_000_000,
                },
            ),
            (
                ExposureCurveType.MIXED_EXPONENTIAL,
                {
                    "parameters_mus": [10.0, 20.0, 30.0],
                    "parameter_weights": [1.0, 1.0, 1.0],
                },
            ),
        ]
        for curve_type, params in cases:
            with self.subTest(curve_type=curve_type):
                model = ExposureModel(
                    exposures=None,
                    ri_contract=None,
                    selected_curve=curve_type,
                    curve_parameters=params,
                )
                result = model.calculate_exposure_curve(curve_type, params, position=0.5)
                self.assertIsInstance(result, float)

    def test_adapter_matches_calling_underlying_function_directly(self):
        # Same inputs through the adapter and through mbbefd_curve() directly must
        # produce the same value -- proves the adapter doesn't change behavior.
        params = {"curve": swissRe_c_values.COMMERCIAL_LINES_MEDIUM}
        model = ExposureModel(
            exposures=None,
            ri_contract=None,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters=params,
        )

        adapter_result = model.calculate_exposure_curve(
            ExposureCurveType.MBBEFD, params, position=0.5
        )
        direct_result = mbbefd_curve(
            curve=swissRe_c_values.COMMERCIAL_LINES_MEDIUM, curve_position=0.5
        )

        self.assertEqual(adapter_result, direct_result)


class TestCalculateIlfAdjustedRate(unittest.TestCase):
    """Covers task 14: optional ILF integration into ExposureModel."""

    def test_ilf_adjusted_rate_differs_from_unadjusted_for_higher_limit(self):
        from functools import partial

        from pyre.models.Exposure.exposure_ILF_functions import pareto_ilf

        # pareto_ilf(limit_1, limit_2, alpha, x_m) -- bind limit_1 (the basic
        # limit) positionally and alpha/x_m by keyword, leaving limit_2 (the
        # "limit" ExposureModel will call the function with) unbound.
        model = ExposureModel(
            exposures=None,
            ri_contract=None,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": 3.0},
            ilf_function=partial(pareto_ilf, 100_000.0, alpha=1.5, x_m=100_000.0),
        )

        rate_at_base = model.calculate_ilf_adjusted_rate(
            base_limit=100_000.0, target_limit=100_000.0
        )
        rate_at_higher = model.calculate_ilf_adjusted_rate(
            base_limit=100_000.0, target_limit=500_000.0
        )

        self.assertGreater(rate_at_higher, rate_at_base)

    def test_calculate_ilf_adjusted_rate_without_ilf_function_raises(self):
        model = ExposureModel(
            exposures=None,
            ri_contract=None,
            selected_curve=ExposureCurveType.MBBEFD,
            curve_parameters={"curve": 3.0},
        )

        with self.assertRaises(ValueError):
            model.calculate_ilf_adjusted_rate(base_limit=100_000.0, target_limit=500_000.0)


class TestKernelSharesMatchCalculateCurvePath(unittest.TestCase):
    """Pins `resolve_curve` + `_core.exposure_layer_shares` to the Python
    `calculate_curve` path (the pre-rewrite share formula) for every curve type."""

    @staticmethod
    def _reference_share(model, policy_attachment, policy_limit, layer):
        total = policy_attachment + policy_limit
        bottom = min(policy_attachment + layer.occurrence_attachment, total)
        if layer.occurrence_limit + layer.occurrence_attachment < policy_limit:
            top = policy_attachment + layer.occurrence_limit + layer.occurrence_attachment
        else:
            top = total

        def curve(position):
            return model.calculate_exposure_curve(
                model._selected_curve, model._curve_parameters, position
            )

        return (curve(top / total) - curve(bottom / total)) / (
            curve(total / total) - curve(policy_attachment / total)
        )

    def test_kernel_shares_equal_calculate_curve_shares_for_all_curve_types(self):
        cases = [
            (ExposureCurveType.MBBEFD, {"curve": swissRe_c_values.COMMERCIAL_LINES_MEDIUM}),
            (ExposureCurveType.MBBEFD, {"curve": 3.0}),
            (
                ExposureCurveType.MIXED_EXPONENTIAL,
                {"parameters_mus": [2.0, 5.0, 9.0], "parameter_weights": [0.5, 0.3, 0.2]},
            ),
            (ExposureCurveType.RIEBESELL, {"z_value": 0.2, "base_limit": 1_000_000.0}),
        ]
        layers = [
            _build_layer(1, 100_000.0, 400_000.0),
            _build_layer(2, 500_000.0, 600_000.0),
            _build_layer(3, 0.0, 250_000.0),
        ]
        exposure = _build_exposure("EXP-K", attachment_point=0.0, limit=1_000_000.0)
        for curve_type, params in cases:
            with self.subTest(curve_type=curve_type, params=params):
                model = ExposureModel(
                    exposures=Exposures([exposure]),
                    ri_contract=_build_contract(layers),
                    selected_curve=curve_type,
                    curve_parameters=params,
                )
                shares = model.calculate_all_shares()["EXP-K"]
                for layer in layers:
                    expected = self._reference_share(model, 0.0, 1_000_000.0, layer)
                    self.assertAlmostEqual(shares[layer.layer_id], expected, delta=1e-9)


if __name__ == "__main__":
    unittest.main()
