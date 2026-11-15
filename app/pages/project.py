"""Project bar shown above the workbench tabs: which project is open, Undo / Redo, and the
project picker (New, Open, Recent, Import legacy database).

Opening/creating a project or Undo/Redo replace the whole working state, so they call
``on_change`` and the caller (``app/main.py``) rebuilds every tab; the bar itself is not a
tab, so rebuilding them never pulls the widget whose callback is running.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import panel as pn

from app.db import DB_PATH
from app.project import recent
from app.project.migrate import import_legacy_db
from app.project.session import ProjectSession
from app.project.store import ProjectError
from app.state import WorkbenchState

_FAILED = (ProjectError, ValueError, OSError)


@dataclass
class ProjectBar:
    view: pn.Column
    refresh: Callable[[], None]


def open_into(state: WorkbenchState, session: ProjectSession) -> Optional[str]:
    """Make ``session`` the state's project and remember it; returns its lock warning."""
    state.open_project(session)
    recent.remember(session.path)
    return session.lock_warning


def open_startup_project(state: WorkbenchState) -> Optional[str]:
    """Open the most recently used project, if any (best effort). Returns a message."""
    for path in recent.recent_projects()[:1]:
        try:
            warning = open_into(state, ProjectSession.open(path))
        except _FAILED as exc:
            return f"Could not reopen {path}: {exc}"
        return warning
    return None


def _status_text(state: WorkbenchState) -> str:
    if state.project is None:
        return (
            "**No project open** — edits are kept in memory only and are lost when you close "
            "Freyja. Create or open a project below."
        )
    edits = len(state.project.state.active)
    return f"**Project:** {state.project.name} — `{state.project.path}` · {edits} edit(s) in effect"


def build_project_bar(
    state: WorkbenchState,
    on_change: Optional[Callable[[], None]] = None,
    startup_message: Optional[str] = None,
) -> ProjectBar:
    status = pn.pane.Markdown(_status_text(state), sizing_mode="stretch_width")
    message = pn.pane.Alert(
        startup_message or "", alert_type="warning", visible=bool(startup_message)
    )
    undo_button = pn.widgets.Button(name="Undo", button_type="default", width=90)
    redo_button = pn.widgets.Button(name="Redo", button_type="default", width=90)

    new_name = pn.widgets.TextInput(name="New project name", placeholder="e.g. Acme XoL 2027")
    new_folder = pn.widgets.TextInput(
        name="In folder", value=str(recent.default_projects_dir()), width=420
    )
    create_button = pn.widgets.Button(name="Create project", button_type="primary")
    open_path = pn.widgets.TextInput(name="Project folder (.freyja)", width=420)
    open_button = pn.widgets.Button(name="Open project", button_type="default")
    recent_select = pn.widgets.Select(name="Recent projects", width=420)
    open_recent_button = pn.widgets.Button(name="Open recent", button_type="default")
    legacy_path = pn.widgets.TextInput(name="Legacy database", value=str(DB_PATH), width=420)
    legacy_name = pn.widgets.TextInput(name="Imported project name", value="Imported workbench")
    legacy_button = pn.widgets.Button(name="Import legacy database", button_type="default")
    picker = pn.Card(
        pn.Row(new_name, new_folder, create_button),
        pn.Row(open_path, open_button),
        pn.Row(recent_select, open_recent_button),
        pn.Row(legacy_path, legacy_name, legacy_button),
        title="Projects",
        collapsed=state.project is not None,
        sizing_mode="stretch_width",
    )

    def _say(text: str, kind: Any) -> None:
        message.object, message.alert_type, message.visible = text, kind, bool(text)

    def refresh() -> None:
        status.object = _status_text(state)
        project = state.project
        undo_button.disabled = project is None or not project.state.can_undo
        redo_button.disabled = project is None or not project.state.can_redo
        undo_button.description = (project.undo_description() if project else None) or "Undo"
        redo_button.description = (project.redo_description() if project else None) or "Redo"
        recent_select.options = {str(p): str(p) for p in recent.recent_projects()}

    def _opened(session: ProjectSession, verb: str) -> None:
        warning = open_into(state, session)
        picker.collapsed = True
        _say(warning or f"{verb} project {session.name}.", "warning" if warning else "success")
        if on_change is not None:
            on_change()
        refresh()

    def _on_create(_event) -> None:
        try:
            session = ProjectSession.create(
                recent.project_path(new_name.value or "", new_folder.value),
                (new_name.value or "").strip(),
            )
        except _FAILED as exc:
            _say(f"Could not create the project: {exc}", "danger")
            return
        _opened(session, "Created")

    def _open(path: str) -> None:
        if not path.strip():
            _say("Enter the project folder to open.", "warning")
            return
        try:
            session = ProjectSession.open(Path(path.strip()))
        except _FAILED as exc:
            _say(f"Could not open {path}: {exc}", "danger")
            return
        _opened(session, "Opened")

    def _on_import_legacy(_event) -> None:
        try:
            name = (legacy_name.value or "").strip()
            target = recent.project_path(name, new_folder.value)
            report = import_legacy_db(Path((legacy_path.value or "").strip()), target, name=name)
            session = ProjectSession.open(report.project_path)
        except _FAILED as exc:
            _say(f"Could not import the legacy database: {exc}", "danger")
            return
        _opened(session, "Imported")
        text = f"Imported {len(report.versions)} version(s) into {session.name}."
        if report.warnings:
            text += " " + " ".join(report.warnings)
        _say(text, "warning" if report.warnings or session.lock_warning else "success")

    def _undo_redo(action: str) -> None:
        if state.project is None:
            return
        try:
            state.apply_project(lambda p: getattr(p, action)())
        except _FAILED as exc:
            _say(str(exc), "danger")
            refresh()
            return
        _say("", "info")
        if on_change is not None:
            on_change()
        refresh()

    create_button.on_click(_on_create)
    open_button.on_click(lambda _e: _open(open_path.value or ""))
    open_recent_button.on_click(lambda _e: _open(recent_select.value or ""))
    legacy_button.on_click(_on_import_legacy)
    undo_button.on_click(lambda _e: _undo_redo("undo"))
    redo_button.on_click(lambda _e: _undo_redo("redo"))
    refresh()

    view = pn.Column(
        pn.Row(status, undo_button, redo_button, sizing_mode="stretch_width"),
        message,
        picker,
        sizing_mode="stretch_width",
    )
    return ProjectBar(view=view, refresh=refresh)
