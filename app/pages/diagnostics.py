"""Diagnostics tab: hvPlot charts over the working data and the last pricing run."""

from __future__ import annotations

import holoviews as hv
import hvplot.pandas  # noqa: F401  (registers the .hvplot accessor)
import pandas as pd
import panel as pn

from app.diagnostics import PALETTE, claims_summary, curve_fit_frame, ibner_frame, triangle_frames
from app.state import STALE_TEXT, WorkbenchState
from pyre import Triangle

pn.extension()  # idempotent; HoloViews panes need the bokeh backend loaded
hv.extension("bokeh")

CHART = {"responsive": True, "height": 320}


RAMP = [PALETTE[2], PALETTE[0]]  # light blue -> navy: no white, so no clash with missing cells


def _years(df: pd.DataFrame, *cols: str) -> pd.DataFrame:
    """Copy with integer year/period columns as strings so axes are categorical."""
    out = df.copy()
    for col in cols:
        out[col] = out[col].astype(int).astype(str)
    return out


def _empty(title: str) -> hv.Element:
    return hv.Curve([], "x", "y").opts(title=f"{title} (no data)", **CHART)


def _pane(plot) -> pn.pane.HoloViews:
    return pn.pane.HoloViews(plot, sizing_mode="stretch_width", linked_axes=False)


def _notes(notes: list[str]) -> list[pn.pane.Alert]:
    return [pn.pane.Alert(n, alert_type="warning") for n in notes]


def _heatmap(claims, value_type: str):
    df = triangle_frames(claims, value_type)["cumulative"]
    title = f"Claims triangle ({value_type})"
    if df.empty:
        return _empty(title)
    df = _years(df.sort_values(["origin_year", "dev_period"]), "origin_year", "dev_period")
    return df.hvplot.heatmap(
        x="dev_period", y="origin_year", C="value", cmap=RAMP, title=title,
        clipping_colors={"NaN": "transparent"}, **CHART,
    )


def _factor_chart(claims) -> tuple[hv.Element, list[str]]:
    title = "Average age-to-age factors"
    frames = triangle_frames(claims, "incurred")
    avg = frames["average_factors"]
    if avg.empty:
        return _empty(title), []
    avg = _years(avg, "dev_period")
    plot = avg.hvplot.bar(
        x="dev_period", y=["simple", "volume"], color=[PALETTE[0], PALETTE[1]], title=title,
        **CHART,
    )
    fits, notes = curve_fit_frame(Triangle.from_claims(claims, value_type="incurred"))
    if not fits.empty:
        fits = _years(fits, "dev_period")
        lines = fits.hvplot.line(
            x="dev_period", y="fitted", by="curve", color=PALETTE[2:], line_width=2, **CHART
        )
        plot = plot * lines
    return plot, notes


def _ibner_chart(claims) -> tuple[hv.Element, list[str]]:
    title = "IBNER pattern"
    df, notes = ibner_frame(Triangle.from_claims(claims, value_type="incurred"))
    if df.empty:
        return _empty(title), notes
    df = _years(df, "origin_year")
    return df.hvplot.line(
        x="origin_year", y="ibner_factor", color=PALETTE[0], title=title, marker="o", **CHART
    ), notes


def _bar(df: pd.DataFrame, x: str, y, title: str, color):
    if df.empty:
        return _empty(title)
    return _years(df, x).hvplot.bar(x=x, y=y, color=color, title=title, **CHART)


def build_diagnostics_page(state: WorkbenchState) -> pn.Column:
    if state.claims is None or state.exposures is None:
        return pn.Column(
            pn.pane.Alert("Load data and run pricing to see diagnostics.", alert_type="info"),
            sizing_mode="stretch_width",
        )

    claims = state.claims
    toggle = pn.widgets.RadioButtonGroup(
        label="Triangle values", options=["incurred", "paid"], value="incurred"
    )

    def _heatmap_pane(value_type: str) -> pn.pane.HoloViews:
        return _pane(_heatmap(claims, value_type))

    items: list = []
    if state.results_stale:
        items.append(pn.pane.Alert(STALE_TEXT, alert_type="warning"))
    items += [pn.Row(toggle), pn.bind(_heatmap_pane, toggle)]

    factor_plot, factor_notes = _factor_chart(claims)
    items += [_pane(factor_plot), *_notes(factor_notes)]
    ibner_plot, ibner_notes = _ibner_chart(claims)
    items += [_pane(ibner_plot), *_notes(ibner_notes)]

    by_year = claims_summary(claims)["by_year"]
    items += [
        _pane(_bar(by_year, "modelling_year", "claim_count", "Claim count by year", PALETTE[0])),
        _pane(_bar(by_year, "modelling_year", "capped_incurred", "Capped incurred", PALETTE[1])),
    ]

    results = state.results
    if results is None:
        items.append(
            pn.pane.Alert("Run pricing to see exposure and layer charts.", alert_type="info")
        )
    else:
        items.append(
            _pane(
                _bar(
                    results.exposures_by_year, "modelling_year", ["written", "earned"],
                    "Exposures written vs earned", [PALETTE[0], PALETTE[1]],
                )
            )
        )
        byly = _years(results.by_layer_year, "modelling_year")
        if byly.empty:
            items += [_pane(_empty("Ceded incurred by layer")), _pane(_empty("Loss ratio"))]
        else:
            items.append(
                _pane(
                    byly.hvplot.bar(
                        x="modelling_year", y="ceded_incurred", by="layer_name", color=PALETTE,
                        title="Ceded incurred by layer and year", **CHART,
                    )
                )
            )
            items.append(
                _pane(
                    byly.hvplot.line(
                        x="modelling_year", y="loss_ratio", by="layer_name", color=PALETTE,
                        title="Loss ratio by year", marker="o", **CHART,
                    )
                )
            )
    return pn.Column(*items, sizing_mode="stretch_width")
