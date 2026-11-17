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


class TestImportReadsOnlyVerifiedFiles(_Tmp):
    """``import_project`` rebuilds a project only from files the manifest lists and that
    match their sha256 -- nothing unlisted, nothing outside the export folder."""

    def setUp(self) -> None:
        super().setUp()
        from app.project.bundle import export_project

        session = _demo_project(self.tmp / "p.freyja", "p")
        session.update_settings("aggregate", {"random_seed": 7}, {"random_seed": 1})
        session.save_version("v1")
        session.close()
        self.export = export_project(self.tmp / "p.freyja", self.tmp / "export")
        self.manifest = json.loads((self.export / "manifest.json").read_text())

    def _write_manifest(self) -> None:
        (self.export / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def _refused(self, message: str) -> None:
        from app.project.bundle import import_project
        from app.project.store import ProjectError

        with self.assertRaises(ProjectError) as cm:
            import_project(self.export, self.tmp / "copy.freyja")
        self.assertIn(message, str(cm.exception))
        self.assertFalse((self.tmp / "copy.freyja").exists())

    def test_the_round_trip_still_works(self):
        from app.project.bundle import import_project

        with import_project(self.export, self.tmp / "copy.freyja") as store:
            self.assertEqual(store.replay().settings, {"aggregate": {"random_seed": 7}})

    def test_a_file_dropped_from_the_manifest_is_refused_not_trusted(self):
        events = self.export / "events.jsonl"
        events.write_text(events.read_text().replace('"new_value":7', '"new_value":666'))
        del self.manifest["files_sha256"]["events.jsonl"]
        self._write_manifest()
        self._refused("does not list events.jsonl")

    def test_an_unlisted_dataset_file_is_refused(self):
        name = next(n for n in self.manifest["files_sha256"] if n.startswith("datasets/"))
        del self.manifest["files_sha256"][name]
        self._write_manifest()
        self._refused(f"does not list {name}")

    def test_names_outside_the_export_are_refused(self):
        for name in ("../p.freyja/README.txt", "/etc/hostname", "datasets/../../x.json",
                     "C:\\\\x.json"):
            with self.subTest(name=name):
                self.manifest["files_sha256"] = {
                    **{k: v for k, v in self.manifest["files_sha256"].items()
                       if not k.startswith(("..", "/", "C:"))},
                    name: "0" * 64,
                }
                self._write_manifest()
                self._refused("unsafe file name")

    def test_a_missing_listed_file_is_a_project_error(self):
        (self.export / "notes.jsonl").unlink()
        self._refused("notes.jsonl cannot be read")


class TestReplayRules(_Tmp):
    """Spec 3.3 end to end on one project, every step checked against the replayed state,
    the statuses and a fresh replay of project.db (nothing lost, same result)."""

    def setUp(self) -> None:
        super().setUp()
        self.s = _demo_project(self.tmp / "p.freyja", "p")
        self.addCleanup(lambda: self.s.close())
        frame = self.s.state.claims_frame
        self.paid0 = float(frame.at[0, "cumulative_paid"])
        self.paid1 = float(frame.at[1, "cumulative_paid"])

    def paid(self, row: int) -> float:
        return float(self.s.state.claims_frame.at[row, "cumulative_paid"])

    def assert_persisted(self) -> None:
        with ProjectStore.open(self.s.path) as again:
            fresh = again.replay()
        self.assertEqual(fresh.inputs_payload(), self.s.state.inputs_payload())
        self.assertEqual(fresh.status, self.s.state.status)
        self.assertEqual((fresh.undo_stack, fresh.redo_stack),
                         (self.s.state.undo_stack, self.s.state.redo_stack))

    def test_undo_redo_and_a_new_change_clears_redo(self):
        a = self.s.set_cell("claims", 0, "cumulative_paid", 11.0)
        b = self.s.set_cell("claims", 0, "cumulative_paid", 22.0)
        self.s.undo()
        self.assertEqual(self.paid(0), 11.0)
        self.assertEqual(self.s.state.status[b.seq], "undone")
        self.s.redo()
        self.assertEqual(self.paid(0), 22.0)
        self.s.undo()
        self.s.undo()
        self.assertEqual(self.paid(0), self.paid0)
        self.assertEqual(self.s.state.redo_stack, [b.seq, a.seq])
        c = self.s.set_cell("claims", 1, "cumulative_paid", 33.0)  # a new change
        self.assertFalse(self.s.state.can_redo)
        self.assertEqual((self.paid(0), self.paid(1)), (self.paid0, 33.0))
        self.assertEqual([self.s.state.status[e.seq] for e in (a, b, c)],
                         ["undone", "undone", "active"])
        self.assert_persisted()

    def test_revert_cell_revert_all_and_undoing_them(self):
        a = self.s.set_cell("claims", 0, "cumulative_paid", 11.0)
        b = self.s.set_cell("claims", 1, "cumulative_paid", 22.0)
        x = self.s.set_cell("exposures", 0, "exposure_value", 5.0)
        self.s.update_settings("aggregate", {"random_seed": 3}, {"random_seed": 1})
        r = self.s.revert_cell("claims", a.record_key, "cumulative_paid")
        self.assertEqual((self.paid(0), self.paid(1)), (self.paid0, 22.0))
        self.assertEqual(r.new_value, self.paid0)  # the original value it goes back to
        self.assertEqual(self.s.state.status[a.seq], "reverted")
        self.s.undo()  # undo the revert: the edit is back
        self.assertEqual(self.paid(0), 11.0)
        self.assertEqual(self.s.state.status[a.seq], "active")
        self.s.revert_all("claims")  # claims only
        self.assertEqual((self.paid(0), self.paid(1)), (self.paid0, self.paid1))
        self.assertEqual(float(self.s.state.exposures_frame.at[0, "exposure_value"]), 5.0)
        self.assertEqual(self.s.state.settings, {"aggregate": {"random_seed": 3}})
        self.assertEqual([self.s.state.status[e.seq] for e in (a, b, x)],
                         ["reverted", "reverted", "active"])
        self.s.revert_all()  # everything, settings included
        self.assertEqual(self.s.state.settings, {})
        self.assertEqual(self.s.state.active, [])
        self.assertEqual(self.s.state.inputs_payload(), self.s.state.original_inputs_payload())
        self.assert_persisted()

    def test_load_dataset_supersedes_and_undo_brings_the_edits_back(self):
        a = self.s.set_cell("claims", 0, "cumulative_paid", 11.0)
        x = self.s.set_cell("exposures", 0, "exposure_value", 5.0)
        claims, _, _, _ = demo_inputs()
        load = self.s.load("claims", type(claims)(claims.claims[:3]), "smaller file")
        self.assertEqual(len(self.s.state.claims.claims), 3)
        self.assertEqual(self.s.state.status[a.seq], "superseded")
        self.assertEqual(self.s.state.status[x.seq], "active")  # other entities untouched
        self.assertEqual(self.paid(0), self.paid0)  # the new original, unedited
        self.s.undo()
        self.assertEqual(self.s.state.status[load.seq], "undone")
        self.assertEqual(self.s.state.status[a.seq], "active")
        self.assertEqual(self.paid(0), 11.0)
        self.assert_persisted()

    def test_restore_version_then_edits_on_top_and_undo(self):
        self.s.set_cell("claims", 0, "cumulative_paid", 11.0)
        v1 = self.s.save_version("v1")
        at_v1 = self.s.state.inputs_payload()
        self.s.set_cell("claims", 0, "cumulative_paid", 22.0)
        later = self.s.set_cell("claims", 1, "cumulative_paid", 33.0)
        before_restore = self.s.state.inputs_payload()
        restore = self.s.restore_version(v1)
        self.assertEqual(self.s.state.inputs_payload(), at_v1)
        self.assertEqual(self.s.state.status[later.seq], "reverted")
        self.assertEqual(self.s.state.status[restore.seq], "active")
        on_top = self.s.set_cell("claims", 1, "cumulative_paid", 44.0)
        self.assertEqual((self.paid(0), self.paid(1)), (11.0, 44.0))
        self.s.undo()
        self.s.undo()  # the restore itself
        self.assertEqual(self.s.state.inputs_payload(), before_restore)
        self.assertEqual(self.s.state.status[on_top.seq], "undone")
        self.assertEqual(self.s.store.version_state(v1).inputs_payload(), at_v1)
        self.assert_persisted()


class TestProjectNames(_Tmp):
    def test_a_name_is_one_portable_folder_name(self):
        from app.project.recent import project_path
        from app.project.store import ProjectError

        base = self.tmp / "Freyja Projects"
        self.assertEqual(project_path(" Acme 2027 ", base), (base / "Acme 2027.freyja").resolve())
        for bad in (".", " . ", "..", "C:renewal", "a:b", "what?", "x*", "a|b", 'q"', "<x>",
                    "tab\there"):
            with self.subTest(name=bad), self.assertRaises(ProjectError):
                project_path(bad, base)


if __name__ == "__main__":
    unittest.main()
