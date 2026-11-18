"""Human-readable exports of a project (spec sections 3.1 and 3.4). Panel-free.

* ``write_version_export(store, version_id)`` writes ``versions/NNNN-label/`` (manifest,
  inputs, originals, effective edits, settings, results, notes) as pretty JSON.
* ``export_project(store, out_dir)`` writes the whole project as plain files and
  ``import_project(out_dir, new_project)`` rebuilds an identical project from them: the same
  datasets (and sha256s), events, versions, results and notes, hence the same replay.

Every folder is written to a temporary sibling and renamed into place, so a crash never
leaves a half-written export. JSON files are UTF-8, ``indent=2``, ``sort_keys=True``;
``.jsonl`` files hold one compact JSON object per line.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any, Mapping, Optional

from app.models_service import DEFAULT_SETTINGS
from app.project.events import DATA_ENTITIES, Event, ReplayState
from app.project.store import (
    SCHEMA_VERSION,
    VERSIONS_DIR,
    ProjectError,
    ProjectStore,
    VersionInfo,
    canonical_json,
    current_user,
    now,
    pretty_json,
    sha256_json,
    sha256_text,
)
from pyre import __about__

VERSION_FORMAT = "freyja-version"
EXPORT_FORMAT = "freyja-project-export"
_INPUT_KEYS = {
    "claims": "claims",
    "exposures": "exposures",
    "contract": "contract_metadata",
    "layers": "layers",
}

EXPORT_README = """\
This folder is a complete, plain-file copy of a Freyja pricing project (UTF-8 JSON).

manifest.json          what this export is, when it was made, counts, and the sha256 of every
                       file (so you can check nothing was changed).
meta.json              the project's name, id, creator and creation time.
datasets/NNNN-*.json   each ORIGINAL dataset exactly as loaded (pyre to_dict() JSON) with its
                       sha256 (of the compact sorted JSON text of "payload").
events.jsonl           every change, one JSON object per line, in order (seq). The current
                       data = the active originals + the active edits.
versions.json          the saved versions (label, parent, final flag, event cursor).
version_results.jsonl  the model results saved with each version.
notes.jsonl            every revision of the pricing notes (version_id null = working notes).
versions/NNNN-label/   a readable snapshot of each version (see its manifest.json).

Rebuild a project from this folder with:
    python -m app.project import <this folder> <new project folder>
"""


def slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40].strip("-")
    return slug or "version"


def version_dir_name(info: VersionInfo) -> str:
    return f"{info.id:04d}-{slugify(info.label)}"


def effective_settings(settings: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Every model's settings: its defaults overlaid with the project's setting events."""
    out = {key: {**factory(), **settings.get(key, {})} for key, factory in DEFAULT_SETTINGS.items()}
    for key, values in settings.items():
        out.setdefault(key, dict(values))
    result: dict[str, dict[str, Any]] = json.loads(canonical_json(out))
    return result


def seeds(settings: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    return {
        f"{model}.{key}": value
        for model, values in sorted(settings.items())
        for key, value in sorted(values.items())
        if "seed" in key
    }


def input_hashes(payload: Mapping[str, Any]) -> dict[str, Optional[str]]:
    """sha256 of each input's canonical JSON (``None`` for a missing input)."""
    return {
        entity: sha256_json(payload[key]) if payload.get(key) is not None else None
        for entity, key in _INPUT_KEYS.items()
    }


def _jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(canonical_json(r) + "\n" for r in rows)


def version_files(store: ProjectStore, version_id: int) -> dict[str, str]:
    """``{file name: text}`` of one version's export folder."""
    info = store.version(version_id)
    state = store.version_state(version_id)
    meta = store.meta()
    inputs = state.inputs_payload()
    originals = state.original_inputs_payload()
    settings = effective_settings(state.settings)
    notes = {
        key: {"markdown": n.markdown, "edited_at": n.edited_at, "edited_by": n.edited_by}
        for key, n in sorted(store.notes(version_id).items())
    }
    files = {
        "inputs.json": pretty_json(inputs),
        "original_inputs.json": pretty_json(originals),
        "edits.jsonl": _jsonl([e.to_dict() for e in state.active]),
        "settings.json": pretty_json(settings),
        "results.json": pretty_json(store.version_results(version_id)),
        "notes.json": pretty_json(notes),
    }
    manifest = {
        "format": VERSION_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "project_id": meta.get("project_id"),
        "project_name": meta.get("name"),
        "version": {k: v for k, v in info.to_dict().items() if k != "export_dir"},
        "created_at": info.created_at,
        "created_by": info.created_by,
        "pyre_version": info.pyre_version,
        "exported_with_pyre": __about__.__version__,
        "seeds": seeds(settings),
        "inputs_sha256": input_hashes(inputs),
        "original_inputs_sha256": input_hashes(originals),
        "datasets": {
            entity: {"id": ds.id, "sha256": ds.sha256, "source": ds.source}
            for entity, ds in sorted(state.datasets.items())
        },
        "active_edits": len(state.active),
        "files_sha256": {name: sha256_text(text) for name, text in sorted(files.items())},
    }
    files["manifest.json"] = pretty_json(manifest)
    return files


def write_dir_atomic(final: Path, files: Mapping[str, str], *, replace: bool = False) -> Path:
    """Write ``files`` (relative path -> text) into a temp sibling, then rename to ``final``."""
    final = Path(final)
    if final.exists() and not replace and any(final.iterdir()):
        raise ProjectError(f"{final} already exists and is not empty")
    final.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{final.name}.tmp-", dir=final.parent))
    try:
        for rel, text in files.items():
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        if final.exists():
            old = final.with_name(f".{final.name}.old-{uuid.uuid4().hex[:8]}")
            os.replace(final, old)
            os.replace(tmp, final)
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.replace(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return final


def write_version_export(store: ProjectStore, version_id: int) -> Path:
    """(Re)write ``versions/NNNN-label/`` and record it as the version's ``export_dir``."""
    info = store.version(version_id)
    name = version_dir_name(info)
    target = write_dir_atomic(store.versions_dir / name, version_files(store, version_id),
                              replace=True)
    store.set_export_dir(version_id, f"{VERSIONS_DIR}/{name}")
    return target


def _read_manifest(folder: Path, kind: str) -> dict[str, Any]:
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"{folder} has no readable manifest.json ({exc})") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != kind:
        raise ProjectError(f"{folder} is not a Freyja {kind.split('-', 1)[1]} export")
    if not isinstance(manifest.get("files_sha256"), dict):
        raise ProjectError(f"{folder}/manifest.json lists no files")
    return manifest


def _verified_files(
    folder: Path, manifest: Mapping[str, Any], required: tuple[str, ...]
) -> dict[str, str]:
    """``{name: text}`` of every file ``manifest`` lists, each checked against its sha256.

    A name must be a plain relative path inside ``folder`` (no ``..``, no absolute or drive
    path), and every ``required`` file must be listed: a file read without a check could be
    changed (or swapped) without anyone noticing."""
    listed: Mapping[str, Any] = manifest["files_sha256"]
    missing = [name for name in required if name not in listed]
    if missing:
        raise ProjectError(f"{folder}/manifest.json does not list {', '.join(missing)}")
    root = folder.resolve()
    files: dict[str, str] = {}
    for name, digest in listed.items():
        if not _safe_name(root, name):
            raise ProjectError(f"{folder}/manifest.json lists an unsafe file name {name!r}")
        try:
            text = (folder / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ProjectError(f"{folder / name} cannot be read ({exc})") from exc
        if sha256_text(text) != digest:
            raise ProjectError(f"{folder / name} does not match its sha256 in manifest.json")
        files[name] = text
    return files


def _safe_name(root: Path, name: Any) -> bool:
    """A plain relative POSIX path that stays inside ``root``."""
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        return False
    parts = Path(name).parts
    if Path(name).is_absolute() or any(part in ("..", ".") for part in parts):
        return False
    return (root / name).resolve().is_relative_to(root)


VERSION_FILES = ("inputs.json", "original_inputs.json", "edits.jsonl", "settings.json",
                 "results.json", "notes.json")
EXPORT_FILES = ("meta.json", "events.jsonl", "versions.json", "version_results.jsonl",
                "notes.jsonl")


def read_version_export(folder: Path) -> dict[str, Any]:
    """Load a version folder back (``inputs``, ``original_inputs``, ``edits``, ...),
    checking every file against the manifest's sha256."""
    folder = Path(folder)
    manifest = _read_manifest(folder, VERSION_FORMAT)
    out: dict[str, Any] = {"manifest": manifest}
    for name, text in _verified_files(folder, manifest, VERSION_FILES).items():
        stem = name.rsplit(".", 1)[0]
        if name.endswith(".jsonl"):
            out[stem] = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            out[stem] = json.loads(text)
    return out


# ---------------------------------------------------------------------------------------
# Whole-project export / import.


def export_files(store: ProjectStore) -> dict[str, str]:
    datasets = store.datasets()
    events = store.events()
    versions = sorted(store.list_versions(), key=lambda v: v.id)
    files: dict[str, str] = {"README.txt": EXPORT_README, "meta.json": pretty_json(store.meta())}
    for ds in sorted(datasets.values(), key=lambda d: d.id):
        files[f"datasets/{ds.id:04d}-{ds.entity}.json"] = pretty_json(
            {
                "id": ds.id, "entity": ds.entity, "sha256": ds.sha256, "source": ds.source,
                "loaded_at": ds.loaded_at, "loaded_by": ds.loaded_by, "payload": ds.payload,
            }
        )
    files["events.jsonl"] = _jsonl([e.to_dict() for e in events])
    files["versions.json"] = pretty_json([v.to_dict() for v in versions])
    files["version_results.jsonl"] = _jsonl(store.all_version_results())
    files["notes.jsonl"] = _jsonl(store.all_notes())
    for info in versions:
        for name, text in version_files(store, info.id).items():
            files[f"{VERSIONS_DIR}/{version_dir_name(info)}/{name}"] = text
    meta = store.meta()
    manifest = {
        "format": EXPORT_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "project_id": meta.get("project_id"),
        "name": meta.get("name"),
        "exported_at": now(),
        "exported_by": current_user(),
        "pyre_version": __about__.__version__,
        "counts": {
            "datasets": len(datasets), "events": len(events), "versions": len(versions),
            "notes": len(store.all_notes()),
        },
        "dataset_sha256": {str(ds.id): ds.sha256 for ds in datasets.values()},
        "files_sha256": {name: sha256_text(text) for name, text in sorted(files.items())},
    }
    files["manifest.json"] = pretty_json(manifest)
    return files


def export_project(
    store: ProjectStore | Path | str, out_dir: Path | str, *, force: bool = False
) -> Path:
    """Write the whole project to ``out_dir`` (which must not exist or be empty).

    ``force`` opens a project path even if another computer has it open."""
    if isinstance(store, ProjectStore):
        return write_dir_atomic(Path(out_dir), export_files(store))
    with ProjectStore.open(store, force=force) as opened:
        return write_dir_atomic(Path(out_dir), export_files(opened))


def _lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def import_project(export_dir: Path | str, new_project: Path | str) -> ProjectStore:
    """Rebuild a project from an ``export_project`` folder; returns the open new store.

    Only files the manifest lists are read, each checked against its sha256 (every file
    the project is rebuilt from must be listed), and every dataset's payload is checked
    against its own sha256, before anything is written.
    """
    src = Path(export_dir)
    manifest = _read_manifest(src, EXPORT_FORMAT)
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ProjectError(f"{src} has schema {manifest.get('schema_version')!r}")
    files = _verified_files(src, manifest, EXPORT_FILES)
    meta = json.loads(files["meta.json"])
    datasets = []
    for name in sorted(n for n in files if re.fullmatch(r"datasets/[^/]+\.json", n)):
        d = json.loads(files[name])
        if d["entity"] not in DATA_ENTITIES or sha256_json(d["payload"]) != d["sha256"]:
            raise ProjectError(f"{src / name} payload does not match its sha256")
        datasets.append(d)
    unlisted = sorted(
        p.relative_to(src).as_posix() for p in (src / "datasets").glob("*.json")
        if p.relative_to(src).as_posix() not in files
    ) if (src / "datasets").is_dir() else []
    if unlisted:
        raise ProjectError(f"{src}/manifest.json does not list {', '.join(unlisted)}")
    expected = manifest.get("dataset_sha256")
    if isinstance(expected, dict) and {str(d["id"]): d["sha256"] for d in datasets} != expected:
        raise ProjectError(f"{src}: the datasets do not match manifest.json")
    events = [Event.from_dict(row) for row in _lines(files["events.jsonl"])]
    versions = json.loads(files["versions.json"])
    results = _lines(files["version_results.jsonl"])
    notes = _lines(files["notes.jsonl"])

    store = ProjectStore.create(
        new_project,
        meta.get("name"),
        meta={**meta, "imported_at": now(), "imported_from": meta.get("project_id", "")},
    )
    try:
        store.import_rows(datasets, versions, events, results, notes)
        for info in store.list_versions():
            write_version_export(store, info.id)
    except BaseException:
        store.close()
        raise
    return store


def replay_summary(state: ReplayState) -> dict[str, Any]:
    """A small JSON-able fingerprint of a replay (used by ``info`` and round-trip tests)."""
    return {
        "inputs_sha256": input_hashes(state.inputs_payload()),
        "original_inputs_sha256": input_hashes(state.original_inputs_payload()),
        "settings": state.settings,
        "active": [e.seq for e in state.active],
        "undo_stack": state.undo_stack,
        "redo_stack": state.redo_stack,
        "status": {str(k): v for k, v in sorted(state.status.items())},
    }
