import contextlib
import json
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence

from app.audit import EditRecord
from app.notes import NoteRecord
from pyre import Claims, Exposures, RIContractMetadata, RILayer, __about__

# The legacy (no project open) database. FREYJA_LEGACY_DB moves it (read once, at import):
# the packaged desktop app keeps it in ~/.freyja/, not in its possibly read-only install folder.
LEGACY_DB_ENV = "FREYJA_LEGACY_DB"
DB_PATH = Path(
    os.environ.get(LEGACY_DB_ENV)
    or Path(__file__).resolve().parent.parent / "data" / "workbench.db"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pricing_versions (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    parent_id INTEGER REFERENCES pricing_versions(id) ON DELETE SET NULL,
    is_final INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    pyre_version TEXT NOT NULL,
    contract_id TEXT,
    cedent_name TEXT,
    contract_description TEXT,
    inception_date TEXT,
    expiration_date TEXT,
    inputs_blob BLOB NOT NULL,
    original_inputs_blob BLOB
);

CREATE TABLE IF NOT EXISTS pricing_results_by_layer_year (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    layer_id INTEGER NOT NULL,
    layer_name TEXT NOT NULL,
    modelling_year INTEGER NOT NULL,
    ceded_paid REAL NOT NULL,
    ceded_incurred REAL NOT NULL,
    claim_count INTEGER NOT NULL,
    earned_premium REAL NOT NULL,
    loss_ratio REAL
);

CREATE TABLE IF NOT EXISTS pricing_results_exposures_by_year (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    modelling_year INTEGER NOT NULL,
    written REAL NOT NULL,
    earned REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pricing_edit_log (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    entity TEXT NOT NULL,
    record_key TEXT NOT NULL,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    edited_at TEXT NOT NULL,
    edited_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pricing_model_runs (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    model_key TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    outputs_json TEXT NOT NULL,
    ran_at TEXT NOT NULL,
    pyre_version TEXT NOT NULL,
    UNIQUE (version_id, model_key)
);

CREATE TABLE IF NOT EXISTS pricing_chart_cache (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    chart_key TEXT NOT NULL,
    data_json TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    UNIQUE (version_id, chart_key)
);

CREATE TABLE IF NOT EXISTS pricing_view_state (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    view_key TEXT NOT NULL,
    state_json TEXT NOT NULL,
    UNIQUE (version_id, view_key)
);

CREATE TABLE IF NOT EXISTS pricing_notes (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    section_key TEXT NOT NULL,
    markdown TEXT NOT NULL,
    edited_at TEXT NOT NULL,
    edited_by TEXT NOT NULL
);
"""


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(path) as conn:
        conn.executescript(_SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(pricing_versions)")}
        if "original_inputs_blob" not in columns:
            conn.execute("ALTER TABLE pricing_versions ADD COLUMN original_inputs_blob BLOB")
            conn.commit()


@contextlib.contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()


@dataclass
class ModelSnapshot:
    claims: Optional[Claims]
    exposures: Optional[Exposures]
    contract_metadata: Optional[RIContractMetadata]
    layers: list[RILayer]


SNAPSHOT_SCHEMA = 1


def _json_default(obj: Any) -> Any:
    raise TypeError(
        f"Snapshot contains a value that is not JSON-serialisable: {type(obj).__name__} {obj!r}"
    )


def _snapshot_to_json(snapshot: ModelSnapshot) -> bytes:
    """Encode a snapshot as deterministic, version-neutral UTF-8 JSON."""
    payload = {
        "schema": SNAPSHOT_SCHEMA,
        "claims": snapshot.claims.to_dict() if snapshot.claims is not None else None,
        "exposures": snapshot.exposures.to_dict() if snapshot.exposures is not None else None,
        "contract_metadata": (
            snapshot.contract_metadata.to_dict() if snapshot.contract_metadata is not None else None
        ),
        "layers": [layer.to_dict() for layer in snapshot.layers],
    }
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=_json_default
    ).encode("utf-8")


def _snapshot_from_json(blob: bytes) -> ModelSnapshot:
    """Decode a snapshot blob. Raises ValueError if it is not a valid schema-1 snapshot
    (including JSON nested too deeply to decode, which json.loads reports as RecursionError)."""
    try:
        payload = json.loads(bytes(blob).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"snapshot is not valid UTF-8 JSON: {exc}") from None
    if not isinstance(payload, dict):
        raise ValueError("snapshot top level is not an object")
    if payload.get("schema") != SNAPSHOT_SCHEMA:
        raise ValueError(f"unsupported snapshot schema {payload.get('schema')!r}")
    try:
        claims = payload["claims"]
        exposures = payload["exposures"]
        metadata = payload["contract_metadata"]
        return ModelSnapshot(
            claims=Claims.from_dict(claims) if claims is not None else None,
            exposures=Exposures.from_dict(exposures) if exposures is not None else None,
            contract_metadata=(
                RIContractMetadata.from_dict(metadata) if metadata is not None else None
            ),
            layers=[RILayer.from_dict(d) for d in payload["layers"]],
        )
    except Exception as exc:
        raise ValueError(f"corrupt snapshot payload: {exc}") from exc


@dataclass
class VersionSummary:
    id: int
    label: str
    parent_id: Optional[int]
    is_final: bool
    created_at: str
    updated_at: str
    contract_id: Optional[str]
    cedent_name: Optional[str]
    contract_description: Optional[str]
    inception_date: Optional[str]
    expiration_date: Optional[str]
    has_results: bool
    has_notes: bool = False
    models_run: list[str] = field(default_factory=list)


class IncompatibleSnapshotError(Exception):
    """Raised when a stored snapshot blob can't be decoded under the current pyre version."""

    def __init__(self, stored_pyre_version: str, current_pyre_version: str):
        self.stored_pyre_version = stored_pyre_version
        self.current_pyre_version = current_pyre_version
        super().__init__(
            f"Stored snapshot was saved with pyre {stored_pyre_version}, "
            f"which is incompatible with the currently installed pyre {current_pyre_version}."
        )


def _dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)


def _loads_or_none(text: str) -> Any:
    """Decode one stored JSON payload; a corrupt row reads as missing, never fatal."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _insert_model_runs(
    conn: sqlite3.Connection, version_id: int, runs: Mapping[str, Mapping[str, Any]]
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for model_key, run in runs.items():
        conn.execute(
            "INSERT INTO pricing_model_runs ("
            "version_id, model_key, settings_json, outputs_json, ran_at, pyre_version"
            ") VALUES (?, ?, ?, ?, ?, ?)",
            (
                version_id,
                model_key,
                _dumps(run.get("settings", {})),
                _dumps(run.get("outputs", {})),
                run.get("ran_at", now),
                __about__.__version__,
            ),
        )


def _insert_chart_cache(
    conn: sqlite3.Connection, version_id: int, charts: Mapping[str, Any], computed_at: str
) -> None:
    for chart_key, data in charts.items():
        conn.execute(
            "INSERT INTO pricing_chart_cache (version_id, chart_key, data_json, computed_at) "
            "VALUES (?, ?, ?, ?)",
            (version_id, chart_key, _dumps(data), computed_at),
        )


def _insert_view_state(
    conn: sqlite3.Connection, version_id: int, view_state: Mapping[str, Any]
) -> None:
    for view_key, value in view_state.items():
        conn.execute(
            "INSERT INTO pricing_view_state (version_id, view_key, state_json) VALUES (?, ?, ?)",
            (version_id, view_key, _dumps(value)),
        )


def _insert_notes(conn: sqlite3.Connection, version_id: int, notes: Sequence[NoteRecord]) -> None:
    start = conn.execute(
        "SELECT COALESCE(MAX(seq) + 1, 0) FROM pricing_notes WHERE version_id = ?", (version_id,)
    ).fetchone()[0]
    for seq, note in enumerate(notes, start=start):
        conn.execute(
            "INSERT INTO pricing_notes ("
            "version_id, seq, section_key, markdown, edited_at, edited_by"
            ") VALUES (?, ?, ?, ?, ?, ?)",
            (version_id, seq, note.section_key, note.markdown, note.edited_at, note.edited_by),
        )


def _touch(conn: sqlite3.Connection, version_id: int) -> None:
    conn.execute(
        "UPDATE pricing_versions SET updated_at = ? WHERE id = ?",
        (datetime.now(timezone.utc).isoformat(), version_id),
    )


def save_model_runs(
    path: Path, version_id: int, runs: Mapping[str, Mapping[str, Any]]
) -> None:
    """Replace a version's stored model runs ({model_key: {"settings", "outputs"}})."""
    with _connect(path) as conn:
        conn.execute("DELETE FROM pricing_model_runs WHERE version_id = ?", (version_id,))
        _insert_model_runs(conn, version_id, runs)
        _touch(conn, version_id)
        conn.commit()


def save_chart_cache(path: Path, version_id: int, charts: Mapping[str, Any]) -> None:
    """Replace a version's frozen chart data ({chart_key: JSON-able frame payload})."""
    with _connect(path) as conn:
        conn.execute("DELETE FROM pricing_chart_cache WHERE version_id = ?", (version_id,))
        _insert_chart_cache(conn, version_id, charts, datetime.now(timezone.utc).isoformat())
        _touch(conn, version_id)
        conn.commit()


def save_view_state(path: Path, version_id: int, view_state: Mapping[str, Any]) -> None:
    """Replace a version's saved widget/view settings ({view_key: {widget: value}})."""
    with _connect(path) as conn:
        conn.execute("DELETE FROM pricing_view_state WHERE version_id = ?", (version_id,))
        _insert_view_state(conn, version_id, view_state)
        _touch(conn, version_id)
        conn.commit()


def append_notes(path: Path, version_id: int, notes: Sequence[NoteRecord]) -> None:
    """Add note revisions to an existing version (insert-only; the latest per section wins).

    Notes are commentary, not pricing inputs, so this never creates a new version.
    """
    if not notes:
        return
    with _connect(path) as conn:
        _insert_notes(conn, version_id, notes)
        _touch(conn, version_id)
        conn.commit()


def load_model_runs(path: Path, version_id: int) -> dict[str, dict[str, Any]]:
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT model_key, settings_json, outputs_json FROM pricing_model_runs "
            "WHERE version_id = ? ORDER BY model_key",
            (version_id,),
        ).fetchall()
    runs: dict[str, dict[str, Any]] = {}
    for model_key, settings_json, outputs_json in rows:
        settings, outputs = _loads_or_none(settings_json), _loads_or_none(outputs_json)
        if isinstance(settings, dict) and isinstance(outputs, dict):
            runs[model_key] = {"settings": settings, "outputs": outputs}
    return runs


def load_chart_cache(path: Path, version_id: int) -> tuple[dict[str, Any], Optional[str]]:
    """Frozen chart payloads for a version and when they were computed (None if none)."""
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT chart_key, data_json, computed_at FROM pricing_chart_cache "
            "WHERE version_id = ? ORDER BY chart_key",
            (version_id,),
        ).fetchall()
    charts: dict[str, Any] = {}
    computed_at: Optional[str] = None
    for chart_key, data_json, at in rows:
        data = _loads_or_none(data_json)
        if data is not None:
            charts[chart_key] = data
            computed_at = at
    return charts, computed_at


def load_view_state(path: Path, version_id: int) -> dict[str, Any]:
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT view_key, state_json FROM pricing_view_state WHERE version_id = ? "
            "ORDER BY view_key",
            (version_id,),
        ).fetchall()
    view_state: dict[str, Any] = {}
    for view_key, state_json in rows:
        value = _loads_or_none(state_json)
        if value is not None:
            view_state[view_key] = value
    return view_state


def _note_rows(conn: sqlite3.Connection, version_id: int) -> list[NoteRecord]:
    rows = conn.execute(
        "SELECT section_key, markdown, edited_at, edited_by FROM pricing_notes "
        "WHERE version_id = ? ORDER BY seq",
        (version_id,),
    ).fetchall()
    return [NoteRecord(*row) for row in rows]


def load_notes(path: Path, version_id: int) -> dict[str, NoteRecord]:
    """The latest note per section for a version."""
    with _connect(path) as conn:
        return {note.section_key: note for note in _note_rows(conn, version_id)}


def notes_history(path: Path, version_id: int, section_key: str) -> list[NoteRecord]:
    """Every revision of one section's note, newest first."""
    with _connect(path) as conn:
        rows = _note_rows(conn, version_id)
    return [note for note in reversed(rows) if note.section_key == section_key]


def save_version(
    path: Path,
    snapshot: ModelSnapshot,
    label: str,
    parent_id: Optional[int] = None,
    is_final: bool = False,
    *,
    original: Optional[ModelSnapshot] = None,
    edit_log: Sequence[EditRecord] = (),
    model_runs: Optional[Mapping[str, Mapping[str, Any]]] = None,
    charts: Optional[Mapping[str, Any]] = None,
    view_state: Optional[Mapping[str, Any]] = None,
    notes: Sequence[NoteRecord] = (),
) -> int:
    """Insert a new version with its audit trail, model runs, frozen charts, view state
    and notes -- all in one transaction, so a failure persists nothing."""
    blob = _snapshot_to_json(snapshot)
    original_blob = _snapshot_to_json(original) if original is not None else blob
    now = datetime.now(timezone.utc).isoformat()
    metadata = snapshot.contract_metadata

    contract_id = metadata.contract_id if metadata is not None else None
    cedent_name = metadata.cedent_name if metadata is not None else None
    contract_description = metadata.contract_description if metadata is not None else None
    inception_date = metadata.inception_date.isoformat() if metadata is not None else None
    expiration_date = metadata.expiration_date.isoformat() if metadata is not None else None

    with _connect(path) as conn:
        cursor = conn.execute(
            "INSERT INTO pricing_versions ("
            "label, parent_id, is_final, created_at, updated_at, pyre_version, "
            "contract_id, cedent_name, contract_description, inception_date, expiration_date, "
            "inputs_blob, original_inputs_blob"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                label,
                parent_id,
                int(is_final),
                now,
                now,
                __about__.__version__,
                contract_id,
                cedent_name,
                contract_description,
                inception_date,
                expiration_date,
                blob,
                original_blob,
            ),
        )
        assert cursor.lastrowid is not None
        version_id = cursor.lastrowid
        for seq, record in enumerate(edit_log):
            row = record.to_row()
            conn.execute(
                "INSERT INTO pricing_edit_log ("
                "version_id, seq, entity, record_key, field, old_value, new_value, "
                "edited_at, edited_by"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    version_id,
                    seq,
                    row["entity"],
                    row["record_key"],
                    row["field"],
                    row["old_value"],
                    row["new_value"],
                    row["edited_at"],
                    row["edited_by"],
                ),
            )
        _insert_model_runs(conn, version_id, model_runs or {})
        _insert_chart_cache(conn, version_id, charts or {}, now)
        _insert_view_state(conn, version_id, view_state or {})
        _insert_notes(conn, version_id, notes)
        conn.commit()  # single commit: version row and child rows persist together or not at all
        return version_id


def save_results(
    path: Path,
    version_id: int,
    by_layer_year: list[dict],
    exposures_by_year: list[dict],
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(path) as conn:
        conn.execute(
            "DELETE FROM pricing_results_by_layer_year WHERE version_id = ?", (version_id,)
        )
        conn.execute(
            "DELETE FROM pricing_results_exposures_by_year WHERE version_id = ?", (version_id,)
        )
        for row in by_layer_year:
            conn.execute(
                "INSERT INTO pricing_results_by_layer_year ("
                "version_id, layer_id, layer_name, modelling_year, ceded_paid, ceded_incurred, "
                "claim_count, earned_premium, loss_ratio"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    version_id,
                    row["layer_id"],
                    row["layer_name"],
                    row["modelling_year"],
                    row["ceded_paid"],
                    row["ceded_incurred"],
                    row["claim_count"],
                    row["earned_premium"],
                    row["loss_ratio"],
                ),
            )
        for row in exposures_by_year:
            conn.execute(
                "INSERT INTO pricing_results_exposures_by_year ("
                "version_id, modelling_year, written, earned"
                ") VALUES (?, ?, ?, ?)",
                (
                    version_id,
                    row["modelling_year"],
                    row["written"],
                    row["earned"],
                ),
            )
        conn.execute(
            "UPDATE pricing_versions SET updated_at = ? WHERE id = ?", (now, version_id)
        )
        conn.commit()


def load_version(path: Path, version_id: int) -> tuple[ModelSnapshot, list[dict], list[dict]]:
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT inputs_blob, pyre_version FROM pricing_versions WHERE id = ?",
            (version_id,),
        ).fetchone()
        blob, stored_pyre_version = row

        try:
            snapshot = _snapshot_from_json(blob)
        except ValueError:
            raise IncompatibleSnapshotError(
                stored_pyre_version=stored_pyre_version,
                current_pyre_version=__about__.__version__,
            ) from None

        conn.row_factory = sqlite3.Row
        by_layer_year_rows = conn.execute(
            "SELECT layer_id, layer_name, modelling_year, ceded_paid, ceded_incurred, "
            "claim_count, earned_premium, loss_ratio "
            "FROM pricing_results_by_layer_year WHERE version_id = ? "
            "ORDER BY layer_id, modelling_year",
            (version_id,),
        ).fetchall()
        exposures_by_year_rows = conn.execute(
            "SELECT modelling_year, written, earned "
            "FROM pricing_results_exposures_by_year WHERE version_id = ? "
            "ORDER BY modelling_year",
            (version_id,),
        ).fetchall()

        by_layer_year: list[dict[str, Any]] = [dict(r) for r in by_layer_year_rows]
        exposures_by_year: list[dict[str, Any]] = [dict(r) for r in exposures_by_year_rows]

    return snapshot, by_layer_year, exposures_by_year


def load_original(path: Path, version_id: int) -> ModelSnapshot:
    """The unedited input snapshot for a version (falls back to ``inputs_blob`` for old rows)."""
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT original_inputs_blob, inputs_blob, pyre_version "
            "FROM pricing_versions WHERE id = ?",
            (version_id,),
        ).fetchone()
    original_blob, inputs_blob, stored_pyre_version = row
    blob = original_blob if original_blob is not None else inputs_blob
    try:
        return _snapshot_from_json(blob)
    except ValueError:
        raise IncompatibleSnapshotError(
            stored_pyre_version=stored_pyre_version,
            current_pyre_version=__about__.__version__,
        ) from None


def edit_log_for(path: Path, version_id: int) -> list[EditRecord]:
    with _connect(path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT entity, record_key, field, old_value, new_value, edited_at, edited_by "
            "FROM pricing_edit_log WHERE version_id = ? ORDER BY seq",
            (version_id,),
        ).fetchall()
    return [EditRecord.from_row(dict(r)) for r in rows]


def edit_counts(path: Path) -> dict[int, int]:
    """Number of logged edits per version id (versions with no edits map to 0)."""
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT v.id, COUNT(l.id) FROM pricing_versions v "
            "LEFT JOIN pricing_edit_log l ON l.version_id = v.id GROUP BY v.id"
        ).fetchall()
    return {version_id: count for version_id, count in rows}


def list_versions(path: Path, *, final_only: bool = False) -> list[VersionSummary]:
    with _connect(path) as conn:
        query = (
            "SELECT id, label, parent_id, is_final, created_at, updated_at, "
            "contract_id, cedent_name, contract_description, inception_date, expiration_date, "
            "EXISTS (SELECT 1 FROM pricing_results_by_layer_year WHERE version_id = pricing_versions.id) AS has_results "
            "FROM pricing_versions"
        )
        if final_only:
            query += " WHERE is_final = 1"
        query += " ORDER BY created_at DESC"

        rows = conn.execute(query).fetchall()
        noted = {r[0] for r in conn.execute("SELECT DISTINCT version_id FROM pricing_notes")}
        models_run: dict[int, list[str]] = {}
        for version_id, model_key in conn.execute(
            "SELECT version_id, model_key FROM pricing_model_runs ORDER BY model_key"
        ):
            models_run.setdefault(version_id, []).append(model_key)

        summaries = []
        for row in rows:
            summary = VersionSummary(
                id=row[0],
                label=row[1],
                parent_id=row[2],
                is_final=bool(row[3]),
                created_at=row[4],
                updated_at=row[5],
                contract_id=row[6],
                cedent_name=row[7],
                contract_description=row[8],
                inception_date=row[9],
                expiration_date=row[10],
                has_results=bool(row[11]),
                has_notes=row[0] in noted,
                models_run=models_run.get(row[0], []),
            )
            summaries.append(summary)

        return summaries


def set_final(path: Path, version_id: int, is_final: bool) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect(path) as conn:
        conn.execute(
            "UPDATE pricing_versions SET is_final = ?, updated_at = ? WHERE id = ?",
            (int(is_final), now, version_id),
        )
        conn.commit()


def copy_version(path: Path, version_id: int, new_label: str) -> int:
    snapshot, by_layer_year, exposures_by_year = load_version(path, version_id)

    original = load_original(path, version_id)
    log = edit_log_for(path, version_id)
    charts, _computed_at = load_chart_cache(path, version_id)
    with _connect(path) as conn:
        note_history = _note_rows(conn, version_id)

    # One transaction: version row, original snapshot, edit log, model runs, charts,
    # view state and the full note history commit together.
    new_version_id = save_version(
        path,
        snapshot,
        label=new_label,
        parent_id=version_id,
        is_final=False,
        original=original,
        edit_log=log,
        model_runs=load_model_runs(path, version_id),
        charts=charts,
        view_state=load_view_state(path, version_id),
        notes=note_history,
    )

    # If the original has results, copy them to the new version
    if by_layer_year or exposures_by_year:
        save_results(path, new_version_id, by_layer_year, exposures_by_year)

    return new_version_id


def delete_version(path: Path, version_id: int) -> None:
    with _connect(path) as conn:
        conn.execute("DELETE FROM pricing_versions WHERE id = ?", (version_id,))
        conn.commit()


@dataclass
class LayerFieldChange:
    layer_id: int
    field: str
    old_value: Any
    new_value: Any


@dataclass
class ResultsRowDiff:
    layer_id: int
    layer_name: str
    modelling_year: int
    ceded_paid_old: float
    ceded_paid_new: float
    ceded_incurred_old: float
    ceded_incurred_new: float
    loss_ratio_old: Optional[float]
    loss_ratio_new: Optional[float]


@dataclass
class ModelOutputChange:
    model_key: str
    metric: str
    old_value: Optional[float]
    new_value: Optional[float]


@dataclass
class VersionDiff:
    claims_count_old: int
    claims_count_new: int
    claims_total_incurred_old: float
    claims_total_incurred_new: float
    exposures_count_old: int
    exposures_count_new: int
    exposures_total_value_old: float
    exposures_total_value_new: float
    layer_changes: list[LayerFieldChange]
    results_changes: list[ResultsRowDiff]
    layers_added: list[int]
    layers_removed: list[int]
    notes_changed: list[str] = field(default_factory=list)
    model_output_changes: list[ModelOutputChange] = field(default_factory=list)


def _headlines(runs: dict[str, dict[str, Any]]) -> dict[tuple[str, str], Any]:
    return {
        (model_key, metric): value
        for model_key, run in runs.items()
        for metric, value in (run["outputs"].get("headline") or {}).items()
    }


def _model_output_changes(
    runs_old: dict[str, dict[str, Any]], runs_new: dict[str, dict[str, Any]]
) -> list[ModelOutputChange]:
    old, new = _headlines(runs_old), _headlines(runs_new)
    return [
        ModelOutputChange(key[0], key[1], old.get(key), new.get(key))
        for key in sorted(old.keys() | new.keys())
        if old.get(key) != new.get(key)
    ]


def _notes_changed(old: Mapping[str, str], new: Mapping[str, str]) -> list[str]:
    return sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))


def _claims_count_and_total_incurred(claims: Optional[Claims]) -> tuple[int, float]:
    if claims is None:
        return 0, 0.0
    count = len(claims.claims)
    total_incurred = sum(
        claim.capped_claim_development_history.latest_incurred for claim in claims.claims
    )
    return count, total_incurred


def _exposures_count_and_total_value(exposures: Optional[Exposures]) -> tuple[int, float]:
    if exposures is None:
        return 0, 0.0
    count = len(exposures.exposures)
    total_value = sum(exposure.exposure_values.exposure_value for exposure in exposures.exposures)
    return count, total_value


def diff_versions(path: Path, version_id_old: int, version_id_new: int) -> VersionDiff:
    snapshot_old, by_layer_year_old, _ = load_version(path, version_id_old)
    snapshot_new, by_layer_year_new, _ = load_version(path, version_id_new)
    return diff_snapshots(
        snapshot_old,
        snapshot_new,
        by_layer_year_old,
        by_layer_year_new,
        runs_old=load_model_runs(path, version_id_old),
        runs_new=load_model_runs(path, version_id_new),
        notes_old={k: n.markdown for k, n in load_notes(path, version_id_old).items()},
        notes_new={k: n.markdown for k, n in load_notes(path, version_id_new).items()},
    )


def diff_snapshots(
    snapshot_old: ModelSnapshot,
    snapshot_new: ModelSnapshot,
    by_layer_year_old: Sequence[Mapping[str, Any]],
    by_layer_year_new: Sequence[Mapping[str, Any]],
    *,
    runs_old: dict[str, dict[str, Any]],
    runs_new: dict[str, dict[str, Any]],
    notes_old: Mapping[str, str],
    notes_new: Mapping[str, str],
) -> VersionDiff:
    """The ``VersionDiff`` of two versions' inputs, cached by-layer-year rows, model runs
    (``{model_key: {"outputs": {"headline": ...}}}``) and latest notes per section."""
    claims_count_old, claims_total_incurred_old = _claims_count_and_total_incurred(
        snapshot_old.claims
    )
    claims_count_new, claims_total_incurred_new = _claims_count_and_total_incurred(
        snapshot_new.claims
    )
    exposures_count_old, exposures_total_value_old = _exposures_count_and_total_value(
        snapshot_old.exposures
    )
    exposures_count_new, exposures_total_value_new = _exposures_count_and_total_value(
        snapshot_new.exposures
    )

    layers_old = {layer.layer_id: layer for layer in snapshot_old.layers}
    layers_new = {layer.layer_id: layer for layer in snapshot_new.layers}
    layers_added = sorted(layers_new.keys() - layers_old.keys())
    layers_removed = sorted(layers_old.keys() - layers_new.keys())
    layer_changes: list[LayerFieldChange] = []
    for layer_id in sorted(layers_old.keys() & layers_new.keys()):
        layer_old = layers_old[layer_id]
        layer_new = layers_new[layer_id]
        for field_name in RILayer.field_names():
            old_value = getattr(layer_old, field_name)
            new_value = getattr(layer_new, field_name)
            if old_value != new_value:
                layer_changes.append(
                    LayerFieldChange(
                        layer_id=layer_id,
                        field=field_name,
                        old_value=old_value,
                        new_value=new_value,
                    )
                )

    results_old_by_key = {
        (row["layer_id"], row["modelling_year"]): row for row in by_layer_year_old
    }
    results_new_by_key = {
        (row["layer_id"], row["modelling_year"]): row for row in by_layer_year_new
    }
    results_changes: list[ResultsRowDiff] = []
    for key in sorted(results_old_by_key.keys() & results_new_by_key.keys()):
        row_old = results_old_by_key[key]
        row_new = results_new_by_key[key]
        layer_id, modelling_year = key
        results_changes.append(
            ResultsRowDiff(
                layer_id=layer_id,
                layer_name=row_new["layer_name"],
                modelling_year=modelling_year,
                ceded_paid_old=row_old["ceded_paid"],
                ceded_paid_new=row_new["ceded_paid"],
                ceded_incurred_old=row_old["ceded_incurred"],
                ceded_incurred_new=row_new["ceded_incurred"],
                loss_ratio_old=row_old["loss_ratio"],
                loss_ratio_new=row_new["loss_ratio"],
            )
        )

    return VersionDiff(
        claims_count_old=claims_count_old,
        claims_count_new=claims_count_new,
        claims_total_incurred_old=claims_total_incurred_old,
        claims_total_incurred_new=claims_total_incurred_new,
        exposures_count_old=exposures_count_old,
        exposures_count_new=exposures_count_new,
        exposures_total_value_old=exposures_total_value_old,
        exposures_total_value_new=exposures_total_value_new,
        layer_changes=layer_changes,
        results_changes=results_changes,
        layers_added=layers_added,
        layers_removed=layers_removed,
        notes_changed=_notes_changed(notes_old, notes_new),
        model_output_changes=_model_output_changes(runs_old, runs_new),
    )
