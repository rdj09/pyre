"""Markdown notes editor shared by every rating model and diagnostics group.

Typing updates ``state.notes`` only -- notes are commentary, never a pricing input,
so editing one does not go through ``mark_inputs_changed``. They are stored with
"Save Version", or straight onto the loaded version with this editor's
"Save notes to version" button (a new insert-only revision, no new version). With a
project open every accepted edit is committed at once as a working-note revision.
"""

from __future__ import annotations

from pathlib import Path

import panel as pn

from app.db import append_notes, notes_history
from app.notes import NOTE_SECTIONS, safe_markdown
from app.state import WorkbenchState


def _caption(state: WorkbenchState, section_key: str) -> str:
    stored = state.notes_baseline.get(section_key)
    if stored is None:
        return "Not saved yet."
    when = stored.edited_at[:16].replace("T", " ")
    where = " to the project" if state.project is not None else ""
    return f"Last saved{where} {when} UTC by {stored.edited_by}."


def build_notes_editor(state: WorkbenchState, section_key: str, db_path: Path) -> pn.Card:
    """``db_path`` comes from the calling page, so a page's DB patch in tests covers it."""
    section = NOTE_SECTIONS[section_key]
    editor = pn.widgets.TextAreaInput(
        name=f"{section.title} notes (Markdown)",
        value=state.notes.get(section_key, ""),
        placeholder=section.placeholder,
        auto_grow=True,
        min_height=120,
        sizing_mode="stretch_width",
    )
    preview = pn.pane.Markdown(
        safe_markdown(editor.value or "") or "*Nothing written yet.*",
        sizing_mode="stretch_width",
    )
    caption = pn.pane.Markdown(_caption(state, section_key), styles={"opacity": "0.7"})
    status = pn.pane.Markdown("")
    save_button = pn.widgets.Button(
        name="Save notes to version", button_type="default",
        visible=state.loaded_version_id is not None,
    )
    history = pn.Column(sizing_mode="stretch_width")

    def _refresh_history() -> None:
        if state.project is not None:  # the project's working-note revisions
            revisions = state.project.store.notes_history(None, section_key)
        elif state.loaded_version_id is None:
            history[:] = []
            return
        else:
            revisions = notes_history(db_path, state.loaded_version_id, section_key)
        history[:] = [
            pn.pane.Markdown(
                f"**{rec.edited_at[:16].replace('T', ' ')} — {rec.edited_by}**\n\n"
                + (safe_markdown(rec.markdown) or "*(cleared)*"),
                sizing_mode="stretch_width",
            )
            for rec in revisions[1:]  # the newest is what the editor shows
        ]

    def _on_input(event) -> None:
        preview.object = safe_markdown(event.new or "") or "*Nothing written yet.*"

    def _on_value(event) -> None:
        # Project mode: the revision is committed to the project before state changes.
        saved = state.set_note(section_key, event.new or "")
        if saved is not None:
            caption.object = _caption(state, section_key)
            status.object = ""
            _refresh_history()
            return
        status.object = (
            "*Unsaved changes.*" if section_key in state.changed_note_sections() else ""
        )

    def _on_save(_event) -> None:
        if state.loaded_version_id is None:
            return
        state.notes[section_key] = editor.value or ""
        records = [r for r in state.pending_notes() if r.section_key == section_key]
        if not records:
            status.object = "*Nothing to save.*"
            return
        append_notes(db_path, state.loaded_version_id, records)
        state.mark_notes_saved(records)
        caption.object = _caption(state, section_key)
        status.object = f"*Saved to version #{state.loaded_version_id}.*"
        _refresh_history()

    editor.param.watch(_on_input, "value_input")
    editor.param.watch(_on_value, "value")
    save_button.on_click(_on_save)
    _refresh_history()

    return pn.Card(
        pn.Tabs(("Write", editor), ("Preview", preview), dynamic=False),
        pn.Row(save_button, caption, status),
        pn.Card(history, title="Earlier revisions", collapsed=True, sizing_mode="stretch_width"),
        title=f"Notes — {section.title}",
        collapsed=False,
        sizing_mode="stretch_width",
    )
