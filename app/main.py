"""Panel entrypoint for the pyre treaty pricing workbench.

Run with:  panel serve app/main.py --show --autoreload
(or:       hatch run panel:serve)

Note: this entrypoint must not be named app.py -- Bokeh's script loader
registers the running script under a module name derived from its filename
("app"), which would collide with and shadow the `app` package itself,
breaking `from app.pages import ...` et al.
"""

import panel as pn

from app.db import DB_PATH, init_db
from app.pages.compare import build_compare_page
from app.pages.contract_config import build_contract_config_page
from app.pages.data_loading import build_data_loading_page
from app.pages.diagnostics import build_diagnostics_page
from app.pages.model_library import build_model_library_page
from app.pages.models import build_models_page
from app.pages.results import build_results_page
from app.state import WorkbenchState
from app.theme import branded_template

pn.extension("tabulator")


def build_tabs(state: WorkbenchState) -> pn.Tabs:
    """Build the seven workbench tabs and wire their rebuild callbacks."""

    # Forward-reference closures: each of these is only *called* later (after
    # `tabs` exists below), never at definition time, so it's safe for them to
    # reference each other and `tabs` out of definition order.
    def _data_page():
        return build_data_loading_page(state, on_edit=_on_data_edit)

    def _contract_page():
        return build_contract_config_page(state, on_edit=_on_contract_edit)

    def _results_page():
        return build_results_page(state, on_save=_refresh_catalog_tabs, on_run=_rebuild_diagnostics)

    def _build_editable_tabs():
        return [
            ("1. Load data", _data_page()),
            ("2. Configure contract", _contract_page()),
            ("3. Run pricing", _results_page()),
        ]

    def _diagnostics_page():
        return build_diagnostics_page(state, on_refresh=_on_diagnostics_refresh)

    def _models_page():
        return build_models_page(state, on_run=_rebuild_diagnostics)

    def _rebuild_diagnostics():
        tabs[5] = ("6. Diagnostics", _diagnostics_page())

    def _rebuild_models():
        tabs[6] = ("7. Rating models", _models_page())

    def _on_diagnostics_refresh():
        # Refresh / Update saved charts on tab 6 replace model runs and notes: the
        # pages showing them (results notes, rating models) must follow. Tab 6
        # re-renders itself.
        tabs[2] = ("3. Run pricing", _results_page())
        _rebuild_models()

    def _rebuild_results_and_diagnostics():
        tabs[2] = ("3. Run pricing", _results_page())
        _rebuild_diagnostics()
        _rebuild_models()  # input edits flag model runs stale

    # Never rebuild the tab whose callback is running (unsafe mid-callback; that page
    # refreshes its own tables), and never throw away unsaved form input needlessly.
    def _on_data_edit(reverted: bool = False):
        if reverted:
            # A revert can change the layers, so the contract tab must follow.
            tabs[1] = ("2. Configure contract", _contract_page())
        _rebuild_results_and_diagnostics()

    def _on_contract_edit(reverted: bool = False):
        _rebuild_results_and_diagnostics()

    def _on_load():
        new_tabs = _build_editable_tabs()
        for i, pair in enumerate(new_tabs):
            tabs[i] = pair
        _rebuild_diagnostics()
        _rebuild_models()

    def _refresh_catalog_tabs():
        # Saving a version (tab 2), or Copying/Deleting one (tab 3 itself),
        # changes the set of saved versions -- rebuild both the Saved Models
        # catalog/picker and the Compare picker so neither keeps showing
        # stale (session-start, or pre-change) options.
        tabs[3] = (
            "4. Saved Models",
            build_model_library_page(state, on_load=_on_load, on_change=_refresh_catalog_tabs),
        )
        tabs[4] = ("5. Compare", build_compare_page(state))

    tabs = pn.Tabs(*_build_editable_tabs())
    tabs.append(
        (
            "4. Saved Models",
            build_model_library_page(state, on_load=_on_load, on_change=_refresh_catalog_tabs),
        )
    )
    tabs.append(("5. Compare", build_compare_page(state)))
    tabs.append(("6. Diagnostics", _diagnostics_page()))
    tabs.append(("7. Rating models", _models_page()))
    return tabs


def build_app() -> pn.template.BootstrapTemplate:
    state = WorkbenchState()
    init_db(DB_PATH)
    return branded_template(build_tabs(state))


if pn.state.curdoc is not None:  # served by `panel serve`; skipped on a plain import
    build_app().servable()
