"""Panel-free glue between WorkbenchState and the DB for model runs, charts, views and notes.

Pages call these so Save / Load / Refresh-from-database / Recompute behave the
same everywhere and stay unit-testable without a Panel server.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from app.chart_cache import (
    ChartBundle,
    ChartDiff,
    build_bundle,
    bundle_from_payloads,
    bundle_to_payloads,
    diff_bundles,
)
from app.db import (
    ModelSnapshot,
    VersionDiff,
    diff_snapshots,
    load_chart_cache,
    load_model_runs,
    load_notes,
    load_version,
    load_view_state,
    save_chart_cache,
    save_model_runs,
)
from app.frames import frame_from_payload
from app.models_service import MODEL_TITLES, ModelOutput, run_model
from app.notes import NoteRecord
from app.service import PricingResults
from app.state import WorkbenchState
from pyre import ExperienceModelData, RIContract


def save_project_version(
    state: WorkbenchState, label: str, *, is_final: bool = False
) -> int | str:
    """Save the open project's current state as a version; the new id or a refusal text.

    Results are always current, so saved inputs and saved results agree: any simulation
    still updating is finished first (``calc.settle``). The version is a checkpoint of the
    event log (cursor = last event) plus its results and the latest working notes; its
    export folder ``versions/NNNN-label/`` is written too.
    """
    assert state.project is not None
    refusal = settle_for_save(state)
    if refusal is not None:
        return refusal
    version_id = state.project.save_version(
        label.strip() or "Untitled",
        parent_id=state.project_version_id,
        is_final=is_final,
        results=state.model_runs_payload(),
    )
    state.project_version_id = version_id
    return version_id


def settle_for_save(state: WorkbenchState) -> str | None:
    """Finish any calculation still updating so a save pairs inputs with their results;
    the refusal text if some model output still is not current (never expected)."""
    state.calc.settle()
    if state.stale_models:
        names = ", ".join(MODEL_TITLES[k] for k in sorted(state.stale_models))
        return f"These results are still updating — try again in a moment: {names}."
    return None


def diff_project_versions(store: Any, version_id_old: int, version_id_new: int) -> VersionDiff:
    """Compare two versions of an open project (``ProjectStore``) like ``app.db.diff_versions``:
    inputs from each version's replay, results from its saved experience-rating frame."""

    def side(version_id: int) -> tuple[ModelSnapshot, list[dict], dict, dict[str, str]]:
        rs = store.version_state(version_id)
        snapshot = ModelSnapshot(rs.claims, rs.exposures, rs.contract_metadata, list(rs.layers))
        runs = store.version_results(version_id)
        rows: list[dict] = []
        frames = runs.get("experience", {}).get("outputs", {}).get("frames", {})
        if "by_layer_year" in frames:
            try:
                rows = frame_from_payload(frames["by_layer_year"]).to_dict("records")
            except ValueError:
                rows = []
        notes = {k: n.markdown for k, n in store.notes(version_id).items()}
        return snapshot, rows, runs, notes

    old, new = side(version_id_old), side(version_id_new)
    return diff_snapshots(
        old[0], new[0], old[1], new[1],
        runs_old=old[2], runs_new=new[2], notes_old=old[3], notes_new=new[3],
    )


def load_project_version(state: WorkbenchState, version_id: int) -> list[str]:
    """Restore a project version (a ``restore_version`` event: undoable, nothing deleted)
    and show its saved results, model runs and notes. Returns unreadable-piece problems."""
    assert state.project is not None
    state.apply_project(lambda p: p.restore_version(version_id))
    problems: list[str] = []
    # The restore recalculated every result for the version's inputs; its saved runs are
    # shown until the next change (they agree unless pyre's numbers moved since).
    for key, run in state.project.store.version_results(version_id).items():
        try:
            state.model_outputs[key] = ModelOutput.from_dict(run["outputs"])
        except ValueError:
            problems.append(f"Saved output of model {key!r} could not be read.")
    state.frozen_bundle = None
    experience = state.model_outputs.get("experience")
    if experience is not None and "by_layer_year" in experience.frames:
        state.results = PricingResults(
            by_layer_year=experience.frames["by_layer_year"],
            exposures_by_year=experience.frames.get("exposures_by_year", pd.DataFrame()),
        )
    saved = state.project.store.notes(version_id)
    for key in sorted(saved.keys() | state.notes.keys()):
        state.set_note(key, saved[key].markdown if key in saved else "")
    state.project_version_id = version_id
    return problems


def notes_for_new_version(state: WorkbenchState) -> list[NoteRecord]:
    """Every non-empty note: unchanged ones keep their stored authorship, edited ones are new."""
    changed = set(state.changed_note_sections())
    records = []
    for key in sorted(state.notes.keys() | state.notes_baseline.keys()):
        text = state.notes.get(key, "")
        if key in changed:
            if text:
                records.append(NoteRecord.now(key, text))
        elif key in state.notes_baseline and text:
            records.append(state.notes_baseline[key])
    return records


def save_kwargs(state: WorkbenchState) -> dict[str, Any]:
    """The extra ``save_version`` arguments for the current session."""
    return {
        "model_runs": state.model_runs_payload(),
        "charts": bundle_to_payloads(state.chart_bundle()),
        "view_state": state.view_state,
        "notes": notes_for_new_version(state),
    }


def load_presentation(state: WorkbenchState, path: Path, version_id: int) -> list[str]:
    """Replace model runs, frozen charts, view state and notes with the stored ones.

    Returns human-readable problems (unreadable saved pieces); never raises on them.
    """
    problems: list[str] = []
    state.model_settings = {}
    state.model_outputs = {}
    for key, run in load_model_runs(path, version_id).items():
        try:
            state.model_outputs[key] = ModelOutput.from_dict(run["outputs"])
            state.model_settings[key] = run["settings"]
        except ValueError:
            problems.append(f"Saved output of model {key!r} could not be read.")
    payloads, computed_at = load_chart_cache(path, version_id)
    if payloads:
        state.frozen_bundle, chart_problems = bundle_from_payloads(
            payloads, computed_at, f"version:{version_id}"
        )
        problems += chart_problems
    else:
        state.frozen_bundle = None  # nothing frozen (older version): draw live
    state.view_state = load_view_state(path, version_id)
    state.notes_baseline = load_notes(path, version_id)
    state.notes = {key: note.markdown for key, note in state.notes_baseline.items()}
    return problems


@dataclass
class Recompute:
    outputs: dict[str, ModelOutput]
    settings: dict[str, dict]
    bundle: ChartBundle
    diffs: list[ChartDiff]
    problems: list[str] = field(default_factory=list)


def recompute_saved(path: Path, version_id: int) -> Recompute:
    """Re-run the version's saved model settings on its own stored inputs (never live state).

    Raises ``IncompatibleSnapshotError`` from ``load_version`` and ``ValueError`` when
    the stored inputs are incomplete.
    """
    snapshot, _, _ = load_version(path, version_id)
    if (
        snapshot.claims is None
        or snapshot.exposures is None
        or snapshot.contract_metadata is None
        or not snapshot.layers
    ):
        raise ValueError("This version has no complete claims/exposures/contract to recompute.")
    data = ExperienceModelData(
        claims=snapshot.claims,
        exposures=snapshot.exposures,
        ri_contract=RIContract(contract_meta_data=snapshot.contract_metadata,
                               layers=snapshot.layers),
    )
    saved_runs = load_model_runs(path, version_id)
    settings = {key: run["settings"] for key, run in saved_runs.items()}
    settings.setdefault("experience", {})
    outputs = {key: run_model(key, s, data) for key, s in settings.items()}
    source = f"version:{version_id}"
    fresh = build_bundle(snapshot.claims, list(snapshot.layers), outputs, source=source)
    payloads, computed_at = load_chart_cache(path, version_id)
    saved, problems = bundle_from_payloads(payloads, computed_at, source)
    return Recompute(outputs, settings, fresh, diff_bundles(saved, fresh), problems)


def write_recompute(path: Path, version_id: int, recompute: Recompute) -> None:
    """Make a recompute the version's saved model runs and frozen charts."""
    save_model_runs(
        path,
        version_id,
        {
            key: {"settings": recompute.settings[key], "outputs": output.to_dict()}
            for key, output in recompute.outputs.items()
        },
    )
    save_chart_cache(path, version_id, bundle_to_payloads(recompute.bundle))
