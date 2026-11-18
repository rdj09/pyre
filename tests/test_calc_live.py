"""app.calc.live: results always current in WorkbenchState; debounce, background progress,
superseded simulations, project subscription, disk cache and "as original vs current"."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.calc.live import LiveCalc
from app.calc.worker import Worker
from app.models_service import MODEL_KEYS
from app.project.session import ProjectSession
from app.state import WorkbenchState
from tests.calc_data import demo_inputs, with_attachment


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _state(calc=None, *, n_simulations=3000) -> WorkbenchState:
    claims, exposures, meta, layers = demo_inputs()
    state = WorkbenchState(calc=calc) if calc is not None else WorkbenchState()
    state.contract_metadata = meta
    state.layers = list(layers)
    state.set_loaded_data(claims=claims, exposures=exposures)
    state.settings_for("aggregate").update(n_simulations=n_simulations, random_seed=99)
    return state


class TestInline(unittest.TestCase):
    def test_every_model_is_pushed_and_fresh(self):
        state = _state()
        state.recalculate()
        self.assertIsNotNone(state.results)
        self.assertEqual(set(state.model_outputs), set(MODEL_KEYS))
        for key in MODEL_KEYS:
            self.assertTrue(state.calc.status(key).fresh, key)
            self.assertEqual(state.calc.status(key).badge(), "")
        self.assertEqual(state.stale_models, set())

    def test_an_unchanged_refresh_pushes_nothing(self):
        state = _state()
        state.recalculate()
        outputs = dict(state.model_outputs)
        self.assertEqual(state.recalculate(), set())
        for key, output in outputs.items():
            self.assertIs(state.model_outputs[key], output)

    def test_layer_edit_reprices_without_resampling(self):
        state = _state()
        state.recalculate()
        state.calc.current.graph.recompute_log.clear()
        state.layers = [state.layers[0], with_attachment(state.layers[1], 250_000.0)]
        changed = state.recalculate()
        self.assertIn("aggregate", changed)
        log = state.calc.current.graph.recompute_log
        self.assertIn("sim_results[2]", log)
        self.assertNotIn("ground_up_sims", log)
        self.assertNotIn("sim_results[1]", log)

    def test_not_ready_clears_results(self):
        state = _state()
        state.recalculate()
        state.layers = []
        state.recalculate()
        self.assertIsNone(state.results)
        self.assertEqual(state.model_outputs, {})
        self.assertEqual(state.calc.status("burn_cost").state, "idle")

    def test_results_error_is_reported(self):
        from tests.calc_data import layer

        state = _state()
        state.layers = [layer(1, 0.0, 1e6, layer_type="SURPLUS_SHARE")]  # no sum insured
        state.recalculate()
        self.assertIsNone(state.results)
        self.assertIn("sum_insured", state.calc.results_error or "")

    def test_force_recomputes_everything(self):
        state = _state()
        state.recalculate()
        before = state.model_outputs["aggregate"]
        state.calc.current.graph.recompute_log.clear()
        state.recalculate(force=True)
        self.assertIn("ground_up_sims", state.calc.current.graph.recompute_log)
        self.assertIsNot(state.model_outputs["aggregate"], before)
        self.assertEqual(state.model_outputs["aggregate"].headline, before.headline)

    def test_as_original_vs_current(self):
        state = _state()
        state.recalculate()
        self.assertFalse(state.calc.has_edits())
        frame = state.calc.comparison()
        self.assertFalse(frame.empty)
        self.assertTrue((frame["change"].fillna(0) == 0).all())
        from app.pages.data_loading import _handle_claims_edit

        self.assertIsNone(_handle_claims_edit(state, 3, "cumulative_incurred", 900_000.0))
        self.assertTrue(state.calc.has_edits())
        frame = state.calc.comparison().set_index("metric")
        total = frame.loc["total_ceded_incurred"]
        self.assertNotEqual(total["change"], 0)
        self.assertAlmostEqual(total["current"] - total["as_original"], total["change"])

    def test_has_edits_before_any_input_is_false_and_quiet(self):
        calc = LiveCalc()  # never refreshed: no input has been set
        with self.assertNoLogs("app.calc.live", level="ERROR"):
            self.assertFalse(calc.has_edits())

    def test_has_edits_logs_an_unexpected_failure(self):
        state = _state()
        state.recalculate()
        graph = type(state.calc.current.graph)
        with mock.patch.object(graph, "key", side_effect=RuntimeError("boom")), \
                self.assertLogs("app.calc.live", level="ERROR") as logs:
            self.assertFalse(state.calc.has_edits())
        (record,) = logs.records
        self.assertIn("could not compare", record.getMessage())
        self.assertIsInstance(record.exc_info[1], RuntimeError)

    def test_report_is_json_with_provenance(self):
        state = _state()
        state.recalculate()
        report = json.loads(json.dumps(state.calc.report()))
        self.assertIn("claims", report["provenance"]["input_keys"])
        self.assertEqual(report["simulation"]["n_simulations"], 3000)
        self.assertEqual(report["models"]["aggregate"]["headline"],
                         state.model_outputs["aggregate"].headline)


class TestWithWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker = Worker()
        cls.worker.pid()  # started and warm

    @classmethod
    def tearDownClass(cls):
        cls.worker.shutdown()

    def setUp(self):
        self.clock = FakeClock()
        self.calc = LiveCalc(self.worker, clock=self.clock)
        self.addCleanup(self.calc.close)

    def _until_done(self, timeout=60.0):
        progress = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.calc.poll()
            status = self.calc.status("aggregate")
            if status.progress is not None and status.progress not in progress:
                progress.append(status.progress)
            if not self.calc.busy():
                return progress
            time.sleep(0.001)
        raise AssertionError("simulation did not finish")

    def test_cheap_results_at_once_simulation_after_the_debounce(self):
        state = _state(self.calc, n_simulations=5000)
        state.recalculate()
        for key in ("experience", "burn_cost", "freq_sev", "exposure"):
            self.assertTrue(self.calc.status(key).fresh, key)
        self.assertTrue(self.calc.status("aggregate").updating)
        self.assertEqual(self.calc.status("aggregate").badge(), "updating")
        self.assertEqual(state.stale_models, set())  # nothing shown yet, nothing stale
        self.calc.poll()
        self.assertIsNone(self.worker.job(self.calc._channel("current")))  # debouncing
        self.clock.advance(0.1)
        state.recalculate()  # another change inside the window restarts it
        self.clock.advance(0.1)
        self.calc.poll()
        self.assertIsNone(self.worker.job(self.calc._channel("current")))
        self.clock.advance(0.06)
        self.calc.poll()
        self.assertIsNotNone(self.worker.job(self.calc._channel("current")))
        progress = self._until_done()
        self.assertTrue(self.calc.status("aggregate").fresh)
        self.assertIn("aggregate", state.model_outputs)
        n_done = [p.n_done for p in progress]
        self.assertEqual(n_done, sorted(n_done))
        self.assertTrue(all(p.n_total == 5000 for p in progress))
        inline = _state(n_simulations=5000)
        inline.recalculate()
        self.assertEqual(state.model_outputs["aggregate"].headline,
                         inline.model_outputs["aggregate"].headline)

    def test_last_good_output_stays_while_updating(self):
        state = _state(self.calc)
        state.recalculate()
        self.clock.advance(1)
        self._until_done()
        good = state.model_outputs["aggregate"]
        state.settings_for("aggregate")["random_seed"] = 5
        state.recalculate()
        self.assertIs(state.model_outputs["aggregate"], good)
        self.assertEqual(state.stale_models, {"aggregate"})
        self.clock.advance(1)
        self._until_done()
        self.assertIsNot(state.model_outputs["aggregate"], good)
        self.assertEqual(state.stale_models, set())

    def test_a_change_supersedes_the_running_simulation(self):
        state = _state(self.calc, n_simulations=400_000)
        state.recalculate()
        self.clock.advance(1)
        self.calc.poll()
        old = self.worker.job(self.calc._channel("current"))
        self.assertIsNotNone(old)
        if old.finished:  # a starved machine let all 400 chunks land in that one poll
            self.skipTest("the simulation finished before it could be superseded")
        state.settings_for("aggregate").update(n_simulations=2000)
        state.recalculate()
        self.assertTrue(old.cancelled)
        self.clock.advance(1)
        self._until_done()
        self.assertIn("2000 simulations", state.model_outputs["aggregate"].notes[-1])

    def test_layer_edit_while_idle_needs_no_worker(self):
        state = _state(self.calc)
        state.recalculate()
        self.clock.advance(1)
        self._until_done()
        state.layers = [state.layers[0], with_attachment(state.layers[1], 350_000.0)]
        state.recalculate()
        self.assertTrue(self.calc.status("aggregate").fresh)
        self.assertFalse(self.calc.busy())

    def test_watchers_hear_about_background_results_only(self):
        state = _state(self.calc)
        heard = []
        self.calc.watch("t", heard.append)
        state.recalculate()
        self.assertEqual(heard, [])  # the caller of a synchronous change redraws itself
        self.clock.advance(1)
        self._until_done()
        self.assertTrue(any("aggregate" in changed for changed in heard))

    def test_one_simulation_serves_both_graphs_when_they_agree(self):
        state = _state(self.calc)
        state.recalculate()
        self.clock.advance(1)
        self.calc.poll()
        self.assertIsNotNone(self.worker.job(self.calc._channel("current")))
        self.assertIsNone(self.worker.job(self.calc._channel("original")))
        self._until_done()
        self.assertTrue(self.calc.status("aggregate", "original").fresh)
        self.assertEqual(self.calc.outputs("original")["aggregate"].headline,
                         state.model_outputs["aggregate"].headline)

    def test_settle_finishes_pending_work(self):
        state = _state(self.calc)
        state.recalculate()
        self.assertTrue(self.calc.status("aggregate").updating)
        self.calc.settle()
        self.assertTrue(self.calc.status("aggregate").fresh)
        self.assertFalse(self.calc.busy())


class TestProjectMode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "p.freyja"
        claims, exposures, meta, layers = demo_inputs()
        session = ProjectSession.create(self.path, "p")
        session.load_many([("claims", claims, "t"), ("exposures", exposures, "t"),
                           ("contract", meta, "t"), ("layers", layers, "t")])
        self.state = WorkbenchState()
        self.state.open_project(session)
        self.addCleanup(self.state.close_project)

    def test_open_project_prices_at_once(self):
        self.assertIsNotNone(self.state.results)
        self.assertEqual(set(self.state.model_outputs), set(MODEL_KEYS))

    def test_a_commit_recalculates_through_the_subscription(self):
        before = self.state.model_outputs["experience"].headline
        # Straight through the session (not the WorkbenchState): the subscription fires.
        self.state.project.set_cell("claims", 3, "cumulative_incurred", 1_500_000.0)
        self.assertNotEqual(self.state.model_outputs["experience"].headline, before)
        self.state.project.undo()
        self.assertEqual(self.state.model_outputs["experience"].headline, before)

    def test_fits_and_simulations_are_cached_on_disk(self):
        files = sorted(p.suffix for p in (self.path / "cache" / "calc").glob("*/*"))
        self.assertIn(".json", files)
        self.assertIn(".parquet", files)
        reopened = WorkbenchState()
        self.state.close_project()
        reopened.open_project(ProjectSession.open(self.path))
        self.addCleanup(reopened.close_project)
        self.assertEqual(sorted(reopened.calc.current.graph.disk_log),
                         ["freq_sev_fits", "ground_up_sims"])
        self.assertNotIn("ground_up_sims", reopened.calc.current.graph.recompute_log)

    def test_original_graph_uses_the_original_datasets(self):
        self.assertFalse(self.state.calc.has_edits())
        self.state.apply_project(lambda p: p.set_cell("claims", 3, "cumulative_incurred", 9e5))
        self.assertTrue(self.state.calc.has_edits())
        original = self.state.calc.outputs("original")["experience"].headline
        current = self.state.model_outputs["experience"].headline
        self.assertNotEqual(original, current)
        self.state.apply_project(lambda p: p.revert_all())
        self.assertFalse(self.state.calc.has_edits())


class TestImports(unittest.TestCase):
    def _modules(self, code: str) -> set[str]:
        import subprocess
        import sys

        out = subprocess.run(
            [sys.executable, "-c", f"{code}; import sys; print(' '.join(sys.modules))"],
            capture_output=True, text=True, check=True, cwd=Path(__file__).resolve().parent.parent,
        ).stdout
        return {name.split(".")[0] for name in out.split()}

    def test_the_calculation_is_panel_free(self):
        loaded = self._modules("import app.calc.live, app.state, app.persistence")
        self.assertNotIn("panel", loaded)
        self.assertNotIn("bokeh", loaded)

    def test_the_worker_process_imports_stay_light(self):
        loaded = self._modules("import app.calc.worker")
        self.assertFalse(loaded & {"pandas", "numpy", "panel", "bokeh"})


if __name__ == "__main__":
    unittest.main()
