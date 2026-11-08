"""Pure-pandas data behind the Diagnostics tab and the Results summary strip.

No panel/hvplot imports: every function returns DataFrames or plain values and
never raises on thin data (failures become human-readable notes).
"""

from __future__ import annotations

from math import exp
from typing import Any

import pandas as pd

from pyre import IBNERPatternExtractor, Triangle
from pyre.enums import CurveType

# Freyja palette (see app/assets/freyja.css).
PALETTE: list[str] = ["#0A2E50", "#C9A076", "#8EBED5", "#8C98A6", "#4F7F5A", "#A94438"]

_CURVE_COLUMNS = ["dev_period", "curve", "observed", "fitted", "r_squared"]
_IBNER_COLUMNS = ["origin_year", "ibner_factor"]


def _fitted_factor(curve: CurveType, params: dict[str, float], dp: int) -> float:
    if curve == CurveType.EXPONENTIAL:
        return 1 + exp(params["a"] + params["b"] * dp)
    if curve == CurveType.POWER:
        return params["a"] * (params["b"] ** dp)
    if curve == CurveType.WEIBULL:
        return 1 / (1 - exp(-params["a"] * (dp ** params["b"])))
    return float(1 + params["a"] * ((dp + params["c"]) ** params["b"]))


def triangle_frames(claims, value_type: str = "incurred") -> dict[str, pd.DataFrame]:
    tri = Triangle.from_claims(claims, value_type=value_type)
    cumulative = [
        (origin, dev, value)
        for origin, row in tri.triangle.items()
        for dev, value in row.items()
        if value is not None
    ]
    ata = [
        (origin, dev, factor)
        for origin, row in tri.calculate_age_to_age_factors().items()
        for dev, factor in row.items()
        if factor is not None
    ]
    simple = tri.get_average_age_to_age_factors(method="simple")
    volume = tri.get_average_age_to_age_factors(method="volume")
    average = [(dp, simple.get(dp), volume.get(dp)) for dp in sorted(set(simple) | set(volume))]
    diagonal = list(tri.get_latest_diagonal().items())
    return {
        "cumulative": pd.DataFrame(cumulative, columns=["origin_year", "dev_period", "value"]),
        "age_to_age": pd.DataFrame(ata, columns=["origin_year", "dev_period", "factor"]),
        "average_factors": pd.DataFrame(average, columns=["dev_period", "simple", "volume"]),
        "latest_diagonal": pd.DataFrame(diagonal, columns=["origin_year", "value"]),
    }


def curve_fit_frame(triangle) -> tuple[pd.DataFrame, list[str]]:
    """Observed vs fitted age-to-age factors per curve; failed fits become notes."""
    rows: list[tuple[int, str, float, float, float]] = []
    notes: list[str] = []
    for curve in CurveType:
        if curve == CurveType.OTHER:
            continue
        try:
            avg = triangle.get_average_age_to_age_factors(method="simple")
            params, metrics = triangle.fit_curve(curve)
            block = [
                (dp, curve.name, avg[dp], _fitted_factor(curve, params, dp), metrics["r_squared"])
                for dp in sorted(avg)
            ]
        except Exception as exc:
            notes.append(f"{curve.name}: not enough data ({type(exc).__name__})")
            continue
        rows.extend(block)
    return pd.DataFrame(rows, columns=_CURVE_COLUMNS), notes


def ibner_frame(triangle) -> tuple[pd.DataFrame, list[str]]:
    try:
        pattern = IBNERPatternExtractor(triangle=triangle).get_IBNER_pattern()
    except Exception as exc:
        return pd.DataFrame(columns=_IBNER_COLUMNS), [
            f"IBNER: not enough data ({type(exc).__name__})"
        ]
    return pd.DataFrame(list(pattern.items()), columns=_IBNER_COLUMNS), []


def claims_summary(claims) -> dict[str, pd.DataFrame]:
    records = [
        (
            c.claims_meta_data.claim_id,
            c.claims_meta_data.modelling_year,
            c.capped_claim_development_history.latest_incurred,
            c.claims_meta_data.status,
        )
        for c in claims
    ]
    df = pd.DataFrame(records, columns=["claim_id", "modelling_year", "capped_incurred", "status"])
    by_year = (
        df.groupby("modelling_year")
        .agg(claim_count=("claim_id", "size"), capped_incurred=("capped_incurred", "sum"))
        .reset_index()
    )
    top = df.sort_values("capped_incurred", ascending=False, kind="stable").head(10)
    status_counts = (
        df["status"]
        .fillna("Unknown")
        .value_counts()
        .rename_axis("status")
        .reset_index(name="count")
    )
    return {
        "by_year": by_year,
        "top_claims": top.reset_index(drop=True),
        "status_counts": status_counts,
    }


def results_summary(results) -> dict[str, Any]:
    byly = results.by_layer_year
    totals = {
        str(name): float(total)
        for name, total in byly.groupby("layer_name", sort=False)["ceded_incurred"].sum().items()
    }
    lr = byly["loss_ratio"].dropna() if "loss_ratio" in byly else byly.iloc[0:0]
    years = byly["modelling_year"].dropna()
    return {
        "total_ceded_incurred_by_layer": totals,
        "mean_loss_ratio": float(lr.mean()) if len(lr) else None,
        "year_range": (int(years.min()), int(years.max())) if len(years) else None,
    }
