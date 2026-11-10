import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db import init_db


class TestInitDb(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_creates_expected_tables(self):
        init_db(self.path)

        conn = sqlite3.connect(self.path)
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()

        self.assertEqual(
            names,
            {
                "pricing_versions",
                "pricing_results_by_layer_year",
                "pricing_results_exposures_by_year",
                "pricing_edit_log",
                "pricing_model_runs",
                "pricing_chart_cache",
                "pricing_view_state",
                "pricing_notes",
            },
        )

    def test_foreign_keys_enabled_on_connection(self):
        from app.db import _connect

        init_db(self.path)
        with _connect(self.path) as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_deleting_a_version_with_children_nulls_their_parent_id_not_errors(self):
        from app.db import _connect

        init_db(self.path)
        with _connect(self.path) as conn:
            conn.execute(
                "INSERT INTO pricing_versions (id, label, is_final, created_at, updated_at, pyre_version, inputs_blob) "
                "VALUES (1, 'parent', 0, '2026-01-01', '2026-01-01', '0.0.1', x'00')"
            )
            conn.execute(
                "INSERT INTO pricing_versions (id, label, parent_id, is_final, created_at, updated_at, pyre_version, inputs_blob) "
                "VALUES (2, 'child', 1, 0, '2026-01-01', '2026-01-01', '0.0.1', x'00')"
            )
            conn.execute("DELETE FROM pricing_versions WHERE id = 1")
            conn.commit()
            remaining = conn.execute("SELECT id, parent_id FROM pricing_versions").fetchall()

        self.assertEqual(remaining, [(2, None)])


class TestSaveLoadVersion(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_round_trips_a_full_snapshot(self):
        from datetime import date

        from pyre import (
            Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData,
            Exposure, ExposureMetaData, Exposures, ExposureValues,
            RIContractMetadata, RILayer,
        )
        from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType
        from app.db import ModelSnapshot, load_version, save_version

        claims = Claims([Claim(
            ClaimsMetaData(claim_id="C1", currency="USD", contract_limit=1_000_000.0, loss_date=date(2022, 1, 1)),
            ClaimDevelopmentHistory(development_months=[12], cumulative_dev_paid=[1000.0], cumulative_dev_incurred=[2000.0]),
        )])
        exposures = Exposures([Exposure(
            ExposureMetaData(exposure_id="E1", exposure_name="E1", exposure_period_start=date(2022, 1, 1), exposure_period_end=date(2022, 12, 31), currency="USD"),
            ExposureValues(exposure_value=500_000.0, attachment_point=0.0, limit=500_000.0),
        )])
        metadata = RIContractMetadata(
            contract_id="C-0001", contract_description="Test", cedent_name="Acme",
            trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
            indexation_margin=0.0, inception_date=date(2022, 1, 1), expiration_date=date(2022, 12, 31),
            fx_rates={"USD": 1.0},
        )
        layer = RILayer(
            layer_id=1, layer_name="L1", layer_type=ContractType.EXCESS_OF_LOSS,
            occurrence_attachment=100_000.0, occurrence_limit=200_000.0,
            aggregate_attachment=0.0, aggregate_limit=0.0, subject_lines_of_business=[],
            subject_lob_exposure_amounts=[], full_subject_premium=0.0, written_line=1.0,
            signed_line=1.0, number_of_reinstatements=0, reinstatement_cost={},
        )
        snapshot = ModelSnapshot(claims=claims, exposures=exposures, contract_metadata=metadata, layers=[layer])

        version_id = save_version(self.path, snapshot, label="v1")
        loaded_snapshot, by_layer_year, exposures_by_year = load_version(self.path, version_id)

        self.assertEqual(loaded_snapshot.contract_metadata.contract_id, "C-0001")
        self.assertEqual(loaded_snapshot.layers[0].occurrence_limit, 200_000.0)
        self.assertEqual(loaded_snapshot.claims.claims[0].claims_meta_data.claim_id, "C1")
        self.assertEqual(by_layer_year, [])
        self.assertEqual(exposures_by_year, [])

    def test_round_trips_an_empty_draft(self):
        from app.db import ModelSnapshot, load_version, save_version

        snapshot = ModelSnapshot(claims=None, exposures=None, contract_metadata=None, layers=[])
        version_id = save_version(self.path, snapshot, label="draft")
        loaded_snapshot, by_layer_year, exposures_by_year = load_version(self.path, version_id)

        self.assertIsNone(loaded_snapshot.claims)
        self.assertIsNone(loaded_snapshot.contract_metadata)
        self.assertEqual(loaded_snapshot.layers, [])
        self.assertEqual(by_layer_year, [])

    def test_save_results_then_load_returns_the_rows(self):
        from app.db import ModelSnapshot, load_version, save_results, save_version

        version_id = save_version(self.path, ModelSnapshot(None, None, None, []), label="v1")
        by_layer_year = [{
            "layer_id": 1, "layer_name": "L1", "modelling_year": 2022, "ceded_paid": 0.0,
            "ceded_incurred": 150000.0, "claim_count": 1, "earned_premium": 1_000_000.0, "loss_ratio": 0.15,
        }]
        exposures_by_year = [{"modelling_year": 2022, "written": 1_000_000.0, "earned": 1_000_000.0}]
        save_results(self.path, version_id, by_layer_year, exposures_by_year)

        _, loaded_by_layer_year, loaded_exposures_by_year = load_version(self.path, version_id)

        self.assertEqual(loaded_by_layer_year, by_layer_year)
        self.assertEqual(loaded_exposures_by_year, exposures_by_year)

    def test_load_raises_named_error_on_incompatible_blob(self):
        from app.db import IncompatibleSnapshotError, _connect, load_version

        with _connect(self.path) as conn:
            conn.execute(
                "INSERT INTO pricing_versions (id, label, is_final, created_at, updated_at, pyre_version, inputs_blob) "
                "VALUES (1, 'bad', 0, '2026-01-01', '2026-01-01', '0.0.0-does-not-exist', x'ffff')"
            )
            conn.commit()

        with self.assertRaises(IncompatibleSnapshotError) as ctx:
            load_version(self.path, 1)
        self.assertEqual(ctx.exception.stored_pyre_version, "0.0.0-does-not-exist")


class TestListVersionsAndSetFinal(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_lists_versions_without_touching_the_blob(self):
        from app.db import ModelSnapshot, list_versions, save_version

        save_version(self.path, ModelSnapshot(None, None, None, []), label="a")
        save_version(self.path, ModelSnapshot(None, None, None, []), label="b")

        summaries = list_versions(self.path)

        self.assertEqual({s.label for s in summaries}, {"a", "b"})
        self.assertFalse(summaries[0].has_results)

    def test_final_only_filters_to_final_versions_and_coexist_is_allowed(self):
        from app.db import ModelSnapshot, list_versions, save_version, set_final

        id_a = save_version(self.path, ModelSnapshot(None, None, None, []), label="a")
        id_b = save_version(self.path, ModelSnapshot(None, None, None, []), label="b")
        set_final(self.path, id_a, True)
        set_final(self.path, id_b, True)

        self.assertEqual(len(list_versions(self.path, final_only=True)), 2)
        self.assertEqual(len(list_versions(self.path)), 2)

    def test_final_only_returns_empty_list_when_none_are_final(self):
        from app.db import ModelSnapshot, list_versions, save_version

        save_version(self.path, ModelSnapshot(None, None, None, []), label="a")

        self.assertEqual(list_versions(self.path, final_only=True), [])


class TestCopyVersion(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_copy_produces_an_independent_version_pointing_at_its_parent(self):
        from pyre import Claims
        from app.db import ModelSnapshot, copy_version, list_versions, load_version, save_version

        original_id = save_version(self.path, ModelSnapshot(Claims([]), None, None, []), label="original")
        copy_id = copy_version(self.path, original_id, new_label="copy")

        self.assertNotEqual(copy_id, original_id)
        summaries = {s.id: s for s in list_versions(self.path)}
        self.assertEqual(summaries[copy_id].parent_id, original_id)
        self.assertEqual(summaries[copy_id].label, "copy")

    def test_copying_a_draft_with_no_results_succeeds(self):
        from app.db import ModelSnapshot, copy_version, load_version, save_version

        original_id = save_version(self.path, ModelSnapshot(None, None, None, []), label="draft")
        copy_id = copy_version(self.path, original_id, new_label="draft copy")

        _, by_layer_year, exposures_by_year = load_version(self.path, copy_id)
        self.assertEqual(by_layer_year, [])
        self.assertEqual(exposures_by_year, [])


class TestDeleteVersion(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_delete_removes_the_version_and_cascades_its_results(self):
        from app.db import ModelSnapshot, _connect, delete_version, save_results, save_version

        version_id = save_version(self.path, ModelSnapshot(None, None, None, []), label="v1")
        save_results(
            self.path, version_id,
            [{"layer_id": 1, "layer_name": "L", "modelling_year": 2022, "ceded_paid": 0.0,
              "ceded_incurred": 0.0, "claim_count": 0, "earned_premium": 0.0, "loss_ratio": None}],
            [],
        )

        delete_version(self.path, version_id)

        with _connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pricing_versions").fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM pricing_results_by_layer_year").fetchone()[0], 0
            )

    def test_deleting_a_version_with_children_orphans_rather_than_blocks(self):
        from app.db import ModelSnapshot, copy_version, delete_version, list_versions, save_version

        parent_id = save_version(self.path, ModelSnapshot(None, None, None, []), label="parent")
        child_id = copy_version(self.path, parent_id, new_label="child")

        delete_version(self.path, parent_id)  # must not raise

        remaining = {s.id: s for s in list_versions(self.path)}
        self.assertEqual(remaining[child_id].parent_id, None)


class TestDiffVersions(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _layer(self, layer_id, occurrence_limit):
        from pyre import RILayer
        from pyre.treaty import ContractType
        return RILayer(
            layer_id=layer_id, layer_name="L", layer_type=ContractType.EXCESS_OF_LOSS,
            occurrence_attachment=100_000.0, occurrence_limit=occurrence_limit,
            aggregate_attachment=0.0, aggregate_limit=0.0, subject_lines_of_business=[],
            subject_lob_exposure_amounts=[], full_subject_premium=0.0, written_line=1.0,
            signed_line=1.0, number_of_reinstatements=0, reinstatement_cost={},
        )

    def test_detects_a_changed_layer_field_and_a_changed_result(self):
        from app.db import ModelSnapshot, diff_versions, save_results, save_version

        id_old = save_version(self.path, ModelSnapshot(None, None, None, [self._layer(1, 200_000.0)]), label="old")
        id_new = save_version(self.path, ModelSnapshot(None, None, None, [self._layer(1, 300_000.0)]), label="new")
        save_results(self.path, id_old,
            [{"layer_id": 1, "layer_name": "L", "modelling_year": 2022, "ceded_paid": 0.0,
              "ceded_incurred": 100.0, "claim_count": 1, "earned_premium": 1000.0, "loss_ratio": 0.1}], [])
        save_results(self.path, id_new,
            [{"layer_id": 1, "layer_name": "L", "modelling_year": 2022, "ceded_paid": 0.0,
              "ceded_incurred": 150.0, "claim_count": 1, "earned_premium": 1000.0, "loss_ratio": 0.15}], [])

        diff = diff_versions(self.path, id_old, id_new)

        self.assertIn(
            ("occurrence_limit", 200_000.0, 300_000.0),
            [(c.field, c.old_value, c.new_value) for c in diff.layer_changes],
        )
        self.assertEqual(len(diff.results_changes), 1)
        self.assertEqual(diff.results_changes[0].ceded_incurred_old, 100.0)
        self.assertEqual(diff.results_changes[0].ceded_incurred_new, 150.0)

    def test_no_overlap_returns_empty_diff_lists_not_an_error(self):
        from app.db import ModelSnapshot, diff_versions, save_version

        id_old = save_version(self.path, ModelSnapshot(None, None, None, [self._layer(1, 200_000.0)]), label="old")
        id_new = save_version(self.path, ModelSnapshot(None, None, None, [self._layer(2, 300_000.0)]), label="new")

        diff = diff_versions(self.path, id_old, id_new)

        self.assertEqual(diff.layer_changes, [])
        self.assertEqual(diff.results_changes, [])
        self.assertEqual(diff.claims_count_old, 0)

    def test_added_and_removed_layers_are_reported_not_silently_dropped(self):
        # The renewal workflow the version tree exists for: copy a version and
        # add a whole new layer. layer_id-intersection diffing alone makes
        # this look like "nothing changed" -- layers_added/layers_removed
        # must surface it instead.
        from app.db import ModelSnapshot, diff_versions, save_version

        id_old = save_version(
            self.path, ModelSnapshot(None, None, None, [self._layer(1, 200_000.0)]), label="old"
        )
        id_new = save_version(
            self.path,
            ModelSnapshot(None, None, None, [self._layer(1, 200_000.0), self._layer(2, 300_000.0)]),
            label="new",
        )

        diff = diff_versions(self.path, id_old, id_new)

        self.assertEqual(diff.layers_added, [2])
        self.assertEqual(diff.layers_removed, [])
        self.assertEqual(diff.layer_changes, [])  # layer 1 itself is unchanged

    def test_removed_layer_is_reported(self):
        from app.db import ModelSnapshot, diff_versions, save_version

        id_old = save_version(
            self.path,
            ModelSnapshot(None, None, None, [self._layer(1, 200_000.0), self._layer(2, 300_000.0)]),
            label="old",
        )
        id_new = save_version(
            self.path, ModelSnapshot(None, None, None, [self._layer(1, 200_000.0)]), label="new"
        )

        diff = diff_versions(self.path, id_old, id_new)

        self.assertEqual(diff.layers_added, [])
        self.assertEqual(diff.layers_removed, [2])


class TestJsonSnapshots(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _insert_blob(self, blob: bytes) -> None:
        from app.db import _connect

        with _connect(self.path) as conn:
            conn.execute(
                "INSERT INTO pricing_versions (id, label, is_final, created_at, updated_at, pyre_version, inputs_blob) "
                "VALUES (1, 'x', 0, '2026-01-01', '2026-01-01', '0.0.1', ?)",
                (blob,),
            )
            conn.commit()

    def test_json_round_trip_edge_fields(self):
        from datetime import date

        from pyre import (
            Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData,
            Exposure, ExposureMetaData, Exposures, ExposureValues,
            RIContractMetadata, RILayer,
        )
        from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType
        from app.db import ModelSnapshot, load_version, save_version

        claims = Claims([Claim(
            ClaimsMetaData(claim_id="C1", currency="USD", contract_limit=1_000_000.0,
                           loss_date=date(2022, 3, 4), line_of_business=None),
            ClaimDevelopmentHistory(development_months=[12, 24], cumulative_dev_paid=[1.0, 2.0],
                                    cumulative_dev_incurred=[3.0, 4.0]),
        )])
        exposures = Exposures([Exposure(
            ExposureMetaData(exposure_id="E1", exposure_name="E1", exposure_period_start=date(2022, 1, 1),
                             exposure_period_end=date(2022, 12, 31), currency="USD"),
            ExposureValues(exposure_value=500_000.0, attachment_point=0.0, limit=500_000.0),
        )])
        metadata = RIContractMetadata(
            contract_id="C-0001", contract_description="Test", cedent_name="Acme",
            trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
            indexation_margin=0.0, inception_date=date(2022, 1, 1), expiration_date=date(2022, 12, 31),
            fx_rates={"USD": 1.0},
        )
        layer = RILayer(
            layer_id=1, layer_name="L1", layer_type=ContractType.EXCESS_OF_LOSS,
            occurrence_attachment=100_000.0, occurrence_limit=200_000.0,
            aggregate_attachment=0.0, aggregate_limit=0.0, subject_lines_of_business=["A"],
            subject_lob_exposure_amounts=[1.0], full_subject_premium=0.0, written_line=1.0,
            signed_line=1.0, number_of_reinstatements=2, reinstatement_cost={1: 1.0, 2: 0.5},
            sum_insured=None,
        )
        snapshot = ModelSnapshot(claims, exposures, metadata, [layer])

        vid = save_version(self.path, snapshot, label="v")
        loaded, _, _ = load_version(self.path, vid)

        self.assertEqual(loaded.layers[0], layer)
        self.assertEqual(loaded.layers[0].reinstatement_cost, {1: 1.0, 2: 0.5})
        self.assertIsNone(loaded.layers[0].sum_insured)
        self.assertEqual(loaded.contract_metadata, metadata)
        self.assertEqual(loaded.contract_metadata.inception_date, date(2022, 1, 1))
        self.assertIs(loaded.contract_metadata.trigger_basis, ClaimTriggerBasis.LOD)
        self.assertEqual(loaded.layers[0].layer_type, ContractType.EXCESS_OF_LOSS)
        self.assertEqual(loaded.claims.to_dict(), claims.to_dict())
        self.assertIsNone(loaded.claims.claims[0].claims_meta_data.line_of_business)
        self.assertEqual(loaded.claims.claims[0].claims_meta_data.loss_date, date(2022, 3, 4))
        self.assertEqual(loaded.exposures.to_dict(), exposures.to_dict())

    def test_empty_snapshot_round_trip(self):
        from app.db import ModelSnapshot, _snapshot_from_json, _snapshot_to_json

        out = _snapshot_from_json(_snapshot_to_json(ModelSnapshot(None, None, None, [])))
        self.assertIsNone(out.claims)
        self.assertIsNone(out.exposures)
        self.assertIsNone(out.contract_metadata)
        self.assertEqual(out.layers, [])

    def test_old_pickle_blob_incompatible(self):
        import pickle

        from app.db import IncompatibleSnapshotError, load_version

        self._insert_blob(pickle.dumps({"a": 1}))
        with self.assertRaises(IncompatibleSnapshotError):
            load_version(self.path, 1)

    def test_unknown_schema_incompatible(self):
        import json

        from app.db import IncompatibleSnapshotError, load_version

        for payload in ({"schema": 2, "claims": None}, {"claims": None}, [1, 2], "str"):
            with self.subTest(payload=payload):
                from app.db import _connect

                with _connect(self.path) as conn:
                    conn.execute("DELETE FROM pricing_versions")
                    conn.commit()
                self._insert_blob(json.dumps(payload).encode())
                with self.assertRaises(IncompatibleSnapshotError):
                    load_version(self.path, 1)

    def test_corrupt_payload_incompatible(self):
        import json

        from app.db import IncompatibleSnapshotError, load_version

        blob = json.dumps({"schema": 1, "claims": {"claims": "nope"}, "exposures": None,
                           "contract_metadata": None, "layers": []}).encode()
        self._insert_blob(blob)
        with self.assertRaises(IncompatibleSnapshotError):
            load_version(self.path, 1)

    def test_deeply_nested_blob_incompatible(self):
        # json.loads raises RecursionError (not ValueError) on pathological nesting.
        from app.db import IncompatibleSnapshotError, load_version

        self._insert_blob(b"[" * 200_000 + b"]" * 200_000)
        with self.assertRaises(IncompatibleSnapshotError):
            load_version(self.path, 1)

    def test_blob_is_json(self):
        import json

        from app.db import SNAPSHOT_SCHEMA, ModelSnapshot, _connect, save_version

        save_version(self.path, ModelSnapshot(None, None, None, []), label="v")
        with _connect(self.path) as conn:
            blob = conn.execute("SELECT inputs_blob FROM pricing_versions").fetchone()[0]
        self.assertEqual(SNAPSHOT_SCHEMA, 1)
        self.assertEqual(
            json.loads(blob.decode("utf-8")),
            {"schema": 1, "claims": None, "exposures": None, "contract_metadata": None, "layers": []},
        )
        self.assertEqual(blob, b'{"claims":null,"contract_metadata":null,"exposures":null,"layers":[],"schema":1}')

    def test_encoder_rejects_non_json_values_clearly(self):
        from datetime import date

        from app.db import _json_default

        with self.assertRaises(TypeError):
            _json_default(date(2022, 1, 1))




def _audit_snapshot(incurred: float = 2000.0):
    from datetime import date

    from app.db import ModelSnapshot
    from pyre import Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData

    claims = Claims([Claim(
        ClaimsMetaData(claim_id="C1", currency="USD", contract_limit=1_000_000.0, loss_date=date(2022, 1, 1)),
        ClaimDevelopmentHistory(development_months=[12], cumulative_dev_paid=[1000.0], cumulative_dev_incurred=[incurred]),
    )])
    return ModelSnapshot(claims=claims, exposures=None, contract_metadata=None, layers=[])


def _records():
    from app.audit import EditRecord

    return [
        EditRecord("claims", "C1|12", "cumulative_incurred", 2000.0, 2500.0, "2026-11-07T10:00:00+00:00", "alice"),
        EditRecord("claims", "C1|12", "loss_date", "2022-01-01", "2022-01-05", "2026-11-07T10:01:00+00:00", "alice"),
        EditRecord("layers", "1", "occurrence_limit", 200000.0, None, "2026-11-07T10:02:00+00:00", "bob"),
    ]


class TestEditAudit(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self._tmpdir.name) / "test.db"
        init_db(self.path)

    def tearDown(self):
        self._tmpdir.cleanup()

    def _incurred(self, snapshot):
        return snapshot.claims.claims[0].uncapped_claim_development_history.cumulative_dev_incurred

    def test_save_load_original_and_log(self):
        from app.db import edit_log_for, load_original, load_version, save_version

        recs = _records()
        vid = save_version(
            self.path, _audit_snapshot(2500.0), "v1",
            original=_audit_snapshot(2000.0), edit_log=recs,
        )
        original = load_original(self.path, vid)
        working, _, _ = load_version(self.path, vid)
        self.assertNotEqual(self._incurred(original), self._incurred(working))
        self.assertEqual(self._incurred(original), [2000.0])
        self.assertEqual(self._incurred(working), [2500.0])
        self.assertEqual(edit_log_for(self.path, vid), recs)

    def test_no_original_means_original_equals_inputs(self):
        from app.db import _connect, load_original, save_version

        vid = save_version(self.path, _audit_snapshot(), "v1")
        with _connect(self.path) as conn:
            orig_blob, inputs_blob = conn.execute(
                "SELECT original_inputs_blob, inputs_blob FROM pricing_versions WHERE id = ?", (vid,)
            ).fetchone()
        self.assertEqual(orig_blob, inputs_blob)
        self.assertEqual(self._incurred(load_original(self.path, vid)), [2000.0])

    def test_copy_version_copies_original_and_log(self):
        from app.db import copy_version, edit_log_for, load_original, save_version

        recs = _records()
        vid = save_version(
            self.path, _audit_snapshot(2500.0), "v1",
            original=_audit_snapshot(2000.0), edit_log=recs,
        )
        new_id = copy_version(self.path, vid, "copy")
        self.assertEqual(edit_log_for(self.path, new_id), recs)
        self.assertEqual(
            load_original(self.path, new_id).claims.to_dict(),
            load_original(self.path, vid).claims.to_dict(),
        )
        self.assertEqual(self._incurred(load_original(self.path, new_id)), [2000.0])

    def test_copy_version_failure_leaves_no_copied_row(self):
        from unittest import mock

        from app import db
        from app.db import _connect, copy_version, save_version

        vid = save_version(
            self.path, _audit_snapshot(2500.0), "v1",
            original=_audit_snapshot(2000.0), edit_log=_records(),
        )
        with mock.patch.object(
            db.EditRecord, "to_row", side_effect=RuntimeError("boom")
        ), self.assertRaises(RuntimeError):
            copy_version(self.path, vid, "copy")
        with _connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pricing_versions").fetchone()[0], 1)

    def test_delete_cascades_only_own_log(self):
        from app.db import delete_version, edit_log_for, save_version

        recs = _records()
        v1 = save_version(self.path, _audit_snapshot(), "v1", edit_log=recs)
        v2 = save_version(self.path, _audit_snapshot(), "v2", edit_log=recs[:1])
        delete_version(self.path, v1)
        self.assertEqual(edit_log_for(self.path, v1), [])
        self.assertEqual(edit_log_for(self.path, v2), recs[:1])

    def test_init_db_upgrades_old_schema(self):
        from app.db import _SCHEMA, _connect, _snapshot_to_json, load_original

        old_path = Path(self._tmpdir.name) / "old.db"
        old_schema = _SCHEMA.replace(",\n    original_inputs_blob BLOB", "")
        old_schema = old_schema[: old_schema.index("CREATE TABLE IF NOT EXISTS pricing_edit_log")]
        self.assertNotIn("original_inputs_blob", old_schema)
        conn = sqlite3.connect(old_path)
        conn.executescript(old_schema)
        conn.execute(
            "INSERT INTO pricing_versions (id, label, is_final, created_at, updated_at, pyre_version, inputs_blob) "
            "VALUES (1, 'old', 0, '2026-01-01', '2026-01-01', '0.0.1', ?)",
            (_snapshot_to_json(_audit_snapshot()),),
        )
        conn.commit()
        conn.close()

        init_db(old_path)
        init_db(old_path)  # idempotent
        with _connect(old_path) as c:
            cols = [r[1] for r in c.execute("PRAGMA table_info(pricing_versions)")]
            self.assertEqual(cols.count("original_inputs_blob"), 1)
        self.assertEqual(self._incurred(load_original(old_path, 1)), [2000.0])

    def test_init_db_idempotent_on_new_db(self):
        init_db(self.path)
        init_db(self.path)

    def test_edit_counts(self):
        from app.db import edit_counts, save_version

        v1 = save_version(self.path, _audit_snapshot(), "v1", edit_log=_records())
        v2 = save_version(self.path, _audit_snapshot(), "v2")
        self.assertEqual(edit_counts(self.path), {v1: 3, v2: 0})

    def test_failed_log_insert_persists_nothing(self):
        from app.audit import EditRecord
        from app.db import _connect, save_version

        bad = EditRecord("claims", "C1|12", "status", object(), 1, "2026-11-07T10:00:00+00:00", "alice")
        with self.assertRaises((TypeError, ValueError)):
            save_version(self.path, _audit_snapshot(), "v1", edit_log=[bad])
        with _connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pricing_versions").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pricing_edit_log").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
