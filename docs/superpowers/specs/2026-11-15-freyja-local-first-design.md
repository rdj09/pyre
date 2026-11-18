# Freyja local-first pricing workbench — design

Date: 2026-11-15 · Branch: `feature/freyja-local-first` (off `feature/rust-core` @ f4dd557)
Baseline: `pytest` 595 passed, 2 skipped (Linux, Python 3.12, all extras).

## 1. Requirements

| # | Requirement (from the brief) |
|---|---|
| R1 | No spinners: edits and calculations feel instant, using local compute. |
| R2 | Network optional: create projects, edit data, simulate, price layers and produce reports fully offline. |
| R3 | An embedded local database on the user's file system is the source of truth. |
| R4 | Data ownership and longevity: projects, contracts, data and parameters live in open, documented, human-readable local files the user owns. |
| R5 | Reactivity: when a material input changes, every dependent calculation is recalculated. |
| R6 | Data is editable. Originals are kept; every change is recorded in the database and used as the basis of calculations; changes can be viewed and undone. |
| R7 | Contract scope: Excess of Loss, Quota Share, Stop Loss, reinstatements. |

Non-goals this iteration: real-time multi-user collaboration (CRDTs), credibility blending
inside `AggregateFeatures.run`, replacing the Panel UI, building the Windows installer
(we ship the build script; it runs on the user's Windows machine).

## 2. Architecture

```
Desktop window (pywebview, Panel UI)              <- workstream D
   │  edits / reads                ▲ progressive results
Pricing core (Panel-free)  ───────► Compute worker (process)   <- B
   │  app/project (store, events)       │
   ▼                                    ▼
pyre engine: Python API over Rust _core            <- C
   │
Project folder  <name>.freyja/  (source of truth)  <- A
   project.db · versions/ · cache/ (derived, deletable)
```

Rules that keep this testable: only `app/main.py`, `app/pages/*`, `app/tables.py`,
`app/theme.py` and `desktop/*` import Panel or pywebview. Everything else is pure Python
and unit-tested without a server, as today.

## 3. Workstream A — project storage and edit event log (R3, R4, R6)

New package `app/project/`: `store.py` (schema + data access), `events.py` (pure replay,
undo/redo), `bundle.py` (version export/import), `migrate.py` (legacy `data/workbench.db`
import), `__main__.py` (CLI: `python -m app.project export|import|info`).

### 3.1 Project folder

```
<name>.freyja/
  README.txt                 explains every file below in plain English
  project.db                 SQLite: the source of truth
  project.lock               pid + host while open (warn on second open)
  versions/0003-final-renewal/
    manifest.json            schema/pyre versions, seed(s), sha256 of every input, created_at/by
    inputs.json              current inputs at that version (pyre to_dict, schema 1)
    original_inputs.json     the untouched originals those inputs derive from
    edits.jsonl              the effective edits, one JSON object per line
    settings.json            model assumptions
    results.json             headline results and result tables
    notes.json               latest note per section
  cache/                     derived, deletable (owned by workstream B)
```

Default projects directory: `~/Documents/Freyja Projects/` (overridable; never inside
the code repository). Export folders are written to a temp dir then renamed (atomic).
JSON is UTF-8, `indent=2`, `sort_keys=True`.

### 3.2 `project.db` schema (schema version 1)

SQLite, `journal_mode=WAL`, `foreign_keys=ON`, `PRAGMA user_version=1`. All structured
values are JSON **text**, never BLOBs or pickles. Append-only tables get
`BEFORE UPDATE/DELETE` triggers that `RAISE(ABORT)`.

- `meta(key TEXT PRIMARY KEY, value TEXT)` — `schema_version`, `project_id` (uuid4),
  `name`, `created_at`, `created_by`, `pyre_version_created`.
- `datasets(id INTEGER PK, entity TEXT CHECK(entity IN ('claims','exposures','contract','layers')),
  sha256 TEXT, payload TEXT, source TEXT, loaded_at TEXT, loaded_by TEXT)` —
  **immutable originals** (append-only). `payload` is the pyre `to_dict()` JSON.
- `edit_events(seq INTEGER PK AUTOINCREMENT, ts TEXT, user TEXT, kind TEXT, entity TEXT,
  record_key TEXT, field TEXT, old_value TEXT, new_value TEXT, target_seq INTEGER,
  dataset_id INTEGER, version_id INTEGER)` — append-only. `kind` ∈
  `set`, `add_layer`, `remove_layer`, `load_dataset`, `setting`, `revert_cell`,
  `revert_all`, `undo`, `redo`, `restore_version`. `entity` ∈ claims, exposures, layers,
  contract, settings. Values are JSON text using `audit._to_jsonable`.
- `versions(id INTEGER PK, label TEXT, parent_id INTEGER, is_final INTEGER, created_at,
  created_by, event_cursor INTEGER, pyre_version TEXT, export_dir TEXT)`.
- `notes(seq INTEGER PK AUTOINCREMENT, version_id INTEGER NULL, section_key, markdown,
  edited_at, edited_by)` — append-only; `version_id NULL` = working notes.
- `version_results(version_id, model_key, settings_json, outputs_json, inputs_hash,
  ran_at, pyre_version, PRIMARY KEY(version_id, model_key))`.

### 3.3 Event semantics (pure, in `events.py`)

`replay(originals, events) -> ReplayState` where `ReplayState` holds the current
claims/exposures/contract/layers/settings, the list of **active** edits, the undo stack and
the redo stack. Rules (linear undo, like a text editor):

- A *change* event (`set`, `add_layer`, `remove_layer`, `load_dataset`, `setting`,
  `revert_cell`, `revert_all`, `restore_version`) is pushed on the undo stack and clears
  the redo stack.
- `undo` pops the latest change (its `target_seq` names it) onto the redo stack; `redo`
  re-applies the latest undone change. Nothing is ever deleted: history shows undone
  edits with status `undone`.
- `revert_cell` sets one field back to its value in the active original dataset.
- `revert_all` (per entity or all) deactivates every active edit before it.
- `load_dataset` makes a new original active for an entity; edits to the previous dataset
  stay in history with status `superseded`.
- `restore_version` resets the working state to that version's state (computed by replay
  up to its `event_cursor`); later events apply on top.
- Edits are validated through the existing `audit.apply_*_edit` functions (key columns
  immutable, typed coercion), so an invalid edit is rejected before it is stored.

Calculations always use `ReplayState` current data (R6). Originals stay available for
"as original" comparisons.

### 3.4 Persistence guarantees

- Every accepted edit, setting change and note is committed to `project.db` **before**
  the UI state changes (R3). Kill the process mid-session and reopen: nothing is lost.
- Save Version = insert a `versions` row with `event_cursor = MAX(seq)` + write the
  export folder. Versions are cheap checkpoints; Copy = new version with `parent_id`.
- `python -m app.project export <project> <dir>` and `import <dir> <new project>` round
  trip losslessly (same replay result and the same sha256s).
- `migrate.import_legacy_db(path, project_dir)` turns each legacy version into datasets +
  events + a version, so existing users keep their history.

### 3.5 Views (R6 "view changes")

`store.changes_frame()` → one row per change event: `seq, ts, user, kind, entity,
record_key, field, original, before, after, status` (`active|undone|reverted|superseded`).
`store.cell_history(entity, record_key, field)` → every value a cell has had.
UI: Undo / Redo buttons, a "Changes" table (filterable) with "Revert selected" and
"Revert all", project picker (New, Open, Recent, Import legacy database), and the existing
edited-cell highlighting driven by active edits.

### 3.6 Compatibility

`app/db.py` stays (legacy import and existing tests). `WorkbenchState` gains a
`project` (an open `ProjectStore`) and derives `edit_log` from active events. Existing
tests stay green; a test that encodes behaviour this spec deliberately changes is updated
and listed in the workstream report.

## 4. Workstream C — engine (R1, R7)

### 4.1 Split the simulation (R1)

Rust `pyre-core`:
- `simulate_ground_up(freq, sev, n_years, seed, chunk_size: Option<usize>) -> GroundUp`
  with CSR layout `year_offsets: Vec<usize>` (len n+1) and `losses: Vec<f64>`.
- `simulate_ground_up_chunk(freq, sev, seed, chunk_index, chunk_size) -> GroundUp`.
  Chunk k uses `Pcg64::seed_from_u64(chunk_seed(seed, k))` (`chunk_seed` = SplitMix64
  of `splitmix64(seed) ^ k`; amended in review: SplitMix64 of `seed ^ k` made nearby seeds
  such as 42 and 43 run the same chunks in another order). **Property:** concatenating chunks `0..m` equals
  `simulate_ground_up(m*chunk_size, chunk_size=Some(chunk_size))` exactly.
- `chunk_size = None` keeps today's single stream, so `simulate_ceded_losses` results are
  unchanged for layers with default terms.
- `apply_layers(&GroundUp, &[LayerTerms]) -> Vec<LayerYears>` where `LayerYears` has
  per-year `ceded`, `reinstatement_premium_factor`.
- `simulate_ceded_losses` becomes `apply_layers(simulate_ground_up(..))`, numerically
  identical to today when terms are defaults.

Python (`pyre._core`, stubs in `_core.pyi`): `GroundUpLosses` pyclass (`n_years`,
`year_offsets`, `losses`, `concat`, `to_dict`/`from_dict`), `simulate_ground_up`,
`simulate_ground_up_chunk`, `apply_layers(ground_up, layers) -> dict[int, dict[str, list[float]]]`.
`Simulation` (Python) gains `from_ground_up(...)` and keeps its public API.

### 4.2 Contract terms applied per year (R7)

For each simulated year (and each modelling year in experience rating):

1. Per-occurrence recovery `r_i = layer.loss(x_i)` (existing formulas), except
   `QUOTA_SHARE` now returns `cession * gross` (default `cession=1.0` keeps old numbers).
2. `AGGREGATE_STOP_LOSS`: annual `S = Σ x_i` (ground-up),
   `C = min(max(S − aggregate_attachment, 0), cap)` — occurrence terms ignored.
3. Other types: `R = Σ r_i`, then `C = min(max(R − aggregate_attachment, 0), cap)`.
4. With `L = occurrence_limit` and `k = number_of_reinstatements` (counted for the XoL
   family only — `EXCESS_OF_LOSS`, `FRANCHISE_DEDUCTIBLE` — and 0 for every other type):
   `cap = min(aggregate_limit, L × (1 + k))` if `aggregate_limit > 0` and `k > 0`;
   `aggregate_limit` if > 0 and `k = 0`; `L × (1 + k)` if only `k > 0`; else unlimited.
   (Legacy: 0/0 = unlimited.) Amended: the reinstatements bound the capacity even when the
   aggregate limit is larger — before, `aggregate_limit > 0` was the capacity on its own.
5. Reinstatement premium factor, pro rata as to amount (not time):
   `f = Σ_{j=1..k} rate_j × min(max(C − (j−1)·L, 0), L) / L`, `rate_j = reinstatement_cost[j]`
   (missing j → 0), `L = occurrence_limit`. Reinstatement premium = `f × deposit premium`.

`Simulation.required_premium_layer` solves the circularity in closed form:
`P = numerator / ((1 − expense_ratio) × (1 + E[f]))` where `numerator` is today's
loss cost + capital charge − investment credit + net retro + profit commission.
Expose `reinstatement_premium_factor` in `SimulationResults`. Capital stays on the ceded
distribution (conservative: reinstatement income not netted). Cite Clark (1996/2014),
*Basics of Reinsurance Pricing* for reinstatement and stop-loss conventions.

Experience rating: `summarize_by_layer_year` applies steps 2–4 per (layer, modelling
year) to `ceded_paid` and `ceded_incurred`. Columns are unchanged, so defaults give
today's numbers. The per-loss `loss_to_layer_fn` keeps its signature. Amended:
`BurnCostModel` applies steps 2–4 to each modelling year's reported (undeveloped) layer
loss with the same functions, then develops the post-terms amount (chain ladder, BF, Cape
Cod prior and projection), so a developed year can exceed the aggregate limit — the chosen
convention. Amended: the Cape Cod prior is the Stanard–Bühlmann ELR `Σ C / Σ (P / LDF)`
(generalised: Gluck's year-specific ELR), replacing a unit-mixing formula (`docs/models.md`).

### 4.3 Stop wasted recomputation (R1)

`ExperienceModelData`: cache `trended_claims`, `trended_exposures`,
`subject_contract_claims`, `aggregate_subject_contract_claims`, `aggregate_exposures`;
invalidate in the setters and `update_trend_factors`. `BurnCostModel.calculate_burn_cost`
reads each aggregate once. Test: trending runs once per burn-cost call (count via a
patched `Trending`), not O(years²).

## 5. Workstream B — reactive calculation graph and worker (R1, R5)

New package `app/calc/`: `graph.py` (generic), `pricing_graph.py` (the pricing DAG),
`worker.py` (background process), `cache.py` (disk cache in `<project>/cache/`).

### 5.1 Graph

- A node is a pure function of named dependencies. Its key is
  `sha256(node_name, node_version, dep keys)`; input nodes hash their content
  (canonical JSON). Changing an input changes its key; downstream keys change only where
  they depend on it. Unchanged branches hit the cache (R5 without manual dirty flags).
- In-memory LRU memo; nodes flagged `persist=True` (fits, ground-up simulation) also
  go to the disk cache (JSON or Parquet). The cache is safe to delete.
- `graph.get(name)` computes on demand; `graph.set_input(name, value)` returns the set
  of affected node names; `graph.recompute_log` records which nodes ran (tests use it).

### 5.2 Pricing DAG (fine-grained)

Inputs: `claims`, `exposures`, `contract`, `layer[<id>]`, `settings[<model>]`.
Derived: `trended_claims`, `trended_exposures`, `ceded_claims[<layer>]`,
`by_layer_year[<layer>]`, `exposures_by_year`, `triangle_incurred/paid`,
`dev_pattern`, `burn_cost[<layer>]`, `freq_sev_fits`, `ground_up_sims`,
`ceded_sims[<layer>]`, `sim_results[<layer>]`, `programme_results`,
`exposure_rating[<layer>]`, chart bundle frames, `report`.
Required invalidation behaviour (each is a test):

| Change | Must recompute | Must NOT recompute |
|---|---|---|
| One claim cell | trended/ceded claims, aggregates, triangles, fits, sims | exposures nodes |
| Layer 2 attachment | `ceded_claims[2]`, `by_layer_year[2]`, `burn_cost[2]`, `ceded_sims[2]`, `sim_results[2]`, programme | anything for layer 1, fits, `ground_up_sims` |
| Trend rate | trended claims and below | `triangle_*` of untrended claims |
| Seed / n simulations | `ground_up_sims` and below | fits, experience nodes |

### 5.3 No spinners

- Cheap nodes run synchronously after an edit (target < 100 ms at demo scale and
  < 500 ms at 2,000 claims × 10 years × 3 layers on the build machine).
- Expensive nodes run in a single background process (`concurrent.futures`
  `ProcessPoolExecutor(max_workers=1)`, spawn context). Simulation runs in chunks
  (default 1,000 years via `simulate_ground_up_chunk`) and streams partial results:
  mean, standard error, percentiles, `n_done/n_total`. A new input bumps a generation
  counter; superseded jobs are cancelled and their results discarded.
- The UI always shows the last good value with a small "updating · 4,000 / 10,000"
  badge — never a blocking spinner. Edits debounce 150 ms before expensive work starts.
- The "Run pricing" button becomes "Recalculate now" (forces a full refresh); results are
  otherwise always current. `results_stale` is replaced by per-node freshness.
- An "As original vs current" panel shows headline metrics computed on a second graph
  rooted at the original datasets (impact of edits, R6).

## 6. Workstream D — desktop shell, offline, reports (R2)

- `desktop/launcher.py`: start the Panel server in-process on `127.0.0.1` and a free
  port, open a pywebview window; if pywebview is missing, open the default browser.
  Single-instance guard per project (`project.lock`).
- Offline: serve all Bokeh/Panel/Tabulator/hvplot JS and CSS locally (inline/served
  resources, no CDN). **Acceptance test:** start the app on localhost, fetch the page and
  every script/link it references, and assert no `http(s)://` URL outside
  `127.0.0.1`/`localhost`; fonts are already self-hosted.
- `desktop/freyja.spec` (PyInstaller) and `desktop/build_windows.ps1` (builds the Rust
  core with maturin, then the app). The installer is built on the user's Windows machine.
- `app/report.py`: a self-contained HTML report (no external assets) and the existing
  Excel export, generated from cached graph results: contract and layers, assumptions,
  results by layer and year, simulation percentiles and required premium, reinstatement
  premium factor, notes, a changes summary, and provenance (pyre version, seeds,
  input sha256s). Export button on the results tab.
- `pyproject.toml`: `desktop` extra (`pywebview`); `pyinstaller` in a dev env.

## 7. Engineering rules for every workstream

- Follow `CLAUDE.md`: enums only in `src/pyre/enums.py`; relative imports inside
  `src/pyre`; new public classes re-exported from `__init__.py`; `_core.pyi` stays in step
  with any Rust API change (zero mypy errors); rerun `maturin develop --release` after
  Rust changes; never regenerate `tests/golden/expected.json`.
- Tests: `unittest.TestCase` style like the rest of `tests/`; new behaviour gets tests;
  full `cargo test --workspace` and `pytest -q` green before handing back.
- Update the relevant `docs/*.md` pages and the lean `CLAUDE.md` module map.
- Small commits on the workstream branch, message style `feat(scope): …`.
