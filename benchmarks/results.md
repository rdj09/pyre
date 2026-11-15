# Benchmark results

Run with `python benchmarks/bench.py` from the repo root. Median of 5 runs, seconds.

## pre-rust-core

Interpreter: CPython 3.12.10 (pure Python, before any Rust).

| Benchmark | Median (s) |
|---|---|
| demo claims -> Triangle.from_claims -> run_pricing | 0.0067 |
| Simulation.run(), 10k sims, 4 layers | 0.1754 |

## rust-core

Interpreter: CPython 3.12.10, `maturin develop --release`.

| Benchmark | Median (s) | Speed-up vs pre-rust-core |
|---|---|---|
| demo claims -> Triangle.from_claims -> run_pricing | 0.0055 | 1.2x |
| Simulation.run(), 10k sims, 4 layers | 0.0025 | 70x |

## freyja-engine

Interpreter: CPython 3.12.3, `maturin develop --release`, 2 shared CPUs (noisy: compare
rows within this table). Simulation is split into ground-up sampling and layer
application (spec §4.1); the ground-up stream is `λ = 5` Poisson × lognormal, as above.

| Benchmark | Median (s) |
|---|---|
| demo claims -> Triangle.from_claims -> run_pricing | 0.0065 |
| Simulation.run(), 10k sims, 4 layers (sampling + apply_layers) | 0.0027 |
| Simulation.from_ground_up(..).output(), 10k sims, 4 layers | 0.0166 |
| simulate_ground_up, 10k sims | 0.0010 |
| apply_layers on cached ground-up, 10k sims, 4 layers | 0.0017 |
| apply_layers on cached ground-up, 10k sims, 1 layer | 0.0004 |

Re-pricing one edited layer on cached ground-up losses takes well under a fifth of a
full re-simulation. `apply_layers` time is mostly building the Python result lists; the
saving grows with the claim frequency (at `λ = 50`: about 6 ms sampling vs 1 ms to
re-apply one layer). `Simulation.output()` now computes each layer's exact mean once per
run instead of once per premium component per layer: about 380 ms before, 16 ms after
(including `from_ground_up`), with bit-identical results.
