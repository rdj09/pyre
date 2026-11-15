"""Panel-free runners for every pyre rating model the workbench exposes.

Each model has JSON-able default settings (``DEFAULT_SETTINGS``) and a runner
returning a ``ModelOutput`` -- DataFrames for tables/charts, numeric headline
figures (what Compare diffs) and human-readable notes. ``run_model`` never
raises on thin or unsuitable data: a failure becomes a note and an empty
headline, the same contract as ``app/diagnostics.py``.

Per-year settings maps use string keys (``{"2021": 2.0}``) so they survive
JSON unchanged; runners convert them back to ints.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from app.frames import frame_from_payload, frame_to_payload
from app.service import PricingResults, run_pricing
from pyre import Claims, ExperienceModelData, IBNERPatternExtractor, Triangle
from pyre.enums import CurveType, FrequencyDistribution, SeverityDistribution
from pyre.models.AggregateFeatures.aggregate_features import AggregateFeatures, ModellingAssumptions
from pyre.models.AggregateFeatures.selections import Selections
from pyre.models.Experience.burn_cost import BurnCostModel, ProjectionMethods
from pyre.models.Experience.frequency_severity import FitResult, FrequencyFit, SeverityFit
from pyre.models.Exposure.exposure_curve_functions import (
    ExposureCurveType,
    calculate_curve,
    mixed_expo_curves,
)
from pyre.models.Exposure.exposure_rating_cost import ExposureModel

MODEL_KEYS: tuple[str, ...] = ("experience", "burn_cost", "freq_sev", "exposure", "aggregate")
MODEL_TITLES: dict[str, str] = {
    "experience": "Experience rating",
    "burn_cost": "Burn cost",
    "freq_sev": "Frequency / severity",
    "exposure": "Exposure rating",
    "aggregate": "Aggregate / simulation",
}
PERCENTILES = (0.5, 0.75, 0.9, 0.95, 0.99, 0.995)


@dataclass
class ModelOutput:
    frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    headline: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "frames": {name: frame_to_payload(df) for name, df in self.frames.items()},
            "headline": dict(self.headline),
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ModelOutput":
        return cls(
            frames={name: frame_from_payload(p) for name, p in d.get("frames", {}).items()},
            headline=dict(d.get("headline", {})),
            notes=list(d.get("notes", [])),
        )


def _year_map(raw: dict[str, Any] | None, cast: Callable[[Any], Any] = float) -> dict[int, Any]:
    return {int(year): cast(value) for year, value in (raw or {}).items()}


def _latest_dev(tri: Triangle) -> dict[int, int]:
    return {
        origin: max(dev for dev, value in row.items() if value is not None)
        for origin, row in tri.triangle.items()
        if any(value is not None for value in row.values())
    }


def development_pattern(
    claims: Claims,
    source: str,
    tail_factor: float = 1.0,
    manual: dict[int, float] | None = None,
) -> tuple[dict[int, float], list[str]]:
    """Cumulative development factor to ultimate per origin year.

    ``source``: ``"none"`` (all 1.0), ``"manual"`` (``manual`` overrides, 1.0 elsewhere),
    ``"simple"``/``"volume"`` (product of the average age-to-age factors from each
    origin's latest age, times ``tail_factor``) or ``"curve:<CurveType name>"``
    (``Triangle.get_selected_development_pattern_by_origin_year``; falls back to
    volume-weighted factors with a note if the fit fails).
    """
    tri = Triangle.from_claims(claims, value_type="incurred")
    origins = sorted(tri.triangle)
    if source == "none":
        return {origin: 1.0 for origin in origins}, []
    if source == "manual":
        manual = manual or {}
        return {origin: float(manual.get(origin, 1.0)) for origin in origins}, []
    notes: list[str] = []
    if source.startswith("curve:"):
        name = source.split(":", 1)[1]
        try:
            pattern = tri.get_selected_development_pattern_by_origin_year(
                CurveType[name], tail_factor
            )
            return {int(o): float(f) for o, f in pattern.items()}, []
        except Exception as exc:
            notes.append(
                f"{name} curve could not be fitted ({type(exc).__name__}); "
                "using volume-weighted factors instead."
            )
            source = "volume"
    factors = tri.get_average_age_to_age_factors(method=source)
    latest = _latest_dev(tri)
    pattern = {}
    for origin in origins:
        cdf = tail_factor
        for dev, factor in factors.items():
            if dev >= latest.get(origin, 0):
                cdf *= factor
        pattern[origin] = cdf
    return pattern, notes


# --- experience -------------------------------------------------------------------------


def _experience_defaults() -> dict[str, Any]:
    return {}


def _run_experience(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    return experience_output(run_pricing(data.claims, data.exposures, data.ri_contract))


def experience_output(results: PricingResults) -> ModelOutput:
    """Experience-rating ``PricingResults`` (tab 3's run) as a ``ModelOutput``."""
    byly = results.by_layer_year
    headline: dict[str, float] = {"total_ceded_incurred": float(byly["ceded_incurred"].sum())}
    for layer_name, total in byly.groupby("layer_name", sort=False)["ceded_incurred"].sum().items():
        headline[f"ceded_incurred[{layer_name}]"] = float(total)
    lr = byly["loss_ratio"].dropna()
    if len(lr):
        headline["mean_loss_ratio"] = float(lr.mean())
    return ModelOutput(
        frames={"by_layer_year": byly, "exposures_by_year": results.exposures_by_year},
        headline=headline,
    )


# --- burn cost --------------------------------------------------------------------------


def _burn_cost_defaults() -> dict[str, Any]:
    return {
        "layer_id": None,
        "method": ProjectionMethods.CHAINLADDER.name,
        "method_by_year": {},
        "weights": {},
        "dev_source": "volume",
        "tail_factor": 1.0,
        "manual_dev": {},
        "a_priori": 0.0,
        "a_priori_by_year": {},
        "claim_trend": 0.0,
        "exposure_trend": 0.0,
        "trend_base_year": 0,  # 0 = the latest modelling year
    }


def trend_indices(years, annual_rate: float, base_year: int) -> dict[int, float]:
    """Cumulative ``Trending`` indices for an annual rate: ``(1 + rate) ** (year - base)``.

    ``Trending`` divides by the index, so a past year is inflated by
    ``(1 + rate) ** (base - year)`` -- the convention documented for ``Trending``.
    """
    return {int(y): (1.0 + annual_rate) ** (int(y) - base_year) for y in years}


def _trended(settings: dict[str, Any], data: ExperienceModelData) -> tuple[
    ExperienceModelData, dict[int, float], dict[int, float]
]:
    """A copy of ``data`` with the settings' trend applied (``data`` itself is untouched),
    plus the claim and exposure multipliers per year."""
    claim_rate, exposure_rate = float(settings["claim_trend"]), float(settings["exposure_trend"])
    claim_years = {c.claims_meta_data.modelling_year for c in data.claims.claims}
    years = sorted(claim_years | set(data.exposures.modelling_years))
    base = int(settings["trend_base_year"]) or max(years)
    no_trend = {y: 1.0 for y in years}
    if claim_rate == 0.0 and exposure_rate == 0.0:
        return data, no_trend, dict(no_trend)
    trended = ExperienceModelData(
        claims=data.claims, exposures=data.exposures, ri_contract=data.ri_contract
    )
    claim_idx = trend_indices([*years, base], claim_rate, base)
    exposure_idx = trend_indices([*years, base], exposure_rate, base)
    trended.update_trend_factors(
        exposure_trend_factors=exposure_idx, claim_trend_factors=claim_idx, base_year=base
    )
    return (
        trended,
        {y: 1.0 / claim_idx[y] for y in years},
        {y: 1.0 / exposure_idx[y] for y in years},
    )


def _run_burn_cost(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    data, claim_trend, exposure_trend = _trended(settings, data)
    layers = list(data.ri_contract.layers)
    layer_id = settings["layer_id"] if settings["layer_id"] is not None else layers[0].layer_id
    years = list(data.exposures.modelling_years)
    pattern, notes = development_pattern(
        data.claims, settings["dev_source"], float(settings["tail_factor"]),
        _year_map(settings["manual_dev"]),
    )
    method_by_year = _year_map(settings["method_by_year"], str)
    methods = {y: ProjectionMethods[method_by_year.get(y, settings["method"])] for y in years}
    explicit_weights = _year_map(settings["weights"])
    weights = {y: explicit_weights.get(y, 1.0) for y in years}
    a_priori_by_year = _year_map(settings["a_priori_by_year"])
    a_priori = {y: a_priori_by_year.get(y, float(settings["a_priori"])) for y in years}
    dev = {y: pattern.get(y, 1.0) for y in years}

    model = BurnCostModel(data, layer_id, weights, methods, dev, a_priori)
    burn = model.calculate_burn_cost()
    claims_agg = data.aggregate_subject_contract_claims.get(layer_id, {})
    exposures_agg = data.aggregate_exposures
    rows = []
    for year in sorted(burn):
        earned = exposures_agg[year]["earned"]
        rows.append({
            "modelling_year": year,
            "latest_incurred": float(claims_agg[year].get("latest_incurred", 0.0)),
            "earned": float(earned),
            "dev_factor": dev[year],
            "method": methods[year].name,
            "a_priori": a_priori[year],
            "weight": weights[year],
            "claim_trend_factor": claim_trend.get(year, 1.0),
            "exposure_trend_factor": exposure_trend.get(year, 1.0),
            "ultimate": burn[year] * earned,
            "burn_cost": burn[year],
        })
    by_year = pd.DataFrame(rows, columns=[
        "modelling_year", "latest_incurred", "earned", "dev_factor", "method", "a_priori",
        "weight", "claim_trend_factor", "exposure_trend_factor", "ultimate", "burn_cost",
    ])
    if by_year.empty:
        return ModelOutput(notes=notes + [f"Layer {layer_id}: no years with claims and exposure."])

    tri = Triangle.from_claims(data.claims, value_type="incurred")
    diagonal = tri.get_latest_diagonal()
    ultimates = pd.DataFrame(
        [(o, diagonal[o], pattern.get(o, 1.0), diagonal[o] * pattern.get(o, 1.0))
         for o in sorted(diagonal)],
        columns=["origin_year", "latest", "cdf", "ultimate"],
    )
    total_weight = by_year["weight"].sum()
    headline: dict[str, float] = {}
    if total_weight > 0:
        headline["weighted_burn_cost"] = float(
            (by_year["burn_cost"] * by_year["weight"]).sum() / total_weight
        )
    else:
        notes.append("All year weights are zero; no weighted burn cost.")
    return ModelOutput(
        frames={"by_year": by_year, "ultimates": ultimates}, headline=headline, notes=notes
    )


# --- frequency / severity ---------------------------------------------------------------


def _freq_sev_defaults() -> dict[str, Any]:
    return {
        "severity": [SeverityDistribution.LOGNORMAL.name, SeverityDistribution.PARETO.name],
        "frequency": [
            FrequencyDistribution.POISSON.name, FrequencyDistribution.NEGATIVE_BINOMIAL.name
        ],
        "use_ibner": False,
    }


def _ibner(data: ExperienceModelData, use_ibner: bool, notes: list[str]) -> dict[int, float]:
    pattern = {year: 1.0 for year in data.trended_claims.modelling_years}
    if use_ibner:
        try:
            tri = Triangle.from_claims(data.claims, value_type="incurred")
            pattern.update(IBNERPatternExtractor(triangle=tri).get_IBNER_pattern())
        except Exception as exc:
            notes.append(f"IBNER pattern unavailable ({type(exc).__name__}); using 1.0.")
    return pattern


def _claim_counts(data: ExperienceModelData) -> dict[int, int]:
    counts = {year: 0 for year in data.exposures.modelling_years}
    for claim in data.trended_claims.claims:
        year = claim.claims_meta_data.modelling_year
        counts[year] = counts.get(year, 0) + 1
    return counts


def _severity_cdf(fit: FitResult, x: float) -> float:
    p = fit.parameters
    if fit.distribution == SeverityDistribution.LOGNORMAL:
        return 0.5 * (1 + math.erf((math.log(x) - p["mu"]) / (p["sigma"] * math.sqrt(2))))
    return 0.0 if x < p["x_m"] else 1 - (p["x_m"] / x) ** p["alpha"]


def _frequency_pmf(fit: FitResult, k: int) -> float:
    p = fit.parameters
    if fit.distribution == FrequencyDistribution.POISSON:
        lam = p["lambda"]
        return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1)) if lam > 0 else float(k == 0)
    r, q = p["r"], p["p"]
    return math.exp(
        math.lgamma(k + r) - math.lgamma(k + 1) - math.lgamma(r)
        + r * math.log(q) + k * math.log(1 - q)
    )


def _fit_each(fitter: Callable[[Any], list[FitResult]], names: list[str], enum, notes, kind):
    fits = []
    for name in names:
        try:
            fits.extend(fitter(enum[name]))
        except Exception as exc:
            notes.append(f"{kind} {name}: could not be fitted ({type(exc).__name__}: {exc})")
    return fits


def _run_freq_sev(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    notes: list[str] = []
    ibner = _ibner(data, bool(settings["use_ibner"]), notes)
    severities = sorted(
        c.capped_claim_development_history.latest_incurred
        * ibner.get(c.claims_meta_data.modelling_year, 1.0)
        for c in data.trended_claims.claims
    )
    counts = _claim_counts(data)
    sev_fits = _fit_each(
        lambda d: SeverityFit([d], data, ibner).fit(), settings["severity"],
        SeverityDistribution, notes, "Severity",
    )
    freq_fits = _fit_each(
        lambda d: FrequencyFit([d], list(counts.values())).fit(), settings["frequency"],
        FrequencyDistribution, notes, "Frequency",
    )

    fit_rows = []
    for kind, fits in (("severity", sev_fits), ("frequency", freq_fits)):
        best = min((f.aic for f in fits), default=None)
        for f in fits:
            fit_rows.append({
                "kind": kind,
                "distribution": f.distribution.name,
                "parameters": json.dumps(f.parameters, sort_keys=True),
                "log_likelihood": f.log_likelihood,
                "aic": f.aic,
                "selected": f.aic == best,
            })
    fits_frame = pd.DataFrame(fit_rows, columns=[
        "kind", "distribution", "parameters", "log_likelihood", "aic", "selected",
    ])

    cdf_rows = [
        (x, "empirical", (i + 1) / len(severities)) for i, x in enumerate(severities) if x > 0
    ]
    positive = [x for x in severities if x > 0]
    if positive:
        grid = np.geomspace(min(positive), max(positive), 50)
        for f in sev_fits:
            cdf_rows += [(float(x), f.distribution.name, _severity_cdf(f, float(x))) for x in grid]
    severity_cdf = pd.DataFrame(cdf_rows, columns=["x", "series", "cdf"])

    n_years = len(counts)
    max_k = max(counts.values(), default=0) + 3
    pmf_rows = [
        (k, "observed", sum(1 for c in counts.values() if c == k) / n_years)
        for k in range(max_k + 1)
    ] if n_years else []
    for f in freq_fits:
        pmf_rows += [(k, f.distribution.name, _frequency_pmf(f, k)) for k in range(max_k + 1)]
    frequency_pmf = pd.DataFrame(pmf_rows, columns=["count", "series", "probability"])

    headline: dict[str, float] = {"claim_count": float(len(severities))}
    if severities:
        headline["mean_severity"] = float(np.mean(severities))
    if counts:
        headline["mean_frequency"] = float(np.mean(list(counts.values())))
    for kind, fits in (("severity", sev_fits), ("frequency", freq_fits)):
        if fits:
            headline[f"{kind}_aic"] = float(min(f.aic for f in fits))
    return ModelOutput(
        frames={
            "fits": fits_frame,
            "severity_cdf": severity_cdf,
            "frequency_pmf": frequency_pmf,
            "claim_counts": pd.DataFrame(
                sorted(counts.items()), columns=["modelling_year", "claim_count"]
            ),
        },
        headline=headline,
        notes=notes,
    )


# --- exposure rating --------------------------------------------------------------------


def _exposure_defaults() -> dict[str, Any]:
    return {
        "curve": ExposureCurveType.MBBEFD.name,
        "mbbefd_c": 3.0,
        "riebesell_z": 0.2,
        "riebesell_base_limit": 1_000_000.0,
        "mixed_curve": "CURVE_ONE",
        "expected_loss_ratio": 0.6,
        "parameter_source": "manual",  # or "fitted" to the claims' empirical curve
        "fit_mpl": 0.0,  # maximum possible loss for the empirical curve; 0 = largest claim
        "ilf_base_position": 0.1,  # ILF = G(position) / G(base position)
    }


def empirical_exposure_curve(sizes: list[float], mpl: float, points: int = 50) -> pd.DataFrame:
    """Empirical exposure curve of claim sizes: ``E[min(X, p*MPL)] / E[min(X, MPL)]``."""
    x = np.asarray([s for s in sizes if s > 0], dtype=float)
    if x.size == 0 or mpl <= 0:
        return pd.DataFrame(columns=["position", "value"])
    total = np.minimum(x, mpl).mean()
    grid = np.linspace(1.0 / points, 1.0, points)
    return pd.DataFrame(
        {"position": grid, "value": [np.minimum(x, p * mpl).mean() / total for p in grid]}
    )


def _fit_exposure_parameters(
    curve: ExposureCurveType, settings: dict[str, Any], data: ExperienceModelData
) -> tuple[dict, pd.DataFrame, float]:
    """Fit ``curve`` to the claims' empirical exposure curve; returns params, data, R-squared.

    Raises ImportError without the ``curve-fitting`` extra (scipy/matplotlib).
    """
    from pyre.models.Exposure.exposure_curve_fitting import ExposureCurveFitter

    sizes = [c.capped_claim_development_history.latest_incurred for c in data.claims.claims]
    mpl = float(settings["fit_mpl"]) or max(sizes, default=0.0)
    empirical = empirical_exposure_curve(sizes, mpl)
    if empirical.empty:
        raise ValueError("no positive claim sizes to fit an exposure curve to")
    fitter = ExposureCurveFitter(empirical["position"].tolist(), empirical["value"].tolist())
    if curve == ExposureCurveType.MBBEFD:
        c, r2 = fitter.fit_mbbefd()
        return {"curve": float(c)}, empirical, float(r2)
    if curve == ExposureCurveType.RIEBESELL:
        z, r2 = fitter.fit_riebesell()
        return (
            {"z_value": float(z), "base_limit": float(settings["riebesell_base_limit"])},
            empirical, float(r2),
        )
    mus, weights, r2 = fitter.fit_mixed_exponential()
    return (
        {"parameters_mus": [float(m) for m in mus],
         "parameter_weights": [float(w) for w in weights]},
        empirical, float(r2),
    )


def exposure_curve_parameters(settings: dict[str, Any]) -> tuple[ExposureCurveType, dict]:
    curve = ExposureCurveType[settings["curve"]]
    if curve == ExposureCurveType.MBBEFD:
        return curve, {"curve": float(settings["mbbefd_c"])}
    if curve == ExposureCurveType.RIEBESELL:
        return curve, {
            "z_value": float(settings["riebesell_z"]),
            "base_limit": float(settings["riebesell_base_limit"]),
        }
    preset = mixed_expo_curves[settings["mixed_curve"]].value
    return curve, {
        "parameters_mus": preset["parameter_mus"],
        "parameter_weights": preset["parameter_weights"],
    }


def _run_exposure(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    curve, params = exposure_curve_parameters(settings)
    notes: list[str] = []
    extra_frames: dict[str, pd.DataFrame] = {}
    fit_headline: dict[str, float] = {}
    if settings["parameter_source"] == "fitted":
        try:
            params, extra_frames["empirical_curve"], r2 = _fit_exposure_parameters(
                curve, settings, data
            )
            fit_headline["fit_r_squared"] = r2
            notes.append(
                f"{curve.name} parameters fitted to the claims' empirical exposure curve "
                f"(R-squared {r2:.3f}): {json.dumps(params, sort_keys=True)}."
            )
        except ImportError:
            notes.append("Fitting needs the curve-fitting extra "
                         "(pip install -e \".[curve-fitting]\"); using the manual parameters.")
        except Exception as exc:
            notes.append(f"Exposure curve fit failed ({type(exc).__name__}: {exc}); "
                         "using the manual parameters.")
    elr = float(settings["expected_loss_ratio"])
    model = ExposureModel(data.exposures, data.ri_contract, curve, params)
    shares = model.calculate_all_shares()
    names = {layer.layer_id: layer.layer_name for layer in data.ri_contract.layers}
    values = {e.exposure_meta.exposure_id: e.exposure_values.exposure_value for e in data.exposures}
    share_rows = [
        {
            "exposure_id": exposure_id,
            "layer_id": layer_id,
            "layer_name": names[layer_id],
            "exposure_value": values[exposure_id],
            "share": share,
            "rating_cost": share * values[exposure_id] * elr,
        }
        for exposure_id, by_layer in shares.items()
        for layer_id, share in by_layer.items()
    ]
    shares_frame = pd.DataFrame(share_rows, columns=[
        "exposure_id", "layer_id", "layer_name", "exposure_value", "share", "rating_cost",
    ])
    by_layer = (
        shares_frame.groupby(["layer_id", "layer_name"], sort=True)
        .agg(subject_premium=("exposure_value", "sum"), rating_cost=("rating_cost", "sum"))
        .reset_index()
    )
    by_layer["rate_on_subject"] = by_layer["rating_cost"] / by_layer["subject_premium"]
    grid = np.linspace(0.0, 1.0, 51)
    curve_frame = pd.DataFrame(
        [(float(x), calculate_curve(curve, params, float(x))) for x in grid],
        columns=["position", "value"],
    )
    base = float(settings["ilf_base_position"])
    base_value = calculate_curve(curve, params, base) if 0 < base <= 1 else 0.0
    if base_value > 0:
        curve_frame["ilf"] = curve_frame["value"] / base_value
    else:
        curve_frame["ilf"] = float("nan")
        notes.append(f"No ILF: the curve is zero at base position {base}.")
    headline = {"total_rating_cost": float(by_layer["rating_cost"].sum()), **fit_headline}
    for _, row in by_layer.iterrows():
        headline[f"rating_cost[{row['layer_name']}]"] = float(row["rating_cost"])
    return ModelOutput(
        frames={"shares": shares_frame, "by_layer": by_layer, "curve": curve_frame,
                **extra_frames},
        headline=headline,
        notes=notes,
    )


# --- aggregate / simulation -------------------------------------------------------------


def _aggregate_defaults() -> dict[str, Any]:
    return {
        "n_simulations": 5000,
        "random_seed": 20240101,
        "use_ibner": False,
        "cost_of_capital": 0.1,
        "required_rate_of_return": 0.08,
        "capital_confidence_level": 0.995,
        "use_tvar": True,
        "investment_yield": 0.0,
        "acquisition_cost_ratio": 0.0,
        "brokerage_cost_ratio": 0.0,
        "mean_payment_duration_years": 0.0,
        "profit_commission_rate": 0.0,
    }


_ASSUMPTION_FIELDS = (
    "cost_of_capital", "required_rate_of_return", "capital_confidence_level", "use_tvar",
    "investment_yield", "acquisition_cost_ratio", "brokerage_cost_ratio",
    "mean_payment_duration_years", "profit_commission_rate",
)


def _run_aggregate(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    notes: list[str] = []
    ibner = _ibner(data, bool(settings["use_ibner"]), notes)
    exposure_model = ExposureModel(
        data.exposures, data.ri_contract, ExposureCurveType.RIEBESELL, {}
    )  # required by AggregateFeatures' signature but not yet used by its run
    features = AggregateFeatures(
        experience_data=data,
        exposure_data=exposure_model,
        selections=Selections(experience_data=data, exposure_data=exposure_model),
        assumptions=ModellingAssumptions(**{k: settings[k] for k in _ASSUMPTION_FIELDS}),
        ibner_dev_pattern=ibner,
    )
    simulation = features.simulate(int(settings["n_simulations"]), settings["random_seed"])
    out = simulation.output()
    names = {layer.layer_id: layer.layer_name for layer in data.ri_contract.layers}
    results = pd.DataFrame(
        [
            {
                "layer_id": lid,
                "layer_name": names.get(lid, str(lid)),
                "loss_cost": out.loss_cost[lid],
                "required_capital": out.required_capital[lid],
                "required_premium": out.required_premium_layer[lid],
                "investment_return": out.investment_return.get(lid, 0.0),
                "profit_commission": out.profit_commission.get(lid, 0.0),
                "reinstatement_premium_factor": out.reinstatement_premium_factor.get(lid, 0.0),
            }
            for lid in sorted(out.loss_cost)
        ]
    )
    hist_rows, pct_rows = [], []
    for lid, losses in sorted(simulation.ceded_losses.items()):
        counts, edges = np.histogram(losses, bins=30)
        hist_rows += [
            (lid, float(edges[i]), float(edges[i + 1]), int(counts[i])) for i in range(len(counts))
        ]
        pct_rows += [(lid, p, float(np.quantile(losses, p))) for p in PERCENTILES]
    headline = {"required_premium_programme": float(out.required_premium_programme)}
    for _, row in results.iterrows():
        headline[f"loss_cost[{row['layer_name']}]"] = float(row["loss_cost"])
        headline[f"required_premium[{row['layer_name']}]"] = float(row["required_premium"])
        headline[f"reinstatement_premium_factor[{row['layer_name']}]"] = float(
            row["reinstatement_premium_factor"]
        )
    freq_fit, sev_fit = simulation.frequency_fit, simulation.severity_fit
    assert freq_fit is not None and sev_fit is not None  # simulate() always fits both
    notes.append(
        f"Frequency: {freq_fit.distribution.name}, severity: "
        f"{sev_fit.distribution.name} (lowest AIC); "
        f"{settings['n_simulations']} simulations, seed {settings['random_seed']}."
    )
    return ModelOutput(
        frames={
            "results": results,
            "loss_histogram": pd.DataFrame(
                hist_rows, columns=["layer_id", "bin_left", "bin_right", "count"]
            ),
            "percentiles": pd.DataFrame(pct_rows, columns=["layer_id", "percentile", "value"]),
        },
        headline=headline,
        notes=notes,
    )


DEFAULT_SETTINGS: dict[str, Callable[[], dict[str, Any]]] = {
    "experience": _experience_defaults,
    "burn_cost": _burn_cost_defaults,
    "freq_sev": _freq_sev_defaults,
    "exposure": _exposure_defaults,
    "aggregate": _aggregate_defaults,
}
_RUNNERS: dict[str, Callable[[dict[str, Any], ExperienceModelData], ModelOutput]] = {
    "experience": _run_experience,
    "burn_cost": _run_burn_cost,
    "freq_sev": _run_freq_sev,
    "exposure": _run_exposure,
    "aggregate": _run_aggregate,
}


def run_model(key: str, settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    """Run one model; unknown keys raise KeyError, every model failure becomes a note.

    Missing settings fall back to the defaults, so settings saved by an older
    workbench still run.
    """
    runner = _RUNNERS[key]
    merged = {**DEFAULT_SETTINGS[key](), **settings}
    try:
        return runner(merged, data)
    except Exception as exc:
        return ModelOutput(notes=[f"{MODEL_TITLES[key]} failed: {type(exc).__name__}: {exc}"])
