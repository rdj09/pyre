"""project.db schema, append-only guarantees, lock file and the commit-first guarantee
(app/project/store.py, spec sections 3.1, 3.2 and 3.4)."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from app.notes import NoteRecord
from app.project.events import Event
from app.project.session import ProjectSession
from app.project.store import (
    LOCK_NAME,
    SCHEMA_VERSION,
    ProjectError,
    ProjectLockedElsewhere,
    ProjectStore,
    canonical_json,
    normalise_path,
    sha256_text,
)
from app.service import parse_claims_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
REPO = Path(__file__).resolve().parent.parent


class _TmpCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def _store(self, name="p"):
        store = ProjectStore.create(self.tmp / name)
        self.addCleanup(store.close)
        return store


class TestFolderAndSchema(_TmpCase):
    def test_folder_layout_and_meta(self):
        store = self._store("Renewal 2027")
        self.assertEqual(store.path.name, "Renewal 2027.freyja")
        for name in ("project.db", "README.txt", "versions", "cache", LOCK_NAME):
            self.assertTrue((store.path / name).exists(), name)
        readme = (store.path / "README.txt").read_text(encoding="utf-8")
        for word in ("project.db", "edit_events", "versions/", "cache/", "manifest.json"):
            self.assertIn(word, readme)
        meta = store.meta()
        self.assertEqual(meta["schema_version"], "1")
        self.assertEqual(meta["name"], "Renewal 2027")
        for key in ("project_id", "created_at", "created_by", "pyre_version_created"):
            self.assertTrue(meta[key])

    def test_pragmas(self):
        store = self._store()
        conn = sqlite3.connect(store.db_path)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(store._conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertLessEqual(
            {"meta", "datasets", "edit_events", "versions", "notes", "version_results"}, tables
        )

    def test_values_are_json_text_never_blobs(self):
        session = ProjectSession(self._store())
        session.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo")
        session.set_cell("claims", 0, "cumulative_paid", 1.0)
        session.save_note("experience", "n")
        session.save_version("v", results={"x": {"settings": {}, "outputs": {"headline": {}}}})
        conn = sqlite3.connect(session.store.db_path)
        self.addCleanup(conn.close)
        for table in ("meta", "datasets", "edit_events", "versions", "notes", "version_results"):
            columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            for column in columns:
                query = f"SELECT DISTINCT typeof({column}) FROM {table}"
                types = {r[0] for r in conn.execute(query)}
                self.assertNotIn("blob", types, f"{table}.{column}")
        payload, digest = conn.execute("SELECT payload, sha256 FROM datasets").fetchone()
        self.assertEqual(sha256_text(payload), digest)
        self.assertEqual(json.loads(payload)["claims"][0]["claims_meta_data"]["claim_id"], "CLM001")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO edit_events (ts, user, kind, new_value) "
                         "VALUES ('t', 'u', 'set', 'not json')")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO edit_events (ts, user, kind) VALUES ('t', 'u', 'nope')")

    def test_append_only_tables_refuse_update_and_delete(self):
        session = ProjectSession(self._store())
        session.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo")
        session.save_note("experience", "n")
        conn = sqlite3.connect(session.store.db_path)
        self.addCleanup(conn.close)
        for table, column in (("datasets", "source"), ("edit_events", "user"),
                              ("notes", "markdown")):
            with self.subTest(table=table):
                with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
                    conn.execute(f"UPDATE {table} SET {column} = 'x'")
                with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
                    conn.execute(f"DELETE FROM {table}")
        self.assertEqual(len(session.store.events()), 1)

    def test_create_refuses_a_non_empty_folder_and_open_a_non_project(self):
        (self.tmp / "busy.freyja").mkdir()
        (self.tmp / "busy.freyja" / "file.txt").write_text("x")
        with self.assertRaises(ProjectError):
            ProjectStore.create(self.tmp / "busy")
        with self.assertRaises(ProjectError):
            ProjectStore.open(self.tmp)

    def test_open_accepts_the_name_without_suffix_and_rejects_other_schema(self):
        self._store("p").close()
        ProjectStore.open(self.tmp / "p").close()
        conn = sqlite3.connect(self.tmp / "p.freyja" / "project.db")
        conn.execute("PRAGMA user_version = 99")
        conn.close()
        with self.assertRaisesRegex(ProjectError, "schema 99"):
            ProjectStore.open(self.tmp / "p.freyja")

    def test_normalise_path(self):
        self.assertEqual(normalise_path("a/b").name, "b.freyja")
        self.assertEqual(normalise_path("a/b.freyja").name, "b.freyja")

    def test_canonical_json_is_compact_sorted_and_rejects_nan(self):
        self.assertEqual(canonical_json({"b": 1, "a": [1.5]}), '{"a":[1.5],"b":1}')
        with self.assertRaises(ValueError):
            canonical_json(float("inf"))


class TestRows(_TmpCase):
    def test_datasets_are_deduplicated_by_content(self):
        store = self._store()
        a = store.insert_dataset("claims", {"claims": []}, "one")
        b = store.insert_dataset("claims", {"claims": []}, "two")
        c = store.insert_dataset("exposures", {"exposures": []}, "three")
        self.assertEqual(a.id, b.id)
        self.assertNotEqual(a.id, c.id)
        with self.assertRaises(ProjectError):
            store.insert_dataset("nonsense", {}, "x")

    def test_append_events_assigns_seq_and_stamps(self):
        store = self._store()
        (e1,) = store.append_events([Event(seq=0, kind="revert_all")])
        e2 = store.append_event(Event(seq=0, kind="revert_all", ts="2020", user="bob"))
        self.assertEqual((e1.seq, e2.seq), (1, 2))
        self.assertTrue(e1.ts and e1.user)
        self.assertEqual((e2.ts, e2.user), ("2020", "bob"))
        with self.assertRaises(ProjectError):
            store.append_event(Event(seq=2, kind="revert_all"))
        with self.assertRaises(ProjectError):
            store.append_event(Event(seq=0, kind="nope"))
        self.assertEqual([e.seq for e in store.events()], [1, 2])

    def test_store_load_dataset_is_one_transaction(self):
        store = self._store()
        ds, event = store.load_dataset("claims", {"claims": []}, "file.csv")
        self.assertEqual((event.kind, event.dataset_id), ("load_dataset", ds.id))
        self.assertEqual(store.replay().dataset_ids, {"claims": ds.id})

    def test_versions_results_and_notes(self):
        store = self._store()
        store.append_event(Event(seq=0, kind="revert_all"))
        note = NoteRecord("experience", "hello", "2026-01-01T00:00:00+00:00", "alice")
        vid = store.save_version(
            "v1", results={"burn_cost": {"settings": {"a": 1}, "outputs": {"headline": {}},
                                         "inputs_hash": "h"}},
            notes=[note],
        )
        info = store.version(vid)
        self.assertEqual((info.label, info.event_cursor, info.is_final), ("v1", 1, False))
        self.assertEqual(store.version_results(vid)["burn_cost"]["settings"], {"a": 1})
        self.assertEqual(store.notes(vid), {"experience": note})
        self.assertEqual(store.notes(None), {})
        store.set_final(vid, True)
        self.assertTrue(store.version(vid).is_final)
        copy_id = store.copy_version(vid, "copy")
        copy = store.version(copy_id)
        self.assertEqual((copy.parent_id, copy.event_cursor), (vid, 1))
        self.assertEqual(store.version_results(copy_id).keys(), {"burn_cost"})
        self.assertEqual(store.notes(copy_id)["experience"].markdown, "hello")
        self.assertEqual([v.id for v in store.list_versions()], [copy_id, vid])
        with self.assertRaises(ProjectError):
            store.version(99)

    def test_note_history_is_newest_first_and_working_notes_separate(self):
        store = self._store()
        store.append_notes(None, [NoteRecord("experience", "a", "t1", "u")])
        store.append_notes(None, [NoteRecord("experience", "b", "t2", "u")])
        self.assertEqual(store.notes()["experience"].markdown, "b")
        self.assertEqual([n.markdown for n in store.notes_history(None, "experience")], ["b", "a"])


class TestLock(_TmpCase):
    def test_lock_written_while_open_and_removed_on_close(self):
        store = self._store()
        info = json.loads((store.path / LOCK_NAME).read_text())
        self.assertEqual((info["pid"], info["host"]), (os.getpid(), socket.gethostname()))
        self.assertIsNone(store.lock_warning)
        store.close()
        self.assertFalse((store.path / LOCK_NAME).exists())

    def test_second_open_in_this_process_warns_and_keeps_the_lock(self):
        store = self._store()
        second = ProjectStore.open(store.path)
        self.assertIn("already open", second.lock_warning)
        second.close()
        self.assertTrue((store.path / LOCK_NAME).exists())

    def test_live_other_process_on_this_computer_warns(self):
        store = self._store()
        path = store.path
        store.close()
        lock = path / LOCK_NAME
        lock.write_text(json.dumps({"pid": os.getppid(), "host": socket.gethostname()}))
        with ProjectStore.open(path) as again:
            self.assertIn("another Freyja window", again.lock_warning)

    def test_another_computers_lock_blocks_opening(self):
        store = self._store()
        path = store.path
        store.close()
        lock = path / LOCK_NAME
        foreign = {"pid": 1, "host": "elsewhere", "user": "bob",
                   "opened_at": "2026-11-17T08:05:00+00:00"}
        lock.write_text(json.dumps(foreign))
        db_before = (path / "project.db").stat().st_mtime_ns
        with self.assertRaises(ProjectLockedElsewhere) as refused:
            ProjectStore.open(path)
        message = str(refused.exception)
        for text in ("elsewhere", "bob", "2026-11-17 08:05 UTC", "open it anyway"):
            self.assertIn(text, message)
        self.assertEqual((refused.exception.host, refused.exception.user),
                         ("elsewhere", "bob"))
        self.assertIsInstance(refused.exception, ProjectError)
        self.assertEqual(json.loads(lock.read_text()), foreign)  # untouched, nothing written
        self.assertEqual((path / "project.db").stat().st_mtime_ns, db_before)
        with self.assertRaises(ProjectLockedElsewhere):
            ProjectSession.open(path)

    def test_force_opens_it_anyway_and_takes_the_lock_over(self):
        store = self._store()
        path = store.path
        store.close()
        lock = path / LOCK_NAME
        lock.write_text(json.dumps({"pid": 1, "host": "elsewhere", "user": "bob"}))
        session = ProjectSession.open(path, force=True)
        try:
            self.assertIn("anyway", session.lock_warning)
            self.assertIn("elsewhere", session.lock_warning)
            info = json.loads(lock.read_text())
            self.assertEqual((info["pid"], info["host"]), (os.getpid(), socket.gethostname()))
            # a second open in this process is the same-computer case (warns, no refusal)
            with ProjectStore.open(path) as second:
                self.assertIn("already open", second.lock_warning)
        finally:
            session.close()
        self.assertFalse(lock.exists())  # released on close, as for any lock of ours

    def test_an_unreadable_lock_does_not_block(self):
        store = self._store()
        path = store.path
        store.close()
        for text in ("not json", "[1, 2]", json.dumps({"host": ""})):
            (path / LOCK_NAME).write_text(text)
            with ProjectStore.open(path) as again:
                self.assertIsNone(again.lock_warning)

    def test_stale_lock_of_a_dead_process_is_taken_over_silently(self):
        store = self._store()
        path = store.path
        store.close()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        (path / LOCK_NAME).write_text(json.dumps({"pid": dead.pid, "host": socket.gethostname()}))
        with ProjectStore.open(path) as again:
            self.assertIsNone(again.lock_warning)
            self.assertEqual(json.loads((path / LOCK_NAME).read_text())["pid"], os.getpid())


class TestCommitFirst(_TmpCase):
    def test_an_accepted_edit_is_in_the_database_before_the_call_returns(self):
        session = ProjectSession(self._store())
        session.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo")
        session.set_cell("claims", 0, "cumulative_paid", 42.0)
        other = sqlite3.connect(session.store.db_path)  # a reader that shares nothing
        self.addCleanup(other.close)
        query = "SELECT kind, field, new_value FROM edit_events ORDER BY seq"
        rows = other.execute(query).fetchall()
        self.assertEqual(rows[-1], ("set", "cumulative_paid", "42.0"))

    def test_killed_process_loses_nothing(self):
        """Crash test: edit, then kill the process without closing or saving; reopen."""
        path = self.tmp / "crash.freyja"
        script = textwrap.dedent(
            f"""
            import os, sys
            sys.path[:0] = [{str(REPO / 'src')!r}, {str(REPO)!r}]
            from pathlib import Path
            from app.project.session import ProjectSession
            from app.service import parse_claims_csv
            s = ProjectSession.create({str(path)!r})
            s.load("claims", parse_claims_csv(Path({str(DEMO / 'claims_demo.csv')!r})), "demo")
            s.set_cell("claims", 0, "cumulative_paid", 777.0)
            s.save_note("experience", "typed before the crash")
            s.update_settings("aggregate", {{"random_seed": 5}}, {{"random_seed": 1}})
            os._exit(0)  # no close(), no save, no lock release
            """
        )
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                                timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((path / LOCK_NAME).exists())  # left behind by the killed process
        session = ProjectSession.open(path)
        self.addCleanup(session.close)
        self.assertIsNone(session.lock_warning)  # the dead process's lock is stale
        self.assertEqual(float(session.state.claims_frame.at[0, "cumulative_paid"]), 777.0)
        self.assertEqual(session.state.settings, {"aggregate": {"random_seed": 5}})
        self.assertEqual(session.working_notes()["experience"].markdown, "typed before the crash")
        session.undo()  # the history survived too
        self.assertEqual(session.state.settings, {})


if __name__ == "__main__":
    unittest.main()
