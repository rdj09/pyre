"""Rating models tab: Burn cost, Frequency/severity, Exposure rating and Aggregate.

Experience rating stays on "3. Run pricing". Each model page is a settings form
generated from ``DEFAULT_SETTINGS`` (plus a per-year table for burn cost), a Run
button, the headline figures, output tables, the model's charts and its notes
editor. Running uses the live inputs; a loaded version shows its saved run until
re-run. Each page re-renders its own output slot and calls ``on_run`` so the
caller can rebuild Diagnostics.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import pandas as pd
import panel as pn

from app.chart_cache import CHART_REGISTRY, ChartBundle
from app.db import DB_PATH
from app.models_service import MODEL_TITLES, ModelOutput, run_model
from app.pages.charts import model_chart_panes
from app.pages.notes import build_notes_editor
from app.state import WorkbenchState
from pyre import ExperienceModelData
from pyre.enums import CurveType, FrequencyDistribution, SeverityDistribution
from pyre.models.Experience.burn_cost import ProjectionMethods
from pyre.models.Exposure.exposure_curve_functions import ExposureCurveType, mixed_expo_curves

PAGE_MODELS = ("burn_cost", "freq_sev", "exposure", "aggregate")
YEAR_MAPS = {  # burn-cost per-year settings shown as one editable table
    "weights": ("weight", 1.0),
    "method_by_year": ("method", None),
    "a_priori_by_year": ("a_priori", None),
    "manual_dev": ("manual_dev", 1.0),
}
STALE_MODEL_TEXT = "Inputs changed since this model was run — run it again before saving."

OPTIONS: dict[tuple[str, str], list] = {
    ("burn_cost", "method"): [m.name for m in ProjectionMethods],
    ("burn_cost", "dev_source"): ["none", "manual", "simple", "volume"]
    + [f"curve:{c.name}" for c in CurveType if c != CurveType.OTHER],
    ("freq_sev", "severity"): [d.name for d in SeverityDistribution],
    ("freq_sev", "frequency"): [d.name for d in FrequencyDistribution],
    ("exposure", "curve"): [c.name for c in ExposureCurveType],
    ("exposure", "mixed_curve"): list(mixed_expo_curves.__members__),
    ("exposure", "parameter_source"): ["manual", "fitted"],
}


def _label(key: str) -> str:
    return key.replace("_", " ").capitalize()


def _settings_widgets(
    state: WorkbenchState, model_key: str, settings: dict[str, Any]
) -> dict[str, pn.widgets.Widget]:
    widgets: dict[str, pn.widgets.Widget] = {}
    for key, value in settings.items():
        if model_key == "burn_cost" and key in YEAR_MAPS:
            continue
        name = _label(key)
        if (model_key, key) == ("burn_cost", "layer_id"):
            layers = {layer.layer_name: layer.layer_id for layer in state.layers}
            ids = list(layers.values())
            widgets[key] = pn.widgets.Select(
                name="Layer", options=layers, value=value if value in ids else next(iter(ids), None)
            )
        elif (model_key, key) in OPTIONS:
            options = OPTIONS[(model_key, key)]
            if isinstance(value, list):
                widgets[key] = pn.widgets.MultiChoice(name=name, options=options, value=list(value))
            else:
                widgets[key] = pn.widgets.Select(name=name, options=options, value=value)
        elif isinstance(value, bool):
            widgets[key] = pn.widgets.Checkbox(name=name, value=value)
        elif isinstance(value, int):
            widgets[key] = pn.widgets.IntInput(name=name, value=value)
        elif isinstance(value, float):
            widgets[key] = pn.widgets.FloatInput(name=name, value=value)
    return widgets


def _year_frame(state: WorkbenchState, settings: dict[str, Any]) -> pd.DataFrame:
    years = list(state.exposures.modelling_years) if state.exposures is not None else []
    rows = []
    for year in years:
        row: dict[str, Any] = {"modelling_year": year}
        for map_key, (column, default) in YEAR_MAPS.items():
            fallback = default
            if column == "method":
                fallback = settings["method"]
            elif column == "a_priori":
                fallback = settings["a_priori"]
            row[column] = settings.get(map_key, {}).get(str(year), fallback)
        rows.append(row)
    return pd.DataFrame(rows, columns=["modelling_year", *[c for c, _ in YEAR_MAPS.values()]])


def _year_table(df: pd.DataFrame) -> pn.widgets.Tabulator:
    return pn.widgets.Tabulator(
        df.copy(),
        show_index=False,
        layout="fit_data_table",
        editors={
            "modelling_year": None,
            "weight": {"type": "number", "step": 0.1},
            "method": {"type": "list", "values": OPTIONS[("burn_cost", "method")]},
            "a_priori": {"type": "number", "step": 0.01},
            "manual_dev": {"type": "number", "step": 0.01},
        },
        name="Per-year settings",
    )


def _read_year_table(df: pd.DataFrame, settings: dict[str, Any]) -> None:
    """Store only per-year values that differ from the page-level defaults."""
    for map_key, (column, default) in YEAR_MAPS.items():
        if column == "method":
            default = settings["method"]
        elif column == "a_priori":
            default = settings["a_priori"]
        settings[map_key] = {
            str(int(row["modelling_year"])): (str(row[column]) if column == "method"
                                              else float(row[column]))
            for _, row in df.iterrows()
            if row[column] != default
        }


def _output_view(state: WorkbenchState, model_key: str) -> list:
    output = state.model_outputs.get(model_key)
    if output is None:
        return [pn.pane.Alert("Not run yet.", alert_type="info")]
    items: list = []
    if model_key in state.stale_models:
        items.append(pn.pane.Alert(STALE_MODEL_TEXT, alert_type="warning"))
    items += [pn.pane.Alert(note, alert_type="warning") for note in output.notes]
    if output.headline:
        items.append(pn.FlexBox(*[
            pn.indicators.Number(name=_label(k), value=v, format="{value:,.4g}", font_size="20pt")
            for k, v in output.headline.items()
        ]))
    bundle = ChartBundle(frames={
        chart_key: output.frames[spec.frame]
        for chart_key, spec in CHART_REGISTRY.items()
        if spec.model == model_key and spec.frame in output.frames
    })
    items += model_chart_panes(bundle, model_key)
    for name, frame in output.frames.items():
        items += [f"#### {_label(name)}", pn.pane.DataFrame(frame, index=False, max_rows=50)]
    return items


def build_model_page(
    state: WorkbenchState, model_key: str, on_run: Optional[Callable[[], None]] = None
) -> pn.Column:
    settings = state.settings_for(model_key)
    widgets = _settings_widgets(state, model_key, settings)
    year_table = _year_table(_year_frame(state, settings)) if model_key == "burn_cost" else None
    run_button = pn.widgets.Button(name=f"Run {MODEL_TITLES[model_key].lower()}",
                                   button_type="primary")
    status = pn.pane.Alert("", alert_type="info", visible=False)
    output_slot = pn.Column(*_output_view(state, model_key), sizing_mode="stretch_width")

    def _on_run(_event) -> None:
        if not state.is_ready_to_price():
            status.object = (
                "Load claims + exposures and configure a contract with at least one layer first."
            )
            status.alert_type, status.visible = "danger", True
            return
        values = {
            key: list(widget.value) if isinstance(widget.value, list) else widget.value
            for key, widget in widgets.items()
        }
        if year_table is not None:
            merged = {**state.settings_for(model_key), **values}
            _read_year_table(year_table.value, merged)
            values.update({key: merged[key] for key in YEAR_MAPS})
        # Committed as model-setting changes first when a project is open.
        state.update_model_settings(model_key, values)
        assert state.claims is not None and state.exposures is not None  # is_ready_to_price
        data = ExperienceModelData(
            claims=state.claims, exposures=state.exposures, ri_contract=state.build_contract()
        )
        output: ModelOutput = run_model(model_key, state.settings_for(model_key), data)
        state.record_model_run(model_key, output)
        output_slot[:] = _output_view(state, model_key)
        failed = not output.headline
        status.object = (f"{MODEL_TITLES[model_key]} could not be run — see the notes below."
                         if failed else f"{MODEL_TITLES[model_key]} run complete.")
        status.alert_type, status.visible = ("warning" if failed else "success"), True
        if on_run is not None:
            on_run()

    run_button.on_click(_on_run)
    form: list = [pn.FlexBox(*widgets.values())]
    if year_table is not None:
        form += ["Per-year weights, projection methods, a-priori loss ratios and manual "
                 "development factors (used when the development source is *manual*):",
                 year_table]
    return pn.Column(
        f"## {MODEL_TITLES[model_key]}",
        *form,
        run_button,
        status,
        output_slot,
        build_notes_editor(state, model_key, DB_PATH),
        name=MODEL_TITLES[model_key],
        sizing_mode="stretch_width",
    )


def build_models_page(
    state: WorkbenchState, on_run: Optional[Callable[[], None]] = None
) -> pn.Tabs:
    return pn.Tabs(
        *[(MODEL_TITLES[key], build_model_page(state, key, on_run)) for key in PAGE_MODELS],
        dynamic=False,
        sizing_mode="stretch_width",
    )
