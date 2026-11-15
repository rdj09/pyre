"""Pricing results page for the treaty pricing workbench."""

from __future__ import annotations

import dataclasses
import io
from typing import Callable, Optional

import pandas as pd
import panel as pn
from bokeh.models.widgets.tables import NumberFormatter

from app.audit import EditRecord
from app.db import (
    DB_PATH,
    IncompatibleSnapshotError,
    ModelSnapshot,
    load_version,
    save_results,
    save_version,
)
from app.diagnostics import results_summary
from app.models_service import MODEL_TITLES, experience_output
from app.pages.notes import build_notes_editor
from app.persistence import (
    recompute_saved,
    save_kwargs,
    save_project_version,
    write_recompute,
)
from app.service import run_pricing
from app.state import STALE_TEXT, WorkbenchState
from app.tables import make_table
from pyre import Claims, ExperienceModelData, Exposures, RIContract
from pyre.io_excel import write_experience_rating_results
from pyre.io_excel._workbook import write_table
from pyre.io_excel.results_io import BY_LAYER_YEAR_COLUMNS
from pyre.models.Experience.experience_preparer import (
    summarize_by_layer_year,
    summarize_exposures_by_year,
)

EDIT_LOG_HEADERS = [f.name for f in dataclasses.fields(EditRecord)]
AMOUNT = NumberFormatter(format="0,0", text_align="right")
TITLES = {
    "layer_id": "Layer ID",
    "layer_name": "Layer",
    "modelling_year": "Modelling year",
    "ceded_paid": "Ceded paid",
    "ceded_incurred": "Ceded incurred",
    "claim_count": "Claims",
    "earned_premium": "Earned premium",
    "loss_ratio": "Loss ratio",
    "written": "Written",
    "earned": "Earned",
}
FORMATTERS = {
    "modelling_year": NumberFormatter(format="0"),
    "ceded_paid": AMOUNT,
    "ceded_incurred": AMOUNT,
    "claim_count": NumberFormatter(format="0", text_align="right"),
    "earned_premium": AMOUNT,
    "loss_ratio": NumberFormatter(format="0.0%", text_align="right"),
    "written": AMOUNT,
    "earned": AMOUNT,
}


def _save_current(state: WorkbenchState, label: str) -> int | str:
    """Save the current model as a new version; returns the new id or the refusal text.

    Saves the last run's inputs when results exist (so saved inputs match saved results),
    otherwise a draft of live state. The audit trail (original inputs + edit log) is
    always attached.
    """
    if state.results_stale:
        return STALE_TEXT
    if state.stale_models:
        names = ", ".join(MODEL_TITLES[k] for k in sorted(state.stale_models))
        return f"Inputs changed since these models were run — re-run them before saving: {names}."
    model_data = state.last_run_model_data
    if state.results is not None and model_data is not None:
        snapshot = ModelSnapshot(
            claims=model_data.claims,
            exposures=model_data.exposures,
            contract_metadata=model_data.ri_contract.contract_meta_data,
            layers=list(model_data.ri_contract.layers),
        )
    else:
        snapshot = ModelSnapshot(
            claims=state.claims,
            exposures=state.exposures,
            contract_metadata=state.contract_metadata,
            layers=state.layers,
        )
    original = ModelSnapshot(
        # ``is not None``, never ``or``: an empty Claims/Exposures/list is falsy.
        claims=state.original_claims if state.original_claims is not None else snapshot.claims,
        exposures=(
            state.original_exposures if state.original_exposures is not None else snapshot.exposures
        ),
        contract_metadata=snapshot.contract_metadata,
        layers=state.original_layers if state.original_layers is not None else snapshot.layers,
    )
    extras = save_kwargs(state)
    new_version_id = save_version(
        DB_PATH,
        snapshot,
        label=label,
        parent_id=state.loaded_version_id,
        original=original,
        edit_log=state.edit_log,
        **extras,
    )
    state.notes_baseline = {note.section_key: note for note in extras["notes"]}
    if model_data is not None and state.results is not None:
        save_results(
            DB_PATH,
            new_version_id,
            summarize_by_layer_year(model_data),
            summarize_exposures_by_year(model_data),
        )
    return new_version_id


def _write_models_and_notes(state: WorkbenchState, buffer: io.BytesIO) -> None:
    """Add the rating models' headline figures and the pricing notes to an export."""
    headlines = [
        [MODEL_TITLES[key], metric, value, "stale" if key in state.stale_models else ""]
        for key, output in state.model_outputs.items()
        for metric, value in output.headline.items()
    ]
    if headlines:
        write_table(
            headers=["model", "metric", "value", "status"],
            rows=headlines,
            path=buffer,
            sheet_name="ModelHeadlines",
        )
    notes = [
        [key, text, *(
            [state.notes_baseline[key].edited_at, state.notes_baseline[key].edited_by]
            if key in state.notes_baseline and key not in state.changed_note_sections()
            else ["(unsaved)", ""]
        )]
        for key, text in sorted(state.notes.items())
        if text
    ]
    if notes:
        write_table(
            headers=["section", "markdown", "edited_at", "edited_by"],
            rows=notes,
            path=buffer,
            sheet_name="Notes",
        )


def _summary_strip(state: WorkbenchState) -> pn.Row:
    """KPI strip for the current results; empty when there are none."""
    if state.results is None or state.results.by_layer_year.empty:
        return pn.Row()
    summary = results_summary(state.results)
    total = sum(summary["total_ceded_incurred_by_layer"].values())
    mean_lr = summary["mean_loss_ratio"]
    year_range = summary["year_range"]
    years_text = f"{year_range[0]}–{year_range[1]}" if year_range else "—"
    return pn.Row(
        pn.indicators.Number(label="Total ceded incurred", value=total, format="{value:,.0f}"),
        pn.indicators.Number(
            label="Mean loss ratio",
            value=mean_lr if mean_lr is not None else 0.0,
            format="{value:.1%}" if mean_lr is not None else "—",
        ),
        pn.pane.Markdown(f"**Years**: {years_text}"),
    )


def build_results_page(
    state: WorkbenchState,
    on_save: Optional[Callable[[], None]] = None,
    on_run: Optional[Callable[[], None]] = None,
) -> pn.Column:
    status = pn.pane.Alert(
        "Load data and configure a contract, then run pricing.", alert_type="warning"
    )
    run_button = pn.widgets.Button(name="Run pricing", button_type="primary")
    version_label_input = pn.widgets.TextInput(name="Version label", value="")
    save_version_button = pn.widgets.Button(name="Save Version", button_type="default")
    recalculate_button = pn.widgets.Button(
        name="Recalculate",
        button_type="default",
        visible=state.loaded_version_id is not None,
    )
    results_table = make_table(
        pd.DataFrame(), name="Results by layer-year", titles=TITLES, formatters=FORMATTERS
    )
    exposures_table = make_table(
        pd.DataFrame(), name="Exposures by year", titles=TITLES, formatters=FORMATTERS
    )

    # A version loaded elsewhere (the Saved Models tab) sets state.results
    # from its cached rows before this page is (re)built -- show them
    # immediately rather than the tables/status staying at their
    # never-run-yet defaults until the next click.
    if state.results is not None:
        results_table.value = state.results.by_layer_year
        exposures_table.value = state.results.exposures_by_year
        shown = state.loaded_version_id if state.project is None else state.project_version_id
        status.object = f"Showing cached results for loaded version #{shown}."
        status.alert_type = "success"
    summary_slot = pn.Row(_summary_strip(state))
    if state.results_stale:
        status.object = STALE_TEXT
        status.alert_type = "warning"

    # The ExperienceModelData from the last *successful* run lives on
    # state.last_run_model_data, so a click on "Export to Excel" always
    # reflects the run that produced the tables on screen -- never whatever
    # is currently (possibly unsaved, or since-changed) sitting in state.

    def _export_results() -> io.BytesIO:
        buffer = io.BytesIO()
        if state.results_stale:
            status.object = STALE_TEXT
            status.alert_type = "warning"
            export_button.visible = False
            return buffer
        # A loaded cached version with no live run this session exports
        # straight from its saved rows; a live run this session (whether or
        # not a version is also loaded) always reflects what's on screen.
        if state.loaded_version_id is not None and state.last_run_model_data is None:
            try:
                _snapshot, by_layer_year, exposures_by_year = load_version(
                    DB_PATH, state.loaded_version_id
                )
            except IncompatibleSnapshotError as exc:
                status.object = str(exc)
                status.alert_type = "danger"
                return io.BytesIO(b"")
            write_table(
                headers=BY_LAYER_YEAR_COLUMNS,
                rows=[[row[col] for col in BY_LAYER_YEAR_COLUMNS] for row in by_layer_year],
                path=buffer,
                sheet_name="ByLayerYear",
            )
            write_table(
                headers=["modelling_year", "written", "earned"],
                rows=[
                    [row["modelling_year"], row["written"], row["earned"]]
                    for row in exposures_by_year
                ],
                path=buffer,
                sheet_name="ExposuresByYear",
            )
        elif state.last_run_model_data is None:
            status.object = "Nothing to export -- run pricing first."
            status.alert_type = "warning"
            return io.BytesIO()
        else:
            write_experience_rating_results(state.last_run_model_data, buffer)
        if state.edit_log:
            write_table(
                headers=EDIT_LOG_HEADERS,
                rows=[[rec.to_row()[h] for h in EDIT_LOG_HEADERS] for rec in state.edit_log],
                path=buffer,
                sheet_name="EditLog",
            )
        _write_models_and_notes(state, buffer)
        buffer.seek(0)
        return buffer

    export_button = pn.widgets.FileDownload(
        label="Export to Excel",
        filename="pricing_results.xlsx",
        callback=_export_results,
        button_type="default",
        # Visible up front only when a cached version with actual results is
        # already loaded (e.g. on (re)building this page after loading one
        # elsewhere) -- a loaded *draft* (no results) has nothing to export.
        # A run/recalculate/save re-asserts this on success and clears it up
        # front on failure, same as before.
        visible=(
            state.loaded_version_id is not None
            and state.results is not None
            and not state.results_stale
        ),
    )

    def _run_pricing_and_refresh(
        claims: Claims, exposures: Exposures, contract: RIContract
    ) -> ExperienceModelData | None:
        """Runs pricing against the given inputs and refreshes the on-screen tables.

        Shared by "Run pricing" (live state) and "Recalculate" (the loaded
        version's own stored inputs, never live state -- see
        `_on_recalculate`) -- both need identical construction and error
        handling, just a different input source. Returns the
        ExperienceModelData used on success, or None on pricing failure
        (status has already been set).
        """
        try:
            model_data = ExperienceModelData(
                claims=claims, exposures=exposures, ri_contract=contract
            )
            state.results = run_pricing(claims, exposures, contract)
            state.record_model_run("experience", experience_output(state.results))
            results_table.value = state.results.by_layer_year
            exposures_table.value = state.results.exposures_by_year
            summary_slot[:] = [_summary_strip(state)]
            return model_data
        except NotImplementedError as exc:
            status.object = f"Unsupported layer configuration: {exc}"
            status.alert_type = "danger"
        except ValueError as exc:
            status.object = f"Could not run pricing: {exc}"
            status.alert_type = "danger"
        except Exception as exc:
            status.object = f"Pricing run failed: {exc}"
            status.alert_type = "danger"
        return None

    def _on_run(_event):
        # Hidden up front for every run: only the success path at the end
        # turns it back on, so no exception type -- caught below or not --
        # can leave a stale run's export live.
        export_button.visible = False
        if not state.is_ready_to_price():
            status.object = (
                "Load claims + exposures and configure a contract with at least one layer first."
            )
            status.alert_type = "danger"
            return
        contract = state.build_contract()
        model_data = _run_pricing_and_refresh(state.claims, state.exposures, contract)
        if model_data is None:
            return
        state.last_run_model_data = model_data
        state.results_stale = False
        status.object = "Pricing run complete. See the tables below."
        status.alert_type = "success"
        export_button.visible = True
        if on_run is not None:
            on_run()

    def _on_save_version(_event):
        if state.project is not None:
            # Project mode: a checkpoint of the project's event log (app.project).
            saved = save_project_version(state, version_label_input.value)
            if isinstance(saved, str):
                status.object, status.alert_type = saved, "warning"
                return
            status.object = f"Saved version #{saved} in project {state.project.name}."
            status.alert_type = "success"
            if state.project.last_export_error:
                status.object += f" ({state.project.last_export_error})"
                status.alert_type = "warning"
            if on_save is not None:
                on_save()
            return
        result = _save_current(state, version_label_input.value)
        if isinstance(result, str):
            status.object = result
            status.alert_type = "warning"
            if state.results_stale:
                export_button.visible = False
            return
        state.loaded_version_id = result
        recalculate_button.visible = True
        # A draft-only save has no results to export -- only switch the
        # export button on when results were actually saved alongside it.
        export_button.visible = state.results is not None and state.last_run_model_data is not None
        status.object = f"Saved version #{result}."
        status.alert_type = "success"
        if on_save is not None:
            on_save()

    def _on_recalculate(_event):
        if state.loaded_version_id is None:
            return
        export_button.visible = False
        # Rebuilds from the *loaded version's own stored inputs*, never live
        # state -- state.layers/state.contract_metadata may have been edited
        # on "Configure contract" since this version was loaded, and
        # recalculating against that live (possibly-edited) state would
        # overwrite the version's cached results with numbers that no longer
        # match its own stored inputs_blob (the exact inconsistency
        # _on_save_version already guards against for the save path).
        try:
            snapshot, _, _ = load_version(DB_PATH, state.loaded_version_id)
        except IncompatibleSnapshotError as exc:
            status.object = str(exc)
            status.alert_type = "danger"
            return
        if (
            snapshot.claims is None
            or snapshot.exposures is None
            or snapshot.contract_metadata is None
            or not snapshot.layers
        ):
            status.object = (
                "This version has no complete claims/exposures/contract to recalculate from."
            )
            status.alert_type = "danger"
            return
        contract = RIContract(contract_meta_data=snapshot.contract_metadata, layers=snapshot.layers)
        model_data = _run_pricing_and_refresh(snapshot.claims, snapshot.exposures, contract)
        if model_data is None:
            return
        state.last_run_model_data = model_data
        save_results(
            DB_PATH,
            state.loaded_version_id,
            summarize_by_layer_year(model_data),
            summarize_exposures_by_year(model_data),
        )
        # Re-run every saved model on the same stored inputs and re-freeze the charts.
        recompute = recompute_saved(DB_PATH, state.loaded_version_id)
        write_recompute(DB_PATH, state.loaded_version_id, recompute)
        state.model_settings.update(recompute.settings)
        state.model_outputs = dict(recompute.outputs)
        state.stale_models = set()
        state.frozen_bundle = recompute.bundle
        status.object = (
            f"Recalculated and updated cached results, model runs and charts for version "
            f"#{state.loaded_version_id}."
        )
        status.alert_type = "success"
        export_button.visible = True

    run_button.on_click(_on_run)
    save_version_button.on_click(_on_save_version)
    recalculate_button.on_click(_on_recalculate)

    return pn.Column(
        "## Pricing results",
        run_button,
        status,
        summary_slot,
        "### Ceded loss by layer and modelling year",
        results_table,
        "### Exposures by modelling year",
        exposures_table,
        pn.Row(version_label_input, save_version_button, recalculate_button),
        export_button,
        build_notes_editor(state, "experience", DB_PATH),
    )
