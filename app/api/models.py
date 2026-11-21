"""The five model screens of the new front end: settings in the user's terms, results,
charts and the per-year burn-cost table.

Panel-free. Each setting is described once (label, kind, unit, help, when it applies)
against ``app.models_service.DEFAULT_SETTINGS``; a change goes through
``WorkbenchState.update_model_settings`` -- one ``setting`` event per value, undoable,
recalculated by the live graph like any other input -- so nothing here runs a model.
Settings are marked edited when they differ from the default (there is no loaded
original for a setting); Reset puts the default back.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from app.api.charts import page_charts, table_of
from app.api.editors import EditorError, FieldSpec, _number
from app.models_service import DEFAULT_SETTINGS, MODEL_TITLES, burn_cost_layer_id

PAGES = ("experience", "burn_cost", "freq_sev", "exposure", "aggregate")
PAGE_TITLES = {"experience": "Experience", "burn_cost": "Burn cost",
               "freq_sev": "Frequency and severity", "exposure": "Exposure rating",
               "aggregate": "Simulation"}

INTROS = {
    "experience": "The layers' ceded losses, year by year, from the claims as reported, with "
                  "each layer's occurrence and annual terms applied. No development or trend.",
    "burn_cost": "Each year's reported layer loss, after the annual terms, developed to "
                 "ultimate and trended, over the year's earned exposure; the years are "
                 "weighted into one burn cost.",
    "freq_sev": "Claim counts and sizes fitted to the trended claims; the lowest AIC of each "
                "kind is the one the simulation uses.",
    "exposure": "Each layer's expected loss from the exposures, shared out by an exposure "
                "curve.",
    "aggregate": "Simulated years of losses through every layer's terms: the loss cost, the "
                 "capital it needs and the premium that pays for both.",
}

METHODS = (
    ("CHAINLADDER", "Chain ladder", "The reported loss times its development factor."),
    ("BF", "Bornhuetter–Ferguson",
     "The reported loss plus the unreported share of the a priori burn cost."),
    ("SIMPLE_CAPE_COD", "Cape Cod",
     "Bornhuetter–Ferguson with an expected loss ratio taken from the selected years."),
    ("GENERALISED_CAPE_COD", "Generalised Cape Cod",
     "Cape Cod with each year's own expected loss ratio, decaying with distance."),
)
CAPE_COD = ("SIMPLE_CAPE_COD", "GENERALISED_CAPE_COD")
DEV_SOURCES = (
    ("volume", "Volume-weighted factors", "Average age-to-age factors weighted by volume."),
    ("simple", "Simple average factors", "The plain average of the age-to-age factors."),
    ("curve:EXPONENTIAL", "Exponential curve", "A curve fitted to the age-to-age factors."),
    ("curve:POWER", "Power curve", "A curve fitted to the age-to-age factors."),
    ("curve:WEIBULL", "Weibull curve", "A curve fitted to the age-to-age factors."),
    ("curve:INVERSE_POWER", "Inverse power curve", "A curve fitted to the age-to-age factors."),
    ("manual", "Manual factors", "Your factor for each year, in the table below."),
    ("none", "No development", "Every year at its reported value."),
)
SEVERITIES = (("LOGNORMAL", "Lognormal", ""), ("PARETO", "Pareto", ""))
FREQUENCIES = (("POISSON", "Poisson", ""), ("NEGATIVE_BINOMIAL", "Negative binomial", ""))
CURVES = (
    ("MBBEFD", "MBBEFD (Swiss Re)", "Bernegger's curves; c picks the curve."),
    ("RIEBESELL", "Riebesell", "A power curve: the rate rises by z for each doubling of the "
                                "limit."),
    ("MIXED_EXPONENTIAL", "Mixed exponential", "A blend of exponential curves."),
)
SOURCES = (("manual", "Set them here", ""),
           ("fitted", "Fit them to the claims", "Falls back to the values here if the fit "
                                                "fails."))
MIXED = (("CURVE_ONE", "Preset 1", ""), ("CURVE_TWO", "Preset 2", ""))
CAPITAL = ((True, "TVaR (expected shortfall)", ""), (False, "VaR", ""))


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    kind: str  # select | multi | bool | percent | number | integer | amount | year
    help: str = ""
    group: str = ""
    options: tuple[tuple[Any, str, str], ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    # (settings) -> why the setting does not apply now, or "" when it does
    unless: Optional[Callable[[Mapping[str, Any]], str]] = None
    hide: bool = False  # hidden (not just disabled) while it does not apply
    plain: bool = False  # a number shown without grouping (a seed)


def _uses(settings: Mapping[str, Any], methods: tuple[str, ...]) -> bool:
    return settings.get("method") in methods or any(
        m in methods for m in (settings.get("method_by_year") or {}).values())


SETTINGS: dict[str, tuple[Setting, ...]] = {
    "experience": (),
    "burn_cost": (
        Setting("layer_id", "Layer", "select", group="What to price",
                help="The burn cost is worked out for one layer at a time."),
        Setting("method", "Projection method", "select", group="Development", options=METHODS,
                help="For every year unless the table below sets another."),
        Setting("dev_source", "Development factors", "select", group="Development",
                options=DEV_SOURCES),
        Setting("tail_factor", "Tail factor", "number", group="Development", minimum=0.0,
                help="Multiplies each year's factor to ultimate.",
                unless=lambda s: "Not used with manual factors or no development."
                if s.get("dev_source") in ("manual", "none") else ""),
        Setting("a_priori", "A priori burn cost", "percent", group="Development", minimum=0.0,
                help="The expected burn cost Bornhuetter–Ferguson starts from, unless the "
                     "table sets one for the year.",
                unless=lambda s: "" if _uses(s, ("BF",)) else
                "Used only by Bornhuetter–Ferguson."),
        Setting("claim_trend", "Claim trend a year", "percent", group="Trend", minimum=-0.5,
                maximum=1.0, help="Inflates past years' claims to the trend year."),
        Setting("exposure_trend", "Exposure trend a year", "percent", group="Trend",
                minimum=-0.5, maximum=1.0,
                help="Inflates past years' exposure to the trend year."),
        Setting("trend_base_year", "Trend to", "year", group="Trend",
                unless=lambda s: "" if (float(s.get("claim_trend") or 0)
                                        or float(s.get("exposure_trend") or 0))
                else "Used once a trend is set."),
    ),
    "freq_sev": (
        Setting("severity", "Claim size distributions", "multi", group="Distributions to fit",
                options=SEVERITIES, help="Each is fitted; the lowest AIC is used."),
        Setting("frequency", "Claim count distributions", "multi",
                group="Distributions to fit", options=FREQUENCIES,
                help="Each is fitted; the lowest AIC is used."),
        Setting("use_ibner", "Develop reported claims (IBNER)", "bool", group="Claims",
                help="Grows each year's claims by the incurred triangle's IBNER pattern "
                     "before fitting."),
    ),
    "exposure": (
        Setting("curve", "Exposure curve", "select", group="Curve", options=CURVES),
        Setting("parameter_source", "Parameters", "select", group="Curve", options=SOURCES),
        Setting("mbbefd_c", "c", "number", group="Curve", minimum=0.0, maximum=10.0,
                help="Swiss Re's curves: 1.5 personal lines, 2 commercial small, 3 commercial "
                     "medium, 4 industrial, 5 Lloyd's.",
                hide=True,
                unless=lambda s: "" if s.get("curve") == "MBBEFD" else "Used by MBBEFD."),
        Setting("riebesell_z", "z", "percent", group="Curve", minimum=0.0, maximum=1.0,
                help="How much the rate rises each time the limit doubles.",
                hide=True, unless=lambda s: "" if s.get("curve") == "RIEBESELL" else
                "Used by Riebesell."),
        Setting("riebesell_base_limit", "Base limit", "amount", group="Curve", minimum=0.0,
                hide=True, unless=lambda s: "" if s.get("curve") == "RIEBESELL" else
                "Used by Riebesell."),
        Setting("mixed_curve", "Preset", "select", group="Curve", options=MIXED,
                hide=True, unless=lambda s: "" if s.get("curve") == "MIXED_EXPONENTIAL" else
                "Used by the mixed exponential curve."),
        Setting("fit_mpl", "Maximum possible loss for the fit", "amount", group="Curve",
                minimum=0.0, help="The claims' curve runs to this amount; 0 means the "
                                  "largest claim.",
                hide=True, unless=lambda s: "" if s.get("parameter_source") == "fitted" else
                "Used when the parameters are fitted."),
        Setting("expected_loss_ratio", "Expected loss ratio", "percent", group="Loss cost",
                minimum=0.0, maximum=5.0,
                help="Applied to the subject premium; the curve shares that loss out between "
                     "the layers."),
        Setting("ilf_base_position", "ILF base", "percent", group="Loss cost", minimum=0.0001,
                maximum=1.0, help="Increased limits factors are relative to the curve at "
                                  "this share of the maximum possible loss."),
    ),
    "aggregate": (
        Setting("n_simulations", "Simulated years", "integer", group="Simulation",
                minimum=100, maximum=1_000_000,
                help="More years steady the tail; the results update as they run."),
        Setting("random_seed", "Random seed", "integer", group="Simulation", minimum=0, plain=True,
                maximum=2**32 - 1, help="The same seed gives the same results."),
        Setting("use_ibner", "Develop reported claims (IBNER)", "bool", group="Simulation",
                help="Grows each year's claims by the IBNER pattern before fitting."),
        Setting("use_tvar", "Capital measure", "select", group="Capital", options=CAPITAL),
        Setting("capital_confidence_level", "Confidence level", "percent", group="Capital",
                minimum=0.5, maximum=0.9999, help="99.5% is one year in 200."),
        Setting("cost_of_capital", "Cost of capital", "percent", group="Capital",
                minimum=0.0, maximum=1.0,
                help="Charged on the capital; part of the required premium."),
        Setting("required_rate_of_return", "Required return", "percent", group="Capital",
                minimum=0.0, maximum=1.0,
                help="Recorded with the run; the required premium uses the cost of "
                     "capital."),
        Setting("investment_yield", "Investment yield", "percent", group="Premium",
                minimum=-0.1, maximum=0.5,
                help="Earned on premium until claims are paid; credited against the "
                     "premium."),
        Setting("mean_payment_duration_years", "Mean payment term (years)", "number",
                group="Premium", minimum=0.0, maximum=50.0,
                help="How long, on average, premium is held before claims are paid."),
        Setting("acquisition_cost_ratio", "Acquisition costs", "percent", group="Premium",
                minimum=0.0, maximum=0.9),
        Setting("brokerage_cost_ratio", "Brokerage", "percent", group="Premium",
                minimum=0.0, maximum=0.9),
        Setting("profit_commission_rate", "Profit commission", "percent", group="Premium",
                minimum=0.0, maximum=1.0),
    ),
}
SPECS = {model: {s.key: s for s in specs} for model, specs in SETTINGS.items()}
SETTING_LABELS = {(model, s.key): s.label for model, specs in SETTINGS.items() for s in specs}
YEAR_LABELS = {"method_by_year": "Method by year", "a_priori_by_year": "A priori by year",
               "weights": "Year weights", "manual_dev": "Manual factors",
               "cape_cod_excluded_years": "Years out of the Cape Cod ELR",
               "weighted_excluded_years": "Years out of the weighted burn cost"}

# Headline figures per page: (headline key, label, unit).
HEADLINES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "experience": (("total_ceded_incurred", "Ceded incurred, all years", "amount"),
                   ("mean_loss_ratio", "Average loss ratio", "percent")),
    "burn_cost": (("weighted_burn_cost", "Weighted burn cost", "percent"),
                  ("cape_cod_elr", "Cape Cod ELR", "percent")),
    "freq_sev": (("claim_count", "Claims", "count"),
                 ("mean_frequency", "Claims a year", "number"),
                 ("mean_severity", "Average claim", "amount")),
    "exposure": (("total_rating_cost", "Exposure rating cost", "amount"),
                 ("fit_r_squared", "Fit R²", "number")),
    "aggregate": (("required_premium_programme", "Required premium, programme", "amount"),),
}

# Output tables per page: (model output frame, title, columns).
TABLES: dict[str, tuple[tuple[str, str, tuple[tuple[str, str, str], ...]], ...]] = {
    "freq_sev": (("claim_counts", "Claims by year", (
        ("modelling_year", "Year", "year"), ("claim_count", "Claims", "int"))),),
    "exposure": (("shares", "Each exposure's share", (
        ("exposure_id", "Exposure", "text"), ("layer_name", "Layer", "text"),
        ("exposure_value", "Exposure", "amount"), ("share", "Share of loss", "percent"),
        ("rating_cost", "Rating cost", "amount"))),),
    "aggregate": (("results", "Each layer", (
        ("layer_name", "Layer", "text"), ("loss_cost", "Loss cost", "amount"),
        ("required_capital", "Capital", "amount"),
        ("investment_return", "Investment credit", "amount"),
        ("profit_commission", "Profit commission", "amount"),
        ("reinstatement_premium_factor", "Reinstatement premium", "percent"),
        ("required_premium", "Required premium", "amount"))),),
}


def _options(spec: Setting, state: Any) -> list[dict[str, Any]]:
    if spec.key == "layer_id":
        return [{"value": layer.layer_id, "label": layer.layer_name} for layer in state.layers]
    if spec.kind == "year":
        years = data_years_of(state)
        latest = max(years) if years else None
        return [{"value": 0, "label": f"The latest year{f' ({latest})' if latest else ''}"},
                *({"value": y, "label": str(y)} for y in years)]
    return [{"value": v, "label": label, "help": h} for v, label, h in spec.options]


def data_years_of(state: Any) -> list[int]:
    years: set[int] = set()
    if state.exposures is not None:
        years |= {int(y) for y in state.exposures.modelling_years}
    if state.claims is not None:
        years |= {int(c.claims_meta_data.modelling_year) for c in state.claims.claims}
    return sorted(years)


def _value(spec: Setting, settings: Mapping[str, Any], state: Any) -> Any:
    value = settings.get(spec.key)
    if spec.key == "layer_id" and state.layers:
        return burn_cost_layer_id(settings, list(state.layers))
    return value


def settings_view(model: str, state: Any) -> list[dict[str, Any]]:
    settings = state.settings_for(model)
    defaults = DEFAULT_SETTINGS[model]()
    out = []
    for spec in SETTINGS[model]:
        value = _value(spec, settings, state)
        default = defaults.get(spec.key)
        if spec.key == "layer_id":
            edited = settings.get("layer_id") is not None and state.layers and \
                value != state.layers[0].layer_id
            default = state.layers[0].layer_id if state.layers else None
        else:
            edited = _jsonish(value) != _jsonish(default)
        reason = spec.unless(settings) if spec.unless else ""
        if reason and spec.hide:
            continue
        out.append({
            "key": spec.key, "label": spec.label, "kind": spec.kind, "group": spec.group,
            "help": spec.help, "value": value, "options": _options(spec, state),
            "minimum": spec.minimum, "maximum": spec.maximum,
            "applies": not reason, "reason": reason, "plain": spec.plain,
            "edited": {"original": default} if edited else None,
        })
    return out


def _jsonish(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return sorted(value, key=str)
    return value


def clean_setting(model: str, key: str, value: Any, state: Any) -> Any:
    """``value`` checked against the setting, in the model's terms; ``EditorError`` says
    what to enter instead."""
    spec = SPECS.get(model, {}).get(key)
    if spec is None:
        raise EditorError(f"{key.replace('_', ' ').capitalize()} is not a setting of "
                          f"{MODEL_TITLES.get(model, model).lower()}.")
    if spec.kind in ("select", "year"):
        allowed = [o["value"] for o in _options(spec, state)]
        match = next((a for a in allowed if a == value or str(a) == str(value)), _MISSING)
        if match is _MISSING:
            raise EditorError(f"Choose one of the options for {spec.label.lower()}.")
        return match
    if spec.kind == "multi":
        if not isinstance(value, (list, tuple)):
            raise EditorError(f"Choose the {spec.label.lower()}.")
        allowed = [v for v, _, _ in spec.options]
        chosen = [a for a in allowed if a in value]
        if not chosen:
            raise EditorError(f"Choose at least one of the {spec.label.lower()}.")
        if len(chosen) != len(set(value)):
            raise EditorError(f"Choose from the listed {spec.label.lower()}.")
        return chosen
    if spec.kind == "bool":
        if not isinstance(value, bool):
            raise EditorError(f"Choose yes or no for {spec.label.lower()}.")
        return value
    number = _number(FieldSpec(key, spec.label, spec.kind), value)
    if spec.kind == "integer":
        if number != int(number):
            raise EditorError(f"{spec.label} must be a whole number.")
        number = int(number)
    if spec.minimum is not None and number < spec.minimum:
        raise EditorError(f"{spec.label} must be at least {_shown(spec, spec.minimum)}.")
    if spec.maximum is not None and number > spec.maximum:
        raise EditorError(f"{spec.label} can be at most {_shown(spec, spec.maximum)}.")
    return number


_MISSING = object()


def _shown(spec: Setting, value: float) -> str:
    if spec.kind == "percent":
        return f"{value * 100:,.4g}%"
    return f"{value:,.10g}"


# -- the burn cost's per-year table -------------------------------------------------------

YEAR_COLUMNS = (
    # key, label, kind, the setting it is stored in
    ("method", "Method", "select", "method_by_year"),
    ("a_priori", "A priori", "percent", "a_priori_by_year"),
    ("weight", "Weight", "number", "weights"),
    ("manual_dev", "Manual factor", "number", "manual_dev"),
    ("in_cape_cod_elr", "In the Cape Cod ELR", "bool", "cape_cod_excluded_years"),
    ("in_weighted_burn_cost", "In the weighted burn cost", "bool", "weighted_excluded_years"),
)
YEAR_RESULTS = (
    ("latest_incurred_after_terms", "Reported, after terms", "amount"),
    ("dev_factor", "Factor to ultimate", "factor"),
    ("ultimate", "Ultimate", "amount"),
    ("burn_cost", "Burn cost", "percent"),
)


def year_table(state: Any, output: Any) -> dict[str, Any]:
    settings = state.settings_for("burn_cost")
    years = [int(y) for y in state.exposures.modelling_years] if state.exposures else []
    methods = {str(k): v for k, v in (settings.get("method_by_year") or {}).items()}
    priors = {str(k): v for k, v in (settings.get("a_priori_by_year") or {}).items()}
    weights = {str(k): v for k, v in (settings.get("weights") or {}).items()}
    manual = {str(k): v for k, v in (settings.get("manual_dev") or {}).items()}
    out_cc = set(settings.get("cape_cod_excluded_years") or [])
    out_w = set(settings.get("weighted_excluded_years") or [])
    by_year = output.frames.get("by_year") if output is not None else None
    results: dict[int, dict[str, Any]] = {}
    if by_year is not None and not by_year.empty:
        for row in by_year.to_dict("records"):
            results[int(row["modelling_year"])] = {
                k: _num(row.get(k)) for k, _, _ in YEAR_RESULTS}
    uses_bf = _uses(settings, ("BF",))
    uses_cc = _uses(settings, CAPE_COD)
    manual_on = settings.get("dev_source") == "manual"
    columns = []
    for key, label, kind, _setting in YEAR_COLUMNS:
        shown = (key != "a_priori" or uses_bf) and (key != "manual_dev" or manual_on) and \
            (key != "in_cape_cod_elr" or uses_cc)
        if not shown:
            continue
        col: dict[str, Any] = {"key": key, "label": label, "kind": kind}
        if key == "method":
            col["options"] = [{"value": v, "label": label_} for v, label_, _ in METHODS]
        columns.append(col)
    rows = []
    for year in years:
        y = str(year)
        method = methods.get(y, settings["method"])
        rows.append({
            "year": year,
            "values": {
                "method": method,
                "a_priori": priors.get(y, settings["a_priori"]),
                "weight": weights.get(y, 1.0),
                "manual_dev": manual.get(y, 1.0),
                "in_cape_cod_elr": year not in out_cc,
                "in_weighted_burn_cost": year not in out_w,
            },
            "own": sorted(k for k, m in (("method", methods), ("a_priori", priors),
                                         ("weight", weights), ("manual_dev", manual)) if y in m)
            + [k for k, s in (("in_cape_cod_elr", out_cc), ("in_weighted_burn_cost", out_w))
               if year in s],
            "disabled": [k for k in ("a_priori",) if method != "BF"],
            "results": results.get(year),
        })
    return {"columns": columns,
            "results": [{"key": k, "label": label, "kind": kind}
                        for k, label, kind in YEAR_RESULTS],
            "rows": rows}


def year_change(state: Any, year: int, column: str, value: Any) -> dict[str, Any]:
    """The settings change one per-year cell makes: ``{setting: new value}``. ``None``
    for a method, a priori, weight or manual factor puts the year back on the default."""
    settings = state.settings_for("burn_cost")
    spec = next((c for c in YEAR_COLUMNS if c[0] == column), None)
    if spec is None:
        raise EditorError(f"{column.replace('_', ' ').capitalize()} is not set by year.")
    key, label, kind, setting = spec
    years = [int(y) for y in state.exposures.modelling_years] if state.exposures else []
    if int(year) not in years:
        raise EditorError(f"{year} is not a year of the exposures.")
    y = str(int(year))
    if kind == "bool":
        if not isinstance(value, bool):
            raise EditorError("Choose yes or no.")
        current = set(settings.get(setting) or [])
        new = current - {int(year)} if value else current | {int(year)}
        return {setting: sorted(new)}
    mapping = {str(k): v for k, v in (settings.get(setting) or {}).items()}
    if value is None:
        mapping.pop(y, None)
        return {setting: mapping}
    if kind == "select":
        if value not in [v for v, _, _ in METHODS]:
            raise EditorError("Choose one of the projection methods.")
        if value == settings["method"]:
            mapping.pop(y, None)  # the default again: follow it
        else:
            mapping[y] = value
        return {setting: mapping}
    number = _number(FieldSpec(key, label, kind), value)
    if number < 0:
        raise EditorError(f"{label} cannot be negative.")
    if key == "manual_dev" and number <= 0:
        raise EditorError("A development factor must be above 0.")
    if key == "a_priori" and number == float(settings["a_priori"]):
        mapping.pop(y, None)
    else:
        mapping[y] = number
    return {setting: mapping}


def _num(value: Any) -> Any:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return value
    return None if math.isnan(out) or math.isinf(out) else out


# -- the page -----------------------------------------------------------------------------


def headline_view(model: str, output: Any) -> list[dict[str, Any]]:
    if output is None:
        return []
    out = []
    for key, label, unit in HEADLINES.get(model, ()):
        value = _num(output.headline.get(key))
        if value is not None:
            out.append({"key": key, "label": label, "unit": unit, "value": value})
    if model == "freq_sev":
        fits = output.frames.get("fits")
        if fits is not None and not fits.empty and "selected" in fits:
            for kind, label in (("frequency", "Claim counts"), ("severity", "Claim sizes")):
                chosen = fits[(fits["kind"] == kind) & fits["selected"].astype(bool)]
                if not chosen.empty:
                    name = str(chosen.iloc[0]["distribution"])
                    out.append({"key": f"{kind}_distribution", "label": label, "unit": "text",
                                "value": _dist_label(name)})
    return out


def _dist_label(name: str) -> str:
    return {v: label for v, label, _ in (*SEVERITIES, *FREQUENCIES)}.get(name, name.title())


def running_view(state: Any) -> Optional[list[dict[str, Any]]]:
    """The simulation's running estimates while it is under way, per layer."""
    progress = state.calc.progress()
    if progress is None:
        return None
    names = {layer.layer_id: layer.layer_name for layer in state.layers}
    rows = []
    for lid, stats in sorted(progress.stats.items()):
        pct = dict(stats.percentiles)
        rows.append({"layer": names.get(lid, str(lid)), "mean": _num(stats.mean),
                     "std_error": _num(stats.std_error), "p99": _num(pct.get(0.99))})
    return rows


def tables_view(model: str, output: Any) -> list[dict[str, Any]]:
    if output is None:
        return []
    out = []
    for frame_key, title, columns in TABLES.get(model, ()):
        frame = output.frames.get(frame_key)
        if frame is None or frame.empty:
            continue
        out.append({"key": frame_key, "title": title, "table": table_of(frame, columns)})
    return out


def page_view(model: str, state: Any, status: Mapping[str, Any]) -> dict[str, Any]:
    output = state.model_outputs.get(model)
    bundle = state.chart_bundle()
    chart_page = "burn_cost" if model == "burn_cost" else model
    headline = dict(output.headline) if output is not None else {}
    charts = page_charts(chart_page, bundle, layers=state.layers, headline=headline)
    notes = [humanise(n) for n in output.notes] if output is not None else []
    view: dict[str, Any] = {
        "key": model, "title": PAGE_TITLES[model], "intro": INTROS[model],
        "status": dict(status), "ready": state.is_ready_to_price(),
        "settings": settings_view(model, state),
        "headline": headline_view(model, output), "notes": notes, "charts": charts,
        "tables": tables_view(model, output),
        "frozen": bundle.source != "live",
    }
    if model == "burn_cost":
        view["years"] = year_table(state, output)
        if state.layers:
            settings = state.settings_for("burn_cost")
            lid = burn_cost_layer_id(settings, list(state.layers))
            view["layer"] = next((lyr.layer_name for lyr in state.layers
                                  if lyr.layer_id == lid), None)
    if model == "aggregate" and status.get("state") == "updating":
        view["running"] = running_view(state)
    return view


def display_setting(model: str, key: str, value: Any) -> Optional[str]:
    """A setting's value as the screens show it (``None``: no special form)."""
    spec = SPECS.get(model, {}).get(key)
    if spec is None:
        return None
    if spec.kind == "percent" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value * 100:,.4g}%"
    if spec.options:
        labels = {str(v): label for v, label, _ in spec.options}
        if isinstance(value, list):
            return ", ".join(labels.get(str(v), str(v)) for v in value)
        return labels.get(str(value))
    if spec.kind == "year" and value == 0:
        return "the latest year"
    if spec.kind == "bool":
        return "yes" if value else "no"
    return None


_NAMES = {
    "NEGATIVE_BINOMIAL": "negative binomial", "POISSON": "Poisson", "LOGNORMAL": "lognormal",
    "PARETO": "Pareto", "CHAINLADDER": "chain ladder", "BF": "Bornhuetter–Ferguson",
    "SIMPLE_CAPE_COD": "Cape Cod", "GENERALISED_CAPE_COD": "generalised Cape Cod",
    "MBBEFD": "MBBEFD", "RIEBESELL": "Riebesell", "MIXED_EXPONENTIAL": "mixed exponential",
    "EXPONENTIAL": "exponential", "INVERSE_POWER": "inverse power", "POWER": "power",
    "WEIBULL": "Weibull",
}
_NAME_RE = re.compile(r"\b(" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\b")


def humanise(note: str) -> str:
    """A model note with the engine's enum names in words (``NEGATIVE_BINOMIAL`` ->
    ``negative binomial``)."""
    return _NAME_RE.sub(lambda m: _NAMES[m.group(1)], note)
