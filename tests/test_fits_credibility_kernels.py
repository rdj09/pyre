"""Edge/error behaviour of the Rust fit, credibility and bulk-layering kernels
(golden parity covers the happy paths)."""

import statistics
import unittest

from pyre import _core
from pyre.enums import FrequencyDistribution, SeverityDistribution
from pyre.models.AggregateFeatures.selections import CredibilityWeight
from pyre.models.Experience.frequency_severity import FitResult, FrequencyFit, SeverityFit


class TestFitKernels(unittest.TestCase):
    def test_fit_result_is_built_from_kernel_tuple(self):
        result = FrequencyFit._fit_poisson([3, 5, 2, 8])
        self.assertIsInstance(result, FitResult)
        self.assertEqual(result.distribution, FrequencyDistribution.POISSON)
        self.assertEqual(set(result.parameters), {"lambda"})
        result = SeverityFit._fit_pareto([50_000.0, 120_000.0, 250_000.0])
        self.assertEqual(result.distribution, SeverityDistribution.PARETO)
        self.assertEqual(list(result.parameters), ["alpha", "x_m"])

    def test_empty_data_raises_statistics_error(self):
        for fn in (_core.fit_lognormal, _core.fit_poisson, _core.fit_negative_binomial):
            with self.subTest(fn=fn.__name__):
                with self.assertRaises(statistics.StatisticsError) as ctx:
                    fn([])
                self.assertEqual(str(ctx.exception), "mean requires at least one data point")
        with self.assertRaises(ValueError) as ctx:
            _core.fit_pareto([])
        self.assertEqual(str(ctx.exception), "min() iterable argument is empty")

    def test_single_point_data(self):
        with self.assertRaises(ValueError) as ctx:
            _core.fit_lognormal([100.0])
        self.assertEqual(str(ctx.exception), "math domain error")
        with self.assertRaises(ZeroDivisionError) as ctx:
            _core.fit_pareto([100.0])
        self.assertEqual(str(ctx.exception), "float division by zero")
        params, ll, _ = _core.fit_poisson([3])
        self.assertEqual(params, {"lambda": 3.0})
        self.assertTrue(ll < 0)

    def test_negative_binomial_message_keeps_python_number_formatting(self):
        with self.assertRaises(ValueError) as ctx:
            _core.fit_negative_binomial([5, 5, 5])
        self.assertTrue(
            str(ctx.exception).endswith("(sample variance 0 must exceed sample mean 5)")
        )
        with self.assertRaises(ValueError) as ctx:
            _core.fit_negative_binomial([5.0, 5.0, 5.0])
        self.assertTrue(
            str(ctx.exception).endswith("(sample variance 0.0 must exceed sample mean 5.0)")
        )

    def test_poisson_with_zero_mean_and_negative_count_are_domain_errors(self):
        for data in ([0, 0], [-1, 5]):
            with self.subTest(data=data):
                with self.assertRaises(ValueError) as ctx:
                    _core.fit_poisson(data)
                self.assertEqual(str(ctx.exception), "math domain error")


class TestCredibilityKernels(unittest.TestCase):
    def setUp(self):
        self.cred = CredibilityWeight(None, None)

    def test_degenerate_inputs_return_zero(self):
        self.assertEqual(self.cred.calculate_sample_variance([]), 0.0)
        self.assertEqual(self.cred.calculate_sample_variance([2.0]), 0.0)
        self.assertEqual(self.cred.estimate_process_variance({}), 0.0)
        self.assertEqual(self.cred.estimate_process_variance({"a": [1.0], "b": []}), 0.0)
        self.assertEqual(self.cred.estimate_variance_of_hypothetical_means({}), 0.0)
        self.assertEqual(self.cred.estimate_variance_of_hypothetical_means({"a": []}), 0.0)

    def test_accepts_integer_data_and_any_mapping(self):
        self.assertAlmostEqual(_core.sample_variance([1, 2, 3, 4]), 5 / 3)
        self.assertAlmostEqual(_core.process_variance({"a": [1, 3], "b": (2, 6)}), 2.5)

    def test_overflow_raises_overflow_error(self):
        with self.assertRaises(OverflowError):
            _core.sample_variance([0.0, 1e200])


if __name__ == "__main__":
    unittest.main()
