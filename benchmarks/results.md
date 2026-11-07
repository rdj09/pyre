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
