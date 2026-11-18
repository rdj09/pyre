"""Whole-project export/import round trip and the CLI (app/project/bundle.py, __main__.py)."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.project.__main__ import main
from app.project.bundle import export_project, import_project, replay_summary, slugify
from app.project.session import ProjectSession
from app.project.store import LOCK_NAME, ProjectError, ProjectStore
from app.service import build_contract_metadata, build_layer, parse_claims_csv, parse_exposures_csv

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


def _busy_project(path: Path) -> ProjectSession:
    """A project exercising every event kind, versions, results and notes."""
    s = ProjectSession.create(path, "Round trip")
    s.load_many([
        ("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo"),
        ("exposures", parse_exposures_csv(DEMO / "exposures_demo.csv"), "demo"),
    ])
    s.set_contract(build_contract_metadata({
        "contract_id": "C-1", "cedent_name": "Acme", "trigger_basis": "LOD",
        "indexation_clause": "FULL_INDEXATION", "inception_date": "2023-01-01",
        "expiration_date": "2023-12-31", "fx_rates": {"USD": 1.0, "EUR": 1.1},
    }))
    s.add_layer(build_layer({"layer_id": 1, "layer_type": "EXCESS_OF_LOSS",
                             "occurrence_limit": 1e6, "reinstatement_cost": {1: 1.0}}))
    s.set_cell("claims", 0, "cumulative_paid", 1234.5)
    s.set_cell("claims", 0, "report_date", "2022-06-30")
    s.set_cell("exposures", 1, "line_of_business", "Motor ünïcode")
    s.set_layer_field(1, "occurrence_limit", 2e6)
    s.add_layer(build_layer({"layer_id": 2, "layer_type": "QUOTA_SHARE", "cession": 0.4}))
    s.save_note("experience", "first")
    v1 = s.save_version("Before review", results={
        "burn_cost": {"settings": {"layer_id": 1}, "outputs": {"headline": {"bc": 0.12}}},
    })
    s.update_settings("aggregate", {"random_seed": 7}, {"random_seed": 1})
    s.remove_layer(2)
    s.revert_cell("claims", "CLM001|12", "cumulative_paid")
    s.revert_all("exposures")
    s.undo()
    s.redo()
    s.undo()
    s.restore_version(v1)
    s.load("claims", parse_claims_csv(DEMO / "claims_demo.csv")[:2], "upload: two.csv")
    s.save_note("experience", "second")
    v2 = s.save_version("Final", results={})
    s.store.set_final(v2, True)
    s.copy_version(v1, "Copy of before review")
    return s


class TestRoundTrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.session = _busy_project(cls.tmp / "orig")
        cls.export = export_project(cls.session.store, cls.tmp / "export")
        cls.imported = import_project(cls.export, cls.tmp / "copy")

    @classmethod
    def tearDownClass(cls):
        cls.imported.close()
        cls.session.close()
        cls._tmp.cleanup()

    def test_same_replay_result(self):
        self.assertEqual(replay_summary(self.imported.replay()), replay_summary(self.session.state))
        for vid in (v.id for v in self.session.store.list_versions()):
            with self.subTest(version=vid):
                self.assertEqual(
                    self.imported.version_state(vid).inputs_payload(),
                    self.session.store.version_state(vid).inputs_payload(),
                )

    def test_same_datasets_and_sha256s(self):
        a, b = self.session.store.datasets(), self.imported.datasets()
        self.assertEqual({k: (v.entity, v.sha256, v.source) for k, v in a.items()},
                         {k: (v.entity, v.sha256, v.source) for k, v in b.items()})
        self.assertEqual({k: v.payload for k, v in a.items()}, {k: v.payload for k, v in b.items()})

    def test_same_events_versions_results_and_notes(self):
        self.assertEqual(self.session.store.events(), self.imported.events())
        strip = [{**v.to_dict(), "export_dir": None} for v in self.session.store.list_versions()]
        self.assertEqual(strip, [{**v.to_dict(), "export_dir": None}
                                 for v in self.imported.list_versions()])
        self.assertEqual(self.session.store.all_version_results(),
                         self.imported.all_version_results())
        self.assertEqual(self.session.store.all_notes(), self.imported.all_notes())
        original_meta = self.session.store.meta()
        imported_meta = self.imported.meta()
        self.assertEqual(imported_meta.pop("imported_from"), original_meta["project_id"])
        imported_meta.pop("imported_at")
        self.assertEqual(imported_meta, original_meta)

    def test_imported_project_has_version_folders_and_keeps_working(self):
        for info in self.imported.list_versions():
            self.assertTrue((self.imported.path / info.export_dir / "manifest.json").exists())
        self.assertTrue((self.imported.path / "README.txt").exists())

    def test_export_folder_is_readable_plain_json(self):
        names = sorted(p.name for p in self.export.iterdir())
        self.assertEqual(names, ["README.txt", "datasets", "events.jsonl", "manifest.json",
                                 "meta.json", "notes.jsonl", "version_results.jsonl", "versions",
                                 "versions.json"])
        manifest = json.loads((self.export / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["counts"]["events"], len(self.session.store.events()))
        dataset_file = sorted((self.export / "datasets").glob("*claims.json"))[0]
        text = dataset_file.read_text(encoding="utf-8")
        self.assertIn('\n  "entity": "claims"', text)
        events = (self.export / "events.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(events[0])["kind"], "load_dataset")
        self.assertIn("Motor ünïcode", (self.export / "events.jsonl").read_text(encoding="utf-8"))

    def test_exporting_twice_gives_identical_files_except_the_stamp(self):
        again = export_project(self.session.store, self.tmp / "export2")
        files = sorted(p.relative_to(self.export) for p in self.export.rglob("*") if p.is_file())
        self.assertEqual(files, sorted(p.relative_to(again) for p in again.rglob("*")
                                       if p.is_file()))
        for rel in files:
            if rel.name != "manifest.json" or rel.parent != Path("."):
                self.assertEqual((self.export / rel).read_text(), (again / rel).read_text(),
                                 str(rel))


class TestImportChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        session = ProjectSession.create(self.tmp / "p")
        session.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo")
        session.set_cell("claims", 0, "cumulative_paid", 1.0)
        self.export = export_project(session.store, self.tmp / "export")
        session.close()

    def test_tampered_file_is_refused(self):
        events = self.export / "events.jsonl"
        events.write_text(events.read_text().replace("1.0", "2.0"), encoding="utf-8")
        with self.assertRaisesRegex(ProjectError, "sha256"):
            import_project(self.export, self.tmp / "copy")
        self.assertFalse((self.tmp / "copy.freyja").exists())

    def test_tampered_dataset_payload_is_refused_even_with_a_fixed_manifest(self):
        path = next((self.export / "datasets").glob("*.json"))
        data = json.loads(path.read_text())
        data["payload"]["claims"][0]["claims_meta_data"]["currency"] = "EUR"
        path.write_text(json.dumps(data), encoding="utf-8")
        manifest = json.loads((self.export / "manifest.json").read_text())
        from app.project.store import sha256_text

        manifest["files_sha256"][f"datasets/{path.name}"] = sha256_text(path.read_text())
        (self.export / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ProjectError, "payload"):
            import_project(self.export, self.tmp / "copy")

    def test_not_an_export(self):
        (self.tmp / "other").mkdir()
        (self.tmp / "other" / "manifest.json").write_text('{"format": "x"}')
        with self.assertRaises(ProjectError):
            import_project(self.tmp / "other", self.tmp / "copy")

    def test_export_refuses_a_non_empty_target_and_writes_atomically(self):
        with self.assertRaises(ProjectError):
            export_project(self.tmp / "p.freyja", self.export)
        with mock.patch("app.project.bundle.os.fsync", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                export_project(self.tmp / "p.freyja", self.tmp / "broken")
        self.assertFalse((self.tmp / "broken").exists())
        self.assertEqual([p for p in self.tmp.iterdir() if p.name.startswith(".broken")], [])

    def test_slugify(self):
        self.assertEqual(slugify("Final renewal 2027 (v3)!"), "final-renewal-2027-v3")
        self.assertEqual(slugify("€€€"), "version")


class TestCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        session = ProjectSession.create(self.tmp / "cli", "CLI project")
        session.load("claims", parse_claims_csv(DEMO / "claims_demo.csv"), "demo")
        session.set_cell("claims", 0, "cumulative_paid", 1.0)
        session.save_version("v1")
        session.close()

    def _run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_info(self):
        code, out, _ = self._run("info", str(self.tmp / "cli.freyja"))
        self.assertEqual(code, 0)
        self.assertIn("CLI project", out)
        self.assertIn("1 edit(s) in effect", out)
        self.assertIn("v1", out)

    def test_export_then_import(self):
        code, out, _ = self._run("export", str(self.tmp / "cli.freyja"), str(self.tmp / "out"))
        self.assertEqual(code, 0, out)
        code, out, _ = self._run("import", str(self.tmp / "out"), str(self.tmp / "back"))
        self.assertEqual(code, 0, out)
        with ProjectStore.open(self.tmp / "back.freyja") as store, \
                ProjectStore.open(self.tmp / "cli.freyja") as orig:
            self.assertEqual(replay_summary(store.replay()), replay_summary(orig.replay()))

    def test_a_project_open_on_another_computer_needs_force(self):
        project = self.tmp / "cli.freyja"
        (project / LOCK_NAME).write_text(json.dumps(
            {"pid": 1, "host": "elsewhere", "user": "bob", "opened_at": "2026-11-17T08:05:00Z"}))
        code, _, err = self._run("info", str(project))
        self.assertEqual(code, 1)
        for text in ("elsewhere", "bob", "2026-11-17 08:05 UTC", "--force"):
            self.assertIn(text, err)
        code, _, err = self._run("export", str(project), str(self.tmp / "out"))
        self.assertEqual(code, 1)
        self.assertFalse((self.tmp / "out").exists())
        code, out, _ = self._run("info", str(project), "--force")
        self.assertEqual(code, 0)
        self.assertIn("anyway", out)  # the forced open's warning
        code, _, _ = self._run("export", str(project), str(self.tmp / "out"))
        self.assertEqual(code, 0)  # the forced open took the lock over and released it

    def test_errors_exit_non_zero(self):
        code, _, err = self._run("info", str(self.tmp / "missing"))
        self.assertEqual(code, 1)
        self.assertIn("not a Freyja project", err)


if __name__ == "__main__":
    unittest.main()
