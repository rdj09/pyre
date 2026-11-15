"""Claims/exposures data loading page for the treaty pricing workbench."""

from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path
from typing import Optional

import pandas as pd
import panel as pn

from app.audit import (
    CLAIMS_EDITABLE,
    EXPOSURES_EDITABLE,
    apply_claims_edit,
    apply_exposures_edit,
)
from app.project.store import ProjectError
from app.service import (
    CLAIMS_REQUIRED_COLUMNS,
    EXPOSURES_REQUIRED_COLUMNS,
    parse_claims_csv,
    parse_exposures_csv,
)
from app.state import WorkbenchState
from app.tables import highlight_edits, make_table

DEMO_DIR = Path(__file__).resolve().parent.parent.parent / "examples" / "panel_demo"
DEMO_CLAIMS_CSV = DEMO_DIR / "claims_demo.csv"
DEMO_EXPOSURES_CSV = DEMO_DIR / "exposures_demo.csv"


_REJECTED = (KeyError, ValueError, TypeError, IndexError, ProjectError)


def _out_of_sync(frame: pd.DataFrame, row: int, column: str, old) -> bool:
    """Cross-check the edit's ``old`` against the state frame (numeric columns only).

    A mismatch means the table was showing something other than the state frame, so the
    edit must not be applied on top of it. Non-numeric cells are skipped: the frontend's
    representation of dates/strings is not reliably comparable.
    """
    if old is None or column not in frame.columns or not 0 <= row < len(frame):
        return False
    if not pd.api.types.is_float_dtype(frame[column]):
        return False
    try:
        old_f = float(old)
    except (TypeError, ValueError):
        return False
    current = float(frame[column].iloc[row])
    if pd.isna(old_f) and pd.isna(current):
        return False
    return old_f != current


def _project_cell_edit(
    state: WorkbenchState, entity: str, row: int, column: str, value
) -> Optional[str]:
    """Project mode: validate, commit the ``set`` event to project.db, then update state."""
    try:
        state.apply_project(lambda p: p.set_cell(entity, row, column, value))
    except _REJECTED as exc:
        return f"Edit rejected: {exc}"
    return None


def _handle_claims_edit(
    state: WorkbenchState, row: int, column: str, value, old=None
) -> Optional[str]:
    """Apply a claims cell edit to ``state``; return the rejection message or None."""
    if state.claims_frame is None:
        return "Edit rejected: no claims loaded"
    if _out_of_sync(state.claims_frame, row, column, old):
        return "Edit rejected: the table was out of date; it has been refreshed"
    if state.project is not None:
        return _project_cell_edit(state, "claims", row, column, value)
    try:
        new_frame, claims, record = apply_claims_edit(
            state.claims_frame, row, column, value, state.claims
        )
    except _REJECTED as exc:
        return f"Edit rejected: {exc}"
    if record is not None:
        state.claims_frame = new_frame
        state.claims = claims
        state.edit_log.append(record)
        state.mark_inputs_changed()
    return None


def _handle_exposures_edit(
    state: WorkbenchState, row: int, column: str, value, old=None
) -> Optional[str]:
    """Apply an exposures cell edit to ``state``; return the rejection message or None."""
    if state.exposures_frame is None:
        return "Edit rejected: no exposures loaded"
    if _out_of_sync(state.exposures_frame, row, column, old):
        return "Edit rejected: the table was out of date; it has been refreshed"
    if state.project is not None:
        return _project_cell_edit(state, "exposures", row, column, value)
    try:
        new_frame, exposures, record = apply_exposures_edit(
            state.exposures_frame, row, column, value, state.exposures
        )
    except _REJECTED as exc:
        return f"Edit rejected: {exc}"
    if record is not None:
        state.exposures_frame = new_frame
        state.exposures = exposures
        state.edit_log.append(record)
        state.mark_inputs_changed()
    return None


def _table_copy(frame: Optional[pd.DataFrame]) -> pd.DataFrame:
    """A table's own copy of a state frame.

    Panel writes a frontend edit into ``table.value`` in place *before* ``on_edit`` fires;
    a table sharing the state frame would make every edit look like a no-op.
    """
    return pd.DataFrame() if frame is None else frame.copy(deep=True)


def build_data_loading_page(
    state: WorkbenchState, on_edit: Optional[Callable[..., None]] = None
) -> pn.Column:
    # Data seeded directly onto the state (no frame yet) becomes the editing baseline.
    # (In project mode the frames always come from the project's replay.)
    if state.claims is not None and state.claims_frame is None:
        state.set_loaded_data(claims=state.claims)
    if state.exposures is not None and state.exposures_frame is None:
        state.set_loaded_data(exposures=state.exposures)

    status = pn.pane.Alert("No data loaded yet.", alert_type="warning")

    claims_file = pn.widgets.FileInput(name="Claims CSV", accept=".csv")
    exposures_file = pn.widgets.FileInput(name="Exposures CSV", accept=".csv")
    load_demo_button = pn.widgets.Button(name="Load demo data", button_type="primary")
    revert_button = pn.widgets.Button(
        label="Revert all edits", color="warning", visible=state.has_edits()
    )

    claims_table = make_table(
        _table_copy(state.claims_frame),
        name="Claims data",
        editable=CLAIMS_EDITABLE,
    )
    exposures_table = make_table(
        _table_copy(state.exposures_frame),
        name="Exposures data",
        editable=EXPOSURES_EDITABLE,
    )
    highlight_edits(claims_table, "claims", lambda: state.edit_log)
    highlight_edits(exposures_table, "exposures", lambda: state.edit_log)

    def _refresh_tables():
        if state.claims_frame is not None:
            claims_table.value = _table_copy(state.claims_frame)
        if state.exposures_frame is not None:
            exposures_table.value = _table_copy(state.exposures_frame)
        claims_table.visible = state.claims_frame is not None
        exposures_table.visible = state.exposures_frame is not None
        revert_button.visible = state.has_edits()

    def _refresh_status():
        n_claims = len(state.claims) if state.claims is not None else 0
        n_exposures = len(state.exposures) if state.exposures is not None else 0
        if state.claims is None and state.exposures is None:
            status.object = "No data loaded yet."
            status.alert_type = "warning"
        elif state.claims is not None and state.exposures is not None:
            status.object = (
                f"Loaded {n_claims} claim(s) and {n_exposures} exposure(s). "
                "Ready to configure a contract."
            )
            status.alert_type = "success"
        elif state.claims is not None:
            status.object = (
                f"Loaded {n_claims} claim(s). Upload an exposures CSV "
                "(or click Load demo data) to continue."
            )
            status.alert_type = "warning"
        else:
            status.object = (
                f"Loaded {n_exposures} exposure(s). Upload a claims CSV "
                "(or click Load demo data) to continue."
            )
            status.alert_type = "warning"

    def _after_load():
        # New data replaces the inputs wholesale: any earlier run no longer matches them.
        state.mark_inputs_changed()
        _refresh_status()
        _refresh_tables()
        if on_edit is not None:
            on_edit(True)

    def _on_claims_upload(_event):
        if claims_file.value is None:
            return
        try:
            state.set_loaded_data(
                claims=parse_claims_csv(io.BytesIO(claims_file.value)),
                source=f"upload: {claims_file.filename or 'claims.csv'}",
            )
        except (ValueError, ProjectError) as exc:
            status.object = f"Failed to load claims CSV: {exc}"
            status.alert_type = "danger"
            return
        _after_load()

    def _on_exposures_upload(_event):
        if exposures_file.value is None:
            return
        try:
            state.set_loaded_data(
                exposures=parse_exposures_csv(io.BytesIO(exposures_file.value)),
                source=f"upload: {exposures_file.filename or 'exposures.csv'}",
            )
        except (ValueError, ProjectError) as exc:
            status.object = f"Failed to load exposures CSV: {exc}"
            status.alert_type = "danger"
            return
        _after_load()

    def _on_load_demo(_event):
        try:
            state.set_loaded_data(
                claims=parse_claims_csv(DEMO_CLAIMS_CSV),
                exposures=parse_exposures_csv(DEMO_EXPOSURES_CSV),
                source="demo data",
            )
        except (ValueError, FileNotFoundError, ProjectError) as exc:
            status.object = f"Failed to load demo data: {exc}"
            status.alert_type = "danger"
            return
        _after_load()

    def _after_edit(table, frame_fn, error):
        if error:
            status.object = error
            status.alert_type = "danger"
        else:
            _refresh_status()
        table.value = _table_copy(frame_fn())
        revert_button.visible = state.has_edits()
        if error is None and on_edit is not None:
            on_edit(False)

    def _on_claims_edit(event):
        error = _handle_claims_edit(
            state, event.row, event.column, event.value, getattr(event, "old", None)
        )
        _after_edit(claims_table, lambda: state.claims_frame, error)

    def _on_exposures_edit(event):
        error = _handle_exposures_edit(
            state, event.row, event.column, event.value, getattr(event, "old", None)
        )
        _after_edit(exposures_table, lambda: state.exposures_frame, error)

    def _on_revert(_event):
        state.revert_all_edits()
        _refresh_status()
        _refresh_tables()
        if on_edit is not None:
            on_edit(True)

    claims_table.on_edit(_on_claims_edit)
    exposures_table.on_edit(_on_exposures_edit)
    revert_button.on_click(_on_revert)
    claims_file.param.watch(_on_claims_upload, "value")
    exposures_file.param.watch(_on_exposures_upload, "value")
    load_demo_button.on_click(_on_load_demo)

    _refresh_status()
    _refresh_tables()

    return pn.Column(
        "## Load claims and exposures",
        pn.Row(
            pn.Column(
                claims_file,
                pn.pane.Markdown(
                    f"*Required columns: {', '.join(CLAIMS_REQUIRED_COLUMNS)}*",
                    margin=(0, 0, 10, 0),
                    sizing_mode="stretch_width",
                ),
                width=400,
            ),
            pn.Column(
                exposures_file,
                pn.pane.Markdown(
                    f"*Required columns: {', '.join(EXPOSURES_REQUIRED_COLUMNS)}*",
                    margin=(0, 0, 10, 0),
                    sizing_mode="stretch_width",
                ),
                width=400,
            ),
        ),
        load_demo_button,
        status,
        revert_button,
        "### Claims",
        claims_table,
        "### Exposures",
        exposures_table,
    )
