"""Import a legacy ``data/workbench.db`` (``app.db``) into a new project (spec section 3.4).

Each legacy version, oldest first, becomes datasets + events + a project version, so the
user keeps their history:

1. Baseline. A version copied/edited from an already-imported parent whose originals and
   edit log it extends starts with ``restore_version`` of that parent; any other version
   starts from its own originals (``load_dataset`` where they differ from the current ones,
   after a reset when earlier edits are still in effect).
2. Its edit log is replayed as ``set`` / ``add_layer`` / ``remove_layer`` events, keeping
   each edit's original time and user.
3. Anything the log does not explain (e.g. contract changes, which the legacy workbench did
   not log) is reconciled against the version's saved inputs with further edits stamped
   ``legacy import``; model settings become ``setting`` events.
4. ``save_version`` with the legacy label, final flag, parent, saved model runs (cached
   experience-rating rows when no run was saved) and every note revision.

The imported version's replayed inputs equal the legacy saved inputs; any version that
cannot be read or reproduced is reported in ``MigrationReport.warnings``. Saved chart data
and widget view settings are not imported (charts are redrawn from the results).

The legacy file is never written to: it is copied (with any ``-wal`` / ``-shm`` /
``-journal`` beside it) into a temporary folder, and the copy is brought up to the current
legacy schema and read.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from app import db
from app.audit import (
    ADDED_FIELD,
    CLAIMS_EDITABLE,
    EXPOSURES_EDITABLE,
    LAYERS_EDITABLE,
    REMOVED_FIELD,
    EditRecord,
    _normalise_current,
    to_jsonable,
)
from app.frames import claims_to_frame, exposures_to_frame
from app.models_service import DEFAULT_SETTINGS, experience_output
from app.notes import NoteRecord
from app.project.session import EditRejected, ProjectSession, _payload
from app.project.store import ProjectError, sha256_json
from app.service import PricingResults
from pyre import RILayer

MIGRATION_USER = "legacy import"
_FAILED = (EditRejected, KeyError, ValueError, TypeError, IndexError, ProjectError)


@dataclass
class MigrationReport:
    project_path: Path
    versions: dict[int, int] = field(default_factory=dict)  # legacy id -> project version id
    warnings: list[str] = field(default_factory=list)


def import_legacy_db(
    path: Path | str, project_dir: Path | str, *, name: Optional[str] = None
) -> MigrationReport:
    """Create the project ``project_dir`` from the legacy database at ``path``."""
    source = Path(path)
    if not source.is_file():
        raise ProjectError(f"{source} does not exist")
    # The copy is only scratch: failing to delete it (on Windows a scanner or indexer may
    # still hold the just-closed file) must not turn a finished import -- the project
    # already exists -- into an error that a retry then refuses ("already exists").
    with tempfile.TemporaryDirectory(prefix="freyja-legacy-", ignore_cleanup_errors=True) as tmp:
        return _import_copy(_private_copy(source, Path(tmp)), project_dir, name)


# SQLite keeps uncommitted or not yet checkpointed changes beside the database file.
_SIDE_FILES = ("-wal", "-shm", "-journal")


def _private_copy(source: Path, folder: Path) -> Path:
    """A copy of the legacy database (and its side files) that only this import uses."""
    copy = folder / source.name
    try:
        shutil.copyfile(source, copy)
        for suffix in _SIDE_FILES:
            side = source.with_name(source.name + suffix)
            if side.is_file():
                shutil.copyfile(side, copy.with_name(copy.name + suffix))
    except OSError as exc:
        raise ProjectError(f"{source} cannot be read ({exc})") from exc
    return copy


def _import_copy(path: Path, project_dir: Path | str, name: Optional[str]) -> MigrationReport:
    db.init_db(path)  # an older legacy file gains any missing tables/columns (the copy only)
    summaries = sorted(db.list_versions(path), key=lambda s: s.id)
    session = ProjectSession.create(project_dir, name)
    report = MigrationReport(project_path=session.path)
    seen: dict[int, tuple[bytes, list[dict]]] = {}
    try:
        for summary in summaries:
            _migrate_version(session, path, summary, report, seen)
        if report.versions:
            latest = max(report.versions.values())
            for key, note in sorted(session.store.notes(latest).items()):
                with session.stamped(note.edited_at, note.edited_by):
                    session.save_note(key, note.markdown)
    finally:
        session.close()
    return report


def _migrate_version(
    session: ProjectSession,
    path: Path,
    summary: db.VersionSummary,
    report: MigrationReport,
    seen: dict[int, tuple[bytes, list[dict]]],
) -> None:
    vid = summary.id
    try:
        snapshot, by_layer_year, exposures_by_year = db.load_version(path, vid)
        original = db.load_original(path, vid)
    except db.IncompatibleSnapshotError as exc:
        report.warnings.append(f"Legacy version {vid} ({summary.label!r}) was skipped: {exc}")
        return
    log = db.edit_log_for(path, vid)
    runs = db.load_model_runs(path, vid)
    with db._connect(path) as conn:
        notes = db._note_rows(conn, vid)
    original_key = db._snapshot_to_json(original)
    log_rows = [rec.to_row() for rec in log]
    stamp = (summary.created_at, MIGRATION_USER)

    parent_new = report.versions.get(summary.parent_id) if summary.parent_id else None
    parent = seen.get(summary.parent_id) if summary.parent_id else None
    start = 0
    if (
        parent_new is not None
        and parent is not None
        and parent[0] == original_key
        and log_rows[: len(parent[1])] == parent[1]
    ):
        with session.stamped(*stamp):
            session.restore_version(parent_new)
        start = len(parent[1])
    else:
        with session.stamped(*stamp):
            _baseline(session, original, vid)

    for rec in log[start:]:
        with session.stamped(rec.edited_at, rec.edited_by):
            try:
                _apply_record(session, rec)
            except _FAILED as exc:
                report.warnings.append(
                    f"Legacy version {vid}: edit {rec.entity} {rec.record_key} {rec.field} "
                    f"could not be replayed ({exc}); the saved inputs are used instead."
                )
    with session.stamped(*stamp):
        _reconcile(session, snapshot, vid, report)
        for key, run in sorted(runs.items()):
            baseline = {**DEFAULT_SETTINGS.get(key, dict)(), **session.state.settings.get(key, {})}
            session.update_settings(key, run["settings"], baseline)

    expected = json.loads(db._snapshot_to_json(snapshot))
    if session.state.inputs_payload() != expected:
        report.warnings.append(
            f"Legacy version {vid} ({summary.label!r}): the imported inputs differ from the "
            "saved ones."
        )
    results: dict[str, dict[str, Any]] = {k: dict(v) for k, v in runs.items()}
    if "experience" not in results and by_layer_year:
        output = experience_output(
            PricingResults(pd.DataFrame(by_layer_year), pd.DataFrame(exposures_by_year))
        )
        results["experience"] = {"settings": {}, "outputs": output.to_dict()}
    new_id = session.save_version(
        summary.label,
        parent_id=parent_new,
        is_final=summary.is_final,
        results=results,
        notes=[NoteRecord(n.section_key, n.markdown, n.edited_at, n.edited_by) for n in notes],
        created_at=summary.created_at,
    )
    report.versions[vid] = new_id
    seen[vid] = (original_key, log_rows)
    if session.last_export_error:
        report.warnings.append(session.last_export_error)


def _baseline(session: ProjectSession, original: db.ModelSnapshot, vid: int) -> None:
    """Make the version's originals the active ones with no edits in effect."""
    targets: dict[str, Any] = {
        "claims": original.claims,
        "exposures": original.exposures,
        "contract": original.contract_metadata,
        "layers": list(original.layers),
    }
    state = session.state
    unloadable = any(
        targets[entity] is None or (entity == "layers" and not targets[entity])
        for entity in state.datasets
    )
    if state.active or unloadable:
        session.reset_to_empty(f"legacy import: start of version {vid}")
    loads = []
    for entity, data in targets.items():
        if data is None or (entity == "layers" and not data):
            continue
        current = session.state.datasets.get(entity)
        if current is not None and current.sha256 == sha256_json(_payload(entity, data)):
            continue
        loads.append((entity, data, f"legacy version {vid}: original {entity}"))
    if loads:
        session.load_many(loads)


def _apply_record(session: ProjectSession, rec: EditRecord) -> None:
    if rec.entity in ("claims", "exposures"):
        session.set_cell(rec.entity, session.row_of(rec.entity, rec.record_key), rec.field,
                         rec.new_value)
    elif rec.entity == "layers":
        if rec.field == ADDED_FIELD:
            session.add_layer(RILayer.from_dict(rec.new_value), as_edit=True)
        elif rec.field == REMOVED_FIELD:
            session.remove_layer(int(rec.record_key), as_edit=True)
        else:
            session.set_layer_field(int(rec.record_key), rec.field, rec.new_value)
    else:
        raise EditRejected(f"unknown entity {rec.entity!r}")


def _norm(column: str, value: Any) -> Any:
    return to_jsonable(_normalise_current(column, value))


def _same_rows(entity: str, a: pd.DataFrame, b: pd.DataFrame) -> bool:
    keys = ["claim_id", "development_month"] if entity == "claims" else ["exposure_id"]
    if len(a) != len(b):
        return False
    return bool((a[keys].astype(str).values == b[keys].astype(str).values).all())


def _reconcile_frame(session: ProjectSession, entity: str, target: Any, vid: int) -> None:
    to_frame = claims_to_frame if entity == "claims" else exposures_to_frame
    want = to_frame(target)
    editable = CLAIMS_EDITABLE if entity == "claims" else EXPOSURES_EDITABLE

    def frame() -> Optional[pd.DataFrame]:
        return session.state.claims_frame if entity == "claims" else session.state.exposures_frame

    current = frame()
    if current is None or not _same_rows(entity, current, want):
        session.load(entity, target, f"legacy version {vid}: saved {entity}")
        return
    try:
        for column in sorted(editable):
            target_values = [_norm(column, v) for v in want[column]]
            for _ in range(len(want)):
                have = frame()
                assert have is not None
                diff = next(
                    (i for i, v in enumerate(have[column]) if _norm(column, v) != target_values[i]),
                    None,
                )
                if diff is None:
                    break
                session.set_cell(entity, diff, column, want[column].iloc[diff])
    except _FAILED:
        session.load(entity, target, f"legacy version {vid}: saved {entity}")
        return
    current_obj = session.state.claims if entity == "claims" else session.state.exposures
    if current_obj is None or sha256_json(current_obj.to_dict()) != sha256_json(target.to_dict()):
        session.load(entity, target, f"legacy version {vid}: saved {entity}")


def _reconcile_layers(session: ProjectSession, layers: list[RILayer], vid: int) -> None:
    want = {layer.layer_id: layer for layer in layers}
    try:
        for layer in list(session.state.layers):
            if layer.layer_id not in want:
                session.remove_layer(layer.layer_id, as_edit=True)
        have_ids = {layer.layer_id for layer in session.state.layers}
        for layer in layers:
            if layer.layer_id not in have_ids:
                session.add_layer(layer, as_edit=True)
        for layer in layers:
            target = json.loads(json.dumps(to_jsonable(layer.to_dict())))
            current = next(lyr for lyr in session.state.layers if lyr.layer_id == layer.layer_id)
            have = json.loads(json.dumps(to_jsonable(current.to_dict())))
            for fld in sorted(LAYERS_EDITABLE):
                if have.get(fld) != target.get(fld):
                    session.set_layer_field(layer.layer_id, fld, target[fld])
    except _FAILED:
        pass
    current_payload = [lyr.to_dict() for lyr in session.state.layers]
    if sha256_json(current_payload) != sha256_json([lyr.to_dict() for lyr in layers]):
        session.load("layers", layers, f"legacy version {vid}: saved layers")


def _reconcile(
    session: ProjectSession, snapshot: db.ModelSnapshot, vid: int, report: MigrationReport
) -> None:
    for entity, target in (("claims", snapshot.claims), ("exposures", snapshot.exposures)):
        if target is not None:
            _reconcile_frame(session, entity, target, vid)
        elif session.state.datasets.get(entity) is not None:
            report.warnings.append(
                f"Legacy version {vid} has no {entity}; the earlier ones remain."
            )
    if snapshot.contract_metadata is not None:
        session.set_contract(snapshot.contract_metadata, source=f"legacy version {vid}: contract")
    _reconcile_layers(session, list(snapshot.layers), vid)
