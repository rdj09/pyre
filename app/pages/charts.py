"""hvPlot rendering of ChartBundle datasets, grouped as on the Diagnostics tab.

Charts read only from a ``ChartBundle`` (live or frozen from a saved version) and
from ``state.view_state`` for render-time choices; every widget writes its value
back with ``state.set_view`` so the choice is saved with the version and restored
on load. Widgets re-render their charts in place (``pane.object = ...``).
"""

from __future__ import annotations

from pathlib import Path

import holoviews as hv
import hvplot.pandas  # noqa: F401  (registers the .hvplot accessor)
import numpy as np
import pandas as pd
import panel as pn

from app.chart_cache import CHART_REGISTRY, GROUPS, ChartBundle
from app.diagnostics import PALETTE
from app.models_service import weighted_burn_cost
from app.pages.notes import build_notes_editor
from app.state import WorkbenchState

pn.extension()  # idempotent; HoloViews panes need the bokeh backend loaded
hv.extension("bokeh")

CHART = {"responsive": True, "height": 320}
RAMP = [PALETTE[2], PALETTE[0]]  # light blue -> navy: no white, so no clash with missing cells
ALL = "All layers"


def _years(df: pd.DataFrame, *cols: str) -> pd.DataFrame:
    """Copy with integer year/period columns as strings so axes are categorical."""
    out = df.copy()
    for col in cols:
        out[col] = out[col].astype(int).astype(str)
    return out


def _title(chart_key: str) -> str:
    return CHART_REGISTRY[chart_key].title


def _empty(title: str, why: str = "no data") -> hv.Element:
    return hv.Curve([], "x", "y").opts(title=f"{title} ({why})", **CHART)


def _pane(plot) -> pn.pane.HoloViews:
    return pn.pane.HoloViews(plot, sizing_mode="stretch_width", linked_axes=False)


def _alerts(notes: list[str]) -> list[pn.pane.Alert]:
    return [pn.pane.Alert(n, alert_type="warning") for n in notes]


def _needs(model_key: str) -> str:
    return f"run the {model_key.replace('_', ' ')} model"


# --- claims ------------------------------------------------------------------------------


def _triangle(bundle: ChartBundle, value_type: str):
    key = f"claims.triangle_{value_type}"
    df = bundle.get(key)
    if df.empty:
        return _empty(_title(key))
    df = _years(df.sort_values(["origin_year", "dev_period"]), "origin_year", "dev_period")
    return df.hvplot.heatmap(
        x="dev_period", y="origin_year", C="value", cmap=RAMP, title=_title(key),
        clipping_colors={"NaN": "transparent"}, **CHART,
    )


def _large_losses(bundle: ChartBundle, top_n: int):
    df = bundle.get("claims.detail")
    title = "Largest losses (capped incurred)"
    if df.empty:
        return _empty(title)
    top = df.sort_values("capped_incurred", ascending=False).head(top_n)
    x = "loss_date" if top["loss_date"].notna().any() else "modelling_year"
    return top.hvplot.scatter(
        x=x, y="capped_incurred", by="status", color=PALETTE, size=60, hover_cols=["claim_id"],
        title=f"{title}, top {top_n}", **CHART,
    )


def _severity_histogram(bundle: ChartBundle, bins: int, log_x: bool):
    df = bundle.get("claims.detail")
    title = "Claim size distribution"
    sizes = df["capped_incurred"] if not df.empty else pd.Series(dtype=float)
    sizes = sizes[sizes > 0]
    if sizes.empty:
        return _empty(title)
    values = np.log10(sizes) if log_x else sizes
    counts, edges = np.histogram(values, bins=bins)
    label = "log10 capped incurred" if log_x else "capped incurred"
    return hv.Histogram((edges, counts), kdims=[label], vdims=["claims"]).opts(
        title=title, color=PALETTE[0], **CHART
    )


def _report_lag(bundle: ChartBundle, bins: int):
    df = bundle.get("claims.detail")
    title = "Report lag (days from loss to report)"
    lags = df["report_lag_days"].dropna() if not df.empty else pd.Series(dtype=float)
    if lags.empty:
        return _empty(title, "no loss/report dates")
    counts, edges = np.histogram(lags, bins=bins)
    return hv.Histogram((edges, counts), kdims=["days"], vdims=["claims"]).opts(
        title=title, color=PALETTE[1], **CHART
    )


def _bar(df: pd.DataFrame, x: str, y, title: str, color, *, by=None):
    if df.empty:
        return _empty(title)
    kwargs = {"by": by} if by else {}
    return _years(df, x).hvplot.bar(x=x, y=y, color=color, title=title, **kwargs, **CHART)


def _claims_group(state: WorkbenchState, bundle: ChartBundle) -> list:
    view = "claims"
    toggle = pn.widgets.RadioButtonGroup(
        name="Triangle values", options=["incurred", "paid"],
        value=state.get_view("claims.triangle", "value_type", "incurred"),
    )
    top_n = pn.widgets.IntSlider(
        name="Largest losses shown", start=5, end=100, step=5,
        value=state.get_view(view, "top_n", 20),
    )
    bins = pn.widgets.IntSlider(
        name="Histogram bins", start=5, end=60, value=state.get_view(view, "bins", 20)
    )
    log_x = pn.widgets.Checkbox(name="Log claim size", value=state.get_view(view, "log_x", True))

    triangle = _pane(_triangle(bundle, toggle.value))
    large = _pane(_large_losses(bundle, int(top_n.value or 20)))
    severity = _pane(_severity_histogram(bundle, int(bins.value or 20), log_x.value))
    lag = _pane(_report_lag(bundle, int(bins.value or 20)))

    def _on_toggle(event):
        state.set_view("claims.triangle", value_type=event.new)
        triangle.object = _triangle(bundle, event.new)

    def _on_top_n(event):
        state.set_view(view, top_n=event.new)
        large.object = _large_losses(bundle, event.new)

    def _on_hist(_event):
        state.set_view(view, bins=bins.value, log_x=log_x.value)
        severity.object = _severity_histogram(bundle, int(bins.value or 20), log_x.value)
        lag.object = _report_lag(bundle, int(bins.value or 20))

    toggle.param.watch(_on_toggle, "value")
    top_n.param.watch(_on_top_n, "value")
    bins.param.watch(_on_hist, "value")
    log_x.param.watch(_on_hist, "value")

    by_year = bundle.get("claims.by_year")
    diagonal = bundle.get("claims.diagonal")
    status = bundle.get("claims.status")
    return [
        pn.Row(toggle),
        triangle,
        pn.Row(top_n),
        large,
        pn.Row(bins, log_x),
        severity,
        lag,
        _pane(_bar(by_year, "modelling_year", "claim_count", "Claim count by year", PALETTE[0])),
        _pane(_bar(by_year, "modelling_year", "capped_incurred", "Capped incurred", PALETTE[1])),
        _pane(_bar(diagonal, "origin_year", ["incurred", "paid"], _title("claims.diagonal"),
                   [PALETTE[0], PALETTE[1]])),
        _pane(
            status.hvplot.bar(x="status", y="count", color=PALETTE[2],
                              title=_title("claims.status"), **CHART)
            if not status.empty else _empty(_title("claims.status"))
        ),
    ]


# --- development ---------------------------------------------------------------------------


def _factor_chart(bundle: ChartBundle, curves: list[str]):
    title = _title("development.average_factors")
    avg = bundle.get("development.average_factors")
    if avg.empty:
        return _empty(title)
    # Numeric development axis for both layers: grouped bars (tuple categories) cannot
    # share a categorical axis with the fitted lines (string categories).
    plot = avg.hvplot.scatter(
        x="dev_period", y=["simple", "volume"], color=[PALETTE[0], PALETTE[1]], size=80,
        title=title, ylabel="factor", **CHART,
    )
    fits = bundle.get("development.curve_fits")
    if not fits.empty:
        fits = fits[fits["curve"].isin(curves)]
    if not fits.empty:
        lines = fits.hvplot.line(
            x="dev_period", y="fitted", by="curve", color=PALETTE[2:], line_width=2, **CHART
        )
        plot = plot * lines
    return plot


def _ata_scatter(bundle: ChartBundle):
    df = bundle.get("development.age_to_age")
    title = _title("development.age_to_age")
    if df.empty:
        return _empty(title)
    return _years(df, "origin_year").hvplot.scatter(
        x="dev_period", y="factor", by="origin_year", color=PALETTE, size=60, title=title, **CHART
    )


def _development_group(state: WorkbenchState, bundle: ChartBundle) -> list:
    fits = bundle.get("development.curve_fits")
    available = sorted(fits["curve"].unique()) if not fits.empty else []
    curves = pn.widgets.MultiChoice(
        name="Fitted curves shown", options=available,
        value=[c for c in state.get_view("development", "curves", available) if c in available],
    )
    factor = _pane(_factor_chart(bundle, curves.value))

    def _on_curves(event):
        state.set_view("development", curves=list(event.new))
        factor.object = _factor_chart(bundle, event.new)

    curves.param.watch(_on_curves, "value")

    cdf = bundle.get("development.cdf")
    ibner = bundle.get("development.ibner")
    items: list = [
        _pane(_ata_scatter(bundle)),
        pn.Row(curves),
        factor,
        _pane(
            cdf.hvplot.line(x="dev_period", y="cdf", by="method", color=PALETTE, marker="o",
                            title=_title("development.cdf"), **CHART)
            if not cdf.empty else _empty(_title("development.cdf"))
        ),
        _pane(
            _years(ibner, "origin_year").hvplot.line(
                x="origin_year", y="ibner_factor", color=PALETTE[0], marker="o",
                title=_title("development.ibner"), **CHART)
            if not ibner.empty else _empty(_title("development.ibner"))
        ),
        _pane(_ultimates(bundle)),
    ]
    return items


# --- layer & pricing -----------------------------------------------------------------------


def _filter_layer(df: pd.DataFrame, layer: str) -> pd.DataFrame:
    if df.empty or layer == ALL or "layer_name" not in df:
        return df
    return df[df["layer_name"] == layer]


def _layer_charts(bundle: ChartBundle, layer: str) -> list:
    byly = _filter_layer(bundle.get("layer.by_layer_year"), layer)
    erosion = _filter_layer(bundle.get("layer.erosion"), layer)
    waterfall = _filter_layer(bundle.get("layer.waterfall"), layer)
    charts = []
    if byly.empty:
        charts += [_empty("Ceded incurred by layer and year", "run pricing"),
                   _empty("Loss ratio by year", "run pricing")]
    else:
        y = _years(byly, "modelling_year")
        charts += [
            y.hvplot.bar(x="modelling_year", y="ceded_incurred", by="layer_name", color=PALETTE,
                         title="Ceded incurred by layer and year", **CHART),
            y.hvplot.line(x="modelling_year", y="loss_ratio", by="layer_name", color=PALETTE,
                          marker="o", title="Loss ratio by year", **CHART),
        ]
    charts.append(_burn_cost(bundle))
    charts.append(
        _years(erosion, "modelling_year").hvplot.line(
            x="modelling_year", y="utilisation", by="layer_name", color=PALETTE, marker="o",
            title=f"{_title('layer.erosion')} (ceded / annual capacity)", **CHART,
        ) * hv.HLine(1.0).opts(color=PALETTE[5], line_dash="dotted")
        if not erosion.empty else _empty(_title("layer.erosion"), "run pricing")
    )
    charts.append(
        waterfall.sort_values("order").hvplot.bar(
            x="stage", y="amount", by="layer_name", color=PALETTE, rot=0,
            title=_title("layer.waterfall"), **CHART,
        )
        if not waterfall.empty else _empty(_title("layer.waterfall"), "run pricing")
    )
    return charts


def _layer_group(state: WorkbenchState, bundle: ChartBundle) -> list:
    exposures = bundle.get("layer.exposures_by_year")
    names = sorted(bundle.get("layer.by_layer_year").get("layer_name", pd.Series()).unique())
    saved = state.get_view("layer", "layer", ALL)
    layer = pn.widgets.Select(
        name="Layer", options=[ALL, *names], value=saved if saved in names else ALL
    )
    panes = [_pane(chart) for chart in _layer_charts(bundle, layer.value)]

    def _on_layer(event):
        state.set_view("layer", layer=event.new)
        for pane, chart in zip(panes, _layer_charts(bundle, event.new), strict=True):
            pane.object = chart

    layer.param.watch(_on_layer, "value")
    return [
        _pane(
            _bar(exposures, "modelling_year", ["written", "earned"],
                 _title("layer.exposures_by_year"), [PALETTE[0], PALETTE[1]])
            if not exposures.empty else _empty(_title("layer.exposures_by_year"), "run pricing")
        ),
        pn.Row(layer),
        *panes,
    ]


# --- fits & simulation ---------------------------------------------------------------------


def _sim_histogram(bundle: ChartBundle, layer_id):
    df = bundle.get("fits.sim_histogram")
    title = _title("fits.sim_histogram")
    if df.empty:
        return _empty(title, _needs("aggregate"))
    block = df[df["layer_id"] == layer_id]
    edges = [*block["bin_left"], block["bin_right"].iloc[-1]]
    plot = hv.Histogram((edges, block["count"]), kdims=["ceded loss"], vdims=["years"]).opts(
        title=f"{title}, layer {layer_id}", color=PALETTE[0], **CHART
    )
    pct = bundle.get("fits.sim_percentiles")
    for _, row in pct[pct["layer_id"] == layer_id].iterrows():
        if row["percentile"] in (0.5, 0.99):
            plot = plot * hv.VLine(row["value"]).opts(color=PALETTE[5], line_dash="dashed")
    return plot


def _fits_group(state: WorkbenchState, bundle: ChartBundle) -> list:
    table = bundle.get("fits.fit_table")
    hist = bundle.get("fits.sim_histogram")
    pct = bundle.get("fits.sim_percentiles")

    layer_ids = sorted(int(i) for i in hist["layer_id"].unique()) if not hist.empty else []
    saved = state.get_view("fits", "sim_layer", layer_ids[0] if layer_ids else None)
    sim_layer = pn.widgets.Select(
        name="Simulated layer", options=layer_ids,
        value=saved if saved in layer_ids else (layer_ids[0] if layer_ids else None),
    )
    sim = _pane(_sim_histogram(bundle, sim_layer.value))

    def _on_sim_layer(event):
        state.set_view("fits", sim_layer=event.new)
        sim.object = _sim_histogram(bundle, event.new)

    sim_layer.param.watch(_on_sim_layer, "value")

    items: list = []
    if not table.empty:
        items += ["#### Distribution fits", pn.pane.DataFrame(table, index=False)]
    items += [
        _pane(_severity_cdf(bundle)),
        _pane(_frequency_pmf(bundle)),
        _pane(_exposure_curve(bundle)),
        _pane(_ilf_curve(bundle)),
        _pane(_exposure_by_layer(bundle)),
        pn.Row(sim_layer),
        sim,
    ]
    if not pct.empty:
        items += ["#### Simulated percentiles", pn.pane.DataFrame(
            pct.pivot(index="percentile", columns="layer_id", values="value"), index=True
        )]
    return items



def _ultimates(bundle: ChartBundle):
    df = bundle.get("development.ultimates")
    if df.empty:
        return _empty(_title("development.ultimates"), _needs("burn_cost"))
    return _bar(df, "origin_year", ["latest", "ultimate"], _title("development.ultimates"),
                [PALETTE[0], PALETTE[1]])


def _burn_cost(bundle: ChartBundle):
    burn = bundle.get("layer.burn_cost")
    if burn.empty:
        return _empty(_title("layer.burn_cost"), _needs("burn_cost"))
    plot = _years(burn, "modelling_year").hvplot.bar(
        x="modelling_year", y="burn_cost", color=PALETTE[0], title=_title("layer.burn_cost"),
        **CHART,
    )
    weighted = weighted_burn_cost(burn)  # over the years in the weighted burn cost only
    if weighted is not None:
        plot = plot * hv.HLine(weighted).opts(color=PALETTE[1], line_dash="dashed")
    return plot


def _severity_cdf(bundle: ChartBundle):
    sev = bundle.get("fits.severity_cdf")
    if sev.empty:
        return _empty(_title("fits.severity_cdf"), _needs("freq_sev"))
    return sev.hvplot.line(x="x", y="cdf", by="series", color=PALETTE, logx=True,
                           title=_title("fits.severity_cdf"), **CHART)


def _frequency_pmf(bundle: ChartBundle):
    freq = bundle.get("fits.frequency_pmf")
    if freq.empty:
        return _empty(_title("fits.frequency_pmf"), _needs("freq_sev"))
    return freq.hvplot.line(x="count", y="probability", by="series", color=PALETTE,
                            title=_title("fits.frequency_pmf"), **CHART)


def _exposure_curve(bundle: ChartBundle):
    curve = bundle.get("fits.exposure_curve")
    if curve.empty:
        return _empty(_title("fits.exposure_curve"), _needs("exposure"))
    plot = curve.hvplot.line(x="position", y="value", color=PALETTE[0], label="selected curve",
                             title=_title("fits.exposure_curve"), **CHART)
    empirical = bundle.get("fits.exposure_empirical")
    if not empirical.empty:  # parameters were fitted: show what they were fitted to
        plot = plot * empirical.hvplot.scatter(
            x="position", y="value", color=PALETTE[1], label="claims (empirical)", **CHART
        )
    return plot


def _ilf_curve(bundle: ChartBundle):
    curve = bundle.get("fits.exposure_curve")
    title = "Implied increased limits factors"
    if curve.empty or "ilf" not in curve or curve["ilf"].isna().all():
        return _empty(title, _needs("exposure"))
    return curve[curve["position"] > 0].hvplot.line(
        x="position", y="ilf", color=PALETTE[4], title=title, ylabel="ILF", **CHART
    )


def _exposure_by_layer(bundle: ChartBundle):
    by_layer = bundle.get("fits.exposure_by_layer")
    if by_layer.empty:
        return _empty(_title("fits.exposure_by_layer"), _needs("exposure"))
    return by_layer.hvplot.bar(x="layer_name", y="rating_cost", color=PALETTE[1],
                               title=_title("fits.exposure_by_layer"), **CHART)


def _first_sim_layer(bundle: ChartBundle):
    hist = bundle.get("fits.sim_histogram")
    return _sim_histogram(bundle, int(hist["layer_id"].min()) if not hist.empty else None)


# Charts drawn on each model's own page (default view settings).
MODEL_CHARTS = {
    "burn_cost": [_burn_cost, _ultimates],
    "freq_sev": [_severity_cdf, _frequency_pmf],
    "exposure": [_exposure_curve, _ilf_curve, _exposure_by_layer],
    "aggregate": [_first_sim_layer],
}


def model_chart_panes(bundle: ChartBundle, model_key: str) -> list[pn.pane.HoloViews]:
    return [_pane(render(bundle)) for render in MODEL_CHARTS.get(model_key, [])]


_GROUP_BUILDERS = {
    "claims": _claims_group,
    "development": _development_group,
    "layer": _layer_group,
    "fits": _fits_group,
}


def build_chart_group(
    state: WorkbenchState, group: str, bundle: ChartBundle, db_path: Path
) -> pn.Column:
    """One Diagnostics group: data notes, view widgets + charts, then its notes editor."""
    items = [
        *_alerts(bundle.notes.get(group, [])),
        *_GROUP_BUILDERS[group](state, bundle),
        build_notes_editor(state, f"diag.{group}", db_path),
    ]
    return pn.Column(*items, name=GROUPS[group], sizing_mode="stretch_width")
