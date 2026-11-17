"""A cleared simulation seed never reaches the engine: the session refuses to store it,
and both calculation paths fall back to the default seed for older saved settings."""
import tempfile
import unittest
from pathlib import Path

from app.calc import pricing_graph
from app.models_service import _aggregate_defaults, resolved_seed
from app.project.session import EditRejected, ProjectSession


class ResolvedSeedTest(unittest.TestCase):
    def test_cleared_seed_falls_back_to_default(self):
        default = _aggregate_defaults()["random_seed"]
        for cleared in (None, "", "   "):
            with self.subTest(cleared=cleared):
                self.assertEqual(resolved_seed({"random_seed": cleared}), default)
        self.assertEqual(resolved_seed({}), default)

    def test_given_seed_is_kept_as_int(self):
        self.assertEqual(resolved_seed({"random_seed": 7}), 7)
        self.assertEqual(resolved_seed({"random_seed": "42"}), 42)

    def test_graph_simulation_settings_never_carry_none(self):
        sim = pricing_graph._sim_settings({"n_simulations": 100, "random_seed": None})
        self.assertEqual(sim["random_seed"], _aggregate_defaults()["random_seed"])


class SessionRefusesClearedSeedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = ProjectSession.create(Path(tmp.name) / "p", "Seed")
        self.addCleanup(self.session.close)

    def test_cleared_seed_is_refused_and_nothing_is_stored(self):
        before = len(self.session.store.events())
        for cleared in (None, ""):
            with self.subTest(cleared=cleared):
                with self.assertRaises(EditRejected):
                    self.session.update_settings(
                        "aggregate", {"random_seed": cleared}, {"random_seed": 1}
                    )
        self.assertEqual(len(self.session.store.events()), before)

    def test_a_real_seed_change_is_stored(self):
        events = self.session.update_settings("aggregate", {"random_seed": 9}, {"random_seed": 1})
        self.assertEqual(len(events), 1)


if __name__ == "__main__":
    unittest.main()
