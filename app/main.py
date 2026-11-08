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
from app.pages.results import build_results_page
from app.state import WorkbenchState
from app.theme import branded_template

pn.extension("tabulator")


def build_app() -> pn.template.BootstrapTemplate:
    state = WorkbenchState()
    init_db(DB_PATH)

    # Forward-reference closures: each of these is only *called* later (after
    # `tabs` exists below), never at definition time, so it's safe for them to
    # reference each other and `tabs` out of definition order.
    def _build_editable_tabs():
        return [
            ("1. Load data", build_data_loading_page(state, on_edit=_edit_from(0))),
            ("2. Configure contract", build_contract_config_page(state, on_edit=_edit_from(1))),
            (
                "3. Run pricing",
                build_results_page(
                    state, on_save=_refresh_catalog_tabs, on_run=_rebuild_diagnostics
                ),
            ),
        ]

    def _rebuild_diagnostics():
        tabs[5] = ("6. Diagnostics", build_diagnostics_page(state))

    def _edit_from(firing_index: int):
        # After an accepted edit, rebuild every tab that shows edited state EXCEPT the one
        # whose callback is running (replacing it mid-callback is unsafe; that page already
        # refreshes its own tables). Rebuilding the contract tab after a data-page edit
        # keeps its Layers table in step with a revert made on the data page.
        def _on_edit():
            builders = [
                lambda: build_data_loading_page(state, on_edit=_edit_from(0)),
                lambda: build_contract_config_page(state, on_edit=_edit_from(1)),
                lambda: build_results_page(
                    state, on_save=_refresh_catalog_tabs, on_run=_rebuild_diagnostics
                ),
            ]
            names = ["1. Load data", "2. Configure contract", "3. Run pricing"]
            for i, build in enumerate(builders):
                if i != firing_index:
                    tabs[i] = (names[i], build())
            _rebuild_diagnostics()

        return _on_edit

    def _on_load():
        new_tabs = _build_editable_tabs()
        for i, pair in enumerate(new_tabs):
            tabs[i] = pair
        _rebuild_diagnostics()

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
    tabs.append(("6. Diagnostics", build_diagnostics_page(state)))

    return branded_template(tabs)


build_app().servable()
