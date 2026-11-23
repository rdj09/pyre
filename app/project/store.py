"""Project folder + ``project.db`` data access (spec sections 3.1 and 3.2). Panel-free.

A project is a folder ``<name>.freyja/`` holding ``project.db`` (SQLite, the source of
truth), ``README.txt``, ``project.lock`` while open, ``versions/`` (human-readable version
exports, see ``app.project.bundle``) and ``cache/`` (derived, deletable).

``project.db``: ``journal_mode=WAL``, ``foreign_keys=ON``, ``PRAGMA user_version=1``. Every
structured value is JSON *text* (checked with ``json_valid``), never a BLOB or pickle.
``datasets``, ``edit_events`` and ``notes`` are append-only: ``BEFORE UPDATE/DELETE``
triggers abort, and so does a ``BEFORE INSERT`` trigger for a key already taken (an
``INSERT OR REPLACE`` would otherwise rewrite a row in place). Each write is one
transaction committed before the call returns.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import socket
import sqlite3
import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, TypeVar

import pandas as pd

from app.audit import to_jsonable
from app.notes import NoteRecord
from app.project import events as ev
from app.project.events import Dataset, Event, MaterialCache, ReplayState
from pyre import __about__

SCHEMA_VERSION = 1
PROJECT_SUFFIX = ".freyja"
DB_NAME = "project.db"
LOCK_NAME = "project.lock"
README_NAME = "README.txt"
VERSIONS_DIR = "versions"
CACHE_DIR = "cache"

_APPEND_ONLY = ("datasets", "edit_events", "notes")
# ``version_results.outputs_json`` of a model whose result was still being simulated when the
# version was saved; replaced by the result (same ``inputs_hash``) once it is final.
PENDING_OUTPUTS: dict[str, Any] = {"pending": True}
_KIND_LIST = ", ".join(f"'{k}'" for k in sorted(ev.KINDS))
_ENTITY_LIST = ", ".join(f"'{k}'" for k in ev.EVENT_ENTITIES)

SCHEMA_SQL = f"""
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY,
    entity TEXT NOT NULL CHECK (entity IN ('claims', 'exposures', 'contract', 'layers')),
    sha256 TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    source TEXT NOT NULL,
    loaded_at TEXT NOT NULL,
    loaded_by TEXT NOT NULL
);
CREATE TABLE versions (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    parent_id INTEGER REFERENCES versions(id),
    is_final INTEGER NOT NULL DEFAULT 0 CHECK (is_final IN (0, 1)),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    event_cursor INTEGER NOT NULL,
    pyre_version TEXT NOT NULL,
    export_dir TEXT
);
CREATE TABLE edit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ({_KIND_LIST})),
    entity TEXT CHECK (entity IS NULL OR entity IN ({_ENTITY_LIST})),
    record_key TEXT,
    field TEXT,
    old_value TEXT CHECK (old_value IS NULL OR json_valid(old_value)),
    new_value TEXT CHECK (new_value IS NULL OR json_valid(new_value)),
    target_seq INTEGER,
    dataset_id INTEGER REFERENCES datasets(id),
    version_id INTEGER REFERENCES versions(id)
);
CREATE TABLE notes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER REFERENCES versions(id),
    section_key TEXT NOT NULL,
    markdown TEXT NOT NULL,
    edited_at TEXT NOT NULL,
    edited_by TEXT NOT NULL
);
CREATE TABLE version_results (
    version_id INTEGER NOT NULL REFERENCES versions(id),
    model_key TEXT NOT NULL,
    settings_json TEXT NOT NULL CHECK (json_valid(settings_json)),
    outputs_json TEXT NOT NULL CHECK (json_valid(outputs_json)),
    inputs_hash TEXT NOT NULL,
    ran_at TEXT NOT NULL,
    pyre_version TEXT NOT NULL,
    PRIMARY KEY (version_id, model_key)
);
CREATE INDEX datasets_sha ON datasets(entity, sha256);
CREATE INDEX notes_version ON notes(version_id, section_key);
""" + "".join(
    f"""
CREATE TRIGGER {table}_no_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;
CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;
"""
    for table in _APPEND_ONLY
)

# ``INSERT OR REPLACE`` deletes the row it conflicts with *without* firing delete triggers
# (SQLite fires them for REPLACE only under ``PRAGMA recursive_triggers``), so the triggers
# above alone let any SQLite tool rewrite an original, an event or a note in place. These
# refuse an insert whose key is taken, for every connection. ``IF NOT EXISTS``: they are
# also added when a project created without them is opened.
_KEYS = {"datasets": "id", "edit_events": "seq", "notes": "seq"}
NO_REPLACE_SQL = "".join(
    f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_replace BEFORE INSERT ON {table}
WHEN EXISTS (SELECT 1 FROM {table} WHERE {_KEYS[table]} = NEW.{_KEYS[table]})
BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;
"""
    for table in _APPEND_ONLY
)


_T = TypeVar("_T")


class ProjectError(Exception):
    """A project folder that cannot be created/opened, or a store operation that failed."""


class ProjectLockedElsewhere(ProjectError):  # noqa: N818 - reads as a state
    """``project.lock`` says another computer has the project open.

    Freyja cannot tell whether a process on another computer is still running, so such a
    lock is never taken over silently: open with ``force=True`` to take it over."""

    def __init__(self, folder: Path, host: str, user: str, opened_at: str):
        self.folder, self.host, self.user, self.opened_at = folder, host, user, opened_at
        super().__init__(
            f"{folder.name} is open on {host} (by {user}, since {_when(opened_at)}): its "
            f"{LOCK_NAME} says so, and Freyja cannot check another computer. Changes from two "
            "computers at once can conflict. Close it there first, or open it anyway if you "
            "are sure it is not in use there."
        )


def _when(stamp: str) -> str:
    """An ISO time stamp as e.g. ``2026-11-18 09:30 UTC`` (as given if it is not one)."""
    try:
        moment = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return stamp or "an unknown time"
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
        return moment.strftime("%Y-%m-%d %H:%M UTC")
    return moment.strftime("%Y-%m-%d %H:%M")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # pragma: no cover - no login name (some containers)
        return "unknown"


def canonical_json(value: Any) -> str:
    """The one JSON text form used for storage and hashing (compact, sorted keys, UTF-8)."""
    return json.dumps(
        to_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    )


def pretty_json(value: Any) -> str:
    """Human-readable JSON for files the user reads: UTF-8, indent 2, sorted keys."""
    return json.dumps(
        to_jsonable(value), indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
    ) + "\n"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def _enc(value: Any) -> Optional[str]:
    return None if value is None else canonical_json(value)


def _dec(text: Optional[str]) -> Any:
    return None if text is None else json.loads(text)


def normalise_path(path: Path | str) -> Path:
    """A project path always ends in ``.freyja``."""
    p = Path(path).expanduser()
    return p if p.suffix == PROJECT_SUFFIX else p.with_name(p.name + PROJECT_SUFFIX)


README_TEXT = """\
This folder is a Freyja pricing project. It belongs to you: everything in it is plain
SQLite or plain UTF-8 JSON/text, readable without Freyja.

project.db
    The source of truth: an SQLite database (open it with any SQLite tool, e.g. the
    sqlite3 command or "DB Browser for SQLite"). Every structured value in it is JSON text.
    Tables:
      meta             project name, id, who created it and when, schema version.
      datasets         the ORIGINAL claims, exposures, contract and layers exactly as they
                       were loaded (pyre to_dict() JSON, with a sha256 of that JSON text).
                       Never changed or deleted.
      edit_events      every change you made, in order: cell edits, added/removed layers,
                       newly loaded data, model-setting changes, reverts, undo, redo and
                       version restores. Never changed or deleted - an undo is a new event.
                       The current data = the active originals + the active edits.
      versions         saved versions: a label and the last event they include
                       (event_cursor).
      version_results  the model results saved with each version (outputs_json
                       {"pending": true}: still being simulated when the version was
                       saved; filled in once the simulation of those inputs finishes).
      notes            every revision of the pricing notes (version_id empty = working
                       notes). Never changed or deleted.
project.lock
    Present while the project is open (who has it open, process id and computer, since
    when). Freyja will not open a project whose lock names another computer unless you
    choose "Open anyway". Safe to delete if Freyja is not running anywhere.
versions/
    One folder per saved version, e.g. versions/0003-final-renewal/, with pretty JSON:
      manifest.json         what the version is, pyre/schema versions, model seeds and the
                            sha256 of every input and of the files fixed when it was saved.
      inputs.json           the inputs the version prices (claims, exposures, contract,
                            layers).
      original_inputs.json  the untouched originals those inputs were edited from.
      edits.jsonl           the edits in effect, one JSON object per line.
      settings.json         the model assumptions.
      notes.json            the latest note per section.
      results.json          the saved model results (a model still being simulated when
                            the version was saved is marked "pending" until it finishes).
      report.html, report.xlsx  the pricing report, once every result is final.
      results_manifest.json the sha256 of results.json and the reports, whether the
                            results are final or pending, and the inputs they belong to.
cache/
    Derived calculation results. Safe to delete at any time; Freyja rebuilds it.

To copy a project as plain files, run:  python -m app.project export <project> <folder>
and to rebuild a project from such a folder:  python -m app.project import <folder> <new project>
"""


@dataclass(frozen=True)
class VersionInfo:
    id: int
    label: str
    parent_id: Optional[int]
    is_final: bool
    created_at: str
    created_by: str
    event_cursor: int
    pyre_version: str
    export_dir: Optional[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "parent_id": self.parent_id,
            "is_final": self.is_final,
            "created_at": self.created_at,
            "created_by": self.created_by,
            "event_cursor": self.event_cursor,
            "pyre_version": self.pyre_version,
            "export_dir": self.export_dir,
        }


# Paths of stores open in this process, so a second open of the same folder warns too.
_OPEN_HERE: dict[str, int] = {}
_OPEN_LOCK = threading.Lock()


def pid_alive(pid: int) -> bool:
    """Whether process ``pid`` is running on this machine."""
    if os.name == "nt":  # os.kill(pid, 0) there sends CTRL_C_EVENT, it does not probe
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - someone else's live process
        return True
    except OSError:  # pragma: no cover
        return False
    return True


def _windows_pid_alive(pid: int) -> bool:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        return bool(error == 5)  # ERROR_ACCESS_DENIED: someone else's live process
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


class ProjectStore:
    """An open project folder. Use ``ProjectStore.create`` / ``ProjectStore.open``."""

    def __init__(self, path: Path, conn: sqlite3.Connection, lock_warning: Optional[str]):
        self.path = path
        self._conn = conn
        self._lock = threading.RLock()
        self.lock_warning = lock_warning
        self._datasets: dict[int, Dataset] = {}
        self._events: list[Event] = []
        self.cache = MaterialCache()
        self._closed = False

    # -- lifecycle ---------------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        return self.path / DB_NAME

    @property
    def versions_dir(self) -> Path:
        return self.path / VERSIONS_DIR

    @property
    def cache_dir(self) -> Path:
        return self.path / CACHE_DIR

    @classmethod
    def create(
        cls,
        path: Path | str,
        name: Optional[str] = None,
        *,
        meta: Optional[Mapping[str, str]] = None,
    ) -> ProjectStore:
        """Create a new project folder (``.freyja`` is appended if missing) and open it.

        ``meta`` overrides/extends the generated meta rows (used by import).
        """
        folder = normalise_path(path)
        if folder.exists() and any(folder.iterdir()):
            raise ProjectError(f"{folder} already exists and is not empty")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / VERSIONS_DIR).mkdir(exist_ok=True)
        (folder / CACHE_DIR).mkdir(exist_ok=True)
        (folder / README_NAME).write_text(README_TEXT, encoding="utf-8")
        rows = {
            "schema_version": str(SCHEMA_VERSION),
            "project_id": str(uuid.uuid4()),
            "name": name or folder.name[: -len(PROJECT_SUFFIX)],
            "created_at": now(),
            "created_by": current_user(),
            "pyre_version_created": __about__.__version__,
        }
        rows.update(meta or {})
        conn = cls._connect(folder / DB_NAME)
        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in _split_sql(SCHEMA_SQL + NO_REPLACE_SQL):
                conn.execute(statement)
            conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", sorted(rows.items()))
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            conn.close()
            raise
        return cls._finish_open(folder, conn)

    @classmethod
    def open(cls, path: Path | str, *, force: bool = False) -> ProjectStore:
        """Open a project folder.

        ``ProjectLockedElsewhere`` (before anything is written) if its ``project.lock``
        names another computer; ``force=True`` opens it anyway, takes the lock over and
        sets ``lock_warning``. A lock of this computer is handled as before: a live owner
        keeps it (with a warning), a dead one's is taken over silently."""
        folder = Path(path).expanduser()
        if not (folder / DB_NAME).exists():
            alt = normalise_path(folder)
            if (alt / DB_NAME).exists():
                folder = alt
            else:
                raise ProjectError(f"{folder} is not a Freyja project (no {DB_NAME})")
        elsewhere = locked_elsewhere(folder)
        if elsewhere is not None and not force:
            raise elsewhere
        conn = cls._connect(folder / DB_NAME)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            conn.close()
            raise ProjectError(
                f"{folder} has project schema {version}; this Freyja reads schema "
                f"{SCHEMA_VERSION}"
            )
        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in _split_sql(NO_REPLACE_SQL):
                conn.execute(statement)
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            conn.close()
            raise ProjectError(f"{folder}: cannot open {DB_NAME} for writing ({exc})") from exc
        (folder / VERSIONS_DIR).mkdir(exist_ok=True)
        (folder / CACHE_DIR).mkdir(exist_ok=True)
        return cls._finish_open(folder, conn, force=force)

    @staticmethod
    def _connect(db: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(db, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @classmethod
    def _finish_open(
        cls, folder: Path, conn: sqlite3.Connection, *, force: bool = False
    ) -> ProjectStore:
        try:
            warning = _take_lock(folder, force=force)
        except ProjectError:
            conn.close()
            raise
        store = cls(folder.resolve(), conn, warning)
        with _OPEN_LOCK:
            key = str(store.path)
            _OPEN_HERE[key] = _OPEN_HERE.get(key, 0) + 1
        store._refresh()
        return store

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._lock:
            self._conn.close()
        with _OPEN_LOCK:
            key = str(self.path)
            _OPEN_HERE[key] = _OPEN_HERE.get(key, 1) - 1
            last_here = _OPEN_HERE[key] <= 0
            if last_here:
                _OPEN_HERE.pop(key, None)
        if last_here:
            _release_lock(self.path)

    def __enter__(self) -> ProjectStore:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- reads -------------------------------------------------------------------------

    def _refresh(self) -> None:
        """Read rows appended since the last read (tables are append-only)."""
        with self._lock:
            last_ds = max(self._datasets, default=0)
            for row in self._conn.execute(
                "SELECT id, entity, sha256, payload, source, loaded_at, loaded_by "
                "FROM datasets WHERE id > ? ORDER BY id",
                (last_ds,),
            ):
                self._datasets[row[0]] = Dataset(
                    id=row[0], entity=row[1], sha256=row[2], payload=json.loads(row[3]),
                    source=row[4], loaded_at=row[5], loaded_by=row[6],
                )
            last_seq = self._events[-1].seq if self._events else 0
            for row in self._conn.execute(
                "SELECT seq, ts, user, kind, entity, record_key, field, old_value, new_value, "
                "target_seq, dataset_id, version_id FROM edit_events WHERE seq > ? ORDER BY seq",
                (last_seq,),
            ):
                self._events.append(
                    Event(
                        seq=row[0], ts=row[1], user=row[2], kind=row[3], entity=row[4],
                        record_key=row[5], field=row[6], old_value=_dec(row[7]),
                        new_value=_dec(row[8]), target_seq=row[9], dataset_id=row[10],
                        version_id=row[11],
                    )
                )

    def meta(self) -> dict[str, str]:
        with self._lock:
            return dict(self._conn.execute("SELECT key, value FROM meta").fetchall())

    @property
    def name(self) -> str:
        return self.meta().get("name", self.path.name)

    @property
    def project_id(self) -> str:
        return self.meta()["project_id"]

    def datasets(self) -> dict[int, Dataset]:
        self._refresh()
        return dict(self._datasets)

    def events(self) -> list[Event]:
        self._refresh()
        return list(self._events)

    def last_seq(self) -> int:
        self._refresh()
        return self._events[-1].seq if self._events else 0

    def replay(self, upto: Optional[int] = None) -> ReplayState:
        """Current state (or the state after event ``upto``)."""
        events = self.events()
        if upto is not None:
            events = [e for e in events if e.seq <= upto]
        return ev.replay(self.datasets(), events, cache=self.cache)

    # -- writes ------------------------------------------------------------------------

    def _write(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        """Run ``fn(conn)`` in one IMMEDIATE transaction; committed before returning."""
        if self._closed:
            raise ProjectError("the project is closed")
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn(self._conn)
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")
        self._refresh()
        return result

    def find_dataset(self, entity: str, sha256: str) -> Optional[Dataset]:
        self._refresh()
        return next(
            (d for d in self._datasets.values() if d.entity == entity and d.sha256 == sha256),
            None,
        )

    def insert_dataset(
        self,
        entity: str,
        payload: Any,
        source: str,
        *,
        loaded_at: Optional[str] = None,
        loaded_by: Optional[str] = None,
        dataset_id: Optional[int] = None,
    ) -> Dataset:
        """Store an original (deduplicated by entity + sha256); no event is appended."""
        return self._write(
            lambda conn: self._insert_dataset(
                conn, entity, payload, source, loaded_at, loaded_by, dataset_id
            )
        )

    def _insert_dataset(
        self,
        conn: sqlite3.Connection,
        entity: str,
        payload: Any,
        source: str,
        loaded_at: Optional[str],
        loaded_by: Optional[str],
        dataset_id: Optional[int],
    ) -> Dataset:
        if entity not in ev.DATA_ENTITIES:
            raise ProjectError(f"unknown dataset entity {entity!r}")
        text = canonical_json(payload)
        digest = sha256_text(text)
        if dataset_id is None:
            row = conn.execute(
                "SELECT id FROM datasets WHERE entity = ? AND sha256 = ? ORDER BY id LIMIT 1",
                (entity, digest),
            ).fetchone()
            if row is not None:
                return self._datasets.get(row[0]) or Dataset(
                    row[0], entity, json.loads(text), digest
                )
        cursor = conn.execute(
            "INSERT INTO datasets (id, entity, sha256, payload, source, loaded_at, loaded_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (dataset_id, entity, digest, text, source, loaded_at or now(),
             loaded_by or current_user()),
        )
        assert cursor.lastrowid is not None
        return Dataset(
            cursor.lastrowid, entity, json.loads(text), digest, source,
            loaded_at or "", loaded_by or "",
        )

    def append_events(self, drafts: Sequence[Event]) -> list[Event]:
        """Append events in one transaction. A draft's ``seq`` is kept when > 0 (it must be
        the next free one), otherwise assigned; blank ``ts``/``user`` are stamped now."""
        return self._write(lambda conn: self._append(conn, drafts))

    def append_event(self, draft: Event) -> Event:
        return self.append_events([draft])[0]

    def _append(self, conn: sqlite3.Connection, drafts: Sequence[Event]) -> list[Event]:
        out = []
        last = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM edit_events").fetchone()[0]
        for draft in drafts:
            if draft.kind not in ev.KINDS:
                raise ProjectError(f"unknown event kind {draft.kind!r}")
            seq = draft.seq if draft.seq > 0 else last + 1
            if seq <= last:
                raise ProjectError(f"event seq {seq} is not after the last event ({last})")
            e = replace(draft, seq=seq, ts=draft.ts or now(), user=draft.user or current_user())
            conn.execute(
                "INSERT INTO edit_events (seq, ts, user, kind, entity, record_key, field, "
                "old_value, new_value, target_seq, dataset_id, version_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (e.seq, e.ts, e.user, e.kind, e.entity, e.record_key, e.field,
                 _enc(e.old_value), _enc(e.new_value), e.target_seq, e.dataset_id,
                 e.version_id),
            )
            out.append(e)
            last = seq
        return out

    def load_dataset(
        self, entity: str, payload: Any, source: str, *, user: Optional[str] = None
    ) -> tuple[Dataset, Event]:
        """Store an original and make it active (``load_dataset`` event), atomically."""

        previous = self.replay().datasets.get(entity)

        def run(conn: sqlite3.Connection) -> tuple[Dataset, Event]:
            ds = self._insert_dataset(conn, entity, payload, source, None, user, None)
            draft = Event(
                seq=0, kind="load_dataset", entity=entity, dataset_id=ds.id, user=user or "",
                old_value=None if previous is None else {"dataset_id": previous.id},
                new_value={"dataset_id": ds.id, "source": source, "sha256": ds.sha256},
            )
            return ds, self._append(conn, [draft])[0]

        return self._write(run)

    def commit(
        self,
        new_datasets: Sequence[tuple[str, Any, str]],
        drafts: Sequence[Event],
    ) -> tuple[list[Dataset], list[Event]]:
        """Insert datasets (``(entity, payload, source)``) and events in one transaction.

        A draft whose ``dataset_id`` is negative refers to ``new_datasets[-dataset_id - 1]``.
        """

        def run(conn: sqlite3.Connection) -> tuple[list[Dataset], list[Event]]:
            stored = [
                self._insert_dataset(conn, entity, payload, source, None, None, None)
                for entity, payload, source in new_datasets
            ]
            fixed = [
                replace(d, dataset_id=stored[-d.dataset_id - 1].id)
                if d.dataset_id is not None and d.dataset_id < 0
                else d
                for d in drafts
            ]
            return stored, self._append(conn, fixed)

        return self._write(run)

    def import_rows(
        self,
        datasets: Sequence[Mapping[str, Any]],
        versions: Sequence[Mapping[str, Any]],
        events: Sequence[Event],
        results: Sequence[Mapping[str, Any]],
        notes: Sequence[Mapping[str, Any]],
    ) -> None:
        """Insert exported rows with their original ids/seqs, in one transaction (import)."""

        def run(conn: sqlite3.Connection) -> None:
            for d in sorted(datasets, key=lambda d: d["id"]):
                self._insert_dataset(
                    conn, d["entity"], d["payload"], d["source"], d["loaded_at"],
                    d["loaded_by"], d["id"],
                )
            for v in sorted(versions, key=lambda v: v["id"]):
                conn.execute(
                    "INSERT INTO versions (id, label, parent_id, is_final, created_at, "
                    "created_by, event_cursor, pyre_version, export_dir) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (v["id"], v["label"], v["parent_id"], int(bool(v["is_final"])),
                     v["created_at"], v["created_by"], v["event_cursor"], v["pyre_version"],
                     v.get("export_dir")),
                )
            self._append(conn, sorted(events, key=lambda e: e.seq))
            for r in results:
                self._insert_results(conn, r["version_id"], {r["model_key"]: r})
            for n in sorted(notes, key=lambda n: n["seq"]):
                conn.execute(
                    "INSERT INTO notes (seq, version_id, section_key, markdown, edited_at, "
                    "edited_by) VALUES (?, ?, ?, ?, ?, ?)",
                    (n["seq"], n["version_id"], n["section_key"], n["markdown"],
                     n["edited_at"], n["edited_by"]),
                )

        self._write(run)

    # -- versions ----------------------------------------------------------------------

    def _version_row(self, row: Sequence[Any]) -> VersionInfo:
        return VersionInfo(
            id=row[0], label=row[1], parent_id=row[2], is_final=bool(row[3]),
            created_at=row[4], created_by=row[5], event_cursor=row[6], pyre_version=row[7],
            export_dir=row[8],
        )

    _VERSION_COLUMNS = (
        "id, label, parent_id, is_final, created_at, created_by, event_cursor, "
        "pyre_version, export_dir"
    )

    def list_versions(self) -> list[VersionInfo]:
        """Every version, newest first."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._VERSION_COLUMNS} FROM versions ORDER BY id DESC"
            ).fetchall()
        return [self._version_row(r) for r in rows]

    def version(self, version_id: int) -> VersionInfo:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._VERSION_COLUMNS} FROM versions WHERE id = ?", (version_id,)
            ).fetchone()
        if row is None:
            raise ProjectError(f"version {version_id} does not exist")
        return self._version_row(row)

    def save_version(
        self,
        label: str,
        *,
        event_cursor: Optional[int] = None,
        parent_id: Optional[int] = None,
        is_final: bool = False,
        results: Optional[Mapping[str, Mapping[str, Any]]] = None,
        pending: Optional[Mapping[str, Mapping[str, Any]]] = None,
        notes: Sequence[NoteRecord] = (),
        created_at: Optional[str] = None,
        created_by: Optional[str] = None,
        pyre_version: Optional[str] = None,
        version_id: Optional[int] = None,
    ) -> int:
        """Insert a version row (cursor defaults to the last event), its results
        (``{model_key: {settings, outputs, inputs_hash?, ran_at?, pyre_version?}}``), a
        pending row per model still being simulated (``pending``: ``{model_key: {settings,
        inputs_hash}}``, see ``attach_results``) and its notes, in one transaction. Returns
        the version id. No export folder is written
        (``app.project.bundle.write_version_export`` does that)."""

        def run(conn: sqlite3.Connection) -> int:
            cursor_seq = event_cursor
            if cursor_seq is None:
                cursor_seq = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM edit_events"
                ).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO versions (id, label, parent_id, is_final, created_at, created_by, "
                "event_cursor, pyre_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (version_id, label, parent_id, int(is_final), created_at or now(),
                 created_by or current_user(), cursor_seq,
                 pyre_version or __about__.__version__),
            )
            assert cur.lastrowid is not None
            vid = cur.lastrowid
            self._insert_results(conn, vid, results or {})
            self._insert_results(conn, vid, {
                key: {**row, "outputs": PENDING_OUTPUTS} for key, row in (pending or {}).items()
            })
            self._insert_notes(conn, vid, notes)
            return vid

        return self._write(run)

    @staticmethod
    def _insert_results(
        conn: sqlite3.Connection, version_id: int, results: Mapping[str, Mapping[str, Any]]
    ) -> None:
        for model_key, run in sorted(results.items()):
            conn.execute(
                "INSERT INTO version_results (version_id, model_key, settings_json, "
                "outputs_json, inputs_hash, ran_at, pyre_version) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (version_id, model_key, canonical_json(run.get("settings", {})),
                 canonical_json(run.get("outputs", {})), run.get("inputs_hash", ""),
                 run.get("ran_at") or now(), run.get("pyre_version") or __about__.__version__),
            )

    @staticmethod
    def _insert_notes(
        conn: sqlite3.Connection, version_id: Optional[int], notes: Iterable[NoteRecord]
    ) -> list[int]:
        seqs = []
        for note in notes:
            cur = conn.execute(
                "INSERT INTO notes (version_id, section_key, markdown, edited_at, edited_by) "
                "VALUES (?, ?, ?, ?, ?)",
                (version_id, note.section_key, note.markdown, note.edited_at, note.edited_by),
            )
            seqs.append(int(cur.lastrowid or 0))
        return seqs

    def copy_version(self, version_id: int, label: str) -> int:
        """A new version with the same cursor, results (pending ones stay pending: they are
        attached to every version waiting for the same inputs) and notes; ``parent_id`` =
        source."""
        source = self.version(version_id)
        return self.save_version(
            label,
            event_cursor=source.event_cursor,
            parent_id=version_id,
            results=self.version_results(version_id),
            pending=self.pending_results().get(version_id, {}),
            notes=list(self.notes(version_id).values()),
        )

    def set_final(self, version_id: int, is_final: bool) -> None:
        self.version(version_id)
        self._write(
            lambda conn: conn.execute(
                "UPDATE versions SET is_final = ? WHERE id = ?", (int(is_final), version_id)
            )
        )

    def set_export_dir(self, version_id: int, export_dir: Optional[str]) -> None:
        self._write(
            lambda conn: conn.execute(
                "UPDATE versions SET export_dir = ? WHERE id = ?", (export_dir, version_id)
            )
        )

    def version_results(self, version_id: int) -> dict[str, dict[str, Any]]:
        """The version's final results (``{model_key: {settings, outputs, inputs_hash,
        ran_at, pyre_version}}``); pending ones are in ``pending_results``."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT model_key, settings_json, outputs_json, inputs_hash, ran_at, "
                "pyre_version FROM version_results WHERE version_id = ? AND outputs_json != ? "
                "ORDER BY model_key",
                (version_id, canonical_json(PENDING_OUTPUTS)),
            ).fetchall()
        return {
            r[0]: {
                "settings": json.loads(r[1]),
                "outputs": json.loads(r[2]),
                "inputs_hash": r[3],
                "ran_at": r[4],
                "pyre_version": r[5],
            }
            for r in rows
        }

    def pending_results(self) -> dict[int, dict[str, dict[str, Any]]]:
        """``{version_id: {model_key: {settings, inputs_hash}}}``: results still being
        simulated when their version was saved."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT version_id, model_key, settings_json, inputs_hash FROM version_results "
                "WHERE outputs_json = ? ORDER BY version_id, model_key",
                (canonical_json(PENDING_OUTPUTS),),
            ).fetchall()
        out: dict[int, dict[str, dict[str, Any]]] = {}
        for vid, key, settings, inputs_hash in rows:
            out.setdefault(vid, {})[key] = {"settings": json.loads(settings),
                                            "inputs_hash": inputs_hash}
        return out

    def attach_results(
        self, version_id: int, model_key: str, run: Mapping[str, Any], inputs_hash: str
    ) -> bool:
        """Replace a pending result by ``run`` (``{outputs, ran_at?, pyre_version?}``) --
        only if it is still pending and was saved for ``inputs_hash`` (results always belong
        to exactly the inputs they were simulated for). True when it was attached."""
        pending = canonical_json(PENDING_OUTPUTS)

        def attach(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE version_results SET outputs_json = ?, ran_at = ?, pyre_version = ? "
                "WHERE version_id = ? AND model_key = ? AND outputs_json = ? AND inputs_hash = ?",
                (canonical_json(run.get("outputs", {})), run.get("ran_at") or now(),
                 run.get("pyre_version") or __about__.__version__, version_id, model_key,
                 pending, inputs_hash),
            )
            return cur.rowcount == 1

        return self._write(attach)

    def version_state(self, version_id: int) -> ReplayState:
        return self.replay(upto=self.version(version_id).event_cursor)

    # -- notes -------------------------------------------------------------------------

    def append_notes(self, version_id: Optional[int], notes: Sequence[NoteRecord]) -> None:
        if notes:
            self._write(lambda conn: self._insert_notes(conn, version_id, notes))

    def _note_rows(self, version_id: Optional[int]) -> list[NoteRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT section_key, markdown, edited_at, edited_by FROM notes "
                "WHERE version_id IS ? ORDER BY seq",
                (version_id,),
            ).fetchall()
        return [NoteRecord(*r) for r in rows]

    def notes(self, version_id: Optional[int] = None) -> dict[str, NoteRecord]:
        """Latest note per section (``version_id=None``: the working notes)."""
        return {n.section_key: n for n in self._note_rows(version_id)}

    def notes_history(self, version_id: Optional[int], section_key: str) -> list[NoteRecord]:
        """Every revision of one section's note, newest first."""
        return [n for n in reversed(self._note_rows(version_id)) if n.section_key == section_key]

    def all_notes(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, version_id, section_key, markdown, edited_at, edited_by "
                "FROM notes ORDER BY seq"
            ).fetchall()
        keys = ("seq", "version_id", "section_key", "markdown", "edited_at", "edited_by")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def all_version_results(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT version_id, model_key, settings_json, outputs_json, inputs_hash, "
                "ran_at, pyre_version FROM version_results ORDER BY version_id, model_key"
            ).fetchall()
        return [
            {
                "version_id": r[0], "model_key": r[1], "settings": json.loads(r[2]),
                "outputs": json.loads(r[3]), "inputs_hash": r[4], "ran_at": r[5],
                "pyre_version": r[6],
            }
            for r in rows
        ]

    # -- views -------------------------------------------------------------------------

    def changes_frame(self, state: Optional[ReplayState] = None) -> pd.DataFrame:
        """One row per change event: ``seq, ts, user, kind, entity, record_key, field,
        original, before, after, status`` (``active|undone|reverted|superseded``)."""
        events = self.events()
        state = state or ev.replay(self.datasets(), events, cache=self.cache)
        return pd.DataFrame(
            ev.change_rows(self.datasets(), events, state), columns=ev.CHANGE_COLUMNS
        )

    def cell_history(self, entity: str, record_key: str, field: str) -> pd.DataFrame:
        """Every value one cell has had (``seq, ts, user, kind, value``), oldest first."""
        rows = ev.cell_history(self.datasets(), self.events(), entity, record_key, field)
        frame = pd.DataFrame(rows, columns=["seq", "ts", "user", "kind", "value"])
        return frame


def _split_sql(script: str) -> list[str]:
    """Split the schema into statements (triggers contain ``;`` inside BEGIN ... END)."""
    statements: list[str] = []
    buf: list[str] = []
    for line in script.splitlines():
        if not line.strip():
            continue
        buf.append(line)
        text = "\n".join(buf)
        if sqlite3.complete_statement(text):
            statements.append(text)
            buf = []
    return statements


def read_lock(folder: Path) -> dict[str, Any]:
    """The ``project.lock`` of ``folder`` (``{}`` if there is none or it cannot be read)."""
    try:
        info = json.loads((folder / LOCK_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def locked_elsewhere(folder: Path) -> Optional[ProjectLockedElsewhere]:
    """The refusal to raise when ``folder``'s lock names another computer, else ``None``.

    A project open in this process is not locked elsewhere (its lock is this process's)."""
    with _OPEN_LOCK:
        if _OPEN_HERE.get(str(folder.resolve()), 0) > 0:
            return None
    info = read_lock(folder)
    host = str(info.get("host") or "")
    if not host or host == socket.gethostname():
        return None
    return ProjectLockedElsewhere(
        folder, host, str(info.get("user") or "someone"), str(info.get("opened_at") or "")
    )


def _take_lock(folder: Path, *, force: bool = False) -> Optional[str]:
    """Write ``project.lock``; return a warning if someone else appears to have it open.

    ``ProjectLockedElsewhere`` if the lock names another computer (unless ``force``: then
    the lock is taken over, with a warning)."""
    lock = folder / LOCK_NAME
    host = socket.gethostname()
    warning = None
    live_owner = False  # another running process on this machine holds the lock
    with _OPEN_LOCK:
        open_here = _OPEN_HERE.get(str(folder.resolve()), 0) > 0
    elsewhere = None if open_here else locked_elsewhere(folder)
    if open_here:
        warning = f"{folder.name} is already open in this Freyja session."
    elif elsewhere is not None:
        if not force:
            raise elsewhere
        warning = (
            f"Opened {folder.name} anyway although it is open on {elsewhere.host} (by "
            f"{elsewhere.user}, since {_when(elsewhere.opened_at)}); changes from two "
            "computers at once can conflict."
        )
    elif lock.exists():
        info = read_lock(folder)
        try:
            pid = int(info.get("pid", 0))
        except (TypeError, ValueError):
            pid = 0
        if pid and pid != os.getpid() and pid_alive(pid):
            live_owner = True
            warning = (
                f"{folder.name} is already open in another Freyja window (process {pid}); "
                "changes from two places at once can conflict."
            )
    # A live owner keeps its lock: taking it over would let this process delete it on
    # close while the owner still has the project open (and the desktop launcher's
    # one-window-per-project check reads it).
    if not open_here and not live_owner:
        lock.write_text(
            pretty_json(
                {"pid": os.getpid(), "host": host, "user": current_user(), "opened_at": now()}
            ),
            encoding="utf-8",
        )
    return warning


def _release_lock(folder: Path) -> None:
    lock = folder / LOCK_NAME
    try:
        info = json.loads(lock.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return
    if info.get("pid") == os.getpid() and info.get("host") == socket.gethostname():
        try:
            lock.unlink()
        except OSError:  # pragma: no cover
            pass


class ReadOnlyStore(ProjectStore):
    """Another project, read without opening it: no lock taken (it may be open on this or
    another computer), nothing written. For starting a new project from a previous one."""

    @classmethod
    def read(cls, path: Path | str) -> ReadOnlyStore:
        folder = Path(path).expanduser()
        if not (folder / DB_NAME).exists():
            alt = normalise_path(folder)
            if (alt / DB_NAME).exists():
                folder = alt
            else:
                raise ProjectError(f"{folder} is not a Freyja project (no {DB_NAME})")
        db = (folder / DB_NAME).resolve()
        try:
            conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True,
                                   isolation_level=None, check_same_thread=False)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.Error as exc:
            raise ProjectError(f"{folder}: cannot read {DB_NAME} ({exc})") from exc
        if version != SCHEMA_VERSION:
            conn.close()
            raise ProjectError(f"{folder} has project schema {version}; this Freyja reads "
                               f"schema {SCHEMA_VERSION}")
        store = cls(folder.resolve(), conn, None)
        store._refresh()
        return store

    def close(self) -> None:  # no lock to release, no open count to keep
        if not self._closed:
            self._closed = True
            with self._lock:
                self._conn.close()

    def _write(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        raise ProjectError(f"{self.path} is open read-only here")
