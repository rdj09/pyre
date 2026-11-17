"""Independent review: data-integrity checks of the project store, session and the
calculation keys derived from it (spec sections 3 and 5)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import sqlite3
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


class TestAppendOnlyAgainstReplace(_Tmp):
    """``INSERT OR REPLACE`` must not rewrite an original, an event or a note in place
    (SQLite skips delete triggers for REPLACE unless recursive_triggers is on)."""

    TAMPER = (
        "INSERT OR REPLACE INTO datasets (id, entity, sha256, payload, source, loaded_at, "
        "loaded_by) VALUES (1, 'claims', 'x', '{\"claims\": []}', 't', 't', 't')",
        "REPLACE INTO edit_events (seq, ts, user, kind, entity, record_key, field, "
        "new_value) VALUES (1, 't', 'x', 'setting', 'settings', 'aggregate', "
        "'random_seed', '999')",
        "INSERT OR REPLACE INTO notes (seq, section_key, markdown, edited_at, edited_by) "
        "VALUES (1, 'experience', 'tampered', 't', 'u')",
    )

    def _project(self) -> Path:
        from app.notes import NoteRecord

        session = _demo_project(self.tmp / "p.freyja", "p")
        session.update_settings("aggregate", {"random_seed": 7}, {"random_seed": 1})
        session.store.append_notes(None, [NoteRecord("experience", "real", "t", "u")])
        path = session.path
        session.close()
        return path

    def _assert_untouched(self, path: Path) -> None:
        conn = sqlite3.connect(path / "project.db")
        self.addCleanup(conn.close)
        before = [conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                  for t in ("datasets", "edit_events", "notes")]
        for sql in self.TAMPER:
            with self.subTest(sql=sql[:30]), self.assertRaises(sqlite3.DatabaseError) as cm:
                conn.execute(sql)
            self.assertIn("append-only", str(cm.exception))
        conn.rollback()
        after = [conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                 for t in ("datasets", "edit_events", "notes")]
        self.assertEqual(after, before)
        # Appending a new row is still fine.
        conn.execute("INSERT INTO notes (section_key, markdown, edited_at, edited_by) "
                     "VALUES ('experience', 'next', 't', 'u')")
        conn.rollback()

    def test_replace_is_refused_in_a_new_project(self):
        self._assert_untouched(self._project())

    def test_opening_an_older_project_adds_the_guard(self):
        path = self._project()
        conn = sqlite3.connect(path / "project.db")
        for table in ("datasets", "edit_events", "notes"):
            conn.execute(f"DROP TRIGGER {table}_no_replace")
        conn.commit()
        conn.close()
        ProjectStore.open(path).close()
        self._assert_untouched(path)


class TestRejectedCommitLeavesNoTrace(_Tmp):
    """Another writer takes the next seq between this session's read and its commit (two
    windows on one project, which the lock only warns about). The edit is refused, and the
    state replayed afterwards must be the stored log -- never the refused edit's frame
    cached for the trial replay under the seq the other writer took."""

    def test_the_other_writers_edit_is_what_this_session_sees(self):
        from app.project.session import EditRejected

        a = _demo_project(self.tmp / "p.freyja", "p")
        self.addCleanup(a.close)
        b = ProjectSession.open(a.path)
        self.addCleanup(b.close)
        real_commit = a.store.commit

        def racing_commit(new_datasets, drafts):
            b.set_cell("claims", 3, "cumulative_incurred", 250_000.0)  # takes the seq
            return real_commit(new_datasets, drafts)

        a.store.commit = racing_commit  # type: ignore[method-assign]
        with self.assertRaises(EditRejected):
            a.set_cell("claims", 3, "cumulative_incurred", 150_000.0)
        a.store.commit = real_commit  # type: ignore[method-assign]
        self.assertEqual(float(a.state.claims_frame.at[3, "cumulative_incurred"]), 250_000.0)
        claims = a.state.claims.claims
        row = a.state.claims_frame.iloc[3]
        claim = next(c for c in claims if c.claims_meta_data.claim_id == row["claim_id"])
        self.assertIn(250_000.0, claim.uncapped_claim_development_history.cumulative_dev_incurred)
        self.assertEqual(a.store.replay().claims.to_dict(), a.state.claims.to_dict())


if __name__ == "__main__":
    unittest.main()
