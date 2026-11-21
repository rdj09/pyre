"""Panel entrypoint for the pyre treaty pricing workbench.

Run with:  panel serve app/main.py --show --autoreload
(or:       hatch run panel:serve)

Note: this entrypoint must not be named app.py -- Bokeh's script loader
registers the running script under a module name derived from its filename
("app"), which would collide with and shadow the `app` package itself,
breaking `from app.pages import ...` et al.
"""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Optional

import panel as pn

from app.calc.worker import shared_worker
from app.db import DB_PATH, init_db
from app.pages.changes import build_changes_page
from app.pages.compare import build_compare_page
from app.pages.contract_config import build_contract_config_page
from app.pages.data_loading import build_data_loading_page
from app.pages.diagnostics import build_diagnostics_page
from app.pages.model_library import build_model_library_page
from app.pages.models import build_models_page
from app.pages.project import build_project_bar, open_startup_project
from app.pages.results import build_results_page
from app.state import WorkbenchState
from app.theme import branded_template, use_local_resources

log = logging.getLogger(__name__)

use_local_resources()  # every JS/CSS asset from this server, no CDN (works offline)
pn.extension("tabulator")

TAB_TITLES = [
    "1. Load data", "2. Configure contract", "3. Run pricing", "4. Saved Models",
    "5. Compare", "6. Diagnostics", "7. Rating models", "8. Changes",
]


def _wire(
    state: WorkbenchState, after_change: Optional[Callable[[], None]] = None
) -> tuple[pn.Tabs, Callable[[], None]]:
    """Build the eight workbench tabs and wire their rebuild callbacks.

    Returns the tabs and a function rebuilding all of them (for changes made outside any
    tab: opening a project, Undo/Redo). ``after_change`` runs after every recorded change,
    so the project bar can refresh its Undo/Redo buttons.
    """

    def _changed():
        if after_change is not None:
            after_change()

    # Forward-reference closures: each of these is only *called* later (after
    # `tabs` exists below), never at definition time, so it's safe for them to
    # reference each other and `tabs` out of definition order.
    def _data_page():
        return build_data_loading_page(state, on_edit=_on_data_edit)

    def _contract_page():
        return build_contract_config_page(state, on_edit=_on_contract_edit)

    def _results_page():
        return build_results_page(state, on_save=_refresh_catalog_tabs, on_run=_on_recalculated)

    def _build_editable_tabs():
        return [
            (TAB_TITLES[0], _data_page()),
            (TAB_TITLES[1], _contract_page()),
            (TAB_TITLES[2], _results_page()),
        ]

    def _library_page():
        return build_model_library_page(state, on_load=_on_load, on_change=_refresh_catalog_tabs)

    def _diagnostics_page():
        return build_diagnostics_page(state, on_refresh=_on_diagnostics_refresh)

    def _models_page():
        return build_models_page(state, on_run=_on_model_run)

    def _changes_page():
        return build_changes_page(state, on_change=_on_changes_tab_change)

    deferred: dict[int, Callable[[], pn.viewable.Viewable]] = {}

    def _set_tab(index: int, builder: Callable[[], pn.viewable.Viewable]) -> None:
        # The chart-heavy tabs are rebuilt when next shown (in a served session), so an
        # edit only pays for the tabs on screen; their results are current either way.
        if pn.state.curdoc is not None and tabs.active != index:
            deferred[index] = builder
            return
        deferred.pop(index, None)
        tabs[index] = (TAB_TITLES[index], builder())

    def _on_active(event) -> None:
        builder = deferred.pop(event.new, None)
        if builder is not None:
            tabs[event.new] = (TAB_TITLES[event.new], builder())

    def _rebuild_diagnostics():
        _set_tab(5, _diagnostics_page)

    def _rebuild_models():
        _set_tab(6, _models_page)

    def _rebuild_changes():
        tabs[7] = (TAB_TITLES[7], _changes_page())

    def _on_recalculated():
        # "Recalculate now" refreshed every result: the charts and model pages follow.
        _rebuild_diagnostics()
        _rebuild_models()

    def _on_model_run():
        # A run can record model-setting changes (project mode): the Changes tab follows.
        _rebuild_diagnostics()
        _rebuild_changes()
        _changed()

    def _on_diagnostics_refresh():
        # Refresh / Update saved charts on tab 6 replace model runs and notes: the
        # pages showing them (results notes, rating models) must follow. Tab 6
        # re-renders itself.
        tabs[2] = (TAB_TITLES[2], _results_page())
        _rebuild_models()

    def _rebuild_results_and_diagnostics():
        tabs[2] = (TAB_TITLES[2], _results_page())
        _rebuild_diagnostics()
        _rebuild_models()  # input edits flag model runs stale

    # Never rebuild the tab whose callback is running (unsafe mid-callback; that page
    # refreshes its own tables), and never throw away unsaved form input needlessly.
    def _on_data_edit(reverted: bool = False):
        if reverted:
            # A revert can change the layers, so the contract tab must follow.
            tabs[1] = (TAB_TITLES[1], _contract_page())
        _rebuild_results_and_diagnostics()
        _rebuild_changes()
        _changed()

    def _on_contract_edit(reverted: bool = False):
        _rebuild_results_and_diagnostics()
        _rebuild_changes()
        _changed()

    def _on_changes_tab_change():
        # A revert from the Changes tab (which refreshes itself) touches any input.
        for i, pair in enumerate(_build_editable_tabs()):
            tabs[i] = pair
        _rebuild_diagnostics()
        _rebuild_models()
        _changed()

    def _on_load():
        new_tabs = _build_editable_tabs()
        for i, pair in enumerate(new_tabs):
            tabs[i] = pair
        _rebuild_diagnostics()
        _rebuild_models()
        _rebuild_changes()
        _changed()

    def _refresh_catalog_tabs():
        # Saving a version (tab 2), or Copying/Deleting one (tab 3 itself),
        # changes the set of saved versions -- rebuild both the Saved Models
        # catalog/picker and the Compare picker so neither keeps showing
        # stale (session-start, or pre-change) options.
        tabs[3] = (TAB_TITLES[3], _library_page())
        tabs[4] = (TAB_TITLES[4], build_compare_page(state))
        _changed()

    def _reload_all():
        _on_load()
        tabs[3] = (TAB_TITLES[3], _library_page())
        tabs[4] = (TAB_TITLES[4], build_compare_page(state))

    tabs = pn.Tabs(*_build_editable_tabs())
    tabs.append((TAB_TITLES[3], _library_page()))
    tabs.append((TAB_TITLES[4], build_compare_page(state)))
    tabs.append((TAB_TITLES[5], _diagnostics_page()))
    tabs.append((TAB_TITLES[6], _models_page()))
    tabs.append((TAB_TITLES[7], _changes_page()))
    tabs.param.watch(_on_active, "active")
    # A saved version's simulated results arrived (in the background): its catalog entry
    # and the Compare picker follow.
    state.calc.watch("catalog", lambda changed: _refresh_catalog_tabs()
                     if "saved" in changed else None)
    return tabs, _reload_all


def build_tabs(state: WorkbenchState) -> pn.Tabs:
    """The workbench tabs alone (no project bar)."""
    return _wire(state)[0]


def build_workbench(state: WorkbenchState, startup_message: Optional[str] = None) -> pn.Column:
    """Project bar (which project, Undo/Redo, project picker) above the tabs."""
    bars: list = []
    tabs, reload_all = _wire(state, after_change=lambda: bars[0].refresh() if bars else None)

    def _on_bar_change():
        reload_all()

    bar = build_project_bar(state, on_change=_on_bar_change, startup_message=startup_message)
    bars.append(bar)
    return pn.Column(bar.view, tabs, sizing_mode="stretch_width")


CALC_POLL_MS = 50  # how often a session folds in background simulation progress


def start_live_calculation(state: WorkbenchState) -> None:
    """Simulate in the shared background worker and poll it from this session (served
    sessions only; a plain import or a test keeps the inline calculator)."""
    if pn.state.curdoc is None:
        return
    state.calc.use_worker(shared_worker())
    pn.state.add_periodic_callback(state.calc.tick, period=CALC_POLL_MS)


def build_app(force_project: Optional[Path] = None) -> pn.template.BootstrapTemplate:
    """One session's workbench. ``force_project``: open that (most recent) project even if
    another computer has it open (``python -m desktop --force``)."""
    state = WorkbenchState()
    init_db(DB_PATH)
    start_live_calculation(state)
    # the most recently used project, if any
    message = open_startup_project(state, force_path=force_project)
    if pn.state.curdoc is not None:  # closing the browser tab releases the project
        pn.state.on_session_destroyed(lambda _context: _end_session(state))
    return branded_template(build_workbench(state, startup_message=message))


def session_safe_watchers(calc) -> None:
    """Make ``calc``'s watchers run inside the Panel session that registered them.

    The new front end (``app/api``) shares one ``WorkbenchState`` with the classic workbench
    at ``/classic``: an edit or a simulation step arriving through the API notifies the
    calculation's watchers outside any Bokeh session, so each watcher a classic page
    registers is re-routed to its own document (``add_next_tick_callback``). Idempotent.
    """
    if getattr(calc, "_session_safe", False):
        return
    register = calc.watch

    def watch(name, fn):
        doc = pn.state.curdoc
        if doc is None:
            return register(name, fn)

        def in_session(changed):
            if pn.state.curdoc is doc:
                fn(changed)
                return
            try:
                doc.add_next_tick_callback(lambda: fn(changed))
            except Exception:  # the session has gone: nothing to update
                log.debug("dropped a calculation update for a closed session")

        return register(name, in_session)

    calc.watch = watch
    calc._session_safe = True


NEW_UI_LINK = (
    '<a class="freyja-new-ui" href="/" title="Back to the new workbench">New workbench</a>'
)


def build_classic_app(state: WorkbenchState) -> pn.template.BootstrapTemplate:
    """The classic workbench over ``state``, shared with the new front end (``/classic``).

    Unlike ``build_app`` it neither opens the startup project (the API did) nor closes the
    project when its browser session ends (the new front end still has it open), and its
    header links back to the new workbench.
    """
    session_safe_watchers(state.calc)
    template = branded_template(build_workbench(state))
    header = template.header
    assert header is not None  # branded_template always has one
    header.insert(0, pn.pane.HTML(NEW_UI_LINK, margin=(0, 12, 0, 0)))
    return template


def _end_session(state: WorkbenchState) -> None:
    state.calc.close()
    state.close_project()


if pn.state.curdoc is not None:  # served by `panel serve`; skipped on a plain import
    build_app().servable()
