"""Burn-cost trend, implied ILFs and fitted exposure-curve parameters (app/models_service)."""

import importlib.util
import unittest
from unittest import mock

import numpy as np
import pandas as pd
import panel as pn

from app.chart_cache import build_bundle
from app.models_service import (
    DEFAULT_SETTINGS,
    empirical_exposure_curve,
    exposure_curve_parameters,
    run_model,
    trend_indices,
)
from pyre.models.Exposure.exposure_curve_functions import calculate_curve
from tests.test_app_models_service import _rich_model_data
from tests.test_workbench_charts_notes_ui import _find, _state, _UiCase

HAS_FITTING = all(importlib.util.find_spec(m) for m in ("scipy", "matplotlib"))


def _burn(**overrides):
    settings = DEFAULT_SETTINGS["burn_cost"]()
    settings.update(layer_id=1, method="CHAINLADDER", **overrides)
    return settings


class TestTrendIndices(unittest.TestCase):
    def test_indices_follow_the_documented_trending_convention(self):
        idx = trend_indices([2020, 2022, 2023], 0.05, 2022)
        self.assertAlmostEqual(idx[2020], 1 / 1.05**2)  # the docs' example
        self.assertEqual(idx[2022], 1.0)
        self.assertAlmostEqual(idx[2023], 1.05)


class TestBurnCostTrend(unittest.TestCase):
    def setUp(self):
        self.data = _rich_model_data()

    def test_zero_trend_is_a_no_op(self):
        out = run_model("burn_cost", _burn(), self.data).frames["by_year"]
        self.assertTrue((out["claim_trend_factor"] == 1.0).all())
        self.assertTrue((out["exposure_trend_factor"] == 1.0).all())

    def test_factors_inflate_past_years_to_the_latest_year_by_default(self):
        out = run_model("burn_cost", _burn(claim_trend=0.05, exposure_trend=0.02), self.data)
        by_year = out.frames["by_year"].set_index("modelling_year")
        for year in by_year.index:
            self.assertAlmostEqual(by_year.loc[year, "claim_trend_factor"], 1.05 ** (2023 - year))
            self.assertAlmostEqual(by_year.loc[year, "exposure_trend_factor"],
                                   1.02 ** (2023 - year))
        self.assertEqual(by_year.loc[2023, "claim_trend_factor"], 1.0)

    def test_explicit_base_year(self):
        out = run_model("burn_cost", _burn(claim_trend=0.1, trend_base_year=2025), self.data)
        by_year = out.frames["by_year"].set_index("modelling_year")
        self.assertAlmostEqual(by_year.loc[2023, "claim_trend_factor"], 1.1**2)

    def test_exposure_trend_alone_divides_burn_cost_exactly(self):
        plain = run_model("burn_cost", _burn(), self.data).frames["by_year"]
        trended = run_model("burn_cost", _burn(exposure_trend=0.03), self.data).frames["by_year"]
        for (_, p), (_, t) in zip(plain.iterrows(), trended.iterrows(), strict=True):
            self.assertAlmostEqual(t["burn_cost"], p["burn_cost"] / t["exposure_trend_factor"])

    def test_claim_trend_raises_layer_losses_of_past_years_only(self):
        plain = run_model("burn_cost", _burn(), self.data).frames["by_year"]
        trended = run_model("burn_cost", _burn(claim_trend=0.1), self.data).frames["by_year"]
        plain, trended = plain.set_index("modelling_year"), trended.set_index("modelling_year")
        self.assertEqual(trended.loc[2023, "latest_incurred"], plain.loc[2023, "latest_incurred"])
        self.assertGreater(trended.loc[2019, "latest_incurred"],
                           plain.loc[2019, "latest_incurred"])

    def test_the_callers_model_data_is_not_trended(self):
        run_model("burn_cost", _burn(claim_trend=0.2, exposure_trend=0.1), self.data)
        self.assertEqual(set(self.data.trending.claim_trend_factors.values()), {1.0})
        plain = run_model("burn_cost", _burn(), self.data).frames["by_year"]
        self.assertTrue((plain["claim_trend_factor"] == 1.0).all())


class TestIlf(unittest.TestCase):
    def test_ilf_is_curve_relative_to_the_base_position(self):
        settings = DEFAULT_SETTINGS["exposure"]()
        settings["ilf_base_position"] = 0.2
        out = run_model("exposure", settings, _rich_model_data())
        curve = out.frames["curve"].set_index("position")
        kind, params = exposure_curve_parameters(settings)
        base = calculate_curve(kind, params, 0.2)
        self.assertAlmostEqual(curve.loc[0.2, "ilf"], 1.0)
        self.assertAlmostEqual(curve.loc[1.0, "ilf"], curve.loc[1.0, "value"] / base)
        self.assertTrue(curve["ilf"].is_monotonic_increasing)

    def test_invalid_base_position_gives_a_note_and_no_ilf(self):
        settings = DEFAULT_SETTINGS["exposure"]()
        settings["ilf_base_position"] = 0.0
        out = run_model("exposure", settings, _rich_model_data())
        self.assertTrue(out.frames["curve"]["ilf"].isna().all())
        self.assertTrue(any("No ILF" in n for n in out.notes))
        self.assertIn("total_rating_cost", out.headline)


class TestEmpiricalCurve(unittest.TestCase):
    def test_limited_expected_value_ratio(self):
        df = empirical_exposure_curve([10.0, 20.0, 40.0], mpl=40.0, points=4)
        self.assertEqual(df["position"].tolist(), [0.25, 0.5, 0.75, 1.0])
        # E[min(X, 10)] = 10, E[min(X, 40)] = 70/3
        self.assertAlmostEqual(df["value"].iloc[0], 10 / (70 / 3))
        self.assertAlmostEqual(df["value"].iloc[-1], 1.0)
        self.assertTrue(df["value"].is_monotonic_increasing)

    def test_no_positive_sizes_or_mpl_is_empty(self):
        self.assertTrue(empirical_exposure_curve([0.0, -1.0], 10.0).empty)
        self.assertTrue(empirical_exposure_curve([5.0], 0.0).empty)


class TestFittedParameters(unittest.TestCase):
    def setUp(self):
        self.data = _rich_model_data()

    def _run(self, curve, **overrides):
        settings = DEFAULT_SETTINGS["exposure"]()
        settings.update(curve=curve, **overrides)
        return run_model("exposure", settings, self.data)

    @unittest.skipUnless(HAS_FITTING, "needs the curve-fitting extra")
    def test_fitted_parameters_replace_manual_ones_for_every_curve(self):
        for curve in ("MBBEFD", "RIEBESELL", "MIXED_EXPONENTIAL"):
            with self.subTest(curve=curve):
                manual = self._run(curve)
                fitted = self._run(curve, parameter_source="fitted")
                self.assertIn("fit_r_squared", fitted.headline)
                self.assertLessEqual(fitted.headline["fit_r_squared"], 1.0)
                self.assertIn("empirical_curve", fitted.frames)
                self.assertNotEqual(fitted.headline["total_rating_cost"],
                                    manual.headline["total_rating_cost"])
                self.assertTrue(any("fitted to the claims" in n for n in fitted.notes))

    @unittest.skipUnless(HAS_FITTING, "needs the curve-fitting extra")
    def test_mpl_setting_changes_the_empirical_curve(self):
        default = self._run("MBBEFD", parameter_source="fitted").frames["empirical_curve"]
        largest = max(c.capped_claim_development_history.latest_incurred
                      for c in self.data.claims.claims)
        mpl = 5 * largest
        larger = self._run("MBBEFD", parameter_source="fitted", fit_mpl=mpl)
        curve = larger.frames["empirical_curve"]
        # Once position * MPL passes the largest claim every loss is fully covered.
        self.assertTrue(np.allclose(curve.loc[curve["position"] >= 0.2 + 1e-9, "value"], 1.0))
        self.assertLess(default.loc[default["position"] < 0.99, "value"].max(), 1.0)

    @unittest.skipUnless(HAS_FITTING, "needs the curve-fitting extra")
    def test_fitted_run_adds_the_empirical_chart_to_the_bundle(self):
        out = self._run("MBBEFD", parameter_source="fitted")
        bundle = build_bundle(self.data.claims, list(self.data.ri_contract.layers),
                              {"exposure": out})
        pd.testing.assert_frame_equal(bundle.frames["fits.exposure_empirical"],
                                      out.frames["empirical_curve"])

    def test_without_the_extra_falls_back_to_manual_with_a_note(self):
        manual = self._run("MBBEFD")
        real_import = __import__

        def _no_fitting(name, *args, **kwargs):
            if name.endswith("exposure_curve_fitting"):
                raise ImportError("no scipy")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=_no_fitting):
            fitted = self._run("MBBEFD", parameter_source="fitted")
        self.assertTrue(any("curve-fitting extra" in n for n in fitted.notes))
        self.assertEqual(fitted.headline["total_rating_cost"],
                         manual.headline["total_rating_cost"])
        self.assertNotIn("empirical_curve", fitted.frames)

    def test_fit_failure_falls_back_with_a_note(self):
        with mock.patch("app.models_service.empirical_exposure_curve",
                        return_value=pd.DataFrame(columns=["position", "value"])):
            out = self._run("MBBEFD", parameter_source="fitted")
        self.assertTrue(any("Exposure curve fit failed" in n for n in out.notes))
        self.assertIn("total_rating_cost", out.headline)


class TestUi(_UiCase):
    def test_model_pages_expose_the_new_settings(self):
        from app.pages.models import build_models_page

        state = _state()
        page = build_models_page(state)
        _find(page, "FloatInput", "Claim trend").value = 0.05
        _find(page, "IntInput", "Trend base year").value = 2024
        _find(page, "Button", "Run burn cost").clicks += 1
        by_year = state.model_outputs["burn_cost"].frames["by_year"].set_index("modelling_year")
        self.assertAlmostEqual(by_year.loc[2023, "claim_trend_factor"], 1.05)
        source = _find(page, "Select", "Parameter source")
        self.assertEqual(source.options, ["manual", "fitted"])
        _find(page, "FloatInput", "Ilf base position").value = 0.5
        _find(page, "Button", "Run exposure rating").clicks += 1
        curve = state.model_outputs["exposure"].frames["curve"].set_index("position")
        self.assertAlmostEqual(curve.loc[0.5, "ilf"], 1.0)

    def test_ilf_chart_is_drawn_once_exposure_has_run(self):
        from app.pages.diagnostics import build_diagnostics_page

        state = _state()
        state.record_model_run("exposure", run_model(
            "exposure", DEFAULT_SETTINGS["exposure"](), _rich_model_data()))
        titles = [
            str(p.object.opts.get().kwargs.get("title", ""))
            for p in build_diagnostics_page(state).select(pn.pane.HoloViews)
        ]
        self.assertIn("Implied increased limits factors", titles)
        self.assertTrue(np.isfinite(state.model_outputs["exposure"].frames["curve"]["ilf"]).any())


if __name__ == "__main__":
    unittest.main()
