"""Pricing results page for the treaty pricing workbench.

Results are always current (R5): every input or settings change recalculates them
(``state.calc``), so the page only shows them. The simulation runs in the background
worker; until it finishes, its last good values stay on screen with an
"updating · n / N" badge. "Recalculate now" forces a full refresh. The "As original vs
current" panel compares the headline figures on the original datasets with the current
ones (the impact of the edits).

Nothing here waits for the simulation. Save Version saves at once and the simulated
results follow (``app.persistence``); "Export report" is downloadable once the simulation
has finished (until then it says how far it is), and "Export now (provisional)" exports the
years simulated so far, marked provisional.
"""

from __future__ import annotations

import dataclasses
import io
from typing import Any, Callable, Optional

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
    legacy_save_runs,
    recompute_saved,
    save_kwargs,
    save_project_version,
    write_recompute,
)
from app.report import (
    ReportNotReady,
    ReportPending,
    excel_bytes,
    html_bytes,
    report_filename,
    report_now,
)
from app.service import run_pricing
from app.state import WorkbenchState
from app.tables import make_table
from pyre import ExperienceModelData, RIContract
from pyre.io_excel._workbook import write_table
from pyre.io_excel.results_io import BY_LAYER_YEAR_COLUMNS
from pyre.models.Experience.experience_preparer import (
    summarize_by_layer_year,
    summarize_exposures_by_year,
)

EDIT_LOG_HEADERS = [f.name for f in dataclasses.fields(EditRecord)]
AMOUNT = NumberFormatter(format="0,0", text_align="right")
PERCENT = NumberFormatter(format="0.0%", text_align="right")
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
    "loss_cost": "Loss cost",
    "required_capital": "Required capital",
    "required_premium": "Required premium",
    "reinstatement_premium_factor": "Reinstatement premium factor",
    "model": "Model",
    "metric": "Metric",
    "as_original": "As original",
    "current": "Current",
    "change": "Change",
    "change_pct": "Change %",
    "status": "",
}
FORMATTERS = {
    "modelling_year": NumberFormatter(format="0"),
    "ceded_paid": AMOUNT,
    "ceded_incurred": AMOUNT,
    "claim_count": NumberFormatter(format="0", text_align="right"),
    "earned_premium": AMOUNT,
    "loss_ratio": PERCENT,
    "written": AMOUNT,
    "earned": AMOUNT,
    "loss_cost": AMOUNT,
    "required_capital": AMOUNT,
    "required_premium": AMOUNT,
    "reinstatement_premium_factor": NumberFormatter(format="0.000", text_align="right"),
    "as_original": NumberFormatter(format="0,0.[0000]", text_align="right"),
    "current": NumberFormatter(format="0,0.[0000]", text_align="right"),
    "change": NumberFormatter(format="+0,0.[0000]", text_align="right"),
    "change_pct": NumberFormatter(format="+0.0%", text_align="right"),
}
SIM_COLUMNS = ["layer_id", "layer_name", "loss_cost", "required_capital", "required_premium",
               "reinstatement_premium_factor"]
NOT_READY_TEXT = "Load data and configure a contract with at least one layer to see results."
CURRENT_TEXT = "Results are current: every change recalculates them."


def _save_current(state: WorkbenchState, label: str) -> int:
    """Save the current model as a new (legacy) version; returns the new id at once.

    Never waits for the simulation: the version is saved with every final result, and a
    model still being simulated is added to it when the simulation of these inputs
    finishes (``app.persistence.legacy_save_runs``). The audit trail (original inputs +
    edit log) is always attached.
    """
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
    db_path = DB_PATH
    notes: list = []

    def write(runs: dict, charts: Optional[dict]) -> int:
        extras = save_kwargs(state, model_runs=runs, charts=charts)
        notes.extend(extras["notes"])
        return save_version(
            db_path,
            snapshot,
            label=label,
            parent_id=state.loaded_version_id,
            original=original,
            edit_log=state.edit_log,
            **extras,
        )

    new_version_id = legacy_save_runs(state, db_path, write)
    state.notes_baseline = {note.section_key: note for note in notes}
    by_layer_year, exposures_by_year = state.calc.experience_rows()
    if by_layer_year or exposures_by_year:
        save_results(db_path, new_version_id, by_layer_year, exposures_by_year)
    return new_version_id


def _write_models_and_notes(state: WorkbenchState, buffer: io.BytesIO) -> None:
    """Add the rating models' headline figures and the pricing notes to an export."""
    headlines = [
        [MODEL_TITLES[key], metric, value, "updating" if key in state.stale_models else ""]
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


def _rows(frame: pd.DataFrame, columns: list[str]) -> list[list]:
    return [
        [None if isinstance(v, float) and pd.isna(v) else v for v in row]
        for row in frame.reindex(columns=columns).itertuples(index=False, name=None)
    ]


def _summary_strip(state: WorkbenchState) -> pn.Row:
    """KPI strip for the current results; empty when there are none."""
    if state.results is None or state.results.by_layer_year.empty:
        return pn.Row()
    summary = results_summary(state.results)
    total = sum(summary["total_ceded_incurred_by_layer"].values())
    mean_lr = summary["mean_loss_ratio"]
    year_range = summary["year_range"]
    years_text = f"{year_range[0]}–{year_range[1]}" if year_range else "—"
    items: list = [
        pn.indicators.Number(label="Total ceded incurred", value=total, format="{value:,.0f}"),
        pn.indicators.Number(
            label="Mean loss ratio",
            value=mean_lr if mean_lr is not None else 0.0,
            format="{value:.1%}" if mean_lr is not None else "—",
        ),
    ]
    aggregate = state.model_outputs.get("aggregate")
    if aggregate is not None and "required_premium_programme" in aggregate.headline:
        items.append(pn.indicators.Number(
            label="Required premium (programme)",
            value=aggregate.headline["required_premium_programme"], format="{value:,.0f}",
        ))
    items.append(pn.pane.Markdown(f"**Years**: {years_text}"))
    return pn.Row(*items)


def _simulation_frame(state: WorkbenchState) -> pd.DataFrame:
    aggregate = state.model_outputs.get("aggregate")
    if aggregate is None or "results" not in aggregate.frames:
        return pd.DataFrame(columns=SIM_COLUMNS)
    return aggregate.frames["results"].reindex(columns=SIM_COLUMNS)


def _simulation_badge(state: WorkbenchState) -> str:
    status = state.calc.status("aggregate")
    if status.updating:
        return f"**{status.badge()}** — showing the last simulated results."
    if status.state == "failed" and status.message:
        return f"Simulation: {status.message}"
    return ""


def _comparison(state: WorkbenchState) -> tuple[pd.DataFrame, str]:
    frame = state.calc.comparison()
    if frame.empty:
        return frame, ""
    if not state.calc.has_edits():
        return frame, ("No edits to the claims, exposures, contract or layers: "
                       "as original = current.")
    updating = state.calc.status("aggregate", "original").updating
    note = "Original datasets priced with the current assumptions."
    if updating:
        progress = state.calc.progress("original")
        note += f" Simulating the original data: {progress.badge() if progress else 'updating'}."
    return frame, note


def build_results_page(
    state: WorkbenchState,
    on_save: Optional[Callable[[], None]] = None,
    on_run: Optional[Callable[[], None]] = None,
) -> pn.Column:
    """``on_run`` is called after "Recalculate now" (so the caller can redraw the charts)."""
    status = pn.pane.Alert(NOT_READY_TEXT, alert_type="warning")
    recalc_now_button = pn.widgets.Button(name="Recalculate now", button_type="primary")
    version_label_input = pn.widgets.TextInput(name="Version label", value="")
    save_version_button = pn.widgets.Button(name="Save Version", button_type="default")
    recalculate_button = pn.widgets.Button(
        name="Recalculate saved version",
        button_type="default",
        visible=state.loaded_version_id is not None,
    )
    results_table = make_table(
        pd.DataFrame(), name="Results by layer-year", titles=TITLES, formatters=FORMATTERS
    )
    exposures_table = make_table(
        pd.DataFrame(), name="Exposures by year", titles=TITLES, formatters=FORMATTERS
    )
    simulation_table = make_table(
        pd.DataFrame(columns=SIM_COLUMNS), name="Simulated pricing by layer", titles=TITLES,
        formatters=FORMATTERS,
    )
    simulation_badge = pn.pane.Markdown("", css_classes=["freyja-updating"])
    comparison_table = make_table(
        pd.DataFrame(), name="As original vs current", titles=TITLES, formatters=FORMATTERS
    )
    comparison_note = pn.pane.Markdown("")
    summary_slot = pn.Row()

    def _export_results() -> io.BytesIO:
        # What is on screen, at once: a model still simulating is marked "updating".
        buffer = io.BytesIO()
        if state.results is None:
            status.object = "Nothing to export -- load data and configure a contract first."
            status.alert_type = "warning"
            return io.BytesIO()
        write_table(
            headers=BY_LAYER_YEAR_COLUMNS,
            rows=_rows(state.results.by_layer_year, BY_LAYER_YEAR_COLUMNS),
            path=buffer,
            sheet_name="ByLayerYear",
        )
        write_table(
            headers=["modelling_year", "written", "earned"],
            rows=_rows(state.results.exposures_by_year, ["modelling_year", "written", "earned"]),
            path=buffer,
            sheet_name="ExposuresByYear",
        )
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
        visible=state.results is not None,
    )

    def _report(render: Callable[..., io.BytesIO], provisional: bool,
                button: Any, extension: str) -> io.BytesIO:
        # The pricing report (app.report): one self-contained HTML page or a workbook. Never
        # waits: the final report, or (provisional) the years simulated so far. The file
        # name says which it is (FileDownload reads ``filename`` after this callback).
        try:
            try:
                report = report_now(state, provisional=provisional)
            except ReportPending:
                if provisional:
                    raise
                # clicked just as an edit restarted the simulation: what there is, marked
                report = report_now(state, provisional=True)
        except ReportPending as exc:
            status.param.update(object=f"No simulated years to report yet ({exc}).",
                                alert_type="warning")
            return io.BytesIO()
        except ReportNotReady as exc:
            status.param.update(object=f"Nothing to report yet: {exc}.", alert_type="warning")
            return io.BytesIO()
        button.filename = report_filename(state, extension,
                                          provisional=report.provisional is not None)
        return render(report)

    def _download(fmt: str, render: Callable[..., io.BytesIO], provisional: bool):
        extension = "html" if fmt == "HTML" else "xlsx"
        button = pn.widgets.FileDownload(
            label=f"Export now (provisional): {fmt}" if provisional else f"Export report ({fmt})",
            filename=report_filename(state, extension, provisional=provisional),
            button_type="default",
            visible=state.results is not None and not provisional,
        )
        button.callback = lambda: _report(render, provisional, button, extension)
        return button

    report_html_button = _download("HTML", html_bytes, False)
    report_excel_button = _download("Excel", excel_bytes, False)
    provisional_html_button = _download("HTML", html_bytes, True)
    provisional_excel_button = _download("Excel", excel_bytes, True)
    saves_note = pn.pane.Markdown("", css_classes=["freyja-updating"])

    def _refresh(_changed: Optional[set[str]] = None) -> None:
        """Show the state's current results (also after background progress)."""
        error = state.calc.results_error
        if error is not None:
            status.param.update(object=error, alert_type="danger")
        elif state.results is None:
            status.param.update(object=NOT_READY_TEXT, alert_type="warning")
        elif state.frozen_bundle is not None:
            shown = state.loaded_version_id if state.project is None else state.project_version_id
            status.param.update(object=f"Showing results for loaded version #{shown}.",
                                alert_type="success")
        else:
            status.param.update(object=CURRENT_TEXT, alert_type="success")
        if state.results is not None:
            results_table.value = state.results.by_layer_year
            exposures_table.value = state.results.exposures_by_year
        else:
            results_table.value = pd.DataFrame()
            exposures_table.value = pd.DataFrame()
        simulation_table.value = _simulation_frame(state)
        simulation_badge.object = _simulation_badge(state)
        frame, note = _comparison(state)
        comparison_table.value = frame
        comparison_note.object = note
        summary_slot[:] = [_summary_strip(state)]
        export_button.visible = state.results is not None
        _refresh_exports()

    def _refresh_exports() -> None:
        # Auto-ready: the report buttons follow the simulation; never a blocking wait.
        shown = state.results is not None
        final = state.calc.final()
        progress = state.calc.export_progress()
        how_far = (f"{progress.n_done:,} / {progress.n_total:,}" if progress is not None
                   else "starting")
        for button, fmt, ext in ((report_html_button, "HTML", "html"),
                                 (report_excel_button, "Excel", "xlsx")):
            button.param.update(
                visible=shown, disabled=not final, filename=report_filename(state, ext),
                label=(f"Export report ({fmt})" if final else
                       f"Report ({fmt}) ready when the simulation finishes · {how_far}"),
            )
        for button, ext in ((provisional_html_button, "html"),
                            (provisional_excel_button, "xlsx")):
            button.param.update(
                visible=shown and not final,
                disabled=progress is None or progress.n_done == 0,
                filename=report_filename(state, ext, provisional=True),
            )
        saves = list(state.version_saves.values())[-3:]
        saves_note.object = "\n\n".join(save.text() for save in saves if save.pending)

    def _on_recalculate_now(_event):
        state.recalculate(force=True)
        _refresh()
        if on_run is not None:
            on_run()

    def _on_save_version(_event):
        # Saves at once; a model still simulating follows when its simulation is done.
        if state.project is not None:
            # Project mode: a checkpoint of the project's event log (app.project).
            saved = save_project_version(state, version_label_input.value)
            save = state.version_saves[saved]
            text = f"Saved version #{saved} in project {state.project.name}."
            kind = "success"
            if save.done and not save.ok:
                text, kind = f"{text} {save.message}", "warning"
            elif state.project.last_export_error:
                text, kind = f"{text} ({state.project.last_export_error})", "warning"
            elif not save.done:
                text += " Its simulation results follow when the simulation finishes."
            status.param.update(object=text, alert_type=kind)
            _refresh_exports()
            if on_save is not None:
                on_save()
            return
        result = _save_current(state, version_label_input.value)
        state.loaded_version_id = result
        recalculate_button.visible = True
        _refresh()
        text = f"Saved version #{result}."
        if not state.version_saves[result].done:
            text += " Its simulation results follow when the simulation finishes."
        status.param.update(object=text, alert_type="success")
        if on_save is not None:
            on_save()

    def _on_recalculate_saved(_event):
        if state.loaded_version_id is None:
            return
        # Rebuilds from the *loaded version's own stored inputs*, never live
        # state -- state.layers/state.contract_metadata may have been edited
        # on "Configure contract" since this version was loaded, and
        # recalculating against that live (possibly-edited) state would
        # overwrite the version's cached results with numbers that no longer
        # match its own stored inputs_blob.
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
        try:
            model_data = ExperienceModelData(
                claims=snapshot.claims, exposures=snapshot.exposures, ri_contract=contract
            )
            state.results = run_pricing(snapshot.claims, snapshot.exposures, contract)
            state.record_model_run("experience", experience_output(state.results))
        except Exception as exc:
            status.object = f"Could not recalculate the saved version: {exc}"
            status.alert_type = "danger"
            return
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
        state.frozen_bundle = recompute.bundle
        _refresh()
        status.object = (
            f"Recalculated and updated cached results, model runs and charts for version "
            f"#{state.loaded_version_id}."
        )
        status.alert_type = "success"

    recalc_now_button.on_click(_on_recalculate_now)
    save_version_button.on_click(_on_save_version)
    recalculate_button.on_click(_on_recalculate_saved)
    state.calc.watch("results", _refresh)
    _refresh()

    return pn.Column(
        "## Pricing results",
        recalc_now_button,
        status,
        summary_slot,
        "### Ceded loss by layer and modelling year",
        results_table,
        "### Exposures by modelling year",
        exposures_table,
        "### Simulated pricing by layer",
        simulation_badge,
        simulation_table,
        "### As original vs current",
        comparison_note,
        comparison_table,
        pn.Row(version_label_input, save_version_button, recalculate_button),
        saves_note,
        pn.Row(report_html_button, report_excel_button, provisional_html_button,
               provisional_excel_button, export_button),
        build_notes_editor(state, "experience", DB_PATH),
    )
