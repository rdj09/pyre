"""Import of a legacy data/workbench.db into a project (app/project/migrate.py)."""

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db
from app.audit import ADDED_FIELD, EditRecord, apply_claims_edit, apply_layer_edit
from app.frames import claims_to_frame
from app.notes import NoteRecord
from app.project.__main__ import main
from app.project.migrate import MIGRATION_USER, import_legacy_db
from app.project.session import ProjectSession
from app.project.store import ProjectError
from app.service import build_contract_metadata, build_layer, parse_claims_csv, parse_exposures_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"
CLAIMS = parse_claims_csv(DEMO / "claims_demo.csv")
EXPOSURES = parse_exposures_csv(DEMO / "exposures_demo.csv")


def _contract(cedent="Acme"):
    return build_contract_metadata({
        "contract_id": "C-1", "cedent_name": cedent, "trigger_basis": "LOD",
        "indexation_clause": "FULL_INDEXATION", "inception_date": "2023-01-01",
        "expiration_date": "2023-12-31",
    })


def _layer(layer_id, limit=1_000_000.0):
    return build_layer({"layer_id": layer_id, "layer_type": "EXCESS_OF_LOSS",
                        "occurrence_limit": limit})


def _note(key, text, at):
    return NoteRecord(key, text, at, "alice")


def _legacy_db(path: Path) -> dict[str, int]:
    """Versions the way the legacy workbench saved them (see app/pages/results.py)."""
    db.init_db(path)
    layers = [_layer(1)]
    original = db.ModelSnapshot(CLAIMS, EXPOSURES, _contract(), layers)
    # v1: one claims edit, a burn-cost run, cached experience rows and two note revisions.
    frame, claims1, rec1 = apply_claims_edit(claims_to_frame(CLAIMS), 0, "cumulative_paid", 999.0)
    rec1 = EditRecord(**{**rec1.__dict__, "edited_at": "2026-01-01T10:00:00+00:00",
                         "edited_by": "alice"})
    v1 = db.save_version(
        path, db.ModelSnapshot(claims1, EXPOSURES, _contract(), layers), "renewal draft",
        original=original, edit_log=[rec1],
        model_runs={"burn_cost": {"settings": {"layer_id": 1, "trend": 0.05},
                                  "outputs": {"headline": {"burn_cost": 0.1}}}},
        notes=[_note("experience", "first", "2026-01-01T10:00:00+00:00")],
    )
    db.append_notes(path, v1, [_note("experience", "second", "2026-01-02T10:00:00+00:00")])
    db.save_results(
        path, v1,
        [{"layer_id": 1, "layer_name": "Layer 1", "modelling_year": 2022, "ceded_paid": 1.0,
          "ceded_incurred": 2.0, "claim_count": 1, "earned_premium": 10.0, "loss_ratio": 0.2}],
        [{"modelling_year": 2022, "written": 10.0, "earned": 10.0}],
    )
    # v2: loaded v1, one more edit (claim-level), a new layer (logged), cedent changed (not
    # logged by the legacy workbench) -- saved with parent v1 and marked final.
    frame2, claims2, rec2 = apply_claims_edit(frame, 2, "status", "Closed")
    layers2, rec3 = apply_layer_edit(layers, 1, "occurrence_limit", 2_000_000.0)
    assert rec2 is not None and rec3 is not None
    added = _layer(2, 500_000.0)
    rec4 = EditRecord("layers", "2", ADDED_FIELD, None, added.to_dict(), "t4", "bob")
    v2 = db.save_version(
        path, db.ModelSnapshot(claims2, EXPOSURES, _contract("Acme Re"), [*layers2, added]),
        "renewal final", parent_id=v1, is_final=True, original=original,
        edit_log=[rec1, rec2, rec3, rec4],
    )
    # v3: different data altogether, no edits.
    v3 = db.save_version(
        path, db.ModelSnapshot(CLAIMS[:1], EXPOSURES, _contract("Other"), [_layer(7)]),
        "other contract",
    )
    # v4: a contract-only draft (no claims/exposures).
    v4 = db.save_version(path, db.ModelSnapshot(None, None, _contract(), []), "draft")
    return {"v1": v1, "v2": v2, "v3": v3, "v4": v4}


class TestImportLegacy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.legacy = cls.tmp / "workbench.db"
        cls.ids = _legacy_db(cls.legacy)
        cls.report = import_legacy_db(cls.legacy, cls.tmp / "imported", name="Imported")
        cls.session = ProjectSession.open(cls.report.project_path)

    @classmethod
    def tearDownClass(cls):
        cls.session.close()
        cls._tmp.cleanup()

    def _new(self, key):
        return self.report.versions[self.ids[key]]

    def test_every_version_imported_without_warnings(self):
        self.assertEqual(self.report.warnings, [])
        self.assertEqual(set(self.report.versions), set(self.ids.values()))
        self.assertEqual(self.session.name, "Imported")

    def test_each_version_replays_to_the_legacy_inputs_and_originals(self):
        for key, legacy_id in self.ids.items():
            with self.subTest(version=key):
                snapshot, _, _ = db.load_version(self.legacy, legacy_id)
                state = self.session.store.version_state(self._new(key))
                self.assertEqual(state.inputs_payload(),
                                 json.loads(db._snapshot_to_json(snapshot)))
        state = self.session.store.version_state(self._new("v2"))
        original = db.load_original(self.legacy, self.ids["v2"])
        self.assertEqual(state.original_claims.to_dict(), original.claims.to_dict())
        self.assertEqual([lyr.to_dict() for lyr in state.original_layers],
                         [lyr.to_dict() for lyr in original.layers])

    def test_legacy_edits_keep_their_time_and_user(self):
        state = self.session.store.version_state(self._new("v1"))
        (edit,) = [e for e in state.active if e.entity != "settings"]
        self.assertEqual((edit.kind, edit.record_key, edit.field, edit.new_value),
                         ("set", "CLM001|12", "cumulative_paid", 999.0))
        self.assertEqual((edit.ts, edit.user), ("2026-01-01T10:00:00+00:00", "alice"))

    def test_a_child_version_builds_on_its_parent(self):
        state = self.session.store.version_state(self._new("v2"))
        kinds = [(e.kind, e.field, e.user) for e in state.active]
        self.assertEqual(kinds[0], ("set", "cumulative_paid", "alice"))
        self.assertIn(("add_layer", ADDED_FIELD, "bob"), kinds)
        self.assertIn(("set", "cedent_name", MIGRATION_USER), kinds)  # reconciled
        events = self.session.store.events()
        restores = [e for e in events if e.kind == "restore_version"]
        self.assertIn(self._new("v1"), [e.version_id for e in restores])

    def test_version_metadata_results_and_notes(self):
        v1 = self.session.store.version(self._new("v1"))
        v2 = self.session.store.version(self._new("v2"))
        self.assertEqual((v1.label, v1.is_final, v1.parent_id), ("renewal draft", False, None))
        self.assertEqual((v2.label, v2.is_final, v2.parent_id), ("renewal final", True, v1.id))
        legacy_summary = next(s for s in db.list_versions(self.legacy) if s.id == self.ids["v1"])
        self.assertEqual(v1.created_at, legacy_summary.created_at)
        results = self.session.store.version_results(v1.id)
        self.assertEqual(results["burn_cost"]["outputs"]["headline"], {"burn_cost": 0.1})
        self.assertEqual(results["experience"]["outputs"]["frames"]["by_layer_year"]["data"][0][3],
                         1.0)
        settings = self.session.store.version_state(v1.id).settings
        self.assertEqual(settings["burn_cost"]["trend"], 0.05)
        history = self.session.store.notes_history(v1.id, "experience")
        self.assertEqual([n.markdown for n in history], ["second", "first"])
        self.assertTrue(
            (self.session.path / v1.export_dir / "manifest.json").exists()
        )

    def test_working_state_is_the_last_version_and_its_notes(self):
        self.assertEqual(self.session.state.inputs_payload(),
                         self.session.store.version_state(self._new("v4")).inputs_payload())
        self.assertIsNone(self.session.state.claims)

    def test_the_imported_history_is_undoable(self):
        session = ProjectSession.open(self.report.project_path)
        try:
            self.assertTrue(session.state.can_undo)
        finally:
            session.close()


class TestImportLegacyEdges(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_missing_database(self):
        with self.assertRaises(ProjectError):
            import_legacy_db(self.tmp / "nope.db", self.tmp / "p")

    def test_unreadable_version_is_skipped_with_a_warning(self):
        legacy = self.tmp / "wb.db"
        db.init_db(legacy)
        good = db.save_version(legacy, db.ModelSnapshot(CLAIMS, None, None, []), "good")
        bad = db.save_version(legacy, db.ModelSnapshot(None, None, None, []), "bad")
        conn = sqlite3.connect(legacy)
        conn.execute("UPDATE pricing_versions SET inputs_blob = ? WHERE id = ?", (b"{oops", bad))
        conn.commit()
        conn.close()
        report = import_legacy_db(legacy, self.tmp / "p")
        self.assertEqual(list(report.versions), [good])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("bad", report.warnings[0])

    def test_empty_database_gives_an_empty_project(self):
        legacy = self.tmp / "wb.db"
        db.init_db(legacy)
        report = import_legacy_db(legacy, self.tmp / "p")
        self.assertEqual((report.versions, report.warnings), ({}, []))

    def test_the_legacy_file_is_left_untouched(self):
        """Import reads a private copy: the user's old database keeps its bytes and mtime,
        even when it lacks tables the current legacy schema has (the copy gains them)."""
        folder = self.tmp / "old"
        folder.mkdir()
        legacy = folder / "workbench.db"
        _legacy_db(legacy)
        conn = sqlite3.connect(legacy)
        conn.execute("DROP TABLE pricing_view_state")  # an older file, from before that table
        conn.commit()
        conn.close()
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
        report = import_legacy_db(legacy, self.tmp / "p")
        self.assertEqual(len(report.versions), 4)
        after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
        self.assertEqual(after, before)  # same files (no -wal/-journal left), same bytes, mtime
        conn = sqlite3.connect(f"file:{legacy}?mode=ro", uri=True)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        conn.close()
        self.assertNotIn("pricing_view_state", tables)

    def test_a_temp_copy_that_cannot_be_deleted_does_not_fail_the_import(self):
        """Review: on Windows the private copy may still be held open (a scanner) when the
        import deletes it; the project is already created, so that must not be an error."""
        import tempfile
        from unittest import mock

        legacy = self.tmp / "wb.db"
        _legacy_db(legacy)
        real = tempfile.TemporaryDirectory._rmtree

        def held_open(cls, name, ignore_errors=False, **kwargs):
            if not ignore_errors:
                raise PermissionError(32, "The process cannot access the file", name)
            return real(name, ignore_errors=True, **kwargs)

        with mock.patch.object(tempfile.TemporaryDirectory, "_rmtree", classmethod(held_open)):
            report = import_legacy_db(legacy, self.tmp / "p")
        self.assertEqual(len(report.versions), 4)
        self.assertTrue(report.project_path.is_dir())

    def test_cli(self):
        legacy = self.tmp / "wb.db"
        _legacy_db(legacy)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["import-legacy", str(legacy), str(self.tmp / "cli"), "--name", "X"])
        self.assertEqual(code, 0)
        self.assertIn("Imported 4 legacy version(s)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
