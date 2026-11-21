"""Chart specs for the new front end, from the chart bundle (``app.chart_cache``).

Panel-free. Each spec is plain JSON the front end's chart kit draws: a kind (``bar``,
``line``, ``histogram``, ``heatmap`` or ``table``), axes with labels and units, series of
points, optional reference lines, and the rows behind the chart (every chart can be read
as a table). The data are exactly the bundle's frames -- the same ones the classic
Diagnostics tab and the saved versions use.
"""

from __future__ import annotations

import json
import math
from typing import Any, Callable, Iterable, Mapping, Optional

import pandas as pd

from app.chart_cache import CHART_REGISTRY, ChartBundle

# Which charts each screen shows, in order.
PAGE_CHARTS: dict[str, tuple[str, ...]] = {
    "claims": (
        "claims.triangle_incurred", "claims.triangle_paid", "claims.by_year",
        "claims.detail", "claims.diagonal", "claims.status",
    ),
    "experience": (
        "layer.by_layer_year", "layer.loss_ratio", "layer.erosion", "layer.waterfall",
        "layer.exposures_by_year",
    ),
    "burn_cost": (
        "layer.burn_cost", "development.ultimates", "development.age_to_age",
        "development.average_factors", "development.cdf", "development.curve_fits",
        "development.ibner",
    ),
    "freq_sev": ("fits.severity_cdf", "fits.frequency_pmf", "fits.fit_table"),
    "exposure": ("fits.exposure_curve", "fits.exposure_ilf", "fits.exposure_by_layer"),
    "aggregate": ("fits.sim_histogram", "fits.sim_percentiles"),
}

UNIT_LABELS = {"amount": "", "percent": "%", "factor": "factor", "count": "count",
               "probability": "probability"}


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(out) or math.isinf(out) else out


def _cell(value: Any) -> Any:
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat()
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float):
        return _num(value)
    return value


def table_of(frame: pd.DataFrame, columns: Iterable[tuple[str, str, str]]) -> dict[str, Any]:
    """``{"columns": [{key, label, unit}], "rows": [[...]]}`` of the named frame columns."""
    cols = [(k, label, unit) for k, label, unit in columns if k in frame.columns]
    return {
        "columns": [{"key": k, "label": label, "unit": unit} for k, label, unit in cols],
        "rows": [[_cell(v) for v in row] for row in frame[[k for k, _, _ in cols]].itertuples(
            index=False, name=None)],
    }


def _spec(key: str, title: str, kind: str, *, x: Mapping[str, Any], y: Mapping[str, Any],
          series: list[dict[str, Any]], table: dict[str, Any], subtitle: str = "",
          reference: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    return {"key": key, "title": title, "subtitle": subtitle, "kind": kind, "x": dict(x),
            "y": dict(y), "series": series, "reference": reference or [], "table": table}


def _series(frame: pd.DataFrame, x: str, y: str, by: Optional[str] = None,
            names: Optional[Mapping[Any, str]] = None) -> list[dict[str, Any]]:
    """Points ``[[x, y]]`` per series (one per value of ``by``; else one named ``y``)."""
    if frame.empty:
        return []
    groups = [(None, frame)] if by is None else list(frame.groupby(by, sort=False))
    out = []
    for name, part in groups:
        points = [[_cell(a), _num(b)] for a, b in zip(part[x], part[y], strict=True)
                  if _num(b) is not None]
        label = y if name is None else (names or {}).get(name, str(name))
        out.append({"name": label, "points": points})
    return out


def _wide(frame: pd.DataFrame, x: str, ys: Mapping[str, str]) -> list[dict[str, Any]]:
    return [{"name": label, "points": [[_cell(a), _num(b)] for a, b in
                                       zip(frame[x], frame[col], strict=True)
                                       if _num(b) is not None]}
            for col, label in ys.items() if col in frame.columns]


# -- builders, one per chart ------------------------------------------------------------


def _triangle(key: str, title: str) -> Callable[[pd.DataFrame, Any], dict[str, Any]]:
    def build(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
        origins = sorted({int(v) for v in frame["origin_year"]}) if not frame.empty else []
        devs = sorted({int(v) for v in frame["dev_period"]}) if not frame.empty else []
        values = {(int(o), int(d)): _num(v) for o, d, v in
                  zip(frame.get("origin_year", []), frame.get("dev_period", []),
                      frame.get("value", []), strict=True)}
        spec = _spec(key, title, "heatmap",
                     x={"label": "Development (months)", "type": "category"},
                     y={"label": "Origin year", "unit": "amount"}, series=[],
                     table=table_of(frame, [("origin_year", "Origin year", "year"),
                                            ("dev_period", "Development (months)", "int"),
                                            ("value", "Cumulative", "amount")]))
        spec["grid"] = {"rows": origins, "cols": devs,
                        "values": [[values.get((o, d)) for d in devs] for o in origins]}
        return spec
    return build


def _claims_by_year(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("claims.by_year", "Claims by modelling year", "bar",
                 x={"label": "Modelling year", "type": "category"},
                 y={"label": "Incurred, capped", "unit": "amount"},
                 series=_wide(frame, "modelling_year", {"capped_incurred": "Incurred"}),
                 table=table_of(frame, [("modelling_year", "Modelling year", "year"),
                                        ("claim_count", "Claims", "int"),
                                        ("capped_incurred", "Incurred", "amount")]))


def _claims_detail(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    top = frame.sort_values("capped_incurred", ascending=False).head(20) if not frame.empty \
        else frame
    return _spec("claims.detail", "Largest claims", "bar", subtitle="The 20 largest by incurred",
                 x={"label": "Claim", "type": "category"},
                 y={"label": "Incurred (capped)", "unit": "amount"},
                 series=_wide(top, "claim_id", {"capped_incurred": "Incurred",
                                                "capped_paid": "Paid"}),
                 table=table_of(frame, [("claim_id", "Claim", "text"),
                                        ("modelling_year", "Modelling year", "year"),
                                        ("loss_date", "Loss date", "date"),
                                        ("report_lag_days", "Report lag (days)", "int"),
                                        ("status", "Status", "text"),
                                        ("capped_paid", "Paid", "amount"),
                                        ("capped_incurred", "Incurred", "amount")]))


def _claims_diagonal(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("claims.diagonal", "Latest paid and incurred by origin year", "bar",
                 x={"label": "Origin year", "type": "category"},
                 y={"label": "Latest cumulative", "unit": "amount"},
                 series=_wide(frame, "origin_year", {"incurred": "Incurred", "paid": "Paid"}),
                 table=table_of(frame, [("origin_year", "Origin year", "year"),
                                        ("incurred", "Incurred", "amount"),
                                        ("paid", "Paid", "amount"),
                                        ("paid_to_incurred", "Paid to incurred", "percent")]))


def _claims_status(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("claims.status", "Claims by status", "bar",
                 x={"label": "Status", "type": "category"}, y={"label": "Claims", "unit": "count"},
                 series=_wide(frame, "status", {"count": "Claims"}),
                 table=table_of(frame, [("status", "Status", "text"), ("count", "Claims", "int")]))


def _layer_names(ctx: Any) -> dict[Any, str]:
    return {layer.layer_id: layer.layer_name for layer in (ctx or [])}


def _by_layer_year(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    return _spec("layer.by_layer_year", "Ceded incurred by year", "bar",
                 x={"label": "Modelling year", "type": "category"},
                 y={"label": "Ceded incurred", "unit": "amount"},
                 series=_series(frame, "modelling_year", "ceded_incurred", "layer_name"),
                 table=table_of(frame, [("layer_name", "Layer", "text"),
                                        ("modelling_year", "Modelling year", "year"),
                                        ("ceded_paid", "Ceded paid", "amount"),
                                        ("ceded_incurred", "Ceded incurred", "amount"),
                                        ("claim_count", "Claims", "int"),
                                        ("earned_premium", "Earned premium", "amount"),
                                        ("loss_ratio", "Loss ratio", "percent")]))


def _loss_ratio(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    return _spec("layer.loss_ratio", "Loss ratio by year", "line",
                 x={"label": "Modelling year", "type": "category"},
                 y={"label": "Ceded incurred over earned premium", "unit": "percent"},
                 series=_series(frame, "modelling_year", "loss_ratio", "layer_name"),
                 table=table_of(frame, [("layer_name", "Layer", "text"),
                                        ("modelling_year", "Modelling year", "year"),
                                        ("loss_ratio", "Loss ratio", "percent")]))


def _erosion(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    return _spec("layer.erosion", "How much of each layer was used", "bar",
                 subtitle="Ceded incurred as a share of the layer's annual capacity",
                 x={"label": "Modelling year", "type": "category"},
                 y={"label": "Share of capacity used", "unit": "percent"},
                 series=_series(frame, "modelling_year", "utilisation", "layer_name"),
                 reference=[{"value": 1.0, "label": "Exhausted"}],
                 table=table_of(frame, [("layer_name", "Layer", "text"),
                                        ("modelling_year", "Modelling year", "year"),
                                        ("ceded_incurred", "Ceded incurred", "amount"),
                                        ("capacity", "Capacity", "amount"),
                                        ("utilisation", "Used", "percent")]))


def _waterfall(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    ordered = frame.sort_values(["order"]) if not frame.empty else frame
    return _spec("layer.waterfall", "From ground-up to ceded", "bar",
                 x={"label": "Stage", "type": "category"}, y={"label": "Amount", "unit": "amount"},
                 series=_series(ordered, "stage", "amount", "layer_name"),
                 table=table_of(ordered, [("layer_name", "Layer", "text"),
                                          ("stage", "Stage", "text"),
                                          ("amount", "Amount", "amount")]))


def _exposures_by_year(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("layer.exposures_by_year", "Exposure written and earned", "bar",
                 x={"label": "Modelling year", "type": "category"},
                 y={"label": "Exposure", "unit": "amount"},
                 series=_wide(frame, "modelling_year", {"written": "Written", "earned": "Earned"}),
                 table=table_of(frame, [("modelling_year", "Modelling year", "year"),
                                        ("written", "Written", "amount"),
                                        ("earned", "Earned", "amount")]))


def _burn_cost(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    weighted = (ctx or {}).get("weighted_burn_cost") if isinstance(ctx, dict) else None
    reference = [] if weighted is None else [{"value": weighted, "label": "Weighted burn cost"}]
    return _spec("layer.burn_cost", "Burn cost by year", "bar",
                 subtitle="Developed and trended ceded loss over earned exposure",
                 x={"label": "Modelling year", "type": "category"},
                 y={"label": "Burn cost", "unit": "percent"},
                 series=_wide(frame, "modelling_year", {"burn_cost": "Burn cost"}),
                 reference=reference,
                 table=table_of(frame, [
                     ("modelling_year", "Modelling year", "year"),
                     ("latest_incurred", "Ceded incurred", "amount"),
                     ("latest_incurred_after_terms", "After annual terms", "amount"),
                     ("dev_factor", "Development factor", "factor"),
                     ("claim_trend_factor", "Claim trend", "factor"),
                     ("exposure_trend_factor", "Exposure trend", "factor"),
                     ("earned", "Earned exposure", "amount"), ("method", "Method", "text"),
                     ("a_priori", "A priori", "percent"),
                     ("cape_cod_elr", "Cape Cod ELR", "percent"),
                     ("weight", "Weight", "factor"), ("ultimate", "Ultimate", "amount"),
                     ("burn_cost", "Burn cost", "percent")]))


def _ultimates(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("development.ultimates", "Latest and ultimate by origin year", "bar",
                 x={"label": "Origin year", "type": "category"},
                 y={"label": "Incurred", "unit": "amount"},
                 series=_wide(frame, "origin_year", {"latest": "Latest", "ultimate": "Ultimate"}),
                 table=table_of(frame, [("origin_year", "Origin year", "year"),
                                        ("latest", "Latest", "amount"),
                                        ("cdf", "Factor to ultimate", "factor"),
                                        ("ultimate", "Ultimate", "amount")]))


def _age_to_age(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("development.age_to_age", "Age-to-age factors by origin year", "line",
                 x={"label": "Development (months)", "type": "linear"},
                 y={"label": "Factor", "unit": "factor"},
                 series=_series(frame, "dev_period", "factor", "origin_year"),
                 table=table_of(frame, [("origin_year", "Origin year", "year"),
                                        ("dev_period", "Development (months)", "int"),
                                        ("factor", "Factor", "factor")]))


def _average_factors(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("development.average_factors", "Average age-to-age factors", "line",
                 x={"label": "Development (months)", "type": "linear"},
                 y={"label": "Factor", "unit": "factor"},
                 series=_wide(frame, "dev_period", {"simple": "Simple average",
                                                    "volume": "Volume weighted"}),
                 table=table_of(frame, [("dev_period", "Development (months)", "int"),
                                        ("simple", "Simple average", "factor"),
                                        ("volume", "Volume weighted", "factor")]))


def _cdf(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("development.cdf", "Factors to ultimate", "line",
                 x={"label": "Development (months)", "type": "linear"},
                 y={"label": "Cumulative factor", "unit": "factor"},
                 series=_series(frame, "dev_period", "cdf", "method",
                                {"simple": "Simple average", "volume": "Volume weighted"}),
                 table=table_of(frame, [("method", "Method", "text"),
                                        ("dev_period", "Development (months)", "int"),
                                        ("cdf", "Cumulative factor", "factor")]))


def _curve_fits(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    series: list[dict[str, Any]] = []
    if not frame.empty:
        series = _wide(frame.drop_duplicates("dev_period"), "dev_period", {"observed": "Observed"})
        for curve, part in frame.groupby("curve", sort=False):
            series.append({"name": f"{str(curve).replace('_', ' ').capitalize()} fit",
                           "points": [[_cell(a), _num(b)] for a, b in
                                      zip(part["dev_period"], part["fitted"], strict=True)]})
    return _spec("development.curve_fits", "Fitted development curves", "line",
                 x={"label": "Development (months)", "type": "linear"},
                 y={"label": "Age-to-age factor", "unit": "factor"}, series=series,
                 table=table_of(frame, [("curve", "Curve", "text"),
                                        ("dev_period", "Development (months)", "int"),
                                        ("observed", "Observed", "factor"),
                                        ("fitted", "Fitted", "factor"),
                                        ("r_squared", "R²", "factor")]))


def _ibner(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("development.ibner", "IBNER pattern", "bar",
                 subtitle="Expected development of reported claims, by origin year",
                 x={"label": "Origin year", "type": "category"},
                 y={"label": "Factor", "unit": "factor"},
                 series=_wide(frame, "origin_year", {"ibner_factor": "IBNER factor"}),
                 reference=[{"value": 1.0, "label": "No development"}],
                 table=table_of(frame, [("origin_year", "Origin year", "year"),
                                        ("ibner_factor", "IBNER factor", "factor")]))


def _severity(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    names = {"empirical": "Observed"}
    return _spec("fits.severity_cdf", "Claim size: observed and fitted", "line",
                 subtitle="Share of claims at or below each size",
                 x={"label": "Claim size", "type": "log", "unit": "amount"},
                 y={"label": "Cumulative probability", "unit": "percent"},
                 series=[{**s, "name": names.get(s["name"], s["name"].capitalize()),
                          "dots": s["name"] == "empirical"}
                         for s in _series(frame, "x", "cdf", "series")],
                 table=table_of(frame, [("series", "Series", "text"), ("x", "Claim size", "amount"),
                                        ("cdf", "Cumulative probability", "percent")]))


def _frequency(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    names = {"observed": "Observed"}
    series = [{**s, "name": names.get(s["name"], s["name"].replace("_", " ").capitalize())}
              for s in _series(frame, "count", "probability", "series")]
    return _spec("fits.frequency_pmf", "Claims a year: observed and fitted", "bar",
                 x={"label": "Claims in a year", "type": "category"},
                 y={"label": "Probability", "unit": "percent"}, series=series,
                 table=table_of(frame, [("series", "Series", "text"),
                                        ("count", "Claims in a year", "int"),
                                        ("probability", "Probability", "percent")]))


def _fit_table(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    shown = frame.copy()
    if not shown.empty:
        shown["kind"] = shown["kind"].map(
            {"severity": "Claim size", "frequency": "Claims a year"}).fillna(shown["kind"])
        shown["distribution"] = shown["distribution"].map(_DISTRIBUTIONS).fillna(
            shown["distribution"])
        shown["parameters"] = shown["parameters"].map(_parameters)
    return _spec("fits.fit_table", "Distributions fitted", "table",
                 x={}, y={}, series=[],
                 subtitle="The lowest AIC of each kind is selected",
                 table=table_of(shown, [("kind", "Kind", "text"),
                                        ("distribution", "Distribution", "text"),
                                        ("parameters", "Parameters", "text"),
                                        ("log_likelihood", "Log-likelihood", "factor"),
                                        ("aic", "AIC", "factor"),
                                        ("selected", "Selected", "bool")]))


_DISTRIBUTIONS = {"LOGNORMAL": "Lognormal", "PARETO": "Pareto", "POISSON": "Poisson",
                  "NEGATIVE_BINOMIAL": "Negative binomial"}


def _parameters(text: Any) -> str:
    """``{"mu": 12.17, "sigma": 0.511}`` as ``mu 12.17, sigma 0.5114``."""
    try:
        values = json.loads(str(text))
    except ValueError:
        return str(text)
    if not isinstance(values, dict):
        return str(text)
    return ", ".join(f"{k} {v:,.4g}" if isinstance(v, (int, float)) else f"{k} {v}"
                     for k, v in values.items())


def _exposure_curve(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    series = _wide(frame, "position", {"value": "Exposure curve"})
    empirical = (ctx or {}).get("empirical") if isinstance(ctx, dict) else None
    if empirical is not None and not empirical.empty:
        series += [{**s, "dots": True} for s in _wide(empirical, "position",
                                                       {"value": "From the claims"})]
    return _spec("fits.exposure_curve", "Exposure curve", "line",
                 subtitle="Share of the loss cost below each share of the sum insured",
                 x={"label": "Share of maximum possible loss", "type": "linear", "unit": "percent"},
                 y={"label": "Share of loss cost", "unit": "percent"}, series=series,
                 table=table_of(frame, [("position", "Position", "percent"),
                                        ("value", "Curve", "percent"), ("ilf", "ILF", "factor")]))


def _exposure_ilf(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("fits.exposure_ilf", "Increased limits factors", "line",
                 subtitle="The curve relative to its value at the base position",
                 x={"label": "Share of maximum possible loss", "type": "linear", "unit": "percent"},
                 y={"label": "ILF", "unit": "factor"},
                 series=_wide(frame, "position", {"ilf": "ILF"}),
                 reference=[{"value": 1.0, "label": "Base"}],
                 table=table_of(frame, [("position", "Position", "percent"),
                                        ("ilf", "ILF", "factor")]))


def _exposure_by_layer(frame: pd.DataFrame, _ctx: Any) -> dict[str, Any]:
    return _spec("fits.exposure_by_layer", "Exposure rating cost by layer", "bar",
                 x={"label": "Layer", "type": "category"},
                 y={"label": "Rating cost", "unit": "amount"},
                 series=_wide(frame, "layer_name", {"rating_cost": "Rating cost"}),
                 table=table_of(frame, [("layer_name", "Layer", "text"),
                                        ("subject_premium", "Subject premium", "amount"),
                                        ("rating_cost", "Rating cost", "amount"),
                                        ("rate_on_subject", "Rate on subject", "percent")]))


def _sim_histogram(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    names = _layer_names(ctx if isinstance(ctx, list) else None)
    series = []
    if not frame.empty:
        for lid, part in frame.groupby("layer_id", sort=True):
            series.append({"name": names.get(lid, f"Layer {lid}"),
                           "bins": [[_num(a), _num(b), int(c)] for a, b, c in
                                    zip(part["bin_left"], part["bin_right"], part["count"],
                                        strict=True)]})
    return _spec("fits.sim_histogram", "Simulated ceded loss a year", "histogram",
                 x={"label": "Ceded loss in a year", "type": "linear", "unit": "amount"},
                 y={"label": "Simulated years", "unit": "count"}, series=series,
                 table=table_of(frame, [("layer_id", "Layer", "int"),
                                        ("bin_left", "From", "amount"),
                                        ("bin_right", "To", "amount"),
                                        ("count", "Years", "int")]))


def _sim_percentiles(frame: pd.DataFrame, ctx: Any) -> dict[str, Any]:
    names = _layer_names(ctx if isinstance(ctx, list) else None)
    series = []
    if not frame.empty:
        for lid, part in frame.groupby("layer_id", sort=True):
            series.append({"name": names.get(lid, f"Layer {lid}"),
                           "points": [[_num(p), _num(v)] for p, v in
                                      zip(part["percentile"], part["value"], strict=True)]})
    return _spec("fits.sim_percentiles", "Simulated percentiles", "line",
                 x={"label": "Percentile", "type": "linear", "unit": "percent"},
                 y={"label": "Ceded loss in a year", "unit": "amount"}, series=series,
                 table=table_of(frame, [("layer_id", "Layer", "int"),
                                        ("percentile", "Percentile", "percent"),
                                        ("value", "Ceded loss", "amount")]))


BUILDERS: dict[str, tuple[str, Callable[[pd.DataFrame, Any], dict[str, Any]]]] = {
    # chart key -> (bundle frame it reads, builder)
    "claims.triangle_incurred": ("claims.triangle_incurred",
                                 _triangle("claims.triangle_incurred", "Incurred triangle")),
    "claims.triangle_paid": ("claims.triangle_paid", _triangle("claims.triangle_paid",
                                                               "Paid triangle")),
    "claims.by_year": ("claims.by_year", _claims_by_year),
    "claims.detail": ("claims.detail", _claims_detail),
    "claims.diagonal": ("claims.diagonal", _claims_diagonal),
    "claims.status": ("claims.status", _claims_status),
    "layer.by_layer_year": ("layer.by_layer_year", _by_layer_year),
    "layer.loss_ratio": ("layer.by_layer_year", _loss_ratio),
    "layer.erosion": ("layer.erosion", _erosion),
    "layer.waterfall": ("layer.waterfall", _waterfall),
    "layer.exposures_by_year": ("layer.exposures_by_year", _exposures_by_year),
    "layer.burn_cost": ("layer.burn_cost", _burn_cost),
    "development.ultimates": ("development.ultimates", _ultimates),
    "development.age_to_age": ("development.age_to_age", _age_to_age),
    "development.average_factors": ("development.average_factors", _average_factors),
    "development.cdf": ("development.cdf", _cdf),
    "development.curve_fits": ("development.curve_fits", _curve_fits),
    "development.ibner": ("development.ibner", _ibner),
    "fits.severity_cdf": ("fits.severity_cdf", _severity),
    "fits.frequency_pmf": ("fits.frequency_pmf", _frequency),
    "fits.fit_table": ("fits.fit_table", _fit_table),
    "fits.exposure_curve": ("fits.exposure_curve", _exposure_curve),
    "fits.exposure_ilf": ("fits.exposure_curve", _exposure_ilf),
    "fits.exposure_by_layer": ("fits.exposure_by_layer", _exposure_by_layer),
    "fits.sim_histogram": ("fits.sim_histogram", _sim_histogram),
    "fits.sim_percentiles": ("fits.sim_percentiles", _sim_percentiles),
}


def page_charts(page: str, bundle: ChartBundle, *, layers: Any = None,
                headline: Optional[Mapping[str, float]] = None) -> list[dict[str, Any]]:
    """The chart specs of one screen (``PAGE_CHARTS``); a chart with no data says so."""
    out = []
    for key in PAGE_CHARTS.get(page, ()):
        frame_key, build = BUILDERS[key]
        frame = bundle.get(frame_key)
        ctx: Any = list(layers or [])
        if key == "layer.burn_cost":
            ctx = {"weighted_burn_cost": (headline or {}).get("weighted_burn_cost")}
        elif key == "fits.exposure_curve":
            ctx = {"empirical": bundle.get("fits.exposure_empirical")}
        try:
            spec = build(frame, ctx)
        except Exception as exc:  # a chart must never take the page down
            spec = _spec(key, key, "table", x={}, y={}, series=[],
                         table={"columns": [], "rows": []})
            spec["empty"] = f"This chart could not be drawn ({type(exc).__name__})."
        if frame.empty and "empty" not in spec:
            spec["empty"] = _empty_text(frame_key)
        if key == "development.curve_fits":
            notes = bundle.notes.get("development", [])
            if frame.empty and notes:
                spec["empty"] = ("No curve could be fitted: there are too few development "
                                 "periods in the triangle.")
        group = CHART_REGISTRY.get(frame_key)
        spec["group"] = group.group if group else ""
        out.append(spec)
    return out


def _empty_text(frame_key: str) -> str:
    spec = CHART_REGISTRY.get(frame_key)
    if spec is not None and spec.model:
        return "No results yet: this appears once the model has run on the current inputs."
    return "Not enough data for this chart yet."
