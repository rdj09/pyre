"""Rating models tab: Burn cost, Frequency/severity, Exposure rating and Aggregate.

Experience rating stays on "3. Run pricing". Each model page is a settings form
generated from ``DEFAULT_SETTINGS`` (plus a per-year table for burn cost), a Run
button (it applies the form's settings), the headline figures, output tables, the
model's charts and its notes editor. Outputs are always current: every input or
settings change recalculates them; the simulation shows its last good output with an
"updating · n / N" badge while the background worker runs. Each page re-renders its
own output slot and calls ``on_run`` so the caller can rebuild Diagnostics.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import pandas as pd
import panel as pn

from app.chart_cache import CHART_REGISTRY, ChartBundle
from app.db import DB_PATH
from app.models_service import MODEL_TITLES, burn_cost_selection_summary
from app.pages.charts import model_chart_panes
from app.pages.notes import build_notes_editor
from app.state import WorkbenchState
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
# Burn-cost year selections, stored as exclusion lists and shown as tick columns
# (setting -> (column, title)): the Cape Cod ELR's years and the weighted burn cost's.
SELECTIONS = {
    "cape_cod_excluded_years": ("in_cape_cod_elr", "In Cape Cod ELR"),
    "weighted_excluded_years": ("in_weighted_burn_cost", "In weighted burn cost"),
}
# Per-year columns that fall back to a page-level setting (column -> setting): a cell
# showing that setting's value follows it, so changing the setting moves those cells too.
FOLLOWS_DEFAULT = {"method": "method", "a_priori": "a_priori"}
UPDATING_TEXT = "{badge} — showing the last results until the simulation finishes."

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
        if model_key == "burn_cost" and (key in YEAR_MAPS or key in SELECTIONS):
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
        for key, (column, _title) in SELECTIONS.items():
            row[column] = year not in set(settings.get(key) or [])
        rows.append(row)
    return pd.DataFrame(rows, columns=["modelling_year", *[c for c, _ in YEAR_MAPS.values()],
                                       *[c for c, _ in SELECTIONS.values()]])


def _year_table(df: pd.DataFrame) -> pn.widgets.Tabulator:
    ticks = {column: {"type": "tickCross"} for column, _title in SELECTIONS.values()}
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
            **ticks,
        },
        formatters=dict(ticks),
        titles={column: title for column, title in SELECTIONS.values()},
        name="Per-year settings",
    )


def _same(a: Any, b: Any) -> bool:
    """Cell equality for the per-year table (numbers compared as floats)."""
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return bool(a == b)


def _sync_year_defaults(
    table: pn.widgets.Tabulator, shown: dict[str, Any], column: str, new_default: Any
) -> None:
    """The page-level ``column`` setting changed to ``new_default``: every per-year cell
    still showing the previous default follows it; cells holding another value are
    per-year overrides and keep it. ``shown`` records the default the table now shows."""
    if new_default is None:  # a cleared input: keep showing the last default
        return
    df = table.value.copy()
    old = shown.get(column)
    if column in df.columns:
        follows = [_same(value, old) for value in df[column]]
        df.loc[follows, column] = new_default
        table.value = df
    shown[column] = new_default


def _read_year_table(
    df: pd.DataFrame, settings: dict[str, Any],
    shown_defaults: Optional[dict[str, Any]] = None,
) -> None:
    """Store only per-year values that are overrides, and each selection's unticked years
    as its exclusion list (excluded years that are not in the table -- not in the data
    now -- are kept).

    A method / a-priori cell equal to the default the table was showing (``shown_defaults``, by
    column) follows the page-level setting and is not stored, even if that setting has
    just changed; any other value is stored when it differs from the current setting.
    Without ``shown_defaults`` the current setting is taken as the shown default."""
    shown = {int(year) for year in df["modelling_year"]}
    for key, (column, _title) in SELECTIONS.items():
        kept = [int(year) for year in settings.get(key) or [] if int(year) not in shown]
        unticked = [int(row["modelling_year"]) for _, row in df.iterrows() if not row[column]]
        settings[key] = sorted({*kept, *unticked})
    for map_key, (column, default) in YEAR_MAPS.items():
        follows_default = default
        if column in FOLLOWS_DEFAULT:
            default = settings[FOLLOWS_DEFAULT[column]]
            follows_default = (shown_defaults or {}).get(column, default)
        settings[map_key] = {
            str(int(row["modelling_year"])): (str(row[column]) if column == "method"
                                              else float(row[column]))
            for _, row in df.iterrows()
            if not _same(row[column], follows_default) and not _same(row[column], default)
        }


def _partial_frame(state: WorkbenchState) -> pd.DataFrame:
    """Running statistics of the simulation under way, per layer."""
    progress = state.calc.progress()
    names = {layer.layer_id: layer.layer_name for layer in state.layers}
    rows = []
    if progress is not None:
        for lid, stats in sorted(progress.stats.items()):
            pct = dict(stats.percentiles)
            rows.append({"layer": names.get(lid, str(lid)), "mean": stats.mean,
                         "std_error": stats.std_error, "p99": pct.get(0.99)})
    return pd.DataFrame(rows, columns=["layer", "mean", "std_error", "p99"])


def _output_view(state: WorkbenchState, model_key: str) -> list:
    output = state.model_outputs.get(model_key)
    status = state.calc.status(model_key)
    items: list = []
    if status.updating:
        items.append(pn.pane.Alert(UPDATING_TEXT.format(badge=status.badge()),
                                   alert_type="info"))
        partial = _partial_frame(state)
        if not partial.empty:
            items += ["Running estimates (annual ceded loss):",
                      pn.pane.DataFrame(partial, index=False, float_format="{:,.0f}".format)]
    if output is None:
        return items or [pn.pane.Alert("Not run yet.", alert_type="info")]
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
    # The page-level defaults the per-year table currently shows (see _sync_year_defaults).
    shown_defaults: dict[str, Any] = {}
    if year_table is not None:
        shown_defaults.update({column: settings[key] for column, key in FOLLOWS_DEFAULT.items()})
        for column, key in FOLLOWS_DEFAULT.items():
            if key in widgets:
                widgets[key].param.watch(
                    lambda event, column=column: _sync_year_defaults(
                        year_table, shown_defaults, column, event.new),
                    "value",
                )
    run_button = pn.widgets.Button(name=f"Run {MODEL_TITLES[model_key].lower()}",
                                   button_type="primary")
    status = pn.pane.Alert("", alert_type="info", visible=False)
    output_slot = pn.Column(*_output_view(state, model_key), sizing_mode="stretch_width")
    # The resulting Cape Cod ELR and the years of each selection, above the per-year table.
    selections = pn.pane.Markdown(
        burn_cost_selection_summary(state.model_outputs.get(model_key)),
        name="Burn cost selections", sizing_mode="stretch_width",
    ) if year_table is not None else None

    def _show_selections() -> None:
        if selections is not None:
            selections.object = burn_cost_selection_summary(state.model_outputs.get(model_key))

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
            _read_year_table(year_table.value, merged, shown_defaults)
            values.update({key: merged[key] for key in (*YEAR_MAPS, *SELECTIONS)})
        # Committed as model-setting changes first when a project is open; the change
        # recalculates the model (and everything else depending on these settings).
        state.update_model_settings(model_key, values)
        state.frozen_bundle = None  # a run always shows live charts, as before
        output_slot[:] = _output_view(state, model_key)
        _show_selections()
        calc = state.calc.status(model_key)
        output = state.model_outputs.get(model_key)
        if calc.updating:
            status.object = f"{MODEL_TITLES[model_key]}: {calc.badge()}."
            status.alert_type = "info"
        elif output is None or not output.headline:
            status.object = f"{MODEL_TITLES[model_key]} could not be run — see the notes below."
            status.alert_type = "warning"
        else:
            status.object = f"{MODEL_TITLES[model_key]} run complete."
            status.alert_type = "success"
        status.visible = True
        if on_run is not None:
            on_run()

    def _on_calc(changed: set[str]) -> None:
        # Background progress / a finished simulation: redraw this model's output in place.
        if model_key in changed or (model_key == "aggregate" and "progress" in changed):
            output_slot[:] = _output_view(state, model_key)
            _show_selections()
            if model_key in changed and status.visible and status.alert_type == "info":
                status.param.update(object=f"{MODEL_TITLES[model_key]} run complete.",
                                    alert_type="success")

    run_button.on_click(_on_run)
    state.calc.watch(f"models.{model_key}", _on_calc)
    form: list = [pn.FlexBox(*widgets.values())]
    if year_table is not None:
        form += ["Per-year weights, projection methods, a-priori loss ratios and manual "
                 "development factors (used when the development source is *manual*), and "
                 "the years in the Cape Cod ELR and in the weighted burn cost — two "
                 "independent selections (untick a year to leave it out of one):",
                 selections, year_table]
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
