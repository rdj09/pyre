"""app.calc.worker: a real spawned process; streaming order, cancellation, determinism."""

import os
import unittest

import numpy as np

from app.calc.worker import (
    PERCENTILES,
    SimulationSpec,
    Worker,
    shared_worker,
    shutdown_shared_worker,
    spec_layers,
)
from app.models_service import PERCENTILES as MODEL_PERCENTILES
from pyre._core import GroundUpLosses, apply_layers, simulate_ground_up
from tests.calc_data import layer

FREQ, FREQ_P = "POISSON", {"lambda": 4.0}
SEV, SEV_P = "LOGNORMAL", {"mu": 11.0, "sigma": 1.2}
LAYERS = [layer(1, 100_000.0, 400_000.0), layer(2, 500_000.0, 1_000_000.0)]


def _spec(n_years=4_500, seed=17, chunk_size=1_000, layers=LAYERS, key="k"):
    return SimulationSpec(FREQ, FREQ_P, SEV, SEV_P, n_years, seed, chunk_size,
                          spec_layers(layers), key)


class TestWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = Worker()
        cls.pid = cls.worker.pid()

    @classmethod
    def tearDownClass(cls):
        cls.worker.shutdown()

    def test_runs_in_another_process(self):
        self.assertNotEqual(self.pid, os.getpid())

    def test_streams_partial_results_in_order(self):
        job = self.worker.run(_spec(), channel="order", timeout=120)
        history = job.history
        self.assertEqual([p.chunk_index for p in history], [0, 1, 2, 3, 4])
        self.assertEqual([p.n_done for p in history], [1000, 2000, 3000, 4000, 4500])
        self.assertTrue(all(p.n_total == 4500 for p in history))
        self.assertEqual([p.done for p in history], [False] * 4 + [True])
        for p in history:
            self.assertEqual(set(p.stats), {1, 2})
            stats = p.stats[1]
            self.assertGreater(stats.std_error, 0.0)
            self.assertEqual([q for q, _ in stats.percentiles], list(PERCENTILES))
        self.assertEqual(history[1].badge(), "updating · 2,000 / 4,500")
        self.assertEqual(PERCENTILES, MODEL_PERCENTILES)

    def test_all_chunks_equal_the_one_shot_chunked_run(self):
        for n_years, chunk_size in ((3_000, 1_000), (2_500, 1_000), (700, 1_000)):
            with self.subTest(n_years=n_years, chunk_size=chunk_size):
                spec = _spec(n_years=n_years, chunk_size=chunk_size)
                job = self.worker.run(spec, channel="det", timeout=120)
                one_shot = simulate_ground_up(FREQ, FREQ_P, SEV, SEV_P, n_years, 17, chunk_size)
                self.assertEqual(job.ground_up(), one_shot)
                applied = apply_layers(one_shot, LAYERS)
                final = job.latest.stats[2]
                ceded = np.asarray(applied[2]["ceded"])
                self.assertEqual(job.ceded(2), applied[2]["ceded"])
                self.assertAlmostEqual(final.mean, float(ceded.mean()), places=6)
                self.assertAlmostEqual(dict(final.percentiles)[0.99],
                                       float(np.quantile(ceded, 0.99)), places=6)

    def test_same_seed_same_result_different_seed_differs(self):
        a = self.worker.run(_spec(n_years=2_000), channel="a", timeout=120).ground_up()
        b = self.worker.run(_spec(n_years=2_000), channel="b", timeout=120).ground_up()
        c = self.worker.run(_spec(n_years=2_000, seed=18), channel="c", timeout=120).ground_up()
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_a_new_submit_cancels_the_superseded_job(self):
        heavy = SimulationSpec(FREQ, {"lambda": 300.0}, SEV, SEV_P, 200_000, 5, 1_000,
                               spec_layers(LAYERS), "old")  # a few ms per chunk
        old = self.worker.submit(heavy, "cancel")
        new = self.worker.submit(_spec(n_years=3_000, key="new"), "cancel")
        self.assertTrue(old.cancelled)
        self.assertEqual((old.generation, new.generation),
                         (new.generation - 1, self.worker.generation("cancel")))
        seen = []
        while not new.finished:
            seen += self.worker.poll()
        self.assertTrue(new.done)
        self.assertEqual({p.key for p in seen}, {"new"})
        self.assertFalse(old.done)
        self.assertEqual(old.n_done, 0)  # whatever it still delivered was discarded
        cancelled = sum(f.cancelled() for f in old.futures)
        self.assertGreater(cancelled, 0.8 * len(old.futures))  # queued chunks never ran
        self.assertEqual(new.ground_up(),
                         simulate_ground_up(FREQ, FREQ_P, SEV, SEV_P, 3_000, 17, 1_000))

    def test_cancel_channel_discards_late_results(self):
        job = self.worker.submit(_spec(n_years=50_000, key="gone"), "drop")
        self.worker.cancel("drop")
        self.assertTrue(job.cancelled)
        probe = self.worker.run(_spec(n_years=1_000, key="probe"), "probe", timeout=120)
        self.assertTrue(probe.done)
        self.assertFalse(any(p.key == "gone" for p in self.worker.poll()))
        self.assertIsNone(self.worker.job("drop"))

    def test_channels_are_independent(self):
        a = self.worker.submit(_spec(n_years=2_000, key="a"), "current")
        b = self.worker.submit(_spec(n_years=2_000, seed=3, key="b"), "original")
        a.wait(120), b.wait(120)
        self.assertTrue(a.done and b.done)
        self.assertFalse(a.cancelled or b.cancelled)

    def test_a_failing_chunk_reports_an_error(self):
        bad = SimulationSpec(FREQ, {"lambda": -1.0}, SEV, SEV_P, 2_000, 1)
        job = self.worker.run(bad, "bad", timeout=120)
        self.assertIsNotNone(job.error)
        self.assertIsNotNone(job.latest.error)
        self.assertEqual(job.latest.badge(), "failed")
        self.assertTrue(self.worker.run(_spec(n_years=1_000), "bad", timeout=120).done)

    def test_progress_listener_runs_inside_poll(self):
        got = []
        stop = self.worker.on_progress(got.append)
        try:
            self.worker.run(_spec(n_years=2_000, key="listen"), "listen", timeout=120)
        finally:
            stop()
        self.assertEqual([p.n_done for p in got if p.key == "listen"], [1000, 2000])

    def test_empty_ground_up_and_no_layers(self):
        job = self.worker.run(_spec(n_years=1_500, layers=()), "nolayers", timeout=120)
        self.assertEqual(job.latest.stats, {})
        self.assertEqual(job.ground_up().n_years, 1_500)
        self.assertIsInstance(job.ground_up(), GroundUpLosses)


class TestSharedWorker(unittest.TestCase):
    def test_shared_worker_starts_once_and_shuts_down(self):
        first = shared_worker()
        self.assertIs(shared_worker(), first)
        shutdown_shared_worker()
        self.assertTrue(first.closed)
        second = shared_worker()
        self.assertIsNot(second, first)
        shutdown_shared_worker()
        with self.assertRaises(RuntimeError):
            first.submit(_spec(n_years=10))


if __name__ == "__main__":
    unittest.main()
