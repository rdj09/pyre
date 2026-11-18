"""Independent review: a version's late simulation results are attached only to versions
of exactly the same inputs -- data AND every setting the simulation depends on."""

from __future__ import annotations

import unittest

from app.persistence import save_project_version
from tests.test_nonblocking import _SlowCase


class TestLateResultsGoOnlyToTheirInputs(_SlowCase):
    def test_a_trend_change_between_two_saves_keeps_each_versions_results(self):
        state = self.state
        store = state.project.store
        first = save_project_version(state, "No trend")
        # The burn-cost claim trend is the pricing trend: it moves the frequency/severity
        # fits and so the simulation -- yet the aggregate model's own settings, and the
        # data, are unchanged.
        state.apply_project(lambda p: p.update_settings(
            "burn_cost", {"claim_trend": 0.10}, {"claim_trend": 0.0}))
        state.calc.poll()
        second = save_project_version(state, "10% trend")
        pending = store.pending_results()
        self.assertIn("aggregate", pending[first])
        self.assertIn("aggregate", pending[second])
        self._finish()
        self.assertEqual(store.pending_results(), {})
        for vid in (first, second):
            with self.subTest(version=vid):
                self.assertEqual(store.version_results(vid)["aggregate"]["outputs"],
                                 self._inline_aggregate(store, vid))
        self.assertNotEqual(
            store.version_results(first)["aggregate"]["outputs"]["headline"],
            store.version_results(second)["aggregate"]["outputs"]["headline"],
        )


if __name__ == "__main__":
    unittest.main()
