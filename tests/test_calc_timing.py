"""Spec 5.3 budgets: a cell edit refreshes every cheap result synchronously in < 100 ms at
demo scale and < 500 ms at 2,000 claims x 10 years x 3 layers (the simulation runs in the
background worker). Thresholds here are generous (x2.5) and the tests skip on a machine
too slow to judge (or with FREYJA_SKIP_TIMING=1).
"""

import os
import statistics
import tempfile
import time
import unittest
from pathlib import Path

from app.calc.live import LiveCalc
from app.calc.pricing_graph import PricingGraph, PricingInputs
from app.calc.worker import Worker
from app.project.session import ProjectSession
from app.state import WorkbenchState
from tests.calc_data import demo_inputs, portfolio_inputs

SLACK = 2.5
DEMO_BUDGET, SCALE_BUDGET = 0.100, 0.500


def _calibration_seconds() -> float:
    """A cold full pricing of the demo (about 30 ms on the build machine)."""
    claims, exposures, meta, layers = demo_inputs()
    runs = []
    for _ in range(3):
        started = time.perf_counter()
        pg = PricingGraph()
        pg.update(PricingInputs(claims, exposures, meta, tuple(layers), {}))
        for key in ("experience", "burn_cost", "freq_sev", "exposure", "aggregate"):
            pg.model_output(key)
        runs.append(time.perf_counter() - started)
    return statistics.median(runs)


def setUpModule():
    if os.environ.get("FREYJA_SKIP_TIMING"):
        raise unittest.SkipTest("FREYJA_SKIP_TIMING is set")
    if _calibration_seconds() > 0.3:
        raise unittest.SkipTest("machine too slow (or too busy) to judge the latency budgets")


class _Timing:  # mixed into the TestCases below
    data = staticmethod(demo_inputs)
    budget = DEMO_BUDGET
    rows = (1, 3)
    state: WorkbenchState

    @classmethod
    def setUpClass(cls):
        cls.worker = Worker()
        cls.worker.pid()
        cls.tmp = tempfile.TemporaryDirectory()
        claims, exposures, meta, layers = cls.data()
        session = ProjectSession.create(Path(cls.tmp.name) / "t.freyja", "t")
        session.load_many([("claims", claims, "t"), ("exposures", exposures, "t"),
                           ("contract", meta, "t"), ("layers", layers, "t")])
        session.update_settings("aggregate", {"n_simulations": 10_000}, {})
        cls.state = WorkbenchState(calc=LiveCalc(cls.worker))
        cls.state.open_project(session)
        cls.state.calc.wait(120)

    @classmethod
    def tearDownClass(cls):
        cls.state.close_project()
        cls.state.calc.close()
        cls.worker.shutdown()
        cls.tmp.cleanup()

    def _median(self, change, n=5) -> float:
        times = []
        for i in range(n):
            started = time.perf_counter()
            change(i)
            times.append(time.perf_counter() - started)
            self.state.calc.wait(120)
        return statistics.median(times)

    def test_cell_edit_refreshes_every_cheap_result(self):
        state = self.state

        def edit(i):
            row = self.rows[i % len(self.rows)] + (10 * i if len(state.claims_frame) > 100 else 0)
            value = float(state.claims_frame.at[row, "cumulative_incurred"]) * 1.1
            before = state.model_outputs["experience"]
            state.apply_project(lambda p: p.set_cell("claims", row, "cumulative_incurred", value))
            for key in ("experience", "burn_cost", "freq_sev", "exposure"):
                self.assertTrue(state.calc.status(key).fresh, key)
            self.assertIsNot(state.model_outputs["experience"], before)

        took = self._median(edit)
        self.assertLess(took, self.budget * SLACK, f"cell edit -> results took {took:.3f}s")

    def test_layer_edit_refreshes_the_simulated_premium(self):
        state = self.state

        def edit(i):
            layer = state.layers[1]
            value = layer.occurrence_attachment * 1.05
            before = state.model_outputs["aggregate"]
            state.apply_project(
                lambda p: p.set_layer_field(layer.layer_id, "occurrence_attachment", value)
            )
            self.assertTrue(state.calc.status("aggregate").fresh)  # same simulated years
            self.assertIsNot(state.model_outputs["aggregate"], before)

        took = self._median(edit)
        self.assertLess(took, self.budget * SLACK, f"layer edit -> premium took {took:.3f}s")


class TestDemoScale(_Timing, unittest.TestCase):
    pass


class TestPortfolioScale(_Timing, unittest.TestCase):
    """2,000 claims x 10 development years over 10 accident years, 3 layers."""

    data = staticmethod(portfolio_inputs)
    budget = SCALE_BUDGET
    rows = (9, 19)


if __name__ == "__main__":
    unittest.main()
