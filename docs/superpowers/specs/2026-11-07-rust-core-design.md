# pyRE Rust core (PyO3) — design & plan

## Context

pyRE is ~6,000 lines of pure Python with no runtime deps. Nothing is painfully slow
today. **This is future-proofing**: a compiled foundation before the package grows.
Rhys chose to **replace the internals**, not ship an optional accelerator. Pure-Python
implementations of ported pieces are retired. The data objects themselves become Rust
types, not just the maths. Colleagues and clients install it, so prebuilt wheels are required.

What would make it a failure, even if it ran faster:
- **Harder to extend.** Rhys's answer: **model orchestration stays Python
  permanently** (burn cost, selections, exposure rating, aggregate features, preparer,
  rate monitoring, io_excel, scipy fitters). Rust owns the data objects and heavy kernels.
- **Saved models break on future upgrades.** Existing saves are throwaway (clean break OK),
  but from now on saves must survive pyRE upgrades.

Not an anti-goal: seeded simulation numbers changing (Rust RNG ≠ Python's `random`).

## Goals / non-goals

Goals
- Rust types for the data layer: `ClaimDevelopmentHistory`, `ClaimsMetaData`, `Claim`,
  `Claims`, `ExposureMetaData`, `ExposureValues`, `Exposure`, `Exposures`, `RILayer`,
  `RIContractMetadata`, `RIContract`, `Triangle`, `IBNERPatternExtractor`, `Trending`.
- Rust kernels called from the Python models: Monte Carlo `simulate` + VaR/TVaR,
  layer loss functions, bulk claim layering (for `experience_preparer`), exposure curve
  functions (MBBEFD, mixed exponential, Riebesell), ILF functions, the hand-rolled
  regression in `Experience/curve_fitting.py`, freq/sev closed-form fits, credibility
  variance helpers, `ExposureModel` per-exposure share loop.
- **Same Python API.** Import paths, class names, constructor kwargs and attribute names
  are unchanged, as are the validation errors (same exception classes). The Panel
  workbench keeps working. Test edits are limited to seeded-simulation expectations, the
  strict-typing cases and private-attribute reads listed below.
- Deterministic results match today's Python to float noise (rel 1e-9).
- Version-neutral, JSON-based workbench saves.
- Wheels for Windows x64, macOS (x86_64 + arm64), and Linux x86_64 + aarch64 built in
  GitHub Actions. Installing needs no Rust toolchain.

Non-goals
- Porting the Python model layer. Porting scipy/numpy/pandas fitters
  (`exposure_curve_fitting.py`, `exposure_ILF_fitting.py`). Porting `resampling.py`.
- PyPI publishing (artifacts on GitHub Releases instead). PyPy support (classifier dropped).
- Migrating existing `data/workbench.db` saves.

## Decided architecture

**Cargo workspace under `rust/`** (my call):
- `rust/pyre-core`: pure Rust lib, no PyO3. Holds the domain structs, validation and kernels.
  Tested with `cargo test`. Uses `serde` for the JSON (de)serialisation and `rand` +
  `rand_pcg` + `rand_distr` for seeded sampling.
- `rust/pyre-py`: PyO3 `cdylib`, built as **`pyre._core`**. Thin `#[pyclass]` wrappers
  over `pyre-core`, plus argument conversion and error mapping.

**Build:** switch `[build-system]` from hatchling to **maturin** in a mixed layout
(`python-source = "src"`, `module-name = "pyre._core"`, `abi3-py310` so each platform
needs one wheel). Hatch stays for envs/scripts. The version is single-sourced from the workspace
`Cargo.toml` (`dynamic = ["version"]`). `__about__.py` reads `pyre._core.__version__`.
The toolchain on this machine is cargo 1.99 / maturin 1.8.6.

**Python surface:** the existing modules (`pyre/claims/claims.py`, `pyre/treaty/contracts.py`,
…) shrink to re-exports from `pyre._core`, so `from pyre.claims.claims import Claim` and
`from pyre import Claim` both still work. Hand-written `src/pyre/_core.pyi` stubs serve mypy,
IDEs and mkdocstrings. Docstrings live in the Rust code too.

**Key PyO3 rules (these protect the "same API" goal):**
- Containers (`Claims`, `Exposures`) store `Vec<Py<Claim>>`, not `Vec<Claim>`, so
  `claims[0].x = …` mutates the shared object instead of a copy. They implement the
  sequence protocol directly (`__len__`, `__iter__`, `__getitem__` with slice → same
  type, `append`, `__repr__`). `_container.py` is retired once both are ported.
- Every class is `#[pyclass(subclass)]` so Python models can subclass/extend.
- Validation that the dataclasses do in `__post_init__`/`__setattr__` moves to Rust
  constructors and `#[setter]`s, raising the same `pyre.exceptions` classes. Those classes
  stay Python and are imported into Rust via `PyErr::from_type`.
- **Enums stay Python `enum.Enum`** in `src/pyre/enums.py` (my call). The Panel UI
  relies on iteration, `.name`/`.value` and value lookup, which `#[pyclass]` enums don't
  match. The bindings convert them at the boundary via `.value`. Rust mirrors them as plain Rust enums.
- Every class gets `to_dict()` / `from_dict()`, plus `__reduce__` built on them, so
  `copy.deepcopy` and pickle still work.
- **Live sharing is kept (Rhys's call).** Composite objects hold children as `Py<…>`:
  `Claim` → metadata/history, `Exposure` → metadata/values, `RIContract` → metadata/layers.
  So `claim.claims_meta_data is meta` holds, and editing `meta.contract_limit` after
  construction flows through. Bulk kernels snapshot the Python graph into plain
  `pyre-core` structs once at the start of a call, then run without the GIL.
- **Strict types with sensible coercion (Rhys's call).** Fields have real Rust types,
  and a wrong type raises at construction/assignment. Coercion covers obvious cases:
  int→str for ids, int→float for amounts, and reinstatement terms as `{int: float}`, with
  JSON keys stringified and parsed back to int. Enum-typed fields reject non-enum values
  at assignment. Tests that relied on looseness get updated:
  `test_claims.py` DummyYearType, and `test_treaty.py` int `contract_id`.
- **Subclass overrides (my call):** Python subclasses may add behaviour. Rust kernels read
  the underlying Rust fields and don't see overridden Python properties. This is documented
  in the stubs and docs.
- **Private attributes (my call):** tests reading `_contract_meta_data`, `_layers` and
  `_exposure_meta` are switched to the public accessors. No private-name getters are added.
- `CurveType` moves from `claims/triangles.py` to `enums.py` (re-exported from
  `triangles` for compatibility), in line with the "all enums in enums.py" rule.

**Saves:** `app/db.py` replaces `pickle` with a JSON snapshot
`{"schema": 1, ...}` mirroring the existing `ModelSnapshot` fields (claims, exposures,
`contract_metadata`, `layers`, …), each built from `to_dict()`. `IncompatibleSnapshotError`
keeps its constructor and `stored_pyre_version`. It is raised for an unknown `schema`
or an old pickle row (clean break), and the message names both versions. Bump `schema` only for breaking field changes, and
add a converter when you do.

**RNG:** PCG64 seeded from `seed`. With no seed, use OS entropy. Seeded tests get new
expected values. The simulation is checked statistically (means/quantiles vs analytic or
large-n Python reference, within tolerance), not bit-for-bit.

## Phases (each phase ends with a green full suite and a commit on a feature branch off develop)

0. **Groundwork.** Commit this design to `docs/superpowers/specs/2026-11-07-rust-core-design.md`.
   Tag the pre-rewrite commit. Clear stale `__pycache__` dirs: none of the live tests import
   `src.pyre.*`, but a compiled extension can't load under two module names, so add a
   guard test that keeps it that way. Add `tests/golden/`, a script that runs the
   *current* Python on representative inputs (`examples/panel_demo/` CSVs + test fixtures)
   and freezes the outputs to JSON for parity tests. Scaffold the workspace and maturin, get
   `pyre._core` importing, and add `benchmarks/bench.py`, which times claims→triangle→burn cost
   and a 10k-sim aggregate run.
1. **Treaty:** layer loss functions, `RILayer`, `RIContractMetadata`, `RIContract`.
   In the same phase, replace `dataclasses.fields(RILayer)` in `app/db.py` (`diff_versions`)
   with a `RILayer.field_names()` classmethod, so the Compare tab never breaks.
2. **Claims:** `ClaimDevelopmentHistory` (keep the lazy length check), `ClaimsMetaData`,
   `Claim`, `Claims`.
3. **Exposures:** `ExposureMetaData`, `ExposureValues`, `Exposure`, `Exposures`
   (including parallelogram earning). Retire `_container.py`.
4. **Triangles:** `Triangle` (the Python API still returns nested dicts; internally it's dense
   storage) and `IBNERPatternExtractor`.
5. **Trending** (`models/trending.py`).
6. **Kernels for Python models:** simulation, curves/ILF, regression, freq/sev fits,
   credibility helpers, bulk layering, exposure share. The Python model classes keep their
   API and call `pyre._core` functions.
7. **Saves:** JSON snapshots in `app/db.py`, plus tests in `tests/test_db.py`.
8. **Ship:** `.github/workflows/wheels.yml` (PyO3/maturin-action matrix → artifacts, attached
   to GitHub Releases on tag). Update docs and `CLAUDE.md` (commands: `maturin develop
   --release`, `cargo test`; module map). Run the final benchmark against the tag.

After approval: commit this as the spec, then write a task-by-task implementation plan from it
(superpowers:writing-plans) before any code is written. Work happens on
`feature/rust-core`, branched from `develop`.

## Left to the builder
Internal Rust data layout. Crate choices beyond those named. Kernel function signatures. How the
golden fixtures are chosen. Exact tolerance per test. Ordering inside a phase.

## Verification
- `cargo test --workspace`, `pytest` (full suite, excel extra), `hatch run types:check`, `ruff check`.
- Golden parity tests pass at rel 1e-9 for all deterministic outputs.
- Workbench smoke test: `python run_app.py`, then load demo data → run → save → reload → compare
  → export to Excel.
- Install a CI-built wheel into a clean venv on Windows with no Rust installed. Then
  `python -c "import pyre; print(pyre.__version__)"` and run the test suite against it.
- `benchmarks/bench.py`: post-rewrite numbers are recorded next to the pre-rewrite tag's.
