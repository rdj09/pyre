"""Pure-pandas data behind the Diagnostics tab and the Results summary strip.

No panel/hvplot imports: every function returns DataFrames or plain values and
never raises on thin data (failures become human-readable notes).
"""

from __future__ import annotations

from math import exp, isinf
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


# --- additional chart datasets (claims / development / layer views) ----------------------

_NO_DATE = pd.Timestamp("1900-01-01")  # parse_claims_csv's placeholder for a missing date


def claims_detail_frame(claims) -> pd.DataFrame:
    """One row per claim: dates, report lag and capped/uncapped latest amounts."""
    rows = []
    for c in claims:
        meta = c.claims_meta_data
        loss, report = pd.Timestamp(meta.loss_date), pd.Timestamp(meta.report_date)
        known = loss > _NO_DATE and report > _NO_DATE
        rows.append({
            "claim_id": meta.claim_id,
            "modelling_year": meta.modelling_year,
            "loss_date": loss if loss > _NO_DATE else pd.NaT,
            "report_lag_days": float((report - loss).days) if known else float("nan"),
            "status": meta.status or "Unknown",
            "capped_incurred": c.capped_claim_development_history.latest_incurred,
            "capped_paid": c.capped_claim_development_history.latest_paid,
        })
    return pd.DataFrame(rows, columns=[
        "claim_id", "modelling_year", "loss_date", "report_lag_days", "status",
        "capped_incurred", "capped_paid",
    ])


def diagonal_paid_vs_incurred(claims) -> pd.DataFrame:
    paid = triangle_frames(claims, "paid")["latest_diagonal"].rename(columns={"value": "paid"})
    incurred = triangle_frames(claims, "incurred")["latest_diagonal"].rename(
        columns={"value": "incurred"}
    )
    df = incurred.merge(paid, on="origin_year", how="outer").sort_values("origin_year")
    df["paid_to_incurred"] = df["paid"] / df["incurred"]
    return df.reset_index(drop=True)


def cdf_frame(claims) -> pd.DataFrame:
    """Cumulative development factor to ultimate from each age, simple vs volume averages."""
    tri = Triangle.from_claims(claims, value_type="incurred")
    rows: list[tuple[int, str, float]] = []
    for method in ("simple", "volume"):
        factors = tri.get_average_age_to_age_factors(method=method)
        cdf = 1.0
        for dp in sorted(factors, reverse=True):
            cdf *= factors[dp]
            rows.append((dp, method, cdf))
    return pd.DataFrame(rows, columns=["dev_period", "method", "cdf"]).sort_values(
        ["method", "dev_period"], ignore_index=True
    )


def layer_capacity(layer) -> float:
    """Annual capacity the erosion chart measures against: the engine's
    ``RILayer.aggregate_capacity`` (spec section 4.2 step 4, e.g. ``min(aggregate_limit,
    occurrence_limit * (1 + k))`` for an XoL layer with both), so the chart caps where
    pricing caps. An unlimited layer (legacy 0/0 terms) has no capacity to erode; it is
    drawn against one occurrence limit instead."""
    capacity = float(layer.aggregate_capacity)
    if isinf(capacity):
        return float(layer.occurrence_limit)
    return capacity


def layer_erosion_frame(by_layer_year: pd.DataFrame, layers) -> pd.DataFrame:
    """Ceded incurred per layer-year against the layer's annual capacity."""
    capacity = {layer.layer_id: layer_capacity(layer) for layer in layers}
    df = by_layer_year[["layer_id", "layer_name", "modelling_year", "ceded_incurred"]].copy()
    df["capacity"] = df["layer_id"].map(capacity).astype(float)
    df["utilisation"] = df["ceded_incurred"] / df["capacity"].where(df["capacity"] > 0)
    return df.reset_index(drop=True)


def waterfall_frame(claims, by_layer_year: pd.DataFrame, layers) -> pd.DataFrame:
    """Ground-up capped incurred -> ceded to each layer (100%) -> the signed share."""
    gross = float(sum(c.capped_claim_development_history.latest_incurred for c in claims))
    signed = {layer.layer_id: layer.signed_line for layer in layers}
    rows: list[tuple[str, int, str, float]] = []
    for (layer_id, layer_name), block in by_layer_year.groupby(["layer_id", "layer_name"]):
        ceded = float(block["ceded_incurred"].sum())
        rows += [
            (str(layer_name), 0, "Ground-up incurred", gross),
            (str(layer_name), 1, "Ceded to layer (100%)", ceded),
            (str(layer_name), 2, "Signed share", ceded * signed.get(layer_id, 1.0)),
        ]
    return pd.DataFrame(rows, columns=["layer_name", "order", "stage", "amount"])
