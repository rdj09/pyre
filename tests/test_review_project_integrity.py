"""Independent review: data-integrity checks of the project store, session and the
calculation keys derived from it (spec sections 3 and 5)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path

from app.project.session import ProjectSession
from app.project.store import LOCK_NAME, ProjectStore
from app.state import WorkbenchState
from tests.calc_data import demo_inputs


def _demo_project(path: Path, name: str) -> ProjectSession:
    claims, exposures, meta, layers = demo_inputs()
    session = ProjectSession.create(path, name)
    session.load_many([("claims", claims, "demo"), ("exposures", exposures, "demo"),
                       ("contract", meta, "demo"), ("layers", layers, "demo")])
    return session


class _Tmp(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class TestCalculationKeysAcrossProjects(_Tmp):
    """Two projects from the same demo data, each with one (different) claim edit at the
    same event seq. One browser session opens one, then the other: the second project's
    results must be its own, not the first project's memoised ones."""

    def _edited(self, name: str, value: float) -> ProjectSession:
        session = _demo_project(self.tmp / f"{name}.freyja", name)
        session.set_cell("claims", 3, "cumulative_incurred", value)
        return session

    def test_switching_projects_never_reuses_the_other_projects_results(self):
        a = self._edited("a", 150_000.0)
        b = self._edited("b", 250_000.0)
        self.assertEqual([e.seq for e in a.state.active], [e.seq for e in b.state.active])
        b_total = WorkbenchState()
        b_total.open_project(b)
        expected = b_total.model_outputs["experience"].headline["total_ceded_incurred"]
        b_total.close_project()
        b = ProjectSession.open(self.tmp / "b.freyja")

        state = WorkbenchState()
        self.addCleanup(state.close_project)
        state.open_project(a)
        a_total = state.model_outputs["experience"].headline["total_ceded_incurred"]
        state.open_project(b)  # the same LiveCalc and memo
        got = state.model_outputs["experience"].headline["total_ceded_incurred"]
        self.assertNotEqual(a_total, expected)
        self.assertEqual(got, expected)
        self.assertEqual(float(state.claims_frame.at[3, "cumulative_incurred"]), 250_000.0)

    def test_keys_follow_content_not_seq_numbers(self):
        a = self._edited("a", 150_000.0)
        b = self._edited("b", 250_000.0)
        c = self._edited("c", 150_000.0)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        self.addCleanup(c.close)
        ka, kb, kc = (s.state.input_keys() for s in (a, b, c))
        self.assertNotEqual(ka["claims"], kb["claims"])  # same seqs, different edits
        self.assertEqual(ka["claims"], kc["claims"])  # same content: same key
        self.assertEqual(ka["exposures"], kb["exposures"])


class TestLockOfALiveOwner(_Tmp):
    """Another live Freyja process on this machine holds ``project.lock``. Opening the
    project here (in-app Open/Recent, or ``python -m app.project info|export``) warns; it
    must not take the lock over, or closing it here would delete the owner's lock and the
    desktop launcher's one-instance-per-project guard would let a third window in."""

    def test_a_second_opener_warns_and_leaves_the_owners_lock(self):
        from desktop.launcher import project_in_use

        with ProjectStore.create(self.tmp / "p.freyja", "p") as store:
            path = store.path
        self.assertFalse((path / LOCK_NAME).exists())
        owner = {"pid": os.getppid(), "host": socket.gethostname(), "user": "owner"}
        (path / LOCK_NAME).write_text(json.dumps(owner), encoding="utf-8")

        second = ProjectStore.open(path)
        self.assertIn("another Freyja window", second.lock_warning)
        self.assertEqual(json.loads((path / LOCK_NAME).read_text())["pid"], os.getppid())
        second.close()
        self.assertTrue((path / LOCK_NAME).exists())
        self.assertEqual(json.loads((path / LOCK_NAME).read_text())["pid"], os.getppid())
        self.assertIsNotNone(project_in_use(path))  # a third window is still refused

    def test_cli_info_does_not_release_the_owners_lock(self):
        from app.project.__main__ import main

        with ProjectStore.create(self.tmp / "p.freyja", "p") as store:
            path = store.path
        self.assertFalse((path / LOCK_NAME).exists())
        owner = {"pid": os.getppid(), "host": socket.gethostname(), "user": "owner"}
        (path / LOCK_NAME).write_text(json.dumps(owner), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["info", str(path)]), 0)
        self.assertEqual(json.loads((path / LOCK_NAME).read_text()), owner)


if __name__ == "__main__":
    unittest.main()
