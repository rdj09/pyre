"""Tests for the Rust simulation kernels (`simulate_ceded_losses`, `tail_measure`) and Trending."""

import copy
import math
import pickle
import time
import unittest
from datetime import date

from pyre import _core
from pyre.claims import Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData
from pyre.enums import ContractType
from pyre.exposures import Exposure, ExposureMetaData, Exposures, ExposureValues
from pyre.models.trending import Trending
from pyre.treaty import RILayer


def _layer(layer_id=1, attachment=0.0, limit=1e18, layer_type=ContractType.EXCESS_OF_LOSS, **kw):
    return RILayer(
        layer_id=layer_id,
        layer_name=f"L{layer_id}",
        layer_type=layer_type,
        occurrence_attachment=attachment,
        occurrence_limit=limit,
        aggregate_attachment=0.0,
        aggregate_limit=0.0,
        subject_lines_of_business=[],
        subject_lob_exposure_amounts=[],
        full_subject_premium=0.0,
        written_line=1.0,
        signed_line=1.0,
        number_of_reinstatements=0,
        reinstatement_cost={},
        **kw,
    )


def _py_tail(losses, c, use_tvar):
    s = sorted(losses)
    n = len(s)
    idx = min(max(math.ceil(c * n) - 1, 0), n - 1)
    var = s[idx]
    if use_tvar:
        tail = [x for x in s if x >= var]
        return sum(tail) / len(tail)
    return var


class TestSimulationKernel(unittest.TestCase):
    def test_poisson_high_lambda_terminates(self):
        start = time.perf_counter()
        out = _core.simulate_ceded_losses(
            "POISSON", {"lambda": 1000.0}, "PARETO", {"x_m": 1.0, "alpha": 50.0},
            [_layer()], 200, 1,
        )
        self.assertLess(time.perf_counter() - start, 5.0)
        losses = out[1]
        self.assertEqual(len(losses), 200)
        expected = 1000 * 50.0 / 49.0
        self.assertAlmostEqual(sum(losses) / 200, expected, delta=0.03 * expected)

    def test_seed_reproducible(self):
        args = ("POISSON", {"lambda": 5.0}, "LOGNORMAL", {"mu": 10.0, "sigma": 1.0},
                [_layer(1, 0.0, 1e12), _layer(2, 1e4, 5e4)], 500)
        a = _core.simulate_ceded_losses(*args, 42)
        b = _core.simulate_ceded_losses(*args, 42)
        c = _core.simulate_ceded_losses(*args, 43)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(list(a), [1, 2])
        d = _core.simulate_ceded_losses(*args, -5)
        self.assertEqual(d, _core.simulate_ceded_losses(*args, -5))
        self.assertEqual(len(_core.simulate_ceded_losses(*args, None)[1]), 500)

    def test_lognormal_mean_close_to_analytic(self):
        mu, sigma, lam = 8.0, 0.5, 3.0
        out = _core.simulate_ceded_losses(
            "POISSON", {"lambda": lam}, "LOGNORMAL", {"mu": mu, "sigma": sigma},
            [_layer()], 200_000, 7,
        )
        expected = lam * math.exp(mu + sigma**2 / 2)
        self.assertAlmostEqual(sum(out[1]) / 200_000, expected, delta=0.01 * expected)

    def test_negbin_mean_close_to_analytic(self):
        r, p = 4.0, 0.4
        out = _core.simulate_ceded_losses(
            "NEGATIVE_BINOMIAL", {"r": r, "p": p}, "PARETO", {"x_m": 100.0, "alpha": 100.0},
            [_layer()], 100_000, 11,
        )
        expected = r * (1 - p) / p * 100.0 * 100.0 / 99.0
        self.assertAlmostEqual(sum(out[1]) / 100_000, expected, delta=0.02 * expected)

    def test_errors(self):
        with self.assertRaises(NotImplementedError):
            _core.simulate_ceded_losses("OTHER", {}, "PARETO", {"x_m": 1.0, "alpha": 2.0}, [], 1, 1)
        with self.assertRaises(ValueError):
            _core.simulate_ceded_losses(
                "POISSON", {"lambda": 1.0}, "PARETO", {"x_m": 1.0, "alpha": 2.0},
                [_layer(layer_type=ContractType.SURPLUS_SHARE)], 1, 1,
            )

    def test_negbin_invalid_p_raises_value_error(self):
        # p=1e-30 makes the Gamma-mixed Poisson rate overflow Poisson's limit; it used to
        # silently simulate 0 claims instead of raising like the direct Poisson path.
        for p in (0.0, 1e-30):
            with self.subTest(p=p):
                with self.assertRaises(ValueError):
                    _core.simulate_ceded_losses(
                        "NEGATIVE_BINOMIAL", {"r": 4.0, "p": p}, "PARETO",
                        {"x_m": 1.0, "alpha": 2.0}, [_layer()], 10, 1,
                    )

    def test_tail_measure_matches_python_reference(self):
        losses = [5.0, 1.0, 9.0, 3.0, 7.0, 2.0, 8.0, 4.0, 6.0, 10.0, 0.0]
        for c in (0.0, 0.5, 0.9, 0.95, 0.995, 1.0):
            for tv in (False, True):
                self.assertEqual(_core.tail_measure(losses, c, tv), _py_tail(losses, c, tv))


def _fixtures():
    metas = [
        ClaimsMetaData(
            claim_id=f"C{y}", currency="USD", contract_limit=1e6, contract_deductible=0.0,
            claim_in_xs_of_deductible=False, loss_date=date(y, 3, 1),
            policy_inception_date=date(y, 1, 1), report_date=date(y, 4, 1),
        )
        for y in (2021, 2022)
    ]
    claims = Claims([
        Claim(m, ClaimDevelopmentHistory([12, 24], [100.0, 200.0], [150.0, 250.0])) for m in metas
    ])
    exps = Exposures([
        Exposure(
            ExposureMetaData(
                exposure_id=f"E{y}", exposure_name="n", exposure_period_start=date(y, 1, 1),
                exposure_period_end=date(y, 12, 31), currency="USD",
            ),
            ExposureValues(1000.0, 10.0, 500.0),
        )
        for y in (2021, 2022)
    ])
    return claims, exps


class TestTrendingQuirks(unittest.TestCase):
    def test_trending_quirks_preserved(self):
        f = {2021: 0.8, 2022: 1.0}
        t = Trending(f, None, trend_factors={9: 9.0}, base_year=2022)
        self.assertEqual(t.calculate_trend_factor(2022, for_claims=True), 1.0)
        with self.assertRaises(KeyError) as cm:
            t.calculate_trend_factor(1999)
        self.assertEqual(cm.exception.args, (1999,))
        with self.assertRaises(TypeError) as cm2:
            t.calculate_trend_factor(2021, for_claims=True)
        self.assertEqual(str(cm2.exception), "'NoneType' object is not subscriptable")
        with self.assertRaises(ValueError):
            t._validate_inputs()
        self.assertEqual(
            t.get_trend_factors(),
            {"exposure": f, "claim": None, "base_year": 2022},
        )
        t.claim_trend_factors = f
        t.base_year = 2021
        self.assertEqual(t.calculate_trend_factor(2021, True), 1.0)
        self.assertIsNot(t.exposure_trend_factors, f)  # getters return copies
        self.assertFalse(hasattr(t, "trend_factors"))

    def test_trend_claims_and_exposures(self):
        claims, exps = _fixtures()
        t = Trending(
            {2021: 0.8, 2022: 1.0}, {2021: 0.5, 2022: 1.0}, base_year=2022
        )
        tc = t.trend_claims(claims)
        self.assertIsInstance(tc, Claims)
        self.assertIs(tc[0].claims_meta_data, claims[0].claims_meta_data)
        self.assertEqual(tc[0].uncapped_claim_development_history.cumulative_dev_paid, [200.0, 400.0])
        self.assertEqual(tc[1].uncapped_claim_development_history.cumulative_dev_incurred, [150.0, 250.0])
        te = t.trend_exposures(exps)
        self.assertIsInstance(te, Exposures)
        self.assertIs(te[0].exposure_meta, exps[0].exposure_meta)
        self.assertEqual(te[0].exposure_values.exposure_value, 1250.0)
        self.assertEqual(te[0].exposure_values.limit, 500.0)

    def test_round_trip(self):
        t = Trending({2021: 0.8, 2022: 1.0}, {2021: 0.5, 2022: 1.0}, base_year=2022)
        for t2 in (copy.deepcopy(t), pickle.loads(pickle.dumps(t)), Trending.from_dict(t.to_dict())):
            self.assertEqual(t2.get_trend_factors(), t.get_trend_factors())
        self.assertEqual(type(t).__module__, "pyre.models.trending")

        class Sub(Trending):
            pass

        self.assertIsInstance(Sub({1: 1.0}, base_year=1), Trending)


if __name__ == "__main__":
    unittest.main()
