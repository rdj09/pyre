"""Saved Models page for the treaty pricing workbench.

Catalog of saved pricing versions (Task 1-8's `app/db.py` repository layer)
with Load / Copy / Delete / Mark Final actions. Loading a version mutates
the shared `WorkbenchState` and then calls the `on_load` callback so the
caller (`app/main.py`) can rebuild the other tabs against the newly-loaded
state. Copy and Delete change the *set* of saved versions (not just this
page's own catalog), so they additionally call the optional `on_change`
callback -- letting the caller (e.g. the Compare tab's version picker)
refresh its own stale options too. Mark Final only flips a boolean flag on
an existing version, so it does not call `on_change`.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any, Callable, Optional, cast

import pandas as pd
import panel as pn

from app.audit import original_vs_current_rows
from app.db import (
    DB_PATH,
    IncompatibleSnapshotError,
    VersionSummary,
    copy_version,
    delete_version,
    edit_counts,
    edit_log_for,
    list_versions,
    load_original,
    load_version,
    set_final,
)
from app.frames import claims_to_frame, exposures_to_frame
from app.persistence import load_presentation, load_project_version
from app.project.bundle import write_version_export
from app.project.events import ReplayState
from app.project.store import ProjectError, VersionInfo
from app.service import PricingResults
from app.state import WorkbenchState
from app.tables import make_table

CATALOG_COLUMNS = [
    "label",
    "is_final",
    "contract_id",
    "cedent_name",
    "inception_date",
    "expiration_date",
    "created_at",
    "edits",
    "models",
    "notes",
]

CATALOG_TITLES = {
    "label": "Label",
    "is_final": "Final",
    "contract_id": "Contract ID",
    "cedent_name": "Cedent",
    "inception_date": "Inception",
    "expiration_date": "Expiration",
    "created_at": "Created",
    "edits": "Edits",
    "models": "Models run",
    "notes": "Notes",
}

LOG_COLUMNS = [
    "entity",
    "record_key",
    "field",
    "old_value",
    "new_value",
    "edited_at",
    "edited_by",
]
DIFF_COLUMNS = ["entity", "record_key", "field", "original_value", "current_value"]


def _summaries_to_frame(
    summaries: list[VersionSummary], counts: Optional[dict[int, int]] = None
) -> pd.DataFrame:
    counts = counts or {}
    rows = []
    for summary in summaries:
        row = {
            col: getattr(summary, col)
            for col in CATALOG_COLUMNS
            if col not in ("edits", "models", "notes")
        }
        row["edits"] = counts.get(summary.id, 0)
        row["models"] = ", ".join(summary.models_run)
        row["notes"] = summary.has_notes
        rows.append(row)
    return pd.DataFrame(rows, columns=CATALOG_COLUMNS)


def _version_options(summaries: list[VersionSummary]) -> dict[str, int]:
    # Keys are the display label shown in the Select; values are the int
    # version id actually needed by load_version/copy_version/etc. -- no
    # string-parsing of the selected label required.
    return {f"{summary.id}: {summary.label}": summary.id for summary in summaries}


def _load_into_state(state: WorkbenchState, version_id: int) -> list[str]:
    """Load a saved version into state: working copy, original, edit log, cached results,
    model runs, frozen charts, view settings and notes. Returns unreadable-piece problems."""
    snapshot, by_layer_year, exposures_by_year = load_version(DB_PATH, version_id)
    original = load_original(DB_PATH, version_id)
    edit_log = edit_log_for(DB_PATH, version_id)
    # A load REPLACES every field it owns -- including with None -- so nothing from the
    # previous session survives. Frames come from the *working* copy (page seeding never
    # re-baselines); the originals come from the stored original snapshot.
    state.claims = snapshot.claims
    state.exposures = snapshot.exposures
    state.claims_frame = None if snapshot.claims is None else claims_to_frame(snapshot.claims)
    state.exposures_frame = (
        None if snapshot.exposures is None else exposures_to_frame(snapshot.exposures)
    )
    state.original_claims = original.claims
    state.original_exposures = original.exposures
    state.original_layers = [copy.deepcopy(layer) for layer in original.layers]
    state.edit_log = edit_log
    state.contract_metadata = snapshot.contract_metadata
    state.layers = snapshot.layers
    state.loaded_version_id = version_id
    # Recalculate for the version's inputs now (any calculation for the previous inputs is
    # dropped); the saved results, runs and charts below are shown until the next change.
    state.recalculate()
    if by_layer_year or exposures_by_year:
        state.results = PricingResults(
            by_layer_year=pd.DataFrame(by_layer_year),
            exposures_by_year=pd.DataFrame(exposures_by_year),
        )
    else:
        state.results = None
    return load_presentation(state, DB_PATH, version_id)


def _log_frame(log) -> pd.DataFrame:
    return pd.DataFrame([rec.to_row() for rec in log], columns=LOG_COLUMNS)


PROJECT_CATALOG_COLUMNS = [
    "id", "label", "is_final", "parent_id", "created_at", "created_by", "event_cursor",
    "edits", "models", "notes", "export_dir",
]
PROJECT_CATALOG_TITLES = {
    "id": "#", "label": "Label", "is_final": "Final", "parent_id": "Copied from",
    "created_at": "Created", "created_by": "By", "event_cursor": "Up to change",
    "edits": "Edits", "models": "Models run", "notes": "Notes", "export_dir": "Folder",
}


def _project_catalog(state: WorkbenchState) -> tuple[list[VersionInfo], pd.DataFrame]:
    assert state.project is not None
    store = state.project.store
    versions = store.list_versions()
    pending = store.pending_results()
    rows = []
    for info in versions:
        version_state = store.version_state(info.id)
        models = [*store.version_results(info.id),
                  *(f"{key} (simulating)" for key in pending.get(info.id, {}))]
        rows.append({
            **{col: getattr(info, col) for col in PROJECT_CATALOG_COLUMNS
               if hasattr(info, col)},
            "edits": sum(1 for e in version_state.active if e.entity != "settings"),
            "models": ", ".join(models),
            "notes": bool(store.notes(info.id)),
        })
    return versions, pd.DataFrame(rows, columns=PROJECT_CATALOG_COLUMNS)


def _original_snapshot(rs: ReplayState) -> SimpleNamespace:
    return SimpleNamespace(
        claims=rs.original_claims, exposures=rs.original_exposures,
        layers=rs.original_layers, contract_metadata=rs.original_contract,
    )


def _build_project_library(
    state: WorkbenchState,
    on_load: Callable[[], None],
    on_change: Optional[Callable[[], None]] = None,
) -> pn.Column:
    """Saved Models for an open project: versions are checkpoints of its event log.

    Load restores a version (a ``restore_version`` event -- undoable, nothing deleted),
    Copy makes a new version from it, and versions are never deleted.
    """
    assert state.project is not None
    status = pn.pane.Alert(
        "Select a version below to Load (restore), Copy or mark Final.", alert_type="info"
    )
    versions, frame = _project_catalog(state)
    count_pane = pn.pane.Markdown(f"{len(versions)} saved version(s) in *{state.project.name}*")
    catalog_table = make_table(frame, name="Saved versions", titles=PROJECT_CATALOG_TITLES)
    version_select = pn.widgets.Select(
        name="Version", options={f"{v.id}: {v.label}": v.id for v in versions}
    )
    log_table = make_table(_log_frame([]), name="Edit log")
    diff_table = make_table(pd.DataFrame(columns=DIFF_COLUMNS), name="Original vs edited")
    mark_final_checkbox = pn.widgets.Checkbox(name="Mark as final", value=False)
    copy_label_input = pn.widgets.TextInput(name="New label (for Copy)", value="")
    load_button = pn.widgets.Button(name="Load", button_type="primary")
    copy_button = pn.widgets.Button(name="Copy", button_type="default")
    mark_final_button = pn.widgets.Button(name="Apply final status", button_type="default")

    def _selected_id() -> Optional[int]:
        return cast(Optional[int], version_select.value)

    def _refresh_audit_views(*_events) -> None:
        version_id = _selected_id()
        if version_id is None or state.project is None:
            log_table.value = _log_frame([])
            diff_table.value = pd.DataFrame(columns=DIFF_COLUMNS)
            return
        rs = state.project.store.version_state(version_id)
        log = rs.edit_records()
        log_table.value = _log_frame(log)
        rows = original_vs_current_rows(_original_snapshot(rs), rs, log)
        diff_table.value = pd.DataFrame(rows, columns=DIFF_COLUMNS)

    def _refresh_catalog() -> None:
        refreshed, refreshed_frame = _project_catalog(state)
        catalog_table.value = refreshed_frame
        count_pane.object = f"{len(refreshed)} saved version(s)"
        version_select.options = {f"{v.id}: {v.label}": v.id for v in refreshed}
        _refresh_audit_views()

    def _say(text: str, kind: Any) -> None:
        status.object, status.alert_type = text, kind

    def _on_load(_event):
        version_id = _selected_id()
        if version_id is None:
            _say("Select a version to load first.", "warning")
            return
        try:
            problems = load_project_version(state, version_id)
        except (ProjectError, ValueError) as exc:
            _say(f"Could not restore version #{version_id}: {exc}", "danger")
            return
        _say(f"Restored version #{version_id} (Undo goes back). See tabs 1-3 for its inputs "
             "and results and 7 for its rating models.", "success")
        if problems:
            _say(status.object + " " + " ".join(problems), "warning")
        on_load()

    def _on_copy(_event):
        version_id = _selected_id()
        if version_id is None or state.project is None:
            _say("Select a version to copy first.", "warning")
            return
        label = copy_label_input.value.strip() or f"Copy of #{version_id}"
        new_id = state.project.copy_version(version_id, label)
        _refresh_catalog()
        _say(f"Copied version #{version_id} to new version #{new_id} ('{label}').", "success")
        if on_change is not None:
            on_change()

    def _on_mark_final(_event):
        version_id = _selected_id()
        if version_id is None or state.project is None:
            _say("Select a version to mark first.", "warning")
            return
        state.project.store.set_final(version_id, mark_final_checkbox.value)
        write_version_export(state.project.store, version_id)  # manifest carries the flag
        _refresh_catalog()
        word = "final" if mark_final_checkbox.value else "not final"
        _say(f"Version #{version_id} marked {word}.", "success")

    version_select.param.watch(_refresh_audit_views, "value")
    _refresh_audit_views()
    load_button.on_click(_on_load)
    copy_button.on_click(_on_copy)
    mark_final_button.on_click(_on_mark_final)

    return pn.Column(
        "## Saved models",
        count_pane,
        pn.pane.Markdown(
            "Versions are checkpoints of the project's change history and are never deleted. "
            f"Each has a readable folder under `{state.project.store.versions_dir}`."
        ),
        catalog_table,
        pn.Row(version_select, mark_final_checkbox, mark_final_button),
        pn.Row(load_button, copy_label_input, copy_button),
        status,
        "### Edit log",
        log_table,
        "### Original vs edited",
        diff_table,
    )


def build_model_library_page(
    state: WorkbenchState,
    on_load: Callable[[], None],
    on_change: Optional[Callable[[], None]] = None,
) -> pn.Column:
    if state.project is not None:
        return _build_project_library(state, on_load, on_change)
    status = pn.pane.Alert(
        "Select a version below to Load, Copy, Delete, or mark Final.", alert_type="warning"
    )

    summaries = list_versions(DB_PATH)

    count_pane = pn.pane.Markdown(f"{len(summaries)} saved version(s)")
    catalog_table = make_table(
        _summaries_to_frame(summaries, edit_counts(DB_PATH)),
        name="Saved versions",
        titles=CATALOG_TITLES,
    )
    version_select = pn.widgets.Select(name="Version", options=_version_options(summaries))
    log_table = make_table(_log_frame([]), name="Edit log")
    diff_table = make_table(pd.DataFrame(columns=DIFF_COLUMNS), name="Original vs edited")
    mark_final_checkbox = pn.widgets.Checkbox(name="Mark as final", value=False)
    copy_label_input = pn.widgets.TextInput(name="New label (for Copy)", value="")

    load_button = pn.widgets.Button(name="Load", button_type="primary")
    copy_button = pn.widgets.Button(name="Copy", button_type="default")
    delete_button = pn.widgets.Button(name="Delete", button_type="danger")
    mark_final_button = pn.widgets.Button(name="Apply final status", button_type="default")

    def _selected_id() -> Optional[int]:
        return cast(Optional[int], version_select.value)

    def _refresh_catalog() -> None:
        refreshed = list_versions(DB_PATH)
        catalog_table.value = _summaries_to_frame(refreshed, edit_counts(DB_PATH))
        count_pane.object = f"{len(refreshed)} saved version(s)"
        version_select.options = _version_options(refreshed)
        # With no options left (the last version deleted) the Select keeps the stale id.
        if version_select.value not in {summary.id for summary in refreshed}:
            version_select.value = None
        _refresh_audit_views()

    def _refresh_audit_views(*_events) -> None:
        version_id = _selected_id()
        if version_id is None:
            log_table.value = _log_frame([])
            diff_table.value = pd.DataFrame(columns=DIFF_COLUMNS)
            return
        log = edit_log_for(DB_PATH, version_id)
        log_table.value = _log_frame(log)
        try:
            current, _, _ = load_version(DB_PATH, version_id)
            rows = original_vs_current_rows(load_original(DB_PATH, version_id), current, log)
        except IncompatibleSnapshotError:
            rows = []
        diff_table.value = pd.DataFrame(rows, columns=DIFF_COLUMNS)

    def _on_load(_event):
        version_id = _selected_id()
        if version_id is None:
            status.object = "Select a version to load first."
            status.alert_type = "warning"
            return
        try:
            problems = _load_into_state(state, version_id)
        except IncompatibleSnapshotError as exc:
            status.object = str(exc)
            status.alert_type = "danger"
            return
        status.object = (
            f"Loaded version #{version_id}. See tabs 1-3 for the loaded contract, "
            "6 for its saved charts and 7 for its rating models."
        )
        status.alert_type = "success"
        if problems:
            status.object += " " + " ".join(problems)
            status.alert_type = "warning"
        on_load()

    def _on_copy(_event):
        version_id = _selected_id()
        if version_id is None:
            status.object = "Select a version to copy first."
            status.alert_type = "warning"
            return
        new_label = copy_label_input.value.strip() or f"Copy of #{version_id}"
        new_id = copy_version(DB_PATH, version_id, new_label=new_label)
        _refresh_catalog()
        status.object = f"Copied version #{version_id} to new version #{new_id} ('{new_label}')."
        status.alert_type = "success"
        if on_change is not None:
            on_change()

    def _on_delete(_event):
        version_id = _selected_id()
        if version_id is None:
            status.object = "Select a version to delete first."
            status.alert_type = "warning"
            return
        delete_version(DB_PATH, version_id)
        was_loaded = state.loaded_version_id == version_id
        if was_loaded:
            # Deleting the version currently loaded into tabs 1-3 would
            # otherwise leave those tabs' widgets (notably results.py's
            # Recalculate saved version button) pointing at a version_id that no
            # longer exists -- rebuild them fresh via the same mechanism Load
            # uses, not just this tab's own catalog. The live results stay.
            state.loaded_version_id = None
            state.frozen_bundle = None  # its saved charts no longer exist
            state.notes_baseline = {}
        _refresh_catalog()
        status.object = f"Deleted version #{version_id}."
        status.alert_type = "success"
        if was_loaded:
            on_load()
        if on_change is not None:
            on_change()

    def _on_mark_final(_event):
        version_id = _selected_id()
        if version_id is None:
            status.object = "Select a version to mark first."
            status.alert_type = "warning"
            return
        set_final(DB_PATH, version_id, mark_final_checkbox.value)
        _refresh_catalog()
        final_word = "final" if mark_final_checkbox.value else "not final"
        status.object = f"Version #{version_id} marked {final_word}."
        status.alert_type = "success"

    version_select.param.watch(_refresh_audit_views, "value")
    _refresh_audit_views()
    load_button.on_click(_on_load)
    copy_button.on_click(_on_copy)
    delete_button.on_click(_on_delete)
    mark_final_button.on_click(_on_mark_final)

    return pn.Column(
        "## Saved models",
        count_pane,
        catalog_table,
        pn.Row(version_select, mark_final_checkbox, mark_final_button),
        pn.Row(load_button, copy_label_input, copy_button, delete_button),
        status,
        "### Edit log",
        log_table,
        "### Original vs edited",
        diff_table,
    )
