# CLAUDE.md

Guidance for Claude Code when working in this repository.

**Keep this file lean.** Trust the module map, architecture notes, and
branch policy below rather than re-deriving them by exploring the tree each
session. When something here goes stale, fix that one line in place —
don't grow the file with history, branch-specific caveats, or narrative
about how a fact was confirmed. If a fact is cheaply re-derivable from the
code (exact line numbers, full file contents), don't duplicate it here —
point at the file instead.

## Project Overview

**pyRE** — Python package for non-life reinsurance pricing and analysis. Python 3.10+ with a Rust core (PyO3 extension `pyre._core`), no external runtime Python dependencies. Build system: maturin (wheels; abi3) + Hatch (envs/docs). Docs: MkDocs/Material → GitHub Pages. License: MIT. Version: 0.0.1 (Beta).

## Commands

```bash
maturin develop --release       # build the Rust core into src/pyre/_core*.pyd (needs Rust; dev venv `.venv-dev`, Python 3.12)
cargo test --workspace          # Rust unit tests (rust/pyre-core)
pytest                          # run all tests (src-layout: pythonpath=["src", "."] set in pyproject.toml)
pytest tests/test_claims.py -v  # module-specific

hatch run types:check           # mypy across src/pyre and tests
ruff check src/pyre/            # lint (E, F, I, N, W, B rules; N999 ignored for exposure_ILF_* filenames)
ruff format src/pyre/           # auto-format

hatch run docs:serve            # local docs at localhost:8000
hatch run docs:deploy           # publish to gh-pages

hatch run brand:build           # regenerate app/assets/ AND docs/assets/ (Freyja wordmark, favicon, Montserrat woff2)

pip install -e .                # editable install (builds the Rust core via maturin)
pip install -e ".[panel]"       # install with the Panel treaty pricing workbench's deps
pip install -e ".[excel]"       # install with headless Excel (.xlsx) read/write support
pip install -e ".[curve-fitting]" # install with curve-fitting deps (numpy/scipy/pandas/matplotlib)
pip install -e ".[panel,excel]" # same, plus the workbench's "Export to Excel" button
hatch run panel:serve           # serve app/main.py at localhost (panel serve, --show --autoreload)
cd ui && npm install && npm run build && npm test   # new front end -> app/static (commit it)
python scripts/build_tokens.py  # regenerate design tokens (ui/src/styles/tokens.css, app/assets/freyja-tokens.css)
python -m desktop               # desktop window (needs the desktop extra: pywebview); --browser, --project PATH, --port N
hatch run desktop:build         # PyInstaller one-folder build (desktop/freyja.spec); on Windows: desktop/build_windows.ps1
```

## Architecture

### Module map (`src/pyre/`)

| Path | Purpose |
|------|---------|
| `enums.py` | **Single home for all enums** — `ClaimYearType`, `ExposureBasis`, `ClaimTriggerBasis`, `IndexationClauseType`, `ContractType`, `SeverityDistribution`, `FrequencyDistribution`, `CurveType` |
| `_core.pyi` | Type stubs + docstrings for the Rust extension `pyre._core` (zero mypy errors required; mkdocs renders API docs from it) |
| `claims/` | `Claim`, `ClaimDevelopmentHistory`, `ClaimsMetaData`, `Claims`, `Triangle`, `IBNERPatternExtractor` |
| `exposures/` | `Exposure`, `ExposureMetaData`, `ExposureValues`, `Exposures` |
| `treaty/` | `RILayer`, `RIContractMetadata`, `RIContract`, per-occurrence layer loss functions (QS cedes `cession × gross`) and annual terms (`aggregate_capacity`, `annual_ceded`, `reinstatement_premium_factor`; formulas in `docs/treaty.md`) |
| `models/` | `Experience/`, `Exposure/`, `AggregateFeatures/` submodules + `trending.py`. `ExperienceModelData` caches its derived values (read-only; `invalidate_cache()` after in-place claim/exposure edits). `Simulation` is two-stage: `GroundUpLosses` (sampled once, kept as `.ground_up`) → `apply_layers`; `from_ground_up`/`with_contract` re-price without re-sampling |
| `io_excel/` | Headless `.xlsx` read/write (`read_claims`, `read_exposures`, `write_triangle`, `write_experience_rating_results`, `write_exposure_rating_results`) — optional, requires `pip install -e ".[excel]"` |
| `rust/pyre-core/` (top-level) | Pure-Rust numerical kernels, no PyO3 — `cargo test --workspace`. `simulation.rs`: `GroundUp`, `simulate_ground_up(_chunk)` (chunk k seeded `splitmix64(splitmix64(seed) ^ k)`), `apply_layers`; `treaty.rs`: `LayerTerms` |
| `rust/pyre-py/` (top-level) | PyO3 bindings: pyclasses (`Claim(s)`, `Exposure(s)`, treaty classes, `Triangle`, ...) and kernels, built as `pyre._core`; Python modules re-export from it |
| `rate_monitoring/` | Rate adequacy and rate change tracking |
| `exceptions/` | `GeneralException`, `ExposureException`, `ClaimsException`, `ContractException` |

### Panel treaty pricing workbench (`app/`, top-level — not under `src/pyre/`)

A Panel (HoloViz) dashboard, kept **outside** `src/pyre/` so the core package
stays dependency-free. Install/run via the `panel` optional extra (see
Commands above). Layout:

| Path | Purpose |
|------|---------|
| `app/service.py` | Pure-Python core (no `import panel`) — CSV parsing into `Claims`/`Exposures`, form-dict → `RIContractMetadata`/`RILayer`, `run_pricing()` → `PricingResults` (pandas DataFrames). Unit-tested in `tests/test_app_service.py` without a running server. |
| `app/state.py` | Panel-free shared state (`WorkbenchState`) holding the working claims/exposures/layers plus untouched `original_*` copies, `edit_log`, results, `loaded_version_id`, rating-model `model_settings`/`model_outputs`, `frozen_bundle` (charts of a loaded version; `chart_bundle()` is the single source charts draw from), `view_state` and `notes`/`notes_baseline`. `calc` (`LiveCalc`) keeps `results`/`model_outputs` current: `mark_inputs_changed()`/`update_model_settings()`/`recalculate()` recompute dependents; `stale_models` = outputs still updating (no `results_stale`). `project` (an open `ProjectSession`, or `None` = legacy in-memory session) is the source of truth when set: `apply_project(cmd)` commits then `sync_from_project()` derives inputs/originals/settings/`edit_log` from the replay; `project_version_id` is the project version (never `loaded_version_id`). |
| `app/project/` | Panel-free project folder `<name>.freyja/` (spec §3, format in `docs/project_format.md`): `store.py` `ProjectStore` (`project.db`: JSON text only, append-only `datasets`/`edit_events`/`notes` via triggers, WAL, `project.lock`), `events.py` pure `replay(datasets, events) -> ReplayState` (linear undo/redo; grouped `set` events = one change: members carry the leader's seq in `target_seq`, `group_leaders`; revert_cell/revert_all/load_dataset/restore_version, statuses, `cell_history`, `change_rows`, `input_keys()`), `session.py` `ProjectSession` (validate → commit → update; `subscribe(listener)`), `bundle.py` (atomic `versions/NNNN-label/` folders: `manifest.json` = files fixed at save, `results_manifest.json` = `results.json` + reports, final/pending; `export_project`/`import_project`), `migrate.py` `import_legacy_db` (reads a temp copy, never the legacy file), `store.open(force=)` (`ProjectLockedElsewhere` for another host's lock), pending `version_results` rows (`pending_results`/`attach_results`), `ReadOnlyStore` (reads another project through SQLite `?mode=ro`: no lock, writes raise; used to start a project from a previous one), `recent.py` (default dir `~/Documents/Freyja Projects/`, recent list; `FREYJA_PROJECTS_DIR`/`FREYJA_HOME`), CLI `python -m app.project export|import|info|import-legacy`. |
| `app/calc/` | Panel-free reactive calculation (spec §5): `graph.py` generic content-keyed memo `Graph` (key = sha256(name, version, dep keys); `set_input` returns affected nodes; `key_by_value` selectors; LRU `Memo` shared by graphs; `recompute_log`), `cache.py` `DiskCache` for `persist=True` nodes in `<project>/cache/calc/` (JSON/Parquet), `pricing_graph.py` `PricingGraph` (§5.2 DAG; `MODEL_NODES`; values equal `run_model`; `report` node), `worker.py` one spawned process running chunked simulations (`Worker`, `Progress`, generations/cancel, `shared_worker()`/`shutdown_shared_worker()`), `live.py` `LiveCalc` (current + original graphs, sync cheap nodes, 150 ms debounce, `poll`/`tick`/`status`/`comparison`; never-waiting `result_now`/`provisional_result` -> `CalcResult`, `snapshot()` pins a saved version's inputs and takes over a running job via `Worker.move`; `settle`/`report` wait: scripts/tests only). Tests: `tests/test_calc_*.py`. |
| `app/models_service.py` | Panel-free `run_model(key, settings, model_data) -> ModelOutput` for experience/burn_cost/freq_sev/exposure/aggregate, composed of pieces the graph reuses (`burn_cost_output`, `freq_sev_output`, `exposure_output`, `aggregate_output`, ...); JSON settings in `DEFAULT_SETTINGS`; the burn-cost trend is the pricing trend; simulations use the chunked stream (`SIM_CHUNK_SIZE`); failures become notes, never exceptions. |
| `app/chart_cache.py` | Panel-free `CHART_REGISTRY`, `ChartBundle` (chart_key -> DataFrame), `build_bundle`, payload encode/decode, `diff_bundles`. |
| `app/report.py` | Panel-free pricing report (spec §6): `build_report(state) -> ReportData` from `state.calc.report()`/`comparison()`, `chart_bundle()`, notes and changes; `render_html` (one self-contained page: inline CSS, fonts/wordmark as data URIs, inline SVG charts drawn here, note images become links), `write_excel` (one sheet per table via `pyre.io_excel`'s `write_table`); `report_now(state, provisional=)` never waits (`ReportPending`), `version_report`/`report_files` for version folders, `build_report` settles (scripts/tests). Results tab: "Export report (HTML/Excel)" (auto-ready) + "Export now (provisional)". |
| `app/notes.py` / `app/persistence.py` | Panel-free `NOTE_SECTIONS`/`NoteRecord`/`safe_markdown`; save/load/refresh/recompute glue (`save_project_version` never waits: pending results delivered by `deliver_version_results`, tracked in `state.version_saves`, resumed on open by `resume_version_results`; `legacy_save_runs`, `load_presentation`, `recompute_saved`, `write_recompute`). |
| `app/frames.py` | Panel-free claims/exposures/layers <-> DataFrame conversion (`claims_to_frame` uses the RAW history via `to_dict()`, not the deductible-adjusted one). |
| `app/audit.py` | Panel-free `EditRecord` (entity/record_key/field/old/new/edited_at/edited_by), `apply_*_edit` (validated, key columns immutable, rebuilds objects — never mutates originals), JSON value encoding, and original-vs-current comparison rows. |
| `app/diagnostics.py` | Panel-free DataFrames for the Diagnostics tab and Results summary strip (`triangle_frames`, `curve_fit_frame`, `ibner_frame`, `claims_summary`, `results_summary`) plus the Freyja chart `PALETTE`; thin data yields notes, never exceptions. |
| `app/tables.py` | `make_table` — shared Tabulator factory (editable columns, edit highlight). Imports `panel`. |
| `app/db.py` | Legacy (no project open) SQLite model-versioning repository (stdlib `sqlite3` + `json`, no new deps) — `save_version`/`load_version`/`list_versions`/`copy_version`/`delete_version`/`set_final`/`diff_versions`. Relational tables for version/lineage metadata and cached per-layer-year/exposure results; full input object graph (claims/exposures/contract+layers) serialised as JSON (`schema` 1) into `inputs_blob`; the untouched originals go in `original_inputs_blob` and the edit audit trail in insert-only `pricing_edit_log` (cascade-deleted with the version) — `load_original`/`edit_log_for`/`edit_counts`. Also cascade-deleted `pricing_model_runs`, `pricing_chart_cache`, `pricing_view_state` and insert-only `pricing_notes` (`save_model_runs`/`save_chart_cache`/`save_view_state`/`append_notes` + loaders). `IncompatibleSnapshotError` on an unsupported schema. DB file: `data/workbench.db` (gitignored, created on first run via `init_db`). Unit-tested in `tests/test_db.py`. |
| `app/pages/` | Panel UI pages: `project.py` (project bar above the tabs: New/Open/Recent/Import legacy, Undo/Redo), `changes.py` ("8. Changes": changes table, cell history, Revert selected/all), `contract_config.py`, `data_loading.py` (both seed their widgets from `WorkbenchState` if already populated, e.g. after loading a saved version), `results.py` (always-current results, "Recalculate now", simulated pricing with "updating · n / N" badge, "As original vs current", Save Version, legacy "Recalculate saved version", "Export to Excel" of the current results — needs the `excel` extra), `model_library.py` ("Saved Models" tab — catalog/Load/Copy/Delete/Mark Final), `compare.py` ("Compare" tab — pick two saved versions, view `diff_versions`; the open project's versions via `persistence.diff_project_versions`, both built on the pure `db.diff_snapshots`). Only these and `app/main.py` import `panel`. |
| `app/pages/diagnostics.py` + `charts.py` | "6. Diagnostics": four card groups of hvPlot charts drawn from `state.chart_bundle()`, widgets persisted via `state.set_view`; Refresh from database / Recompute from saved inputs re-render the page's own body. Needs `hvplot` (in the `panel` extra). |
| `app/pages/models.py` / `notes.py` | "7. Rating models" tab (settings form generated from `DEFAULT_SETTINGS`); shared Markdown notes editor — takes the calling page's `DB_PATH`, so tests patching `app.pages.<page>.DB_PATH` cover it. |
| `app/main.py` | Entrypoint (`panel serve app/main.py`). **Not** `app.py` — Bokeh's script loader would register it as module `app`, shadowing the `app` package. |
| `app/theme.py` | Freyja branding (Panel-only — design, header/footer, favicon, dark-mode toggle). Colours/type only from `app/assets/freyja.css`. `use_local_resources()` (called in `app/main.py`) pins Bokeh's resource mode to `server`: every JS/CSS asset from the app's own server, no CDN (offline; `tests/test_offline.py`). |
| `app/assets/` | Brand SVGs/woff2, `freyja.css` (light + dark palette via `:host-context(.freyja-dark)`), `freyja-page.css` (document-level CSS), `theme-init.js` (dark-mode toggle — loaded via `pn.config.js_files`, **not** inlined in an HTML pane: Panel renders panes via `innerHTML`, which never executes `<script>` tags). Regenerate via `hatch run brand:build`; only the SVGs are diffed (woff2 subsetting order isn't deterministic). |
| `run_app.py` | Top-level launcher (`python run_app.py`); serves `app/assets/` at `./assets`. |
| `app/brand_tokens.py` | Panel-free design tokens: brand primitives (= `freyja.css`) and semantic roles for light/dark; `tokens_css()`. `scripts/build_tokens.py` writes `ui/src/styles/tokens.css` + `app/assets/freyja-tokens.css` (`--check` in tests). Tests: WCAG AA for every pair in `CONTRAST_PAIRS`. |
| `app/api/` | New front end's local API. `service.py`: Panel- and Tornado-free `WorkbenchApi` over one `WorkbenchState` (projects, `snapshot()` with per-layer headline figures + freshness, columnar `grid()` with edited cells and originals, `set_cell`/`set_cells` (a paste: one grouped change)/`revert_*`/`undo`/`redo`, `changes`, `cell_history`, contract and layer editing, model screens, versions/compare/report, notes (`render_note`: safe Markdown), import jobs (`import_upload`/`import_layout`/`import_check`/`import_load`: nothing is saved while the check has errors), `previous_project`/`create_from_previous` (`roll_year`, `next_name`, `rolled_contract`); `ApiError`; `rev` bumped by commands and by `tick()`). `editors.py`: contract and layer field specs (which terms each layer type reads), checks before saving, warnings, tower gaps. `models.py`: each model's settings in plain terms (`SETTINGS`, `clean_setting`), the burn cost's per-year table (`year_table`/`year_change`), `page_view`. `charts.py`: chart specs for the front end from the `ChartBundle` (`PAGE_CHARTS`, `BUILDERS`, `page_charts`). `imports.py`: reading a claims or exposures file (`read_file`: .csv with a sniffed delimiter, .xlsx; rows keep their file numbers), the target fields (`TARGETS`), `suggest_mapping`, `parse_number`/`parse_date`, `build` → `Built(frame, problems)` with the checks before saving, `to_pyre`. `versions.py`: the versions list, a version's edits, `compare_view` (as loaded / working copy / any version). `server.py`: Tornado handlers (`routes(hub)` → `pn.serve(extra_patterns=...)`): local hosts only, POST needs `X-Freyja: 1` + a body whose type matches the handler's `ACCEPTS` (JSON; `application/octet-stream` for `/api/import/upload`), long-poll `/api/state?after=rev`, 50 ms tick, `/api/report/view|download` (CSP: nothing runs), serves `app/static` and the app's routes (`APP_ROUTES`, which must match `ui/src/lib/router.tsx`). |
| `app/static/` | Built front end (from `ui/`, committed; `build-info.json` = source hash checked by `tests/test_ui_bundle.py`). Rebuild with `npm run build` in `ui/` after any `ui/` change. |
| `ui/` (top-level) | New front end (React + TypeScript + Vite): app shell, Start, Overview, Claims/Exposures grid, Changes. See `ui/README.md`. Colours only from generated `tokens.css`. |
| `desktop/` (top-level) | Desktop shell (may import Panel/pywebview). `launcher.py` (`python -m desktop`): `prepare_process` (frozen: legacy DB → `~/.freyja/` via `FREYJA_LEGACY_DB`), `prepare_project` (one instance per project via `project.lock`; becomes the startup project), `start_server` (default: new front end at `/` + `app/api` + classic Panel app at `/classic` (`app.main.build_classic_app`) over one shared state; `--classic` or an explicit `app` = Panel alone at `/`), `choose_backend`/`run_window` (pywebview, else browser). Stopping the server (window closed) ends the sessions → projects closed → lock released, then `shutdown_shared_worker()`. `freyja.spec` (PyInstaller one-folder, `freyja.ico`), `build_windows.ps1` (`-Install` → `install_windows.ps1`: per-user install, shortcuts, Settings > Apps entry), `uninstall_windows.ps1` (never removes projects), `.cmd` double-click launchers, `README.md`. Script tests: `tests/test_desktop_install_scripts.py` (run with pwsh). |
| `scripts/build_brand_assets.py` | Regenerates `app/assets/` from the Freyja brand guide. Run via `hatch run brand:build`. |
| `examples/panel_demo/` | Bundled demo CSVs loaded by the "Load demo data" button. |

v1 scope is a single-contract pricing workbench (not a general data explorer or
rate-monitoring dashboard). `RILayer.loss_to_layer_fn` supports `SURPLUS_SHARE`
(requires `RILayer.sum_insured`; raises `ValueError` otherwise) and it is
selectable in the Panel UI (`app/pages/contract_config.py`).

### Key design patterns (post-refactor, develop branch)

**Data-holding classes are Rust pyclasses with dataclass-style behaviour** (`ClaimDevelopmentHistory`, `ClaimsMetaData`, `ExposureMetaData`, `ExposureValues`, `RILayer`, `RIContractMetadata`). Required fields before optional; cross-field validation in the Rust constructors (`#[new]`) and mutation validation in the Rust setters (e.g. date ordering, non-negative checks); computed values are Rust getters. Exception: `ClaimDevelopmentHistory` validates list lengths lazily, only in `cumulative_reserved_amount` — no construction-time check.

**Centralized enums** — all in `src/pyre/enums.py`, never in domain modules: `from pyre.enums import X`.

**Containers** — `Claims`/`Exposures` (Rust, shared helpers in `rust/pyre-py/src/container.rs`) take `list[T]`, expose a domain alias property with setter, support slicing that returns the same subclass.

**Public API** — `from pyre import Claims` works; names are re-exported from `src/pyre/__init__.py` via subpackage `__init__.py`. Add new public classes there.

### Data flow

```
Claims + Exposures + RIContract → ExperienceModelData (with Trending) → Model calculations
```

Triangles: `{origin_year: {dev_period: value}}` nested dicts. Claims organised by `ClaimYearType`.

## Project Structure

```
pyre/
├── src/pyre/
│   ├── __init__.py            # public API surface (from pyre import ...)
│   ├── __about__.py           # re-exports _core.__version__ (single-sourced from the Cargo workspace)
│   ├── enums.py               # ALL enums live here
│   ├── _core.pyi              # stubs for the Rust extension pyre._core
│   ├── claims/
│   ├── exposures/
│   ├── treaty/
│   ├── models/
│   │   ├── Experience/
│   │   ├── Exposure/
│   │   └── AggregateFeatures/
│   ├── io_excel/               # optional, requires pip install -e ".[excel]"
│   ├── rate_monitoring/
│   └── exceptions/
├── tests/                     # unittest.TestCase style; see Known Test State
├── docs/                      # MkDocs source
├── pyproject.toml             # Hatch, ruff, mypy, pytest, coverage config
├── rust/                      # Cargo workspace: pyre-core (pure Rust), pyre-py (PyO3 -> pyre._core)
├── benchmarks/                # bench.py + results.md
└── mkdocs.yml
```

## Known Test State

`feature/rust-core`: `pytest` → **595 passed, 2 skipped** (`.venv-dev`, with
`excel`, `panel` and `curve-fitting` extras; needs a fresh `maturin develop
--release`). `test_exposure_curve_fitting.py` self-skips without the
`curve-fitting` extra — install
it (see Commands) to run it for real. A red suite on `main`/`develop` is a
new regression — don't assume pre-existing failure without checking `git log`.

If this count drifts from reality (new tests added since), trust a fresh
`pytest` run over this file — don't propagate a stale number further.

**Rust-core rules**: list/dict getters return copies (assign a new list to persist); Rust kernels ignore Python overrides of data properties; tests that purge `pyre.*` from `sys.modules` must restore it (pyclasses cache `pyre.enums`); after any Rust change rerun `maturin develop --release`; `tests/golden/expected.json` is frozen at tag `pre-rust-core` — never regenerate.

**Double-import trap**: some tests import via `src.pyre.*` instead of
`pyre.*`. Under `pythonpath=["src", "."]` both resolve to distinct module
objects, so `assertRaises(SomeException)` can fail if the exception was
raised under the other import path. Write new code/tests against `pyre.*`.

## Tooling (configured in pyproject.toml)

- **ruff**: `line-length=100`, `target-version=py310`, rules E/F/I/N/W/B, `N999` ignored (needed for `exposure_ILF_fitting.py`/`exposure_ILF_functions.py` — uppercase "ILF" in the filename); `_core.pyi` has per-file ignores (E402/E501/I001/N802)
- **mypy**: non-strict, `python_version=3.10`, `ignore_missing_imports=true`
- **pytest**: `addopts="--tb=short"`, `pythonpath=["src", "."]` (the `.` lets tests import the top-level `app/` package)
- **pytest-cov**: `source_pkgs=["pyre","tests"]`, branch coverage

## Git Branches

- **main**: stable/production — fast-forward only from `develop`
- **develop**: active development
- **gh-pages**: docs hosting, deployed via `hatch run docs:deploy`

## Important Notes

- Workbench reactivity: results are never stale — don't add "run" steps or stale flags; a new calculation becomes a `PricingGraph` node (bump its `version` when its function changes). A program that starts the worker must keep its main module import-safe (spawn). No UI callback may wait on the worker (never `calc.settle()`/`calc.report()`/`build_report` from a page); `tests/test_nonblocking.py` checks Save Version and exports with a manual (never-running) worker.
- Workbench audit invariants: every input change (cell edit, revert, CSV upload, demo load, add/remove layer, save contract metadata) goes through `WorkbenchState.mark_inputs_changed()` then the page's `on_edit`; with a project open the change is first committed via `state.apply_project(lambda p: p.<command>(...))` (never mutate state inputs directly; settings via `update_model_settings`, notes via `set_note`); Tabulator tables must get a `.copy()` of state frames (Panel writes browser edits into `table.value` in place before `on_edit` fires); test edits via `tests/tabulator_edit.py`, not `_on_edit_callbacks`.
- Offline (R2): never give a Panel widget a named icon (`icon="..."` loads the Tabler font from a CDN; use an SVG icon) or any CDN-only extension; `tests/test_offline.py` fails on any non-local load.
- Subclassing the Rust classes: `super().__init__(...)` works (no-op `__init__`); subclass-only extra ctor args go after all base positional args or by keyword — see `src/pyre/_core.pyi` docstring.
- `models/Experience/frequency_severity.py`: class is `SeverityFit` (was `severity_fit`).
- Relative imports within `pyre` package — always use `from ..enums import X` style, not absolute `from pyre.enums import X`, inside `src/pyre/`.
- Full docs: https://rdj09.github.io/pyre/ — `hatch run docs:serve` locally. The MkDocs site is Freyja-branded too (custom palette via `docs/stylesheets/freyja-docs.css`, logo/favicon/fonts in `docs/assets/`, kept in sync with `app/assets/` by `scripts/build_brand_assets.py`).
