"""No spinners for Save Version and report export (spec §5.3): neither ever waits for the
simulation. With a deliberately slow worker (a chunk runs only when the test says so):

* Save Version and every export return at once (and never call anything that waits);
* a version saved while simulating gets its results -- and its report -- when the
  simulation of *its* inputs finishes, even after later edits (the running job is handed
  over to the version, not cancelled), and copies made meanwhile get them too;
* the report buttons say how far the simulation is and become downloadable when it is done;
  "Export now (provisional)" exports the years so far, marked provisional;
* the final report equals what a synchronous (inline) calculation produces;
* the version folder stays verifiable (manifest + results manifest), across Mark final,
  reopening the project (pending results resume) and export/import.
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from openpyxl import load_workbook

from app import db
from app import report as rp
from app.calc.live import LiveCalc, NotFinal
from app.calc.worker import Job, Worker
from app.pages import results as results_page
from app.pages.results import build_results_page
from app.persistence import save_project_version
from app.project.bundle import (
    RESULTS_MANIFEST,
    export_project,
    import_project,
    read_version_export,
    write_version_export,
)
from app.project.session import ProjectSession
from app.project.store import ProjectError
from app.state import WorkbenchState
from tests.calc_data import demo_inputs

FAST = 0.2  # seconds: what "returns at once" means here
N_SIMS, SEED = 3000, 99  # three chunks of 1,000 years
T = "2026-11-18T12:00:00+00:00"


class ManualExecutor:
    """Stands in for the worker's process pool: a submitted chunk runs (in this process)
    only when the test calls ``run`` -- a worker exactly as slow as the test wants."""

    def __init__(self) -> None:
        self.tasks: list[tuple[Future, Callable[..., Any], tuple]] = []

    def submit(self, fn: Callable[..., Any], *args: Any) -> Future:
        future: Future = Future()
        self.tasks.append((future, fn, args))
        return future

    def run(self, n: int | None = None) -> int:
        ran = 0
        while self.tasks and (n is None or ran < n):
            future, fn, args = self.tasks.pop(0)
            if not future.set_running_or_notify_cancel():
                continue  # cancelled
            future.set_result(fn(*args))
            ran += 1
        return ran

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        pass


def slow_worker() -> tuple[Worker, ManualExecutor]:
    worker = Worker(start=False)
    executor = ManualExecutor()
    worker._executor = executor  # type: ignore[assignment]  # never a real process
    return worker, executor


def _no_waiting():
    """Patches that fail the test at once if anything waits for the worker."""
    waited = AssertionError("waited for the worker")
    return (mock.patch.object(LiveCalc, "settle", side_effect=waited),
            mock.patch.object(Job, "wait", side_effect=waited))


def _clicked(page: Any, name: str) -> None:
    stack = [page]
    while stack:
        obj = stack.pop()
        if type(obj).__name__ == "Button" and obj.name == name:
            obj.clicks += 1
            return
        stack.extend(getattr(obj, "objects", []))
    raise AssertionError(f"no {name!r} button")


def _downloads(page: Any) -> list[Any]:
    found, stack = [], [page]
    while stack:
        obj = stack.pop()
        if type(obj).__name__ == "FileDownload":
            found.append(obj)
        stack.extend(getattr(obj, "objects", []))
    return found


class _SlowCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.worker, self.executor = slow_worker()
        self.addCleanup(self.worker.shutdown)
        self.state = self._open(self._project(), self.worker)

    def _project(self) -> Path:
        claims, exposures, meta, layers = demo_inputs()
        session = ProjectSession.create(self.tmp / "Acme.freyja", "Acme")
        session.load_many([("claims", claims, "demo"), ("exposures", exposures, "demo"),
                           ("contract", meta, "demo"), ("layers", layers, "demo")])
        session.update_settings("aggregate", {"n_simulations": N_SIMS, "random_seed": SEED},
                                {"n_simulations": 5000, "random_seed": 20240101})
        session.save_note("experience", "Large losses capped.")
        path = session.path
        session.close()
        return path

    def _open(self, path: Path, worker: Worker | None) -> WorkbenchState:
        state = WorkbenchState(calc=LiveCalc(worker, debounce=0.0))
        state.open_project(ProjectSession.open(path))
        self.addCleanup(state.close_project)
        state.calc.poll()  # the simulation starts (and waits for the test's executor)
        return state

    def _finish(self, state: WorkbenchState | None = None) -> None:
        state = state or self.state
        for _ in range(100):
            self.executor.run()
            state.calc.poll()
            if not state.calc.busy() and not self.executor.tasks:
                return
        raise AssertionError("the simulation did not finish")

    def _folder(self, version_id: int, state: WorkbenchState | None = None) -> Path:
        project = (state or self.state).project
        assert project is not None
        export_dir = project.store.version(version_id).export_dir
        assert export_dir is not None
        return project.store.path / export_dir

    @staticmethod
    def _inline_aggregate(store: Any, version_id: int) -> dict:
        """The version's aggregate output computed inline from its own inputs."""
        from app.calc.live import replay_inputs

        rs = store.version_state(version_id)
        snap = LiveCalc().snapshot(inputs={"current": replay_inputs(rs),
                                           "original": replay_inputs(rs, original=True)})
        assert snap.result is not None  # no worker: computed inline
        return snap.result.outputs["current"]["aggregate"].to_dict()


class TestNothingWaits(_SlowCase):
    def test_simulation_is_pending(self):
        self.assertTrue(self.state.calc.status("aggregate").updating)
        self.assertEqual(len(self.executor.tasks), N_SIMS // 1000)  # queued, not run

    def test_save_version_returns_at_once(self):
        no_settle, no_wait = _no_waiting()
        with no_settle, no_wait:
            started = time.perf_counter()
            vid = save_project_version(self.state, "Quote 1")
            elapsed = time.perf_counter() - started
        self.assertLess(elapsed, FAST)
        store = self.state.project.store
        self.assertEqual(store.version(vid).event_cursor, store.last_seq())
        self.assertIn("aggregate", store.pending_results()[vid])
        self.assertIn("experience", store.version_results(vid))  # final ones saved now
        folder = self._folder(vid)
        data = read_version_export(folder)  # written at once, and verifiable
        self.assertEqual(data["notes"]["experience"]["markdown"], "Large losses capped.")
        self.assertEqual(data["results"]["aggregate"]["status"], "pending")
        self.assertEqual((data["results_manifest"]["status"],
                          data["results_manifest"]["pending_models"]), ("pending", ["aggregate"]))
        self.assertEqual(data["reports"], {})  # the report follows with the results
        self.assertFalse(self.state.version_saves[vid].done)

    def test_save_version_button_returns_at_once(self):
        page = build_results_page(self.state)
        no_settle, no_wait = _no_waiting()
        with no_settle, no_wait:
            started = time.perf_counter()
            _clicked(page, "Save Version")
            elapsed = time.perf_counter() - started
        self.assertLess(elapsed, FAST)
        alerts = [a.object for a in page.select(results_page.pn.pane.Alert)]
        self.assertTrue(any("results follow when the simulation finishes" in a for a in alerts))

    def test_exports_return_at_once(self):
        page = build_results_page(self.state)
        no_settle, no_wait = _no_waiting()
        with no_settle, no_wait:
            started = time.perf_counter()
            with self.assertRaises(rp.ReportPending):
                rp.report_now(self.state)
            for button in _downloads(page):
                button.callback()  # whatever it is right now; never a wait
            elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 3 * FAST)  # four exports and one refusal

    def test_legacy_save_returns_at_once_and_its_results_follow(self):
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
        no_settle, no_wait = _no_waiting()
        with mock.patch.object(results_page, "DB_PATH", legacy), no_settle, no_wait:
            started = time.perf_counter()
            vid = results_page._save_current(state, "legacy")
            self.assertLess(time.perf_counter() - started, FAST)
        self.assertNotIn("aggregate", db.load_model_runs(legacy, vid))
        self._finish(state)
        runs = db.load_model_runs(legacy, vid)
        self.assertEqual(runs["aggregate"]["outputs"]["headline"],
                         state.model_outputs["aggregate"].headline)
        self.assertTrue(state.version_saves[vid].ok)


class TestVersionResultsArriveLater(_SlowCase):
    def test_results_are_attached_when_the_simulation_finishes(self):
        vid = save_project_version(self.state, "Quote 1")
        store = self.state.project.store
        self._finish()
        self.assertEqual(store.pending_results(), {})
        saved = store.version_results(vid)["aggregate"]
        self.assertEqual(saved["outputs"], self._inline_aggregate(store, vid))
        self.assertEqual(saved["outputs"]["headline"],
                         self.state.model_outputs["aggregate"].headline)
        data = read_version_export(self._folder(vid))
        self.assertEqual(data["results_manifest"]["status"], "final")
        self.assertEqual(data["results"]["aggregate"]["outputs"], saved["outputs"])
        self.assertEqual(sorted(data["reports"]), ["report.html", "report.xlsx"])
        html = data["reports"]["report.html"].decode("utf-8")
        self.assertIn('content="final"', html)
        save = self.state.version_saves[vid]
        self.assertTrue(save.done and save.ok, save.message)

    def test_later_edits_do_not_change_the_saved_versions_results(self):
        vid = save_project_version(self.state, "Before the edit")
        self.executor.run(1)  # a third of the simulation is done before the edit
        self.state.calc.poll()
        job = self.worker.job(self.state.calc._channel("current"))
        self.assertEqual(job.n_done, 1000)
        self.state.apply_project(
            lambda p: p.set_cell("claims", 3, "cumulative_incurred", 900_000.0))
        self.state.calc.poll()
        # the version keeps that very job (not cancelled, not restarted)
        (snap,) = self.state.calc.snapshots()
        self.assertIs(snap.jobs["current"], job)
        self.assertFalse(job.cancelled)
        self.assertIn("snapshot", job.channel)
        self._finish()
        store = self.state.project.store
        saved = store.version_results(vid)["aggregate"]["outputs"]
        self.assertEqual(saved, self._inline_aggregate(store, vid))
        live = self.state.model_outputs["aggregate"].headline
        self.assertNotEqual(saved["headline"], live)  # the edit moved the live pricing only
        report = read_version_export(self._folder(vid))["reports"]["report.html"].decode()
        manifest = read_version_export(self._folder(vid))["manifest"]
        self.assertIn(manifest["inputs_sha256"]["claims"], report)  # the version's inputs
        # a second save, after the edit, gets the edited pricing
        second = save_project_version(self.state, "After the edit")
        self.assertEqual(store.version_results(second)["aggregate"]["outputs"]["headline"], live)

    def test_a_copy_made_while_simulating_gets_the_results_too(self):
        vid = save_project_version(self.state, "Quote 1")
        copy = self.state.project.copy_version(vid, "Copy")
        store = self.state.project.store
        self.assertEqual(set(store.pending_results()), {vid, copy})
        self._finish()
        self.assertEqual(store.pending_results(), {})
        self.assertEqual(store.version_results(copy)["aggregate"],
                         {**store.version_results(vid)["aggregate"],
                          "ran_at": store.version_results(copy)["aggregate"]["ran_at"]})
        self.assertEqual(read_version_export(self._folder(copy))["results_manifest"]["status"],
                         "final")

    def test_pending_results_resume_when_the_project_is_reopened(self):
        vid = save_project_version(self.state, "Quote 1")
        path = self.state.project.path
        self.state.close_project()  # closed before the simulation finished
        with _Opened(path) as store:  # a quick look: still pending on disk
            self.assertIn(vid, store.pending_results())
        reopened = WorkbenchState()  # no worker: resumes inline
        reopened.open_project(ProjectSession.open(path))
        self.addCleanup(reopened.close_project)
        store = reopened.project.store
        self.assertEqual(store.pending_results(), {})
        self.assertEqual(store.version_results(vid)["aggregate"]["outputs"],
                         self._inline_aggregate(store, vid))
        data = read_version_export(self._folder(vid, reopened))
        self.assertEqual(data["results_manifest"]["status"], "final")
        self.assertIn("report.html", data["reports"])


class _Opened:
    """``ProjectStore.open`` as a context manager over a path (a quick look)."""

    def __init__(self, path: Path) -> None:
        from app.project.store import ProjectStore

        self.store = ProjectStore.open(path)

    def __enter__(self):
        return self.store

    def __exit__(self, *exc: Any) -> None:
        self.store.close()


class TestReportExport(_SlowCase):
    def _buttons(self, page: Any) -> dict[str, Any]:
        return {b.filename.rsplit(".", 1)[-1] + ("-provisional" if "provisional" in b.filename
                                                 else ""): b for b in _downloads(page)
                if "report" in b.filename}

    def test_buttons_show_progress_then_become_downloadable(self):
        page = build_results_page(self.state)
        buttons = self._buttons(page)
        final, provisional = buttons["html"], buttons["html-provisional"]
        self.assertTrue(final.disabled)
        self.assertEqual(final.label, "Report (HTML) ready when the simulation finishes · "
                                      "0 / 3,000")
        self.assertTrue(provisional.visible and provisional.disabled)  # no years yet
        self.executor.run(1)
        self.state.calc.poll()  # the page follows through its watcher
        self.assertIn("1,000 / 3,000", final.label)
        self.assertFalse(provisional.disabled)
        self._finish()
        self.assertFalse(final.disabled)
        self.assertEqual(final.label, "Export report (HTML)")  # auto-ready
        self.assertFalse(provisional.visible)
        self.assertIn('content="final"', final.callback().getvalue().decode("utf-8"))

    def test_provisional_report_is_marked_as_such(self):
        with self.assertRaises(rp.ReportPending):  # nothing simulated yet
            rp.report_now(self.state, provisional=True)
        self.executor.run(1)
        self.state.calc.poll()
        report = rp.report_now(self.state, provisional=True, generated_at=T)
        self.assertEqual(report.provisional, {"n_done": 1000, "n_total": N_SIMS})
        self.assertEqual(report.simulation["n_simulations"], 1000)  # exactly those years
        html = rp.render_html(report)
        for text in ('content="provisional"', "Provisional report.", "1,000 / 3,000",
                     "<title>Provisional: "):
            self.assertIn(text, html)
        for key in ("simulation", "premium"):
            section = html[html.index(f'<section id="{key}"'):]
            self.assertIn("provisional · 1,000 / 3,000 simulated years", section[:400])
        summary = dict(rp.excel_sheets(report)["Summary"][1])
        self.assertEqual(summary["status"], "provisional · 1,000 / 3,000 simulated years")
        book = load_workbook(rp.excel_bytes(report))
        rows = {r[0].value: r[1].value for r in book["Summary"].iter_rows(min_row=2)}
        self.assertTrue(rows["status"].startswith("provisional"))
        page = build_results_page(self.state)
        provisional = self._buttons(page)["html-provisional"]
        self.assertEqual(provisional.filename, "Acme-C-1-pricing-report-provisional.html")
        self.assertIn('content="provisional"', provisional.callback().getvalue().decode())

    def test_final_report_equals_a_synchronous_one(self):
        self._finish()
        report = rp.report_now(self.state, generated_at=T)
        self.assertIsNone(report.provisional)
        # the same inputs priced inline by a calculator of its own (own memo, no cache)
        inline = LiveCalc().snapshot(inputs={name: pg.inputs
                                             for name, pg in self.state.calc.graphs.items()})
        synchronous = rp.assemble_report(rp.state_context(self.state), inline.result,
                                         generated_at=T)
        self.assertEqual(rp.render_html(report), rp.render_html(synchronous))
        self.assertEqual(rp.excel_sheets(report), rp.excel_sheets(synchronous))
        self.assertEqual(rp.render_html(rp.build_report(self.state, generated_at=T)),
                         rp.render_html(report))


class TestVersionFolderTrust(_SlowCase):
    def setUp(self) -> None:
        super().setUp()
        self.vid = save_project_version(self.state, "Quote 1")
        self._finish()
        self.folder = self._folder(self.vid)

    def test_a_changed_report_is_detected(self):
        (self.folder / "report.html").write_text("<p>changed</p>", encoding="utf-8")
        with self.assertRaisesRegex(ProjectError, "report.html"):
            read_version_export(self.folder)

    def test_a_results_manifest_of_other_inputs_is_refused(self):
        listing = json.loads((self.folder / RESULTS_MANIFEST).read_text(encoding="utf-8"))
        listing["inputs_sha256"]["claims"] = "0" * 64
        (self.folder / RESULTS_MANIFEST).write_text(json.dumps(listing), encoding="utf-8")
        with self.assertRaisesRegex(ProjectError, "other inputs"):
            read_version_export(self.folder)

    def test_mark_final_keeps_the_verified_reports(self):
        store = self.state.project.store
        before = read_version_export(self.folder)["reports"]
        store.set_final(self.vid, True)
        write_version_export(store, self.vid)
        after = read_version_export(self.folder)
        self.assertTrue(after["manifest"]["version"]["is_final"])
        self.assertEqual(after["reports"], before)

    def test_export_import_round_trip_with_a_pending_version(self):
        self.state.apply_project(lambda p: p.set_cell("claims", 3, "cumulative_incurred", 8e5))
        waiting = save_project_version(self.state, "Waiting")
        store = self.state.project.store
        self.assertIn(waiting, store.pending_results())
        export = export_project(store, self.tmp / "export")
        imported = import_project(export, self.tmp / "copy")
        try:
            self.assertEqual(imported.pending_results(), store.pending_results())
            self.assertEqual(imported.all_version_results(), store.all_version_results())
            folder = imported.path / imported.version(waiting).export_dir
            self.assertEqual(read_version_export(folder)["results_manifest"]["status"],
                             "pending")
            path = imported.path
        finally:
            imported.close()
        reopened = WorkbenchState()  # inline: the imported pending version resumes
        reopened.open_project(ProjectSession.open(path))
        self.addCleanup(reopened.close_project)
        self._finish()
        self.assertEqual(reopened.project.store.version_results(waiting)["aggregate"]["outputs"],
                         store.version_results(waiting)["aggregate"]["outputs"])


class TestCalcNeverWaits(_SlowCase):
    def test_result_now_refuses_and_provisional_needs_years(self):
        with self.assertRaises(NotFinal):
            self.state.calc.result_now()
        with self.assertRaises(NotFinal):
            self.state.calc.provisional_result()
        self.executor.run(2)
        self.state.calc.poll()
        result = self.state.calc.provisional_result()
        self.assertEqual(result.provisional, {"n_done": 2000, "n_total": N_SIMS})
        self._finish()
        self.assertIsNone(self.state.calc.provisional_result().provisional)


if __name__ == "__main__":
    unittest.main()
