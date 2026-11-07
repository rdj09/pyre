"""Median-of-5 timings: ``python benchmarks/bench.py`` from the repo root."""

import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.service import parse_claims_csv, parse_exposures_csv, run_pricing  # noqa: E402
from pyre import Claims  # noqa: E402
from pyre.claims.triangles import Triangle  # noqa: E402
from pyre.enums import FrequencyDistribution, SeverityDistribution  # noqa: E402
from pyre.models.AggregateFeatures.aggregate_features import ModellingAssumptions  # noqa: E402
from pyre.models.AggregateFeatures.simulation_engine import Simulation  # noqa: E402
from pyre.models.Experience.frequency_severity import FitResult  # noqa: E402
from tests.golden.cases import DEMO_DIR, make_contract  # noqa: E402

RUNS = 5


def median_seconds(fn) -> float:
    times = []
    for _ in range(RUNS):
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    return statistics.median(times)


def pricing_pipeline() -> None:
    claims: Claims = parse_claims_csv(DEMO_DIR / "claims_demo.csv")
    exposures = parse_exposures_csv(DEMO_DIR / "exposures_demo.csv")
    Triangle.from_claims(claims, "incurred")
    run_pricing(claims, exposures, make_contract())


def simulation_10k() -> None:
    Simulation(
        frequency_fit=FitResult(FrequencyDistribution.POISSON, {"lambda": 5.0}, 0.0, 0.0),
        severity_fit=FitResult(
            SeverityDistribution.LOGNORMAL, {"mu": 12.0, "sigma": 1.5}, 0.0, 0.0
        ),
        ri_contract=make_contract(),
        assumptions=ModellingAssumptions(cost_of_capital=0.1, required_rate_of_return=0.1),
        n_simulations=10_000,
        random_seed=42,
    ).run()


def main() -> None:
    rows = [
        ("demo claims -> Triangle.from_claims -> run_pricing", median_seconds(pricing_pipeline)),
        ("Simulation.run(), 10k sims, 4 layers", median_seconds(simulation_10k)),
    ]
    print(f"Python {sys.version.split()[0]}, median of {RUNS} runs\n")
    print("| Benchmark | Median (s) |")
    print("|---|---|")
    for name, secs in rows:
        print(f"| {name} | {secs:.4f} |")


if __name__ == "__main__":
    main()
