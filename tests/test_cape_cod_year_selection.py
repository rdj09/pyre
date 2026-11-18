"""The engine's Cape Cod year selection (``BurnCostModel(cape_cod_years=...)``).

The ELR sums run over the selected years only; every Cape Cod year is still projected with
the ELR, selected or not. Every expected figure is worked out by hand in the comments. The
worked example of ``tests/test_cape_cod_stanard_buhlmann.py`` at the projection level
(``BurnCostModel`` reads trended aggregates, so T = 1), m = 1,000,000::

    year      2020   2021   2022   2023
    C         5m     4.8m   3.3m   0.9m      post-terms reported loss (trended)
    P         10m    10m    12m    16m       earned exposure (on-level)
    LDF       1      1.25   2      4    ->   q = 1/LDF = 1, 0.8, 0.5, 0.25
    P q       10m    8m     6m     4m        used-up exposure

    every year:     ELR = (5 + 4.8 + 3.3 + 0.9) / (10 + 8 + 6 + 4) = 14m / 28m = 0.5
    without 2021:   ELR = (5 + 3.3 + 0.9) / (10 + 6 + 4)         = 9.2m / 20m = 0.46
        U = C + 0.46 x P x (1 - q):
        2020  5m   + 0.46 x 10m x 0     = 5m       burn cost 5 / 10     = 0.5
        2021  4.8m + 0.46 x 10m x 0.2   = 5.72m    burn cost 5.72 / 10  = 0.572  (left out)
        2022  3.3m + 0.46 x 12m x 0.5   = 6.06m    burn cost 6.06 / 12  = 0.505
        2023  0.9m + 0.46 x 16m x 0.75  = 6.42m    burn cost 6.42 / 16  = 0.40125
        the selected years: 5 + 6.06 + 6.42 = 17.48m = 0.46 x (10 + 12 + 16)m
"""

from __future__ import annotations

import math
import unittest

import tests.test_cape_cod_stanard_buhlmann as sb
from pyre.models.Experience.burn_cost import (
    NO_CAPE_COD_ELR_YEARS,
    BurnCostModel,
    ProjectionMethods,
    cape_cod_method,
    cape_cod_prior_algo,
    generalised_cape_cod_method,
)

M = sb.M
YEARS = sb.YEARS
TC = [5 * M, 4.8 * M, 3.3 * M, 0.9 * M]  # C at the projection level
P, LDF = sb.P, sb.LDF
ONES = [1.0] * 4
SIMPLE = ProjectionMethods.SIMPLE_CAPE_COD
GENERALISED = ProjectionMethods.GENERALISED_CAPE_COD


class _Case(unittest.TestCase):
    def assert_close(self, actual, expected, msg=None):
        self.assertTrue(math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9),
                        f"{actual!r} != {expected!r} {msg or ''}")

    def assert_by_year(self, actual, expected):
        self.assertEqual(sorted(actual), sorted(expected))
        for year, value in expected.items():
            self.assert_close(actual[year], value, f"[{year}]")


def _data(extra_year=False):
    case = sb.TestBurnCostModel
    losses = [[c] for c in sb.C] + ([[1 * M]] if extra_year else [])
    raw_p = [5 * M, 8 * M, 12 * M, 16 * M] + ([0.0] if extra_year else [])
    return sb._data(case.LAYER, losses, raw_p, case.CLAIM_FACTORS, case.EXPOSURE_FACTORS)


def _model(cape_cod_years=None, method=SIMPLE, data=None, methods=None):
    return BurnCostModel(data or _data(), sb.TestBurnCostModel.LAYER.layer_id,
                         projection_methods=methods or {y: method for y in YEARS},
                         development_pattern=dict(zip(YEARS, LDF, strict=True)),
                         cape_cod_years=cape_cod_years)


class TestElrOverASubset(_Case):
    def test_function_level(self):
        # Without 2021: 9.2m / 20m = 0.46 (see the module docstring).
        selected = [True, False, True, True]
        self.assert_close(cape_cod_prior_algo(ONES, TC, LDF, P, selected=selected), 0.46)
        # At each year's own cost level the losses are trended by T: the same 0.46.
        self.assert_close(cape_cod_prior_algo(sb.T, sb.C, LDF, P, selected=selected), 0.46)

    def test_model(self):
        model = _model([2020, 2022, 2023])
        self.assertEqual(model.cape_cod_years, [2020, 2022, 2023])
        self.assertEqual(model.cape_cod_elr_years(), [2020, 2022, 2023])
        self.assert_close(model.cape_cod_elr(), 0.46)
        self.assert_by_year(model.cape_cod_elrs(), {y: 0.46 for y in YEARS})
        self.assert_by_year(model.calculate_burn_cost(),
                            {2020: 0.5, 2021: 0.572, 2022: 0.505, 2023: 0.40125})

    def test_identity_holds_over_the_selected_years(self):
        burn = _model([2020, 2022, 2023]).calculate_burn_cost()
        exposure = dict(zip(YEARS, P, strict=True))
        selected = [2020, 2022, 2023]
        total = sum(burn[y] * exposure[y] for y in selected)
        self.assert_close(total, 17.48 * M)                                 # 5 + 6.06 + 6.42
        self.assert_close(total, 0.46 * sum(exposure[y] for y in selected))  # 0.46 x 38m
        # ... but not over every year: 2021's 5.72m is projected with an ELR it is not in.
        self.assertNotAlmostEqual(sum(burn[y] * exposure[y] for y in YEARS) / sum(P), 0.46)


class TestExcludedYearIsStillProjected(_Case):
    def test_model(self):
        # 2021 is left out of the ELR (0.46) yet projected with it:
        # U = 4.8m + 0.46 x 10m x (1 - 0.8) = 5.72m; with every year (ELR 0.5) it was 5.8m.
        burn = _model([2020, 2022, 2023]).calculate_burn_cost()
        self.assert_close(burn[2021] * 10 * M, 5.72 * M)
        self.assert_close(_model().calculate_burn_cost()[2021] * 10 * M, 5.8 * M)

    def test_function_level(self):
        # cape_cod_method with year_index pointing at an unselected year: the same 5.72m
        # at the projection level, and C + IBNR / T at 2021's own level (T = 1.2).
        selected = [True, False, True, True]
        self.assert_close(cape_cod_method(TC[1], P[1], LDF[1], ONES, TC, LDF, P,
                                          year_index=1, selected=selected), 5.72 * M)
        self.assert_close(cape_cod_method(sb.C[1], P[1], LDF[1], sb.T, sb.C, LDF, P,
                                          year_index=1, selected=selected),
                          4 * M + 0.92 * M / 1.2)

    def test_a_year_left_out_still_gets_its_elr_listed(self):
        self.assertEqual(sorted(_model([2023]).cape_cod_elrs()), YEARS)


class TestGeneralisedOverASubset(_Case):
    def test_excluded_target_year(self):
        # decay ln 2 (w_ij = 2^-|i - j|), target 2022 (i = 2) left out, S = 2020, 2021, 2023:
        #   w = 1/4, 1/2, (2022 not in S), 1/2
        #   ELR_2022 = (5/4 + 4.8/2 + 0.9/2) / (10/4 + 8/2 + 4/2) = 4.1m / 8.5m
        # (with 2022 in S it would be (4.1 + 3.3) / (8.5 + 6) = 7.4 / 14.5).
        selected = [True, True, False, True]
        elr = cape_cod_prior_algo(ONES, TC, LDF, P, math.log(2), generalised=True,
                                  year_index=2, years=YEARS, selected=selected)
        self.assert_close(elr, 4.1 / 8.5)
        self.assert_close(cape_cod_prior_algo(ONES, TC, LDF, P, math.log(2), generalised=True,
                                              year_index=2, years=YEARS), 7.4 / 14.5)
        # U_2022 = 3.3m + 4.1/8.5 x 12m x (1 - 0.5) = 3.3m + 2.894118m
        self.assert_close(
            generalised_cape_cod_method(TC[2], P[2], LDF[2], ONES, TC, LDF, P, math.log(2),
                                        year_index=2, years=YEARS, selected=selected),
            3.3 * M + 4.1 / 8.5 * 6 * M)

    def test_a_selected_target_weights_only_the_selected_years(self):
        # Target 2023 (i = 3), S = 2020, 2021, 2023: w = 1/8, 1/4, (2022 out), 1
        #   ELR_2023 = (5/8 + 4.8/4 + 0.9) / (10/8 + 8/4 + 4) = 2.725m / 7.25m
        elr = cape_cod_prior_algo(ONES, TC, LDF, P, math.log(2), generalised=True,
                                  year_index=3, years=YEARS, selected=[True, True, False, True])
        self.assert_close(elr, 2.725 / 7.25)

    def test_model_excluded_target_year(self):
        # BurnCostModel's decay is 0: ELR_i is the standard ELR over S = 2020, 2021, 2023,
        #   (5 + 4.8 + 0.9) / (10 + 8 + 4) = 10.7m / 22m, for 2022 too:
        #   U_2022 = 3.3m + 10.7/22 x 12m x 0.5 -> burn cost (3.3 + 64.2/22) / 12.
        model = _model([2020, 2021, 2023], GENERALISED)
        self.assert_by_year(model.cape_cod_elrs(), {y: 10.7 / 22 for y in YEARS})
        burn = model.calculate_burn_cost()
        self.assert_close(burn[2022], (3.3 + 64.2 / 22) / 12)
        self.assertEqual(burn, _model([2020, 2021, 2023], SIMPLE).calculate_burn_cost())


class TestEmptySelection(_Case):
    def test_nothing_selected_raises_a_clear_error(self):
        for years in ([], [2030]):  # 2030: a year not in the data is ignored
            model = _model(years)
            self.assertEqual(model.cape_cod_elr_years(), [])
            for call in (model.calculate_burn_cost, model.cape_cod_elr, model.cape_cod_elrs):
                with self.subTest(years=years, call=call.__name__), \
                        self.assertRaisesRegex(ValueError, "select at least one year"):
                    call()
        self.assertIn("exposure and reported losses", NO_CAPE_COD_ELR_YEARS)

    def test_only_a_year_without_exposure_selected(self):
        # 2024 has a claim but no exposure: not one of the ELR's years, so S is empty.
        data = _data(extra_year=True)
        model = BurnCostModel(data, sb.TestBurnCostModel.LAYER.layer_id,
                              development_pattern={**dict(zip(YEARS, LDF, strict=True)),
                                                   2024: 1.0},
                              cape_cod_years=[2024])
        with self.assertRaisesRegex(ValueError, "select at least one year"):
            model.calculate_burn_cost()

    def test_no_cape_cod_year_needs_no_elr(self):
        # Chain ladder everywhere: an empty selection changes nothing (C x LDF / P).
        burn = _model([], ProjectionMethods.CHAINLADDER).calculate_burn_cost()
        self.assert_by_year(burn, {2020: 0.5, 2021: 0.6, 2022: 6.6 / 12, 2023: 3.6 / 16})

    def test_function_level(self):
        with self.assertRaisesRegex(ValueError, "used-up exposure"):
            cape_cod_prior_algo(ONES, TC, LDF, P, selected=[False] * 4)
        with self.assertRaisesRegex(ValueError, "selection flag"):
            cape_cod_prior_algo(ONES, TC, LDF, P, selected=[True] * 3)


class TestDefaultsAreUnchanged(_Case):
    def test_none_is_every_year(self):
        default = _model()
        self.assertIsNone(default.cape_cod_years)
        self.assertEqual(default.cape_cod_elr_years(), YEARS)
        self.assertEqual(default.cape_cod_elr(), 0.5)                    # 14m / 28m
        burn = default.calculate_burn_cost()
        self.assert_by_year(burn, dict(zip(YEARS, sb.TestBurnCostModel.BURN, strict=True)))
        # Selecting every year (or adding one not in the data) is exactly the default.
        for years in (YEARS, [*YEARS, 2030]):
            with self.subTest(years=years):
                self.assertEqual(_model(years).calculate_burn_cost(), burn)
        self.assertEqual(cape_cod_prior_algo(ONES, TC, LDF, P, selected=[True] * 4),
                         cape_cod_prior_algo(ONES, TC, LDF, P))

    def test_a_year_without_exposure_still_has_no_part(self):
        data = _data(extra_year=True)
        model = BurnCostModel(data, sb.TestBurnCostModel.LAYER.layer_id,
                              development_pattern={**dict(zip(YEARS, LDF, strict=True)),
                                                   2024: 1.0})
        self.assertEqual(model.cape_cod_elr_years(), YEARS)
        self.assertEqual(model.burn_cost_years(), YEARS)

    def test_a_non_positive_development_factor_still_falls_back_to_chain_ladder(self):
        # As before the selection existed: q = 1 / LDF is undefined, so every Cape Cod
        # year is chain ladder (C x LDF / P), whether or not the bad year is selected.
        dev = {2020: 1.0, 2021: 1.25, 2022: 2.0, 2023: 0.0}
        for years in (None, [2020, 2021, 2022]):
            with self.subTest(years=years):
                model = BurnCostModel(_data(), sb.TestBurnCostModel.LAYER.layer_id,
                                      development_pattern=dev, cape_cod_years=years)
                self.assertEqual(model.cape_cod_elrs(), {})
                self.assert_by_year(model.calculate_burn_cost(),
                                    {2020: 0.5, 2021: 0.6, 2022: 6.6 / 12, 2023: 0.0})

    def test_the_selection_can_be_changed(self):
        model = _model()
        model.cape_cod_years = [2020, 2022, 2023]
        self.assert_close(model.cape_cod_elr(), 0.46)
        model.cape_cod_years = None
        self.assertEqual(model.cape_cod_elr(), 0.5)


if __name__ == "__main__":
    unittest.main()
