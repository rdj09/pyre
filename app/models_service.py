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
import numbers
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from app.frames import frame_from_payload, frame_to_payload
from app.service import PricingResults, run_pricing
from pyre import (
    Claims,
    ExperienceModelData,
    Exposures,
    IBNERPatternExtractor,
    RIContract,
    RIContractMetadata,
    RILayer,
    Triangle,
)
from pyre._core import GroundUpLosses, simulate_ground_up
from pyre.enums import CurveType, FrequencyDistribution, SeverityDistribution
from pyre.models.AggregateFeatures.aggregate_features import AggregateFeatures, ModellingAssumptions
from pyre.models.AggregateFeatures.simulation_engine import Simulation
from pyre.models.Experience.burn_cost import CAPE_COD_METHODS, BurnCostModel, ProjectionMethods
from pyre.models.Experience.experience_preparer import is_stop_loss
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
# Every simulation samples ground-up losses in chunks of this many years (the chunked
# stream; the unchunked one differs). The background worker streams the same chunks, so a
# progressive run equals a one-shot ``run_model("aggregate", ...)`` exactly.
SIM_CHUNK_SIZE = 1_000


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
    return development_pattern_from_triangle(
        Triangle.from_claims(claims, value_type="incurred"), source, tail_factor, manual
    )


def development_pattern_from_triangle(
    tri: Triangle,
    source: str,
    tail_factor: float = 1.0,
    manual: dict[int, float] | None = None,
) -> tuple[dict[int, float], list[str]]:
    """``development_pattern`` from an incurred ``Triangle`` already built."""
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
        # Two independent per-year selections, stored as exclusions so a new year is in:
        # the years left out of the Cape Cod ELR, and those left out of the weighted burn cost.
        "cape_cod_excluded_years": [],
        "weighted_excluded_years": [],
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


@dataclass(frozen=True)
class TrendSpec:
    """The trend the burn-cost settings ask for, resolved against the data's years.

    ``claim_index``/``exposure_index`` are ``None`` for no trend (both rates 0): the data
    is then "trended" with ``ExperienceModelData``'s default (factor 1.0, base year =
    contract inception year), which leaves every amount unchanged.
    ``claim_multiplier``/``exposure_multiplier`` are the per-year factors applied.
    """

    base_year: int
    claim_index: Optional[dict[int, float]]
    exposure_index: Optional[dict[int, float]]
    claim_multiplier: dict[int, float]
    exposure_multiplier: dict[int, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_year": self.base_year,
            "claim_index": self.claim_index,
            "exposure_index": self.exposure_index,
        }

    def trending(self) -> Any:
        """The ``Trending`` object ``ExperienceModelData`` would hold for this trend."""
        from pyre.models.trending import Trending

        if self.claim_index is None or self.exposure_index is None:
            default = {year: 1.0 for year in range(self.base_year - 10, self.base_year + 1)}
            return Trending(
                exposure_trend_factors=default, claim_trend_factors=default,
                base_year=self.base_year,
            )
        return Trending(
            exposure_trend_factors=self.exposure_index,
            claim_trend_factors=self.claim_index,
            base_year=self.base_year,
        )


def trend_spec(settings: Mapping[str, Any], years: Sequence[int], inception_year: int) -> TrendSpec:
    """The burn-cost settings' trend for data covering ``years``."""
    claim_rate, exposure_rate = float(settings["claim_trend"]), float(settings["exposure_trend"])
    years = sorted({int(y) for y in years})
    no_trend = {y: 1.0 for y in years}
    if claim_rate == 0.0 and exposure_rate == 0.0:
        return TrendSpec(inception_year, None, None, no_trend, dict(no_trend))
    base = int(settings["trend_base_year"]) or max(years)
    claim_idx = trend_indices([*years, base], claim_rate, base)
    exposure_idx = trend_indices([*years, base], exposure_rate, base)
    return TrendSpec(
        base,
        claim_idx,
        exposure_idx,
        {y: 1.0 / claim_idx[y] for y in years},
        {y: 1.0 / exposure_idx[y] for y in years},
    )


def data_years(claims: Claims, exposures: Exposures) -> list[int]:
    """Every modelling year of the claims and the exposures."""
    claim_years = {c.claims_meta_data.modelling_year for c in claims.claims}
    return sorted(claim_years | set(exposures.modelling_years))


def _trended(settings: dict[str, Any], data: ExperienceModelData) -> tuple[
    ExperienceModelData, dict[int, float], dict[int, float]
]:
    """A copy of ``data`` with the settings' trend applied (``data`` itself is untouched),
    plus the claim and exposure multipliers per year."""
    spec = trend_spec(
        settings, data_years(data.claims, data.exposures),
        data.ri_contract.contract_meta_data.inception_date.year,
    )
    if spec.claim_index is None:
        return data, spec.claim_multiplier, spec.exposure_multiplier
    trended = ExperienceModelData(
        claims=data.claims, exposures=data.exposures, ri_contract=data.ri_contract
    )
    trended.update_trend_factors(
        exposure_trend_factors=spec.exposure_index, claim_trend_factors=spec.claim_index,
        base_year=spec.base_year,
    )
    return trended, spec.claim_multiplier, spec.exposure_multiplier


def burn_cost_layer_id(settings: Mapping[str, Any], layers: Sequence[RILayer]) -> Any:
    """The layer the burn-cost settings select (the first layer when unset)."""
    return settings["layer_id"] if settings["layer_id"] is not None else layers[0].layer_id


# Settings holding a list of years (``validate_settings`` checks them).
YEAR_LIST_SETTINGS: dict[str, tuple[str, ...]] = {
    "burn_cost": ("cape_cod_excluded_years", "weighted_excluded_years"),
}


def year_list(value: Any, name: str = "years") -> list[int]:
    """A year-list setting as sorted, distinct ints. Raises ``ValueError`` unless ``value``
    is a list of integers. A year not in the data is kept (and ignored until it is)."""
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be a list of years; got {value!r}")
    for year in value:
        if isinstance(year, bool) or not isinstance(year, numbers.Integral):
            raise ValueError(f"{name}: years must be integers; got {year!r}")
    return sorted({int(year) for year in value})


def validate_settings(model_key: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """``values`` with every year-list setting checked and normalised (``year_list``);
    raises ``ValueError`` on a bad one."""
    checked = dict(values)
    for key in YEAR_LIST_SETTINGS.get(model_key, ()):
        if key in checked:
            checked[key] = year_list(checked[key], key)
    return checked


def years_text(years: Sequence[int]) -> str:
    """E.g. ``2016–2019, 2021, 2022``: runs of three or more years as a range (en dash);
    ``none`` if empty."""
    ordered = sorted({int(y) for y in years})
    if not ordered:
        return "none"
    runs: list[list[int]] = []
    for year in ordered:
        if runs and year == runs[-1][-1] + 1:
            runs[-1].append(year)
        else:
            runs.append([year])
    parts: list[str] = []
    for run in runs:
        if len(run) >= 3:
            parts.append(f"{run[0]}\u2013{run[-1]}")
        else:
            parts.extend(str(y) for y in run)
    return ", ".join(parts)


BY_YEAR_COLUMNS = [
    "modelling_year", "latest_incurred", "latest_incurred_after_terms", "earned",
    "dev_factor", "method", "a_priori", "weight", "in_weighted_burn_cost", "in_cape_cod_elr",
    "cape_cod_elr", "claim_trend_factor", "exposure_trend_factor", "ultimate", "burn_cost",
]
NO_CAPE_COD_ELR_NOTE = (
    "Select at least one year with exposure and reported losses for the Cape Cod ELR."
)


def weighted_burn_cost(by_year: pd.DataFrame) -> Optional[float]:
    """``sum(weight x burn_cost) / sum(weight)`` over the years in the weighted burn cost
    (``in_weighted_burn_cost``; every year of a frame without that column, as saved before
    the selection existed). ``None`` when no year is in it, one of them has no burn cost or
    their weights do not sum to more than 0."""
    if by_year is None or by_year.empty:
        return None
    if "in_weighted_burn_cost" in by_year:
        by_year = by_year[by_year["in_weighted_burn_cost"].astype(bool)]
    total = by_year["weight"].sum()
    if by_year.empty or by_year["burn_cost"].isna().any() or not total > 0:
        return None
    return float((by_year["burn_cost"] * by_year["weight"]).sum() / total)


def burn_cost_output(
    settings: Mapping[str, Any],
    layer_id: Any,
    years: Sequence[int],
    layer_claims: Mapping[int, Mapping[str, Any]],
    exposures_agg: Mapping[int, Mapping[str, float]],
    pattern: Mapping[int, float],
    pattern_notes: Sequence[str],
    claim_trend: Mapping[int, float],
    exposure_trend: Mapping[int, float],
    triangle: Triangle,
    layer: Optional[RILayer] = None,
    ground_up_agg: Optional[Mapping[int, Mapping[str, Any]]] = None,
) -> ModelOutput:
    """One layer's burn cost from its (trended) per-year claim aggregates
    (``ExperienceModelData.aggregate_subject_contract_claims[layer_id]``), the trended
    exposure aggregates, the development pattern and the incurred triangle (ultimates).

    ``layer``'s annual terms (aggregate deductible, capacity, stop loss) are applied to each
    year's reported loss before development (``BurnCostModel``); a stop loss attaches to
    ``ground_up_agg`` (``ExperienceModelData.aggregate_ground_up_claims``). ``layer=None``
    applies no annual terms. In ``by_year``, ``latest_incurred`` is the year's reported
    total the terms apply to (the ground-up total for a stop loss) and
    ``latest_incurred_after_terms`` what is developed into ``ultimate``.

    Two independent year selections: ``cape_cod_excluded_years`` are left out of the Cape
    Cod ELR (every Cape Cod year is still projected with it) and ``weighted_excluded_years``
    out of the weighted burn cost (an excluded year contributes nothing, whatever its
    weight). ``by_year`` shows them as ``in_cape_cod_elr`` / ``in_weighted_burn_cost``, and
    ``cape_cod_elr`` the ELR each Cape Cod year is projected with (its ELR_i if
    generalised); the headline's ``cape_cod_elr`` is the standard method's ELR. A selection
    that leaves the ELR undefined is a note: the Cape Cod years then have no burn cost."""
    notes = list(pattern_notes)
    years = list(years)
    method_by_year = _year_map(settings["method_by_year"], str)
    methods = {y: ProjectionMethods[method_by_year.get(y, settings["method"])] for y in years}
    explicit_weights = _year_map(settings["weights"])
    weights = {y: explicit_weights.get(y, 1.0) for y in years}
    a_priori_by_year = _year_map(settings["a_priori_by_year"])
    a_priori = {y: a_priori_by_year.get(y, float(settings["a_priori"])) for y in years}
    dev = {y: pattern.get(y, 1.0) for y in years}
    # Excluded years not in the data are kept in the settings and ignored here.
    cape_cod_out = set(year_list(settings.get("cape_cod_excluded_years", []),
                                 "cape_cod_excluded_years")).intersection(years)
    weighted_out = set(year_list(settings.get("weighted_excluded_years", []),
                                 "weighted_excluded_years"))
    cape_cod_years = [y for y in years if y not in cape_cod_out] if cape_cod_out else None

    ground_up = ground_up_agg or {}
    view = SimpleNamespace(
        exposures=SimpleNamespace(modelling_years=years),
        aggregate_subject_contract_claims={layer_id: layer_claims},
        aggregate_exposures=exposures_agg,
        aggregate_ground_up_claims=ground_up,
        ri_contract=SimpleNamespace(layers=[layer]) if layer is not None else None,
    )
    model = BurnCostModel(view, layer_id, weights, methods, dev, a_priori,  # type: ignore[arg-type]
                          cape_cod_years=cape_cod_years)
    elr_undefined = False
    try:
        elrs = model.cape_cod_elrs()
        burn = model.calculate_burn_cost()
    except ValueError:  # the selection leaves the Cape Cod ELR undefined
        elr_undefined, elrs = True, {}
        others = BurnCostModel(view, layer_id, weights, methods, dev, a_priori)  # type: ignore[arg-type]
        others.modelling_years = [y for y in years if methods[y] not in CAPE_COD_METHODS]
        burn = others.calculate_burn_cost()  # the other years' burn costs stand
    elr_years = set(model.cape_cod_elr_years())
    after_terms = model.reported_layer_losses()
    base = ground_up if is_stop_loss(layer) else layer_claims
    rows = []
    for year in sorted(model.burn_cost_years()):
        earned = exposures_agg[year]["earned"]
        burn_cost = burn.get(year, math.nan)
        rows.append({
            "modelling_year": year,
            "latest_incurred": float(base.get(year, {}).get("latest_incurred", 0.0)),
            "latest_incurred_after_terms": float(after_terms[year]),
            "earned": float(earned),
            "dev_factor": dev[year],
            "method": methods[year].name,
            "a_priori": a_priori[year],
            "weight": weights[year],
            "in_weighted_burn_cost": year not in weighted_out,
            "in_cape_cod_elr": year in elr_years,
            "cape_cod_elr": float(elrs.get(year, math.nan)),
            "claim_trend_factor": claim_trend.get(year, 1.0),
            "exposure_trend_factor": exposure_trend.get(year, 1.0),
            "ultimate": burn_cost * earned,
            "burn_cost": burn_cost,
        })
    by_year = pd.DataFrame(rows, columns=BY_YEAR_COLUMNS)
    if by_year.empty:
        return ModelOutput(notes=notes + [f"Layer {layer_id}: no years with claims and exposure."])

    headline: dict[str, float] = {}
    rows_years = list(by_year["modelling_year"])
    cape_cod_rows = [y for y in rows_years if methods[y] in CAPE_COD_METHODS]
    if cape_cod_rows:
        used = sorted(elr_years)
        left_out = [y for y in rows_years if y not in elr_years]
        tail = f" (left out: {years_text(left_out)})" if left_out else ""
        simple = [y for y in cape_cod_rows
                  if y in elrs and methods[y] == ProjectionMethods.SIMPLE_CAPE_COD]
        if elr_undefined:
            notes.append(NO_CAPE_COD_ELR_NOTE)
        elif simple:
            headline["cape_cod_elr"] = float(elrs[simple[0]])
            notes.append(f"Cape Cod ELR {headline['cape_cod_elr']:.4g} from "
                         f"{years_text(used)}{tail}.")
        elif elrs:
            notes.append(f"Cape Cod ELR (each generalised year's own ELR_i) from "
                         f"{years_text(used)}{tail}.")
        fallback = [y for y in cape_cod_rows if y not in elrs and not elr_undefined]
        if fallback:
            notes.append(f"No Cape Cod ELR for {years_text(fallback)} (a development factor "
                         "that is not positive, or a negative exposure): chain ladder used.")

    diagonal = triangle.get_latest_diagonal()
    ultimates = pd.DataFrame(
        [(o, diagonal[o], pattern.get(o, 1.0), diagonal[o] * pattern.get(o, 1.0))
         for o in sorted(diagonal)],
        columns=["origin_year", "latest", "cdf", "ultimate"],
    )
    included = by_year[by_year["in_weighted_burn_cost"]]
    weighted = weighted_burn_cost(by_year)
    left_out = [y for y in rows_years if y in weighted_out]
    if included.empty:
        notes.append("No year is selected for the weighted burn cost.")
    elif weighted is not None:
        headline["weighted_burn_cost"] = weighted
        tail = f" (left out: {years_text(left_out)})" if left_out else ""
        notes.append(f"Weighted burn cost over {years_text(included['modelling_year'])}{tail}.")
    elif included["burn_cost"].isna().any():
        missing = included.loc[included["burn_cost"].isna(), "modelling_year"]
        notes.append(f"No weighted burn cost: {years_text(missing)} "
                     f"{'has' if len(missing) == 1 else 'have'} no burn cost.")
    elif left_out:
        notes.append("The weights of the years in the weighted burn cost are all zero; "
                     "no weighted burn cost.")
    else:
        notes.append("All year weights are zero; no weighted burn cost.")
    return ModelOutput(
        frames={"by_year": by_year, "ultimates": ultimates}, headline=headline, notes=notes
    )


def burn_cost_selection_summary(output: Optional[ModelOutput]) -> str:
    """The burn-cost page's line above the per-year table (Markdown): the Cape Cod ELR and
    the years in each selection, from a burn-cost output; ``""`` without a by-year table
    (or one saved before the selections existed)."""
    if output is None:
        return ""
    by_year = output.frames.get("by_year")
    if by_year is None or by_year.empty or "in_cape_cod_elr" not in by_year:
        return ""
    cape_cod = list(by_year.loc[by_year["in_cape_cod_elr"].astype(bool), "modelling_year"])
    weighted = list(by_year.loc[by_year["in_weighted_burn_cost"].astype(bool),
                                "modelling_year"])
    uses_cape_cod = by_year["method"].isin([m.name for m in CAPE_COD_METHODS]).any()
    if "cape_cod_elr" in output.headline:
        elr = f"**{output.headline['cape_cod_elr']:.4g}** from"
    elif by_year["cape_cod_elr"].notna().any():
        elr = "each generalised year's own ELR_i, from"
    elif uses_cape_cod:
        elr = "**undefined** (select a year with exposure and reported losses); years selected:"
    else:
        elr = "not used (no year uses a Cape Cod method); years selected:"
    if "weighted_burn_cost" in output.headline:
        burn = f"**{output.headline['weighted_burn_cost']:.4g}** over"
    else:
        burn = "**none**; years selected:"
    return (f"Cape Cod ELR: {elr} {years_text(cape_cod)} · "
            f"Weighted burn cost: {burn} {years_text(weighted)}")


def _run_burn_cost(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    data, claim_trend, exposure_trend = _trended(settings, data)
    layers = list(data.ri_contract.layers)
    layer_id = burn_cost_layer_id(settings, layers)
    layer = next((lyr for lyr in layers if lyr.layer_id == layer_id), None)
    tri = Triangle.from_claims(data.claims, value_type="incurred")
    pattern, notes = development_pattern_from_triangle(
        tri, settings["dev_source"], float(settings["tail_factor"]),
        _year_map(settings["manual_dev"]),
    )
    return burn_cost_output(
        settings, layer_id, list(data.exposures.modelling_years),
        data.aggregate_subject_contract_claims.get(layer_id, {}), data.aggregate_exposures,
        pattern, notes, claim_trend, exposure_trend, tri, layer=layer,
        ground_up_agg=data.aggregate_ground_up_claims if is_stop_loss(layer) else None,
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


def raw_ibner(claims: Claims) -> tuple[Optional[dict[int, float]], Optional[str]]:
    """``(IBNER pattern, None)`` from the claims' incurred triangle, or ``(None, error
    type name)`` when it cannot be extracted."""
    try:
        tri = Triangle.from_claims(claims, value_type="incurred")
        return dict(IBNERPatternExtractor(triangle=tri).get_IBNER_pattern()), None
    except Exception as exc:
        return None, type(exc).__name__


def ibner_for(
    trended_claims: Claims,
    raw: tuple[Optional[dict[int, float]], Optional[str]],
    use_ibner: bool,
    notes: list[str],
) -> dict[int, float]:
    """The IBNER factors a fit uses: 1.0 per modelling year, the extracted pattern on top
    when ``use_ibner`` (a note when it is unavailable)."""
    pattern = {year: 1.0 for year in trended_claims.modelling_years}
    if use_ibner:
        found, error = raw
        if found is None:
            notes.append(f"IBNER pattern unavailable ({error}); using 1.0.")
        else:
            pattern.update(found)
    return pattern


def _ibner(data: ExperienceModelData, use_ibner: bool, notes: list[str]) -> dict[int, float]:
    raw = raw_ibner(data.claims) if use_ibner else (None, None)
    return ibner_for(data.trended_claims, raw, use_ibner, notes)


def claim_counts(trended_claims: Claims, exposure_years: Sequence[int]) -> dict[int, int]:
    """Claims per modelling year: every exposure year (0 when claim-free) plus claim years."""
    counts = {year: 0 for year in exposure_years}
    for claim in trended_claims.claims:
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


def _trended_view(trended_claims: Claims, exposure_years: Sequence[int]) -> Any:
    """The two attributes the pyre fitters read from an ``ExperienceModelData``."""
    return SimpleNamespace(
        trended_claims=trended_claims,
        exposures=SimpleNamespace(modelling_years=list(exposure_years)),
    )


def freq_sev_output(
    settings: Mapping[str, Any],
    trended_claims: Claims,
    exposure_years: Sequence[int],
    raw: tuple[Optional[dict[int, float]], Optional[str]],
) -> ModelOutput:
    """The frequency/severity model page: the chosen distributions fitted to the trended
    claims (IBNER-projected when ``use_ibner``) and the claim counts per year."""
    notes: list[str] = []
    ibner = ibner_for(trended_claims, raw, bool(settings["use_ibner"]), notes)
    view = _trended_view(trended_claims, exposure_years)
    severities = sorted(
        c.capped_claim_development_history.latest_incurred
        * ibner.get(c.claims_meta_data.modelling_year, 1.0)
        for c in trended_claims.claims
    )
    counts = claim_counts(trended_claims, exposure_years)
    sev_fits = _fit_each(
        lambda d: SeverityFit([d], view, ibner).fit(), settings["severity"],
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


def _run_freq_sev(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    raw = raw_ibner(data.claims) if settings["use_ibner"] else (None, None)
    return freq_sev_output(settings, data.trended_claims, list(data.exposures.modelling_years),
                           raw)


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
    curve: ExposureCurveType, settings: Mapping[str, Any], claims: Claims
) -> tuple[dict, pd.DataFrame, float]:
    """Fit ``curve`` to the claims' empirical exposure curve; returns params, data, R-squared.

    Raises ImportError without the ``curve-fitting`` extra (scipy/matplotlib).
    """
    from pyre.models.Exposure.exposure_curve_fitting import ExposureCurveFitter

    sizes = [c.capped_claim_development_history.latest_incurred for c in claims.claims]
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


def exposure_curve_parameters(settings: Mapping[str, Any]) -> tuple[ExposureCurveType, dict]:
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


@dataclass
class ExposureCurveChoice:
    """The exposure curve and parameters a run uses (manual, or fitted to the claims)."""

    curve: ExposureCurveType
    params: dict
    extra_frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    fit_headline: dict[str, float] = field(default_factory=dict)

    def identity(self) -> dict[str, Any]:
        """What downstream results depend on (hashable as JSON)."""
        return {"curve": self.curve.name, "params": self.params}


def exposure_curve_choice(
    settings: Mapping[str, Any], claims: Optional[Claims]
) -> ExposureCurveChoice:
    curve, params = exposure_curve_parameters(settings)
    choice = ExposureCurveChoice(curve, params)
    if settings["parameter_source"] == "fitted":
        try:
            if claims is None:
                raise ValueError("no claims loaded")
            choice.params, choice.extra_frames["empirical_curve"], r2 = _fit_exposure_parameters(
                curve, settings, claims
            )
            choice.fit_headline["fit_r_squared"] = r2
            choice.notes.append(
                f"{curve.name} parameters fitted to the claims' empirical exposure curve "
                f"(R-squared {r2:.3f}): {json.dumps(choice.params, sort_keys=True)}."
            )
        except ImportError:
            choice.notes.append("Fitting needs the curve-fitting extra "
                                "(pip install -e \".[curve-fitting]\"); using the manual "
                                "parameters.")
        except Exception as exc:
            choice.notes.append(f"Exposure curve fit failed ({type(exc).__name__}: {exc}); "
                                "using the manual parameters.")
    return choice


def exposure_layer_shares(
    exposures: Exposures, metadata: RIContractMetadata, layer: RILayer, choice: ExposureCurveChoice
) -> dict[str, float]:
    """``{exposure_id: share}`` of one layer (layers are rated independently)."""
    model = ExposureModel(
        exposures, RIContract(contract_meta_data=metadata, layers=[layer]), choice.curve,
        choice.params,
    )
    return {
        exposure_id: by_layer[layer.layer_id]
        for exposure_id, by_layer in model.calculate_all_shares().items()
    }


def exposure_output(
    settings: Mapping[str, Any],
    exposures: Exposures,
    layers: Sequence[RILayer],
    shares_by_layer: Mapping[int, Mapping[str, float]],
    choice: ExposureCurveChoice,
) -> ModelOutput:
    """The exposure-rating model output from each layer's shares (``layers`` in contract
    order, as ``ExposureModel.calculate_all_shares`` lists them)."""
    curve, params = choice.curve, choice.params
    notes = list(choice.notes)
    elr = float(settings["expected_loss_ratio"])
    names = {layer.layer_id: layer.layer_name for layer in layers}
    values = {e.exposure_meta.exposure_id: e.exposure_values.exposure_value for e in exposures}
    share_rows = [
        {
            "exposure_id": exposure_id,
            "layer_id": layer.layer_id,
            "layer_name": names[layer.layer_id],
            "exposure_value": values[exposure_id],
            "share": shares_by_layer[layer.layer_id][exposure_id],
            "rating_cost": shares_by_layer[layer.layer_id][exposure_id]
            * values[exposure_id] * elr,
        }
        for exposure_id in values
        for layer in layers
        if exposure_id in shares_by_layer.get(layer.layer_id, {})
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
    headline = {"total_rating_cost": float(by_layer["rating_cost"].sum()), **choice.fit_headline}
    for _, row in by_layer.iterrows():
        headline[f"rating_cost[{row['layer_name']}]"] = float(row["rating_cost"])
    return ModelOutput(
        frames={"shares": shares_frame, "by_layer": by_layer, "curve": curve_frame,
                **choice.extra_frames},
        headline=headline,
        notes=notes,
    )


def _run_exposure(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    choice = exposure_curve_choice(settings, data.claims)
    layers = list(data.ri_contract.layers)
    metadata = data.ri_contract.contract_meta_data
    shares = {
        layer.layer_id: exposure_layer_shares(data.exposures, metadata, layer, choice)
        for layer in layers
    }
    return exposure_output(settings, data.exposures, layers, shares, choice)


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
SIM_HISTOGRAM_BINS = 30


def resolved_seed(settings: Mapping[str, Any]) -> int:
    """The simulation seed to use. A cleared seed (``None`` or blank) falls back to the
    default seed, so every run is reproducible and the background worker never receives
    ``None`` (the session also refuses to store a cleared seed)."""
    seed = settings.get("random_seed")
    if seed is None or (isinstance(seed, str) and not seed.strip()):
        return int(_aggregate_defaults()["random_seed"])
    return int(seed)


def modelling_assumptions(settings: Mapping[str, Any]) -> ModellingAssumptions:
    return ModellingAssumptions(**{k: settings[k] for k in _ASSUMPTION_FIELDS})


def assumption_values(settings: Mapping[str, Any]) -> dict[str, Any]:
    """The aggregate settings that only re-price (never re-sample) the simulation."""
    return {k: settings[k] for k in _ASSUMPTION_FIELDS}


def fit_simulation_distributions(
    trended_claims: Claims, exposure_years: Sequence[int], ibner: Mapping[int, float]
) -> tuple[FitResult, FitResult]:
    """``(frequency, severity)``: the lowest-AIC fits ``AggregateFeatures`` simulates from."""
    features = AggregateFeatures(
        experience_data=_trended_view(trended_claims, exposure_years),  # type: ignore[arg-type]
        exposure_data=None,  # type: ignore[arg-type]  # accepted, unused by the fit
        selections=None,  # type: ignore[arg-type]
        assumptions=None,  # type: ignore[arg-type]
        ibner_dev_pattern=dict(ibner),
    )
    return features.fit_distributions()


def simulate_ground_up_losses(
    frequency: FitResult, severity: FitResult, n_simulations: int, seed: Optional[int]
) -> GroundUpLosses:
    """The chunked ground-up simulation (``SIM_CHUNK_SIZE``) every aggregate run uses."""
    return simulate_ground_up(
        frequency.distribution.name, frequency.parameters,
        severity.distribution.name, severity.parameters,
        int(n_simulations), seed, SIM_CHUNK_SIZE,
    )


def layer_simulation(
    ground_up: GroundUpLosses,
    metadata: RIContractMetadata,
    layer: RILayer,
    assumptions: ModellingAssumptions,
) -> Simulation:
    """One layer applied to the ground-up losses (no re-sampling)."""
    layer.loss_to_layer_fn(0.0)  # fail early on a layer that cannot be evaluated
    return Simulation.from_ground_up(
        ground_up, RIContract(contract_meta_data=metadata, layers=[layer]), assumptions
    )


def layer_simulation_result(sim: Simulation, layer: RILayer) -> dict[str, Any]:
    """One layer's simulated results: the pricing figures of ``Simulation.output()`` plus
    the ceded-loss mean, standard error, percentiles and histogram."""
    lid = layer.layer_id
    out = sim.output()
    losses = np.asarray(sim.ceded_losses[lid], dtype=float)
    n = int(losses.size)
    counts, edges = np.histogram(losses, bins=SIM_HISTOGRAM_BINS)
    return {
        "layer_id": lid,
        "layer_name": layer.layer_name,
        "n": n,
        "loss_cost": out.loss_cost[lid],
        "required_capital": out.required_capital[lid],
        "required_premium": out.required_premium_layer[lid],
        "investment_return": out.investment_return.get(lid, 0.0),
        "profit_commission": out.profit_commission.get(lid, 0.0),
        "reinstatement_premium_factor": out.reinstatement_premium_factor.get(lid, 0.0),
        "std_error": float(losses.std(ddof=1) / math.sqrt(n)) if n > 1 else 0.0,
        "percentiles": [(p, float(np.quantile(losses, p))) for p in PERCENTILES] if n else [],
        "histogram": [
            (float(edges[i]), float(edges[i + 1]), int(counts[i])) for i in range(len(counts))
        ] if n else [],
    }


def aggregate_output(
    settings: Mapping[str, Any],
    layers: Sequence[RILayer],
    results: Mapping[int, Mapping[str, Any]],
    frequency: FitResult,
    severity: FitResult,
    fit_notes: Sequence[str] = (),
) -> ModelOutput:
    """The aggregate model output from each layer's ``layer_simulation_result`` (``layers``
    in contract order: the programme premium sums them in that order)."""
    notes = list(fit_notes)
    lids = sorted(results)
    frame = pd.DataFrame(
        [
            {key: results[lid][key] for key in (
                "layer_id", "layer_name", "loss_cost", "required_capital", "required_premium",
                "investment_return", "profit_commission", "reinstatement_premium_factor",
            )}
            for lid in lids
        ]
    )
    hist_rows = [(lid, *row) for lid in lids for row in results[lid]["histogram"]]
    pct_rows = [(lid, p, v) for lid in lids for p, v in results[lid]["percentiles"]]
    programme = sum(results[layer.layer_id]["required_premium"] for layer in layers)
    headline = {"required_premium_programme": float(programme)}
    for lid in lids:
        name = results[lid]["layer_name"]
        headline[f"loss_cost[{name}]"] = float(results[lid]["loss_cost"])
        headline[f"required_premium[{name}]"] = float(results[lid]["required_premium"])
        headline[f"reinstatement_premium_factor[{name}]"] = float(
            results[lid]["reinstatement_premium_factor"]
        )
    notes.append(
        f"Frequency: {frequency.distribution.name}, severity: "
        f"{severity.distribution.name} (lowest AIC); "
        f"{settings['n_simulations']} simulations, seed {resolved_seed(settings)}."
    )
    return ModelOutput(
        frames={
            "results": frame,
            "loss_histogram": pd.DataFrame(
                hist_rows, columns=["layer_id", "bin_left", "bin_right", "count"]
            ),
            "percentiles": pd.DataFrame(pct_rows, columns=["layer_id", "percentile", "value"]),
        },
        headline=headline,
        notes=notes,
    )


def _run_aggregate(settings: dict[str, Any], data: ExperienceModelData) -> ModelOutput:
    notes: list[str] = []
    ibner = _ibner(data, bool(settings["use_ibner"]), notes)
    frequency, severity = fit_simulation_distributions(
        data.trended_claims, list(data.exposures.modelling_years), ibner
    )
    layers = list(data.ri_contract.layers)
    for layer in layers:  # fail before sampling on a layer that cannot be evaluated
        layer.loss_to_layer_fn(0.0)
    ground_up = simulate_ground_up_losses(
        frequency, severity, settings["n_simulations"], resolved_seed(settings)
    )
    assumptions = modelling_assumptions(settings)
    metadata = data.ri_contract.contract_meta_data
    results = {
        layer.layer_id: layer_simulation_result(
            layer_simulation(ground_up, metadata, layer, assumptions), layer
        )
        for layer in layers
    }
    return aggregate_output(settings, layers, results, frequency, severity, notes)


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
