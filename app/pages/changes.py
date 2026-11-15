"""Changes tab: every recorded change, its status, per-cell history and reverts.

In project mode the table is ``ProjectSession.changes_frame()`` -- one row per change event
(newest first) with the original value, the value before and after, and its status
(``active``, ``undone``, ``reverted``, ``superseded``). "Revert selected" sets the selected
cells back to their original values and "Revert all" deactivates every active edit; both are
new events (so Undo brings the edits back). Without a project the session's in-memory edit
log is shown read-only.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

import pandas as pd
import panel as pn

from app.project.events import CHANGE_COLUMNS, EDIT_KINDS
from app.project.store import ProjectError
from app.state import WorkbenchState
from app.tables import make_table

CHANGE_TITLES = {
    "seq": "#",
    "ts": "When (UTC)",
    "user": "By",
    "kind": "Change",
    "entity": "Data",
    "record_key": "Record",
    "field": "Field",
    "original": "Original",
    "before": "Before",
    "after": "After",
    "status": "Status",
}
HISTORY_COLUMNS = ["seq", "ts", "user", "kind", "value"]
LEGACY_COLUMNS = ["entity", "record_key", "field", "old_value", "new_value", "edited_at",
                  "edited_by"]
_REJECTED = (KeyError, ValueError, TypeError, IndexError, ProjectError)


def changes_frame(state: WorkbenchState) -> pd.DataFrame:
    """Newest-first change rows of the open project (empty without one)."""
    if state.project is None:
        return pd.DataFrame(columns=CHANGE_COLUMNS)
    frame = state.project.changes_frame()
    return frame.iloc[::-1].reset_index(drop=True)


def revert_rows(state: WorkbenchState, rows: pd.DataFrame) -> tuple[int, list[str]]:
    """Revert the cells of the selected change rows; ``(reverted count, problems)``."""
    assert state.project is not None
    done, problems, seen = 0, [], set()
    for _, row in rows.iterrows():
        if row["kind"] not in EDIT_KINDS or row["status"] != "active":
            problems.append(
                f"#{row['seq']} ({row['kind']}, {row['status']}) has nothing to revert."
            )
            continue
        entity = row["entity"]
        field = row["field"]
        if row["kind"] == "add_layer":
            field = "__added__"
        elif row["kind"] == "remove_layer":
            field = "__removed__"
        key = (entity, row["record_key"], field)
        if key in seen:
            continue
        seen.add(key)
        entity_, record_key, field_ = key
        try:
            if state.apply_project(
                lambda p: p.revert_cell(entity_, record_key, field_)  # noqa: B023 - runs now
            ):
                done += 1
        except _REJECTED as exc:
            problems.append(f"#{row['seq']}: {exc}")
    return done, problems


def build_changes_page(
    state: WorkbenchState, on_change: Optional[Callable[[], None]] = None
) -> pn.Column:
    status = pn.pane.Alert("", alert_type="info", visible=False)
    if state.project is None:
        log = pd.DataFrame([rec.to_row() for rec in state.edit_log], columns=LEGACY_COLUMNS)
        return pn.Column(
            "## Changes",
            pn.pane.Alert(
                "No project is open, so edits live only in this session and cannot be undone. "
                "Create or open a project (Projects, above) to record every change in its "
                "database, with Undo/Redo and a full history.",
                alert_type="warning",
            ),
            make_table(log, name="Edit log"),
        )

    table = make_table(changes_frame(state), name="Changes", titles=CHANGE_TITLES)
    table.selectable = "checkbox"
    history = make_table(pd.DataFrame(columns=HISTORY_COLUMNS), name="Cell history")
    history_title = pn.pane.Markdown("Select one change to see every value its cell has had.")
    revert_selected = pn.widgets.Button(name="Revert selected", button_type="warning")
    revert_all = pn.widgets.Button(name="Revert all", button_type="danger")
    summary = pn.pane.Markdown("")

    def _refresh() -> None:
        table.value = changes_frame(state)
        table.selection = []
        active = len(state.project.state.active) if state.project is not None else 0
        summary.object = (
            f"**{len(table.value)}** change(s) recorded in *{state.project.name}*, "
            f"**{active}** edit(s) in effect."
            if state.project is not None else ""
        )
        revert_all.disabled = active == 0

    def _show_history(*_events) -> None:
        rows = table.selected_dataframe
        if state.project is None or len(rows) != 1:
            history.value = pd.DataFrame(columns=HISTORY_COLUMNS)
            history_title.object = "Select one change to see every value its cell has had."
            return
        row = rows.iloc[0]
        if not row["entity"] or row["kind"] not in (*EDIT_KINDS, "revert_cell"):
            history.value = pd.DataFrame(columns=HISTORY_COLUMNS)
            history_title.object = f"Change #{row['seq']} ({row['kind']}) is not a cell change."
            return
        frame = state.project.cell_history(row["entity"], row["record_key"], row["field"])
        history.value = frame
        history_title.object = (
            f"Every value of **{row['entity']} {row['record_key']} {row['field']}**:"
        )

    def _on_revert_selected(_event) -> None:
        rows = table.selected_dataframe
        if rows.empty:
            status.object, status.alert_type, status.visible = (
                "Select one or more changes first.", "warning", True,
            )
            return
        done, problems = revert_rows(state, rows)
        message = f"Reverted {done} cell(s) to their original values."
        if problems:
            message += " " + " ".join(problems)
        status.object = message
        status.alert_type = "success" if done and not problems else "warning"
        status.visible = True
        _refresh()
        if done and on_change is not None:
            on_change()

    def _on_revert_all(_event) -> None:
        state.revert_all_edits()
        status.object = "Every edit was reverted (Undo brings them back)."
        status.alert_type, status.visible = "success", True
        _refresh()
        if on_change is not None:
            on_change()

    table.param.watch(_show_history, "selection")
    revert_selected.on_click(_on_revert_selected)
    revert_all.on_click(_on_revert_all)
    _refresh()

    return pn.Column(
        "## Changes",
        pn.pane.Markdown(
            "Every change is stored in the project before it takes effect. Nothing is ever "
            "deleted: undo, revert and restore are new changes. Filter with the column headers."
        ),
        summary,
        pn.Row(revert_selected, revert_all),
        status,
        table,
        "### Cell history",
        history_title,
        history,
        sizing_mode="stretch_width",
    )
