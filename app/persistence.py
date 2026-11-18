"""Panel-free glue between WorkbenchState and the DB for model runs, charts, views and notes.

Pages call these so Save / Load / Refresh-from-database / Recompute behave the
same everywhere and stay unit-testable without a Panel server.

Saving a version never waits for the simulation. ``save_project_version`` commits the
version at once with every result that is already final, and a pending row for each model
still being simulated; a ``LiveCalc.snapshot`` pins the version's inputs, and when their
simulation is done ``deliver_version_results`` attaches the results (to every version
waiting for the same inputs) and rewrites the version folder with ``results.json``, the
reports and its results manifest. ``state.version_saves`` tracks each save for the page;
``resume_version_results`` picks up versions left pending when a project is opened.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

import pandas as pd

from app.calc.live import Snapshot, replay_inputs
from app.calc.pricing_graph import settings_node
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
from app.models_service import MODEL_KEYS, MODEL_TITLES, ModelOutput, run_model
from app.notes import NoteRecord
from app.service import PricingResults
from app.state import WorkbenchState
from pyre import ExperienceModelData, RIContract

if TYPE_CHECKING:  # pragma: no cover
    from app.project.session import ProjectSession
    from app.project.store import ProjectStore

log = logging.getLogger(__name__)


@dataclass
class VersionSave:
    """One saved version whose results may still be on their way (``state.version_saves``).

    ``message`` stays ``None`` until the simulation of the version's inputs is done and its
    results were attached (or could not be)."""

    version_id: int
    snapshot: Snapshot
    pending: list[str]  # the models saved as pending
    legacy: bool = False  # a data/workbench.db version (no project open)
    message: Optional[str] = None
    ok: bool = True

    @property
    def done(self) -> bool:
        return self.message is not None

    def text(self) -> str:
        """What the results tab says about this save."""
        if self.message is not None:
            return self.message
        progress = self.snapshot.progress()
        how_far = progress.badge().removeprefix("updating · ") if progress else "starting"
        names = ", ".join(MODEL_TITLES.get(k, k) for k in self.pending)
        return (f"Version #{self.version_id}: {names} results follow when the simulation of "
                f"its inputs finishes · {how_far}. Keep working: later edits do not change "
                "them.")


def snapshot_runs(snapshot: Snapshot) -> tuple[dict[str, dict], dict[str, dict]]:
    """``(final, pending)`` of a snapshot's current data: ``{model: {settings, outputs}}``
    for every result that can be had now, ``{model: settings}`` for each still being
    simulated."""
    pg = snapshot.graphs["current"]
    final: dict[str, dict] = {}
    pending: dict[str, dict] = {}
    if not pg.inputs.ready:
        return final, pending
    for key in MODEL_KEYS:
        settings = dict(pg.graph.input_value(settings_node(key)))
        if snapshot.result is not None:
            output = snapshot.result.outputs["current"].get(key)
            if output is not None:
                final[key] = {"settings": settings, "outputs": output.to_dict()}
        elif pg.needs_worker(key):
            pending[key] = settings
        else:
            final[key] = {"settings": settings, "outputs": pg.model_output(key).to_dict()}
    return final, pending


def save_project_version(
    state: WorkbenchState, label: str, *, is_final: bool = False
) -> int:
    """Save the open project's current state as a version; returns its id at once.

    Never waits for the simulation: the version (event cursor, inputs, originals, edits,
    settings, notes and every final result) is committed now and its folder written; a
    model still being simulated is saved as pending and filled in, with the reports,
    when the simulation of exactly these inputs finishes -- whatever is edited meanwhile
    (``state.version_saves[id]`` follows it)."""
    session = state.project
    assert session is not None
    snap = state.calc.snapshot(label=f"version {label}", owner=session)
    final, pending = snapshot_runs(snap)
    version_id = session.save_version(
        label.strip() or "Untitled",
        parent_id=state.project_version_id,
        is_final=is_final,
        results=final,
        pending=pending,
        write_export=not snap.done,  # done: written once below, with the reports
    )
    state.project_version_id = version_id
    save = VersionSave(version_id, snap, sorted(pending))
    state.version_saves[version_id] = save
    snap.on_done(_deliverer(session, version_id, save))
    return version_id


def _finish(save: VersionSave, outcome: tuple[bool, str]) -> None:
    save.ok, save.message = outcome


def deliver_version_results(
    session: "ProjectSession", version_id: int, snap: Snapshot
) -> tuple[bool, str]:
    """Attach a finished snapshot's results to ``version_id`` -- and to every other version
    waiting for the same results (a copy: the same event cursor, so the same inputs and
    every setting, and the same ``inputs_hash``) -- then rewrite those versions' folders
    with ``results.json``, the reports and the results manifest. Returns ``(ok, message)``.

    ``inputs_hash`` alone does not identify a simulated result: it covers the data and the
    model's own settings, while the simulation also depends on others (the burn-cost claim
    trend is the pricing trend the fits use). Two versions saved while simulating with only
    such a setting changed in between have equal hashes and different results."""
    store = session.store
    if snap.error is not None:
        return False, (f"Version #{version_id}: the simulation failed ({snap.error}); its "
                       "results stay pending and are retried when the project is next opened.")
    assert snap.result is not None
    outputs = snap.result.outputs.get("current", {})
    waiting = store.pending_results()
    cursor = store.version(version_id).event_cursor
    same_state = {vid for vid in waiting
                  if vid == version_id or store.version(vid).event_cursor == cursor}
    targets = {version_id}
    for model, row in waiting.get(version_id, {}).items():
        output = outputs.get(model)
        if output is None:
            continue
        run = {"outputs": output.to_dict()}
        for vid in sorted(same_state):
            other = waiting[vid].get(model)
            if other is not None and other["inputs_hash"] == row["inputs_hash"]:
                if store.attach_results(vid, model, run, row["inputs_hash"]):
                    targets.add(vid)
    problems = []
    for vid in sorted(targets):
        problem = write_version_folder(session, vid, snap)
        if problem:
            problems.append(problem)
    if problems:
        return False, f"Version #{version_id}: results saved; " + "; ".join(problems)
    copies = sorted(targets - {version_id})
    also = f" (and to the copies #{', #'.join(map(str, copies))})" if copies else ""
    return True, (f"Version #{version_id}: every result is final and was added to its folder "
                  f"with the report{also}.")


def write_version_folder(
    session: "ProjectSession", version_id: int, snap: Snapshot
) -> Optional[str]:
    """Rewrite a version's folder with the report of ``snap``'s result (no report when the
    inputs are incomplete). The problem, if the folder could not be written."""
    from app.report import ReportNotReady, report_files, version_report

    assert snap.result is not None
    problem = None
    try:
        reports = report_files(version_report(session.store, version_id, snap.result))
    except ReportNotReady:  # incomplete inputs: nothing to report
        reports = {}
    except Exception as exc:  # the results still go into the folder
        log.exception("report of version %s not written", version_id)
        reports, problem = {}, f"report not written ({type(exc).__name__}: {exc})"
    if not session.export_version(version_id, reports=reports):
        return session.last_export_error
    return problem


def resume_version_results(state: WorkbenchState) -> list[int]:
    """Pick up the open project's versions whose results were still pending when it was
    last closed (or whose folder could not be rewritten when they arrived): pin each
    version's inputs again (fits and simulations come back from the cache folder) and
    deliver them as for a fresh save. Returns those version ids."""
    from app.project.bundle import pending_folders

    session = state.project
    assert session is not None
    store: "ProjectStore" = session.store
    pending = store.pending_results()
    vids = sorted(set(pending) | set(pending_folders(store)))
    for vid in vids:
        rs = store.version_state(vid)
        snap = state.calc.snapshot(
            inputs={"current": replay_inputs(rs), "original": replay_inputs(rs, original=True)},
            label=f"version #{vid}", owner=session,
        )
        save = VersionSave(vid, snap, sorted(pending.get(vid, {})))
        state.version_saves[vid] = save
        snap.on_done(_deliverer(session, vid, save))
    return vids


def _deliverer(
    session: "ProjectSession", version_id: int, save: VersionSave
) -> Callable[[Snapshot], None]:
    def deliver(done: Snapshot) -> None:
        try:
            outcome = deliver_version_results(session, version_id, done)
        except Exception as exc:  # e.g. the database is busy: retried on the next open
            log.exception("results of version %s not attached", version_id)
            outcome = (False, f"Version #{version_id}: its results could not be attached "
                              f"({type(exc).__name__}: {exc}); they stay pending and are "
                              "retried when the project is next opened.")
        _finish(save, outcome)

    return deliver


def legacy_save_runs(
    state: WorkbenchState, db_path: Path, on_saved: Callable[[dict, Optional[dict]], int]
) -> int:
    """Save a legacy (``data/workbench.db``) version without waiting: ``on_saved(final runs,
    final chart payloads)`` writes the version and returns its id; once the pending
    simulation is done its runs and charts replace the version's stored ones."""
    snap = state.calc.snapshot(label="legacy version")
    final, pending = snapshot_runs(snap)
    charts = None
    if pending and state.frozen_bundle is None:
        outputs = {k: v for k, v in state.model_outputs.items() if k not in pending}
        charts = bundle_to_payloads(build_bundle(state.claims, list(state.layers), outputs))
    version_id = on_saved(final, charts)
    save = VersionSave(version_id, snap, sorted(pending), legacy=True)
    state.version_saves[version_id] = save
    if not pending:
        save.message = f"Saved version #{version_id}."
        return version_id

    def deliver(done: Snapshot) -> None:
        if done.error is not None or done.result is None:
            _finish(save, (False, f"Version #{version_id}: the simulation failed "
                                  f"({done.error}); its simulation results were not saved."))
            return
        try:
            runs, _ = snapshot_runs(done)
            save_model_runs(db_path, version_id, runs)
            if done.result.bundle is not None:
                save_chart_cache(db_path, version_id, bundle_to_payloads(done.result.bundle))
        except Exception as exc:  # e.g. the version was deleted meanwhile
            log.exception("results of legacy version %s not saved", version_id)
            _finish(save, (False, f"Version #{version_id}: its simulation results could not "
                                  f"be saved ({type(exc).__name__}: {exc})."))
            return
        _finish(save, (True, f"Version #{version_id}: the simulation results were added."))

    snap.on_done(deliver)
    return version_id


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


def save_kwargs(
    state: WorkbenchState,
    *,
    model_runs: Optional[dict[str, Any]] = None,
    charts: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """The extra ``app.db.save_version`` arguments for the current session (``model_runs``
    / ``charts``: instead of every shown model run and chart -- a save while simulating
    stores only the final ones)."""
    return {
        "model_runs": state.model_runs_payload() if model_runs is None else model_runs,
        "charts": bundle_to_payloads(state.chart_bundle()) if charts is None else charts,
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
