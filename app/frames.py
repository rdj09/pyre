"""Panel-free conversion of pyRE objects to flat pandas DataFrames (the editable-table shape)."""

from __future__ import annotations

import json

import pandas as pd

from pyre import Claims, Exposures
from pyre.treaty import RILayer

CLAIMS_FRAME_COLUMNS: list[str] = [
    "claim_id",
    "currency",
    "contract_limit",
    "contract_deductible",
    "claim_in_xs_of_deductible",
    "claim_year_basis",
    "loss_date",
    "policy_inception_date",
    "report_date",
    "line_of_business",
    "status",
    "development_month",
    "cumulative_paid",
    "cumulative_incurred",
]

EXPOSURES_FRAME_COLUMNS: list[str] = [
    "exposure_id",
    "exposure_name",
    "exposure_period_start",
    "exposure_period_end",
    "currency",
    "aggregate",
    "line_of_business",
    "stacking_id",
    "exposure_type",
    "location",
    "peril",
    "occupancy",
    "exposure_value",
    "attachment_point",
    "limit",
]


def claims_to_frame(claims: Claims) -> pd.DataFrame:
    """One row per claim x development month, using the raw input history."""
    rows: list[dict] = []
    for claim in claims:
        m = claim.claims_meta_data
        h = claim.to_dict()["claims_development_history"]
        for month, paid, incurred in zip(
            h["development_months"],
            h["cumulative_dev_paid"],
            h["cumulative_dev_incurred"],
            strict=True,
        ):
            rows.append(
                {
                    "claim_id": m.claim_id,
                    "currency": m.currency,
                    "contract_limit": m.contract_limit,
                    "contract_deductible": m.contract_deductible,
                    "claim_in_xs_of_deductible": m.claim_in_xs_of_deductible,
                    "claim_year_basis": m.claim_year_basis.name,
                    "loss_date": m.loss_date,
                    "policy_inception_date": m.policy_inception_date,
                    "report_date": m.report_date,
                    "line_of_business": m.line_of_business,
                    "status": m.status,
                    "development_month": month,
                    "cumulative_paid": paid,
                    "cumulative_incurred": incurred,
                }
            )
    return pd.DataFrame(rows, columns=CLAIMS_FRAME_COLUMNS)


def exposures_to_frame(exposures: Exposures) -> pd.DataFrame:
    """One row per exposure."""
    rows: list[dict] = []
    for exposure in exposures:
        m = exposure.exposure_meta
        v = exposure.exposure_values
        rows.append(
            {
                "exposure_id": m.exposure_id,
                "exposure_name": m.exposure_name,
                "exposure_period_start": m.exposure_period_start,
                "exposure_period_end": m.exposure_period_end,
                "currency": m.currency,
                "aggregate": m.aggregate,
                "line_of_business": m.line_of_business,
                "stacking_id": m.stacking_id,
                "exposure_type": m.exposure_type.name if m.exposure_type else None,
                "location": m.location,
                "peril": m.peril,
                "occupancy": m.occupancy,
                "exposure_value": v.exposure_value,
                "attachment_point": v.attachment_point,
                "limit": v.limit,
            }
        )
    return pd.DataFrame(rows, columns=EXPOSURES_FRAME_COLUMNS)


def layers_to_frame(layers: list[RILayer]) -> pd.DataFrame:
    """One row per layer; enums as member names, list/dict fields as JSON strings."""
    columns = list(RILayer.field_names())
    rows: list[dict] = []
    for layer in layers:
        d = layer.to_dict()
        row = {}
        for name in columns:
            value = d[name]
            row[name] = json.dumps(value) if isinstance(value, (list, dict)) else value
        rows.append(row)
    return pd.DataFrame(rows, columns=columns)


def frame_to_payload(df: pd.DataFrame) -> dict:
    """JSON-able, dtype-preserving encoding of a frame (index dropped) for the DB.

    NaN/NaT become null; datetimes become ISO strings and are restored by
    ``frame_from_payload`` from the recorded dtypes.
    """
    split = json.loads(df.reset_index(drop=True).to_json(orient="split", date_format="iso"))
    return {
        "columns": [str(c) for c in df.columns],
        "dtypes": [str(t) for t in df.dtypes],
        "data": split["data"],
    }


def frame_from_payload(payload: dict) -> pd.DataFrame:
    """Inverse of ``frame_to_payload``; raises ValueError on a malformed payload."""
    try:
        columns, dtypes, data = payload["columns"], payload["dtypes"], payload["data"]
        df = pd.DataFrame(data, columns=columns)
        for col, dtype in zip(columns, dtypes, strict=True):
            if dtype.startswith("datetime64"):
                df[col] = pd.to_datetime(df[col]).dt.tz_localize(None)
            elif dtype != "object":
                df[col] = df[col].astype(dtype)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"malformed frame payload: {exc}") from exc
    return df
