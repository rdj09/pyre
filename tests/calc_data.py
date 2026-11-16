"""Test data for app.calc: the demo inputs and a synthetic portfolio at scale."""

from __future__ import annotations

import random
from datetime import date
from pathlib import Path

import pandas as pd

from app.service import (
    build_contract_metadata,
    build_layer,
    claims_from_frame,
    exposures_from_frame,
    parse_claims_csv,
    parse_exposures_csv,
)

DEMO = Path(__file__).resolve().parent.parent / "examples" / "panel_demo"


def contract_metadata(inception: str = "2024-01-01"):
    return build_contract_metadata({
        "contract_id": "C-1", "cedent_name": "Acme", "trigger_basis": "LOD",
        "indexation_clause": "FULL_INDEXATION", "inception_date": inception,
        "expiration_date": inception[:4] + "-12-31",
    })


def layer(layer_id: int, attachment: float, limit: float, **extra):
    return build_layer({
        "layer_id": layer_id, "layer_name": f"L{layer_id}", "layer_type": "EXCESS_OF_LOSS",
        "occurrence_attachment": attachment, "occurrence_limit": limit, **extra,
    })


def demo_inputs():
    """(claims, exposures, contract metadata, [layer 1, layer 2]) from the bundled demo."""
    return (
        parse_claims_csv(DEMO / "claims_demo.csv"),
        parse_exposures_csv(DEMO / "exposures_demo.csv"),
        contract_metadata(),
        [layer(1, 100_000.0, 200_000.0), layer(2, 300_000.0, 500_000.0)],
    )


def portfolio_frames(n_claims: int = 2000, n_years: int = 10, n_dev: int = 10, seed: int = 1):
    """Long-format claims (``n_claims`` claims over ``n_years`` accident years, ``n_dev``
    development points each) and one exposure per year."""
    rng = random.Random(seed)
    years = list(range(2014, 2014 + n_years))
    rows = []
    for i in range(n_claims):
        year = years[i % n_years]
        loss = date(year, rng.randint(1, 12), rng.randint(1, 28)).isoformat()
        ultimate = rng.lognormvariate(11.0, 1.5)
        paid = 0.0
        for d in range(n_dev):
            incurred = ultimate * (0.5 + 0.5 * (d + 1) / n_dev)
            paid = min(incurred, paid + incurred * 0.15)
            rows.append({
                "claim_id": f"C{i:05d}", "currency": "USD", "contract_limit": 5e7,
                "loss_date": loss, "development_month": 12 * (d + 1),
                "cumulative_paid": round(paid, 2), "cumulative_incurred": round(incurred, 2),
            })
    exposures = pd.DataFrame([
        {"exposure_id": f"E{y}", "exposure_name": str(y), "exposure_period_start": f"{y}-01-01",
         "exposure_period_end": f"{y}-12-31", "currency": "USD",
         "exposure_value": 1e8 * (1 + 0.03 * k)}
        for k, y in enumerate(years)
    ])
    return pd.DataFrame(rows), exposures


def portfolio_inputs(n_claims: int = 2000, n_years: int = 10, n_dev: int = 10):
    """(claims, exposures, contract metadata, three XoL layers) at scale."""
    claims_frame, exposures_frame = portfolio_frames(n_claims, n_years, n_dev)
    return (
        claims_from_frame(claims_frame),
        exposures_from_frame(exposures_frame),
        contract_metadata(),
        [layer(1, 250e3, 750e3), layer(2, 1e6, 4e6), layer(3, 5e6, 10e6)],
    )


def with_attachment(lyr, attachment: float):
    """A copy of ``lyr`` with another occurrence attachment (layers are immutable here)."""
    from pyre import RILayer

    d = lyr.to_dict()
    d["occurrence_attachment"] = attachment
    return RILayer.from_dict(d)
