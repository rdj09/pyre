"""Panel-free chart datasets: the registry, the ``ChartBundle`` and its DB encoding.

Every Diagnostics / Rating-model chart is drawn from a ``ChartBundle`` (chart_key ->
DataFrame), never straight from domain objects. A live bundle is built from the
current inputs and model outputs; a loaded version uses the bundle frozen in the
DB at save time, which is what makes a restored version look exactly as saved.
Render-time choices (paid vs incurred, histogram bins, layer filter) live in view
state, so the frozen data is the full dataset behind each chart.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

import pandas as pd

from app.diagnostics import (
    cdf_frame,
    claims_detail_frame,
    claims_summary,
    curve_fit_frame,
    diagonal_paid_vs_incurred,
    ibner_frame,
    layer_erosion_frame,
    triangle_frames,
    waterfall_frame,
)
from app.frames import frame_from_payload, frame_to_payload
from app.models_service import ModelOutput
from pyre import Claims, RILayer, Triangle

GROUPS: dict[str, str] = {
    "claims": "Claims diagnostics",
    "development": "Development & projection",
    "layer": "Layer & pricing views",
    "fits": "Fits & simulation",
}
NOTES_KEY = "_notes"  # reserved chart_cache row holding the bundle's data notes


@dataclass(frozen=True)
class ChartSpec:
    group: str
    title: str
    model: Optional[str] = None  # set: frame comes from that model's output
    frame: Optional[str] = None  # the model output frame name


CHART_REGISTRY: dict[str, ChartSpec] = {
    "claims.triangle_incurred": ChartSpec("claims", "Claims triangle (incurred)"),
    "claims.triangle_paid": ChartSpec("claims", "Claims triangle (paid)"),
    "claims.detail": ChartSpec("claims", "Large losses, claim sizes and report lags"),
    "claims.by_year": ChartSpec("claims", "Claims by modelling year"),
    "claims.status": ChartSpec("claims", "Claim status mix"),
    "claims.diagonal": ChartSpec("claims", "Latest diagonal: paid vs incurred"),
    "development.age_to_age": ChartSpec("development", "Age-to-age factors by origin"),
    "development.average_factors": ChartSpec("development", "Average age-to-age factors"),
    "development.curve_fits": ChartSpec("development", "Fitted development curves"),
    "development.cdf": ChartSpec("development", "Cumulative development factors"),
    "development.ibner": ChartSpec("development", "IBNER pattern"),
    "development.ultimates": ChartSpec(
        "development", "Ultimates by origin year", "burn_cost", "ultimates"
    ),
    "layer.by_layer_year": ChartSpec(
        "layer", "Ceded loss and loss ratio by layer", "experience", "by_layer_year"
    ),
    "layer.exposures_by_year": ChartSpec(
        "layer", "Exposures written vs earned", "experience", "exposures_by_year"
    ),
    "layer.burn_cost": ChartSpec("layer", "Burn cost by year", "burn_cost", "by_year"),
    "layer.erosion": ChartSpec("layer", "Layer erosion"),
    "layer.waterfall": ChartSpec("layer", "Gross to ceded waterfall"),
    "fits.fit_table": ChartSpec("fits", "Distribution fits", "freq_sev", "fits"),
    "fits.severity_cdf": ChartSpec("fits", "Severity: empirical vs fitted", "freq_sev",
                                   "severity_cdf"),
    "fits.frequency_pmf": ChartSpec("fits", "Frequency: observed vs fitted", "freq_sev",
                                    "frequency_pmf"),
    "fits.exposure_curve": ChartSpec("fits", "Exposure curve", "exposure", "curve"),
    "fits.exposure_empirical": ChartSpec("fits", "Empirical exposure curve", "exposure",
                                         "empirical_curve"),
    "fits.exposure_by_layer": ChartSpec("fits", "Exposure rating cost by layer", "exposure",
                                        "by_layer"),
    "fits.sim_histogram": ChartSpec("fits", "Simulated ceded loss", "aggregate",
                                    "loss_histogram"),
    "fits.sim_percentiles": ChartSpec("fits", "Simulated percentiles", "aggregate",
                                      "percentiles"),
}


@dataclass
class ChartBundle:
    frames: dict[str, pd.DataFrame] = field(default_factory=dict)
    notes: dict[str, list[str]] = field(default_factory=dict)  # group -> data notes
    computed_at: Optional[str] = None
    source: str = "live"  # "live" or "version:<id>"

    def get(self, chart_key: str) -> pd.DataFrame:
        """The frame for a chart, or an empty frame if it was not built."""
        return self.frames.get(chart_key, pd.DataFrame())


def claims_chart_frames(
    claims: Claims,
) -> tuple[dict[str, pd.DataFrame], dict[str, list[str]]]:
    """The claims and development chart datasets (they depend on the claims only)."""
    frames: dict[str, pd.DataFrame] = {}
    incurred = triangle_frames(claims, "incurred")
    frames["claims.triangle_incurred"] = incurred["cumulative"]
    frames["claims.triangle_paid"] = triangle_frames(claims, "paid")["cumulative"]
    frames["claims.detail"] = claims_detail_frame(claims)
    summary = claims_summary(claims)
    frames["claims.by_year"] = summary["by_year"]
    frames["claims.status"] = summary["status_counts"]
    frames["claims.diagonal"] = diagonal_paid_vs_incurred(claims)
    frames["development.age_to_age"] = incurred["age_to_age"]
    frames["development.average_factors"] = incurred["average_factors"]
    frames["development.cdf"] = cdf_frame(claims)
    tri = Triangle.from_claims(claims, value_type="incurred")
    fits, fit_notes = curve_fit_frame(tri)
    ibner, ibner_notes = ibner_frame(tri)
    frames["development.curve_fits"] = fits
    frames["development.ibner"] = ibner
    return frames, {"development": fit_notes + ibner_notes}


def layer_chart_frames(
    claims: Optional[Claims], layers: list[RILayer], by_layer_year: Optional[pd.DataFrame]
) -> dict[str, pd.DataFrame]:
    """The layer erosion and gross-to-ceded waterfall datasets."""
    frames: dict[str, pd.DataFrame] = {}
    if by_layer_year is not None and not by_layer_year.empty:
        frames["layer.erosion"] = layer_erosion_frame(by_layer_year, layers)
        if claims is not None:
            frames["layer.waterfall"] = waterfall_frame(claims, by_layer_year, layers)
    return frames


def _input_frames(
    claims: Optional[Claims], layers: list[RILayer], by_layer_year: Optional[pd.DataFrame]
) -> tuple[dict[str, pd.DataFrame], dict[str, list[str]]]:
    frames: dict[str, pd.DataFrame] = {}
    notes: dict[str, list[str]] = {}
    if claims is not None:
        frames, notes = claims_chart_frames(claims)
        frames = dict(frames)
    frames.update(layer_chart_frames(claims, layers, by_layer_year))
    return frames, notes


def assemble_bundle(
    frames: dict[str, pd.DataFrame],
    notes: dict[str, list[str]],
    model_outputs: dict[str, ModelOutput],
    source: str = "live",
) -> ChartBundle:
    """A bundle of the given input-derived frames plus every model output frame."""
    frames = dict(frames)
    for chart_key, spec in CHART_REGISTRY.items():
        output = model_outputs.get(spec.model) if spec.model else None
        if output is not None and spec.frame in output.frames:
            frames[chart_key] = output.frames[spec.frame]
    return ChartBundle(
        frames=frames,
        notes=dict(notes),
        computed_at=datetime.now(timezone.utc).isoformat(),
        source=source,
    )


def build_bundle(
    claims: Optional[Claims],
    layers: list[RILayer],
    model_outputs: dict[str, ModelOutput],
    source: str = "live",
) -> ChartBundle:
    """Every chart dataset derivable from these inputs and model outputs."""
    experience = model_outputs.get("experience")
    by_layer_year = experience.frames.get("by_layer_year") if experience else None
    frames, notes = _input_frames(claims, layers, by_layer_year)
    return assemble_bundle(frames, notes, model_outputs, source)


def bundle_to_payloads(bundle: ChartBundle) -> dict[str, Any]:
    """Encode for ``app.db.save_chart_cache`` / ``save_version(charts=...)``."""
    payloads: dict[str, Any] = {k: frame_to_payload(df) for k, df in bundle.frames.items()}
    payloads[NOTES_KEY] = bundle.notes
    return payloads


def bundle_from_payloads(
    payloads: dict[str, Any], computed_at: Optional[str], source: str
) -> tuple[ChartBundle, list[str]]:
    """Decode a stored bundle; undecodable charts are dropped and reported, never fatal."""
    frames: dict[str, pd.DataFrame] = {}
    problems: list[str] = []
    for chart_key, payload in payloads.items():
        if chart_key == NOTES_KEY:
            continue
        try:
            frames[chart_key] = frame_from_payload(payload)
        except ValueError:
            problems.append(f"Saved chart data for {chart_key!r} could not be read.")
    raw_notes = payloads.get(NOTES_KEY)
    notes = raw_notes if isinstance(raw_notes, dict) else {}
    return ChartBundle(frames, notes, computed_at, source), problems


@dataclass(frozen=True)
class ChartDiff:
    chart_key: str
    status: str  # "changed" | "added" | "removed"
    detail: str


def _frames_equal(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    try:
        pd.testing.assert_frame_equal(
            a.reset_index(drop=True), b.reset_index(drop=True), check_dtype=False,
            check_exact=False, rtol=1e-9,
        )
    except AssertionError:
        return False
    return True


def _describe(a: pd.DataFrame, b: pd.DataFrame) -> str:
    if list(a.columns) != list(b.columns) or a.shape != b.shape:
        return f"shape {a.shape} -> {b.shape}"
    numeric = a.select_dtypes("number").columns
    if len(numeric):
        delta = (b[numeric].astype(float) - a[numeric].astype(float)).abs().max().max()
        if pd.notna(delta) and delta > 0:
            return f"max abs change {delta:,.6g}"
    return "values changed"


def diff_bundles(saved: ChartBundle, fresh: ChartBundle) -> list[ChartDiff]:
    """What a recompute would change relative to the saved charts (empty: identical)."""
    diffs: list[ChartDiff] = []
    for key in sorted(saved.frames.keys() | fresh.frames.keys()):
        if key not in fresh.frames:
            diffs.append(ChartDiff(key, "removed", "no longer produced"))
        elif key not in saved.frames:
            diffs.append(ChartDiff(key, "added", "not in the saved charts"))
        elif not _frames_equal(saved.frames[key], fresh.frames[key]):
            diffs.append(ChartDiff(key, "changed", _describe(saved.frames[key], fresh.frames[key])))
    return diffs

