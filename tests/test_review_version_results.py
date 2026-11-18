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


class TestAnotherSessionPollingTheSharedWorker(_SlowCase):
    """The app's worker is shared by every browser session (``shared_worker``), and each
    session's periodic ``LiveCalc.poll`` drains the worker's one event queue. Progress
    folded in by another session's poll must still reach this session's jobs and
    snapshots."""

    def test_a_version_still_gets_its_results(self):
        from app.calc.live import LiveCalc

        other = LiveCalc(self.worker)  # e.g. a second browser tab (or a reloaded page)
        vid = save_project_version(self.state, "Quote 1")
        store = self.state.project.store
        for _ in range(100):
            self.executor.run()
            other.poll()  # the other session's periodic callback runs first
            self.state.calc.poll()
            if not self.state.calc.busy() and not self.executor.tasks:
                break
        self.assertFalse(self.state.calc.busy(), "this session never saw its results")
        self.assertEqual(store.pending_results(), {})
        self.assertEqual(store.version_results(vid)["aggregate"]["outputs"],
                         self._inline_aggregate(store, vid))
        self.assertTrue(self.state.calc.final())
        self.assertEqual(self.state.model_outputs["aggregate"].headline,
                         store.version_results(vid)["aggregate"]["outputs"]["headline"])


class TestTheWorkerDies(_SlowCase):
    """The worker process dies (every chunk fails with ``BrokenProcessPool``): the save
    says so instead of waiting forever, the version stays pending in the project, and its
    results arrive when the project is next opened."""

    def _die(self) -> None:
        from concurrent.futures.process import BrokenProcessPool

        while self.executor.tasks:
            future, _fn, _args = self.executor.tasks.pop(0)
            if future.set_running_or_notify_cancel():
                future.set_exception(BrokenProcessPool("the worker process died"))

    def test_a_version_saved_while_the_worker_dies(self):
        from app.persistence import save_project_version as save
        from app.state import WorkbenchState
        from app.project.session import ProjectSession

        vid = save(self.state, "Quote 1")
        record = self.state.version_saves[vid]
        for _ in range(10):  # the job, and the snapshot's own retries, all die
            self._die()
            self.state.calc.poll()
            if record.done:
                break
        self.assertTrue(record.done, "the save is still waiting for a dead worker")
        self.assertFalse(record.ok)
        self.assertIn("failed", record.message)
        store = self.state.project.store
        self.assertIn("aggregate", store.pending_results()[vid])
        self.assertEqual(self.state.calc.snapshots(), [])
        path = self.state.project.path
        self.state.close_project()
        reopened = WorkbenchState()  # inline: the pending version resumes
        reopened.open_project(ProjectSession.open(path))
        self.addCleanup(reopened.close_project)
        store = reopened.project.store
        self.assertEqual(store.pending_results(), {})
        self.assertEqual(store.version_results(vid)["aggregate"]["outputs"],
                         self._inline_aggregate(store, vid))


class TestClosedBeforeTheResultsArrive(_SlowCase):
    def test_nothing_is_written_into_a_closed_project(self):
        from app.project.store import LOCK_NAME

        vid = save_project_version(self.state, "Quote 1")
        project = self.state.project
        path = project.path
        folder = project.store.path / project.store.version(vid).export_dir
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.state.close_project()
        self.assertEqual(self.state.calc.snapshots(), [])
        for _ in range(20):  # the simulation finishes after the project was closed
            self.executor.run()
            self.state.calc.poll()
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
        self.assertFalse((path / LOCK_NAME).exists())
        self.assertTrue(self.state.version_saves == {} or not any(
            s.ok and s.done for s in self.state.version_saves.values()))


class TestAFallbackExportIsNamedProvisional(_SlowCase):
    def test_final_button_clicked_as_an_edit_restarts_the_simulation(self):
        from app.pages.results import build_results_page
        from tests.test_nonblocking import _downloads

        self._finish()
        page = build_results_page(self.state)
        final = next(b for b in _downloads(page) if b.filename.endswith("pricing-report.html"))
        self.assertFalse(final.disabled)
        # An edit restarts the simulation; the click was already on its way.
        self.state.apply_project(lambda p: p.set_cell("claims", 3, "cumulative_incurred", 8e5))
        self.state.calc.poll()  # the new simulation starts
        self.executor.run(1)
        self.state.calc.poll()  # 1,000 of its years are in
        html = final.callback().getvalue().decode("utf-8")
        self.assertIn('content="provisional"', html)
        self.assertTrue(final.filename.endswith("pricing-report-provisional.html"),
                        final.filename)
        self._finish()
        html = final.callback().getvalue().decode("utf-8")
        self.assertIn('content="final"', html)
        self.assertTrue(final.filename.endswith("pricing-report.html"), final.filename)


class TestADeliveryThatFails(_SlowCase):
    """Whatever goes wrong while attaching the late results, the save ends with a message:
    the results tab never says "results follow" for a delivery that already gave up."""

    def test_the_project_database_is_busy(self):
        import sqlite3
        from unittest import mock

        vid = save_project_version(self.state, "Quote 1")
        store = self.state.project.store
        busy = sqlite3.OperationalError("database is locked")
        with mock.patch.object(type(store), "attach_results", side_effect=busy):
            self._finish()
        record = self.state.version_saves[vid]
        self.assertTrue(record.done, "still 'results follow' after the delivery gave up")
        self.assertFalse(record.ok)
        self.assertIn("database is locked", record.message)
        self.assertIn("aggregate", store.pending_results()[vid])  # resumed on next open

    def test_a_legacy_version_deleted_while_simulating(self):
        from unittest import mock

        from app import db
        from app.calc.live import LiveCalc
        from app.pages import results as results_page
        from app.state import WorkbenchState
        from tests.calc_data import demo_inputs
        from tests.test_nonblocking import N_SIMS, SEED

        legacy = self.tmp / "wb.db"
        db.init_db(legacy)
        claims, exposures, meta, layers = demo_inputs()
        state = WorkbenchState(calc=LiveCalc(self.worker, debounce=0.0))
        self.addCleanup(state.calc.close)
        state.contract_metadata, state.layers = meta, list(layers)
        state.set_loaded_data(claims=claims, exposures=exposures)
        state.settings_for("aggregate").update(n_simulations=N_SIMS, random_seed=SEED)
        state.recalculate()
        state.calc.poll()
        with mock.patch.object(results_page, "DB_PATH", legacy):
            vid = results_page._save_current(state, "legacy")
        db.delete_version(legacy, vid)  # Saved Models -> Delete, before the results arrive
        self._finish(state)
        record = state.version_saves[vid]
        self.assertTrue(record.done, "still 'results follow' for a deleted version")
        self.assertFalse(record.ok)
        self.assertEqual(db.load_model_runs(legacy, vid), {})
