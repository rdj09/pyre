"""Panel-free glue between WorkbenchState and the DB for model runs, charts, views and notes.

Pages call these so Save / Load / Refresh-from-database / Recompute behave the
same everywhere and stay unit-testable without a Panel server.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.chart_cache import (
    ChartBundle,
    ChartDiff,
    build_bundle,
    bundle_from_payloads,
    bundle_to_payloads,
    diff_bundles,
)
from app.db import (
    load_chart_cache,
    load_model_runs,
    load_notes,
    load_version,
    load_view_state,
    save_chart_cache,
    save_model_runs,
)
from app.models_service import ModelOutput, run_model
from app.notes import NoteRecord
from app.state import WorkbenchState
from pyre import ExperienceModelData, RIContract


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
    state.stale_models = set()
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
