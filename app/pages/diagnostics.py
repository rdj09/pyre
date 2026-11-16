"""Diagnostics tab: grouped charts drawn from the live or saved ChartBundle.

A loaded version shows the charts frozen in the DB at save time, with their saved
view settings and notes. "Refresh from database" re-reads all of that (discarding
unsaved session changes); "Recompute from saved inputs" re-runs the version's saved
model settings on its stored inputs, lists what would change, and only writes back
on "Update saved charts". This page re-renders its own body in place -- rebuilding
the tab whose callback is running is unsafe -- and calls ``on_refresh`` so the
caller can rebuild the other tabs.
"""

from __future__ import annotations

import dataclasses
from typing import Callable, Optional

import pandas as pd
import panel as pn

from app.chart_cache import GROUPS, ChartDiff
from app.db import DB_PATH, IncompatibleSnapshotError, save_view_state
from app.pages.charts import build_chart_group
from app.persistence import Recompute, load_presentation, recompute_saved, write_recompute
from app.state import WorkbenchState

DIFF_COLUMNS = [f.name for f in dataclasses.fields(ChartDiff)]


def _badge_text(state: WorkbenchState) -> str:
    bundle = state.frozen_bundle
    if bundle is None:
        return "**Live charts** — drawn from the current session's inputs and model runs."
    when = (bundle.computed_at or "")[:16].replace("T", " ")
    vid = bundle.source.split(":", 1)[-1]
    return f"**Saved charts from version #{vid}** (computed {when} UTC)."


def _updating_text(state: WorkbenchState) -> str:
    progress = state.calc.progress()
    badge = progress.badge() if progress is not None else "updating"
    return f"*Simulation charts {badge} — showing the last results meanwhile.*"


def build_diagnostics_page(
    state: WorkbenchState, on_refresh: Optional[Callable[[], None]] = None
) -> pn.Column:
    if state.claims is None or state.exposures is None:
        return pn.Column(
            pn.pane.Alert("Load data and run pricing to see diagnostics.", alert_type="info"),
            sizing_mode="stretch_width",
        )

    loaded = state.loaded_version_id is not None
    badge = pn.pane.Markdown(_badge_text(state))
    status = pn.pane.Alert("", alert_type="info", visible=False)
    refresh_button = pn.widgets.Button(
        name="Refresh from database", button_type="default", visible=loaded
    )
    recompute_button = pn.widgets.Button(
        name="Recompute from saved inputs", button_type="default", visible=loaded
    )
    confirm_text = pn.pane.Markdown("**Discard unsaved note changes?**")
    confirm_yes = pn.widgets.Button(name="Yes, discard", button_type="danger")
    confirm_no = pn.widgets.Button(name="Cancel", button_type="default")
    confirm_row = pn.Row(confirm_text, confirm_yes, confirm_no, visible=False)
    diff_table = pn.pane.DataFrame(pd.DataFrame(columns=DIFF_COLUMNS), index=False, visible=False)
    update_button = pn.widgets.Button(
        name="Update saved charts", button_type="primary", visible=False
    )
    body = pn.Column(sizing_mode="stretch_width")
    pending: dict[str, Recompute] = {}

    def _show(message: str, alert_type: str) -> None:
        status.param.update(object=message, alert_type=alert_type, visible=True)

    def _render() -> None:
        bundle = state.chart_bundle()
        cards = []
        for group, title in GROUPS.items():
            card = pn.Card(
                build_chart_group(state, group, bundle, DB_PATH),
                title=title,
                collapsed=state.get_view("diagnostics", f"collapsed.{group}", False),
                sizing_mode="stretch_width",
            )

            def _on_collapsed(event, group=group) -> None:
                state.set_view("diagnostics", **{f"collapsed.{group}": event.new})

            card.param.watch(_on_collapsed, "collapsed")
            cards.append(card)
        body[:] = cards
        badge.object = _badge_text(state)

    def _refresh_now() -> None:
        confirm_row.visible = False
        if state.loaded_version_id is None:
            return
        problems = load_presentation(state, DB_PATH, state.loaded_version_id)
        diff_table.visible = update_button.visible = False
        _render()
        if problems:
            _show(" ".join(problems), "warning")
        else:
            _show(f"Reloaded charts, view settings, model runs and notes for version "
                  f"#{state.loaded_version_id} from the database.", "success")
        if on_refresh is not None:
            on_refresh()

    def _on_refresh(_event) -> None:
        if state.loaded_version_id is None:
            return
        if state.changed_note_sections():
            confirm_row.visible = True
            return
        _refresh_now()

    def _on_confirm_no(_event) -> None:
        confirm_row.visible = False

    def _on_recompute(_event) -> None:
        if state.loaded_version_id is None:
            return
        try:
            result = recompute_saved(DB_PATH, state.loaded_version_id)
        except (IncompatibleSnapshotError, ValueError) as exc:
            _show(str(exc), "danger")
            return
        pending["result"] = result
        diff_table.object = pd.DataFrame(
            [dataclasses.asdict(d) for d in result.diffs], columns=DIFF_COLUMNS
        )
        diff_table.visible = bool(result.diffs)
        update_button.visible = bool(result.diffs)
        if result.diffs:
            _show(f"Recomputing from version #{state.loaded_version_id}'s saved inputs would "
                  f"change {len(result.diffs)} chart(s) — see below.", "warning")
        else:
            _show("Recomputed from saved inputs: identical to the saved charts.", "success")

    def _on_update(_event) -> None:
        result = pending.pop("result", None)
        if result is None or state.loaded_version_id is None:
            return
        write_recompute(DB_PATH, state.loaded_version_id, result)
        save_view_state(DB_PATH, state.loaded_version_id, state.view_state)
        state.model_settings.update(result.settings)
        state.model_outputs = dict(result.outputs)
        state.frozen_bundle = result.bundle
        diff_table.visible = update_button.visible = False
        _render()
        _show(f"Saved charts for version #{state.loaded_version_id} updated.", "success")
        if on_refresh is not None:
            on_refresh()

    refresh_button.on_click(_on_refresh)
    confirm_yes.on_click(lambda _e: _refresh_now())
    confirm_no.on_click(_on_confirm_no)
    recompute_button.on_click(_on_recompute)
    update_button.on_click(_on_update)
    _render()

    updating = pn.pane.Markdown(_updating_text(state), visible=bool(state.stale_models),
                                css_classes=["freyja-updating"])

    def _on_calc(changed: set[str]) -> None:
        # A background simulation progressed or finished: refresh the badge, and the charts
        # once new outputs are in (never re-rendered for mere progress).
        updating.param.update(object=_updating_text(state), visible=bool(state.stale_models))
        if changed - {"progress", "original"}:
            _render()

    state.calc.watch("diagnostics", _on_calc)
    items: list = [
        pn.Row(badge, refresh_button, recompute_button),
        updating,
        confirm_row,
        status,
        diff_table,
        update_button,
        body,
    ]
    return pn.Column(*items, sizing_mode="stretch_width")
