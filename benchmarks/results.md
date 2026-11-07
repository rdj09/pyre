# Benchmark results

Run with `python benchmarks/bench.py` from the repo root. Median of 5 runs, seconds.

## pre-rust-core

Interpreter: CPython 3.12.10 (pure Python, before any Rust).

| Benchmark | Median (s) |
|---|---|
| demo claims -> Triangle.from_claims -> run_pricing | 0.0067 |
| Simulation.run(), 10k sims, 4 layers | 0.1754 |
