# Workbench Diagnostics, Editable Tables & Edit Audit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add diagnostics charts, editable Tabulator tables for claims/exposures/layers, and an immutable-original + edit-log audit trail persisted in the workbench DB.

**Architecture:** Pure-Python modules hold the logic: `app/frames.py`, `app/audit.py`, `app/diagnostics.py` and `app/db.py`, none importing panel. They are unit-tested without a server. Panel pages are thin wiring over them. Edits change only a *working* DataFrame. The pyRE collection is rebuilt from that frame, which runs validation, so the original objects and frames are never mutated. Saves store both JSON snapshots plus insert-only log rows.

**Tech Stack:** Python 3.10+, Panel ≥1.4 (Tabulator), hvPlot ≥0.10 (+holoviews, Bokeh 3), pandas, SQLite (stdlib), pyRE Rust core.

**Spec:** `docs/superpowers/specs/2026-11-07-workbench-diagnostics-audit-design.md`

## Global Constraints

- Add `hvplot>=0.10` to the `panel` extra in `pyproject.toml`. Core `dependencies = []` stays untouched.
- `app/frames.py`, `app/audit.py`, `app/diagnostics.py`, `app/db.py`, `app/state.py` and `app/service.py` never `import panel`. Only `app/pages/*.py`, `app/tables.py` and `app/main.py` do.
- The original data is never mutated, in memory or in the DB. Every save is an INSERT. Log rows are insert-only, and the only way they're deleted is the version `ON DELETE CASCADE`.
- `EditRecord(entity, record_key, field, old_value, new_value, edited_at, edited_by)`:
  - `entity` is one of `"claims"`, `"exposures"` or `"layers"`.
  - `record_key` is `f"{claim_id}|{development_month}"`, `exposure_id`, or `str(layer_id)`.
  - `edited_at` is `datetime.now(timezone.utc).isoformat()`.
  - `edited_by` is `getpass.getuser()`.
- Log values are stored as JSON text: dates as ISO strings, enums as member names, NaN as `null`.
- Editable columns are exactly:
  - claims: `cumulative_paid`, `cumulative_incurred`, `loss_date`, `report_date`, `policy_inception_date`, `contract_limit`, `contract_deductible`, `claim_in_xs_of_deductible`, `line_of_business`, `status`
  - exposures: `exposure_value`, `attachment_point`, `limit`, `exposure_period_start`, `exposure_period_end`, `exposure_type`, `line_of_business`
  - layers: every `RILayer.field_names()` entry except `layer_id`
  - (The spec's claims `paid`/`incurred` are the CSV's `cumulative_paid`/`cumulative_incurred`.)
- An invalid edit reverts the cell, shows the error in the page Alert, and logs nothing. An edit whose new value equals the old one is a no-op and logs nothing.
- After any accepted edit, `state.results_stale = True`. Results show `"Inputs changed since the last run — re-run pricing before saving."`, and Save is blocked until a successful run clears the flag.
- Chart colours come from the Freyja palette in `app/assets/freyja.css`: navy `#0A2E50`, gold `#C9A076`, light blue `#8EBED5`, slate `#8C98A6`, green `#4F7F5A`, red `#A94438`. Put them in one `PALETTE` list in `app/diagnostics.py`.
- `load_version` keeps its current 3-tuple signature. The original snapshot and the log come from the new `load_original` and `edit_log_for`. This deviates from the spec's 5-tuple (my call): it avoids breaking the 4 existing callers, and the stored data is the same.
- Test env: `.venv-dev/Scripts/python -m pytest -q -p no:cacheprovider`. The baseline is 356 passed, 2 skipped. Lint rule: no new mypy/ruff errors. Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Branch: `feature/rust-core`. No push.

## Review Focus

1. **Key columns can't be edited.** Neither the UI nor `apply_*_edit` may change `claim_id`, `development_month`, `currency`, `exposure_id` or `layer_id`. Calls raise `KeyError` and nothing is logged. Pinned in Task 2 (`test_key_columns_rejected`).
2. **A malformed date string**, e.g. `"2021-13-01"` in `loss_date`, is rejected with a readable message. The frame and log stay unchanged. Pinned in Task 2 (`test_bad_date_rejected_frame_unchanged`).
3. **Load, edit, save again keeps the lineage.** The new version's original blob equals the loaded version's original. Its log is the inherited rows followed by the new ones. Pinned in Task 7 (`test_resave_inherits_original_and_log`).
4. **Deleting a version deletes its log rows** and leaves other versions' logs intact. Pinned in Task 3 (`test_delete_cascades_only_own_log`).
5. **Diagnostics with too little data**, e.g. a single development period, show a note rather than an exception. Pinned in Task 4 (`test_curve_fit_frame_insufficient_data_note`).

---

### Task 1: DataFrame ⇄ pyRE frames

**Files:**
- Create: `app/frames.py`, `tests/test_frames.py`
- Modify: `app/service.py` (split the parsers)

**Interfaces:**
- Produces:
  - `service.claims_from_frame(df: pd.DataFrame) -> Claims` and `service.exposures_from_frame(df) -> Exposures`. They carry today's bodies, and today's errors and messages are unchanged. `parse_claims_csv(src)` becomes `claims_from_frame(pd.read_csv(src))`, and likewise for exposures.
  - `frames.CLAIMS_FRAME_COLUMNS: list[str]`: `claim_id, currency, contract_limit, contract_deductible, claim_in_xs_of_deductible, claim_year_basis, loss_date, policy_inception_date, report_date, line_of_business, status, development_month, cumulative_paid, cumulative_incurred`.
  - `frames.EXPOSURES_FRAME_COLUMNS: list[str]`: `exposure_id, exposure_name, exposure_period_start, exposure_period_end, currency, aggregate, line_of_business, stacking_id, exposure_type, location, peril, occupancy, exposure_value, attachment_point, limit`.
  - `frames.claims_to_frame(claims: Claims) -> pd.DataFrame`: one row per claim × development month, raw (not capped) history, dates as `datetime.date`, enums as `.name`.
  - `frames.exposures_to_frame(exposures: Exposures) -> pd.DataFrame`: one row per exposure.
  - `frames.layers_to_frame(layers: list[RILayer]) -> pd.DataFrame`: columns are `RILayer.field_names()`, `layer_type` holds `.name`, and list/dict fields are JSON strings.

- [ ] **Step 1: Write failing tests:**
  - `test_claims_round_trip_identical`: build the demo claims via `parse_claims_csv`, call `claims_from_frame(claims_to_frame(c))`, and check every claim's `claims_meta_data` and `claims_development_history` are `==`.
  - `test_exposures_round_trip_identical`: the same for exposures.
  - `test_frame_columns_order`: the frame's `list(df.columns)` equals the constant.
  - `test_layers_to_frame_types`: `layer_type` is `"EXCESS_OF_LOSS"` and `reinstatement_cost` is `"{}"`.
  - `test_parse_csv_errors_unchanged`: a missing column still raises the same `ValueError` text.
- [ ] **Step 2:** Run `pytest tests/test_frames.py -v`. Expected: FAIL, `ModuleNotFoundError: app.frames`.
- [ ] **Step 3:** Implement as specified, and keep `claims_from_frame` tolerant of the extra frame columns.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass (baseline +5).
- [ ] **Step 5: Commit:** `feat(app): DataFrame <-> pyre frame conversion`.

### Task 2: Audit core and state

**Files:**
- Create: `app/audit.py`, `tests/test_edit_audit.py`
- Modify: `app/state.py`

**Interfaces:**
- Consumes: Task 1 (`claims_from_frame`, `exposures_from_frame`, the frame columns).
- Produces:
  - `audit.EditRecord`: a frozen dataclass with the fields from Global Constraints, plus `to_row() -> dict` (JSON-text values) and `@classmethod from_row(d) -> EditRecord`.
  - `audit.CLAIMS_EDITABLE`, `EXPOSURES_EDITABLE` and `LAYERS_EDITABLE: frozenset[str]`, exactly as listed in Global Constraints.
  - `audit.apply_claims_edit(frame: pd.DataFrame, row: int, column: str, new_value: Any) -> tuple[pd.DataFrame, Claims, EditRecord | None]`:
    - Returns a **new** frame, the rebuilt `Claims`, and the record (`None` for a no-op).
    - A column outside the editable set raises `KeyError(column)`.
    - Invalid values raise `ValueError` or `TypeError` from coercion or `claims_from_frame`. The input frame is left untouched.
    - Dates are coerced through `pd.to_datetime(value).date()`, which raises `ValueError` on a bad date.
  - `audit.apply_exposures_edit(frame, row, column, new_value) -> tuple[pd.DataFrame, Exposures, EditRecord | None]`: the same contract as `apply_claims_edit`.
  - `audit.apply_layer_edit(layers: list[RILayer], layer_id: int, field: str, new_value: Any) -> tuple[list[RILayer], EditRecord | None]`:
    - Deep-copies the target layer, `setattr`s on the copy (the Rust setters validate), and returns a new list.
    - `layer_type` accepts a member name.
  - New `WorkbenchState` fields:
    - `original_claims: Optional[Claims]`, `original_exposures: Optional[Exposures]`, `original_layers: Optional[list[RILayer]]`
    - `claims_frame: Optional[pd.DataFrame]`, `exposures_frame: Optional[pd.DataFrame]`
    - `edit_log: list[EditRecord]`, `results_stale: bool = False`
  - New `WorkbenchState` methods:
    - `set_loaded_data(claims=None, exposures=None)`: sets the working and original copies and the frames, and clears the log entries for that entity.
    - `revert_all_edits()`: restores the working copies from the originals, clears `edit_log`, and sets `results_stale = True`.
    - `has_edits() -> bool`.

- [ ] **Step 1: Write failing tests:**
  - `test_valid_claims_edit_logs_and_rebuilds`: edit `cumulative_incurred` on row 0. The returned Claims shows the new value, the record has `old_value`/`new_value`, `record_key == "CLM001|12"` and `entity == "claims"`.
  - `test_original_untouched`: the input frame `.equals()` a copy taken before the edit, and the `state.original_claims[0]` history is unchanged.
  - `test_bad_date_rejected_frame_unchanged`: `"2021-13-01"` raises `ValueError`, and the frame stays equal to the pre-edit copy.
  - `test_key_columns_rejected`: `claim_id`, `development_month` and `currency` each raise `KeyError`. So do `exposure_id` and `layer_id`.
  - `test_noop_edit_returns_none`.
  - `test_negative_exposure_limit_rejected`: the message contains `"limit cannot be negative"`.
  - `test_layer_edit_validates_and_copies`: a bad `layer_type` raises `TypeError`, and the original layer object is unchanged after a good edit.
  - `test_edit_record_row_round_trip`, with date and enum values.
  - `test_revert_all_edits`.
- [ ] **Step 2:** Run `pytest tests/test_edit_audit.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat(app): edit audit core and working/original state`.

### Task 3: Audit storage in the DB

**Files:**
- Modify: `app/db.py`, `tests/test_db.py`

**Interfaces:**
- Consumes: `audit.EditRecord` (`to_row`/`from_row`); the existing `_snapshot_to_json`/`_snapshot_from_json`.
- Produces:
  - Schema: an `original_inputs_blob BLOB` column on `pricing_versions` (nullable). `init_db` runs `ALTER TABLE pricing_versions ADD COLUMN original_inputs_blob BLOB` when `PRAGMA table_info` shows it missing.
  - Table `pricing_edit_log(id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL REFERENCES pricing_versions(id) ON DELETE CASCADE, seq INTEGER NOT NULL, entity TEXT NOT NULL, record_key TEXT NOT NULL, field TEXT NOT NULL, old_value TEXT, new_value TEXT, edited_at TEXT NOT NULL, edited_by TEXT NOT NULL)`.
  - `save_version(path, snapshot, label, parent_id=None, is_final=False, *, original: ModelSnapshot | None = None, edit_log: Sequence[EditRecord] = ()) -> int`:
    - Runs in one transaction.
    - `original_inputs_blob` gets the JSON of `original`, or `inputs_blob` when `original is None`.
    - Log rows get `seq` 0..n-1 in the order given.
  - `load_original(path, version_id) -> ModelSnapshot`: falls back to `inputs_blob` when the column is NULL (rows saved before this feature). It raises `IncompatibleSnapshotError` like `load_version`.
  - `edit_log_for(path, version_id) -> list[EditRecord]`, ordered by `seq`.
  - `edit_counts(path) -> dict[int, int]`, mapping version id to number of edits.
  - `copy_version` also copies `original_inputs_blob` and the log rows.

- [ ] **Step 1: Write failing tests** in `tests/test_db.py` (`TestEditAudit`):
  - `test_save_load_original_and_log`: the original and the working snapshot differ in one claim. The saved and loaded edit log is equal to what was given, in order.
  - `test_no_original_means_original_equals_inputs`.
  - `test_copy_version_copies_original_and_log`.
  - `test_delete_cascades_only_own_log`.
  - `test_init_db_upgrades_old_schema`: create a DB with the old `_SCHEMA` (no column), insert a row, then run `init_db`. The column exists and `load_original` falls back to `inputs_blob`.
  - `test_edit_counts`.
- [ ] **Step 2:** Run `pytest tests/test_db.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass, including the existing db tests unchanged.
- [ ] **Step 5: Commit:** `feat(app): persist original inputs and edit log per version`.

### Task 4: Diagnostics data module

**Files:**
- Create: `app/diagnostics.py`, `tests/test_diagnostics.py`

**Interfaces:**
- Consumes: Task 1 frames; `pyre.Triangle`, `IBNERPatternExtractor`, `pyre.enums.CurveType`; `service.PricingResults`.
- Produces:
  - `PALETTE: list[str]`, from Global Constraints.
  - `triangle_frames(claims, value_type="incurred") -> dict[str, pd.DataFrame]`:
    - Keys: `"cumulative"` (long: `origin_year, dev_period, value`), `"age_to_age"` (long: `origin_year, dev_period, factor`), `"average_factors"` (`dev_period, simple, volume`) and `"latest_diagonal"` (`origin_year, value`).
  - `curve_fit_frame(triangle) -> tuple[pd.DataFrame, list[str]]`:
    - The frame has columns `dev_period, curve, observed, fitted, r_squared`, one block per `CurveType` other than `OTHER`.
    - The list holds notes such as `"POWER: not enough data (ZeroDivisionError)"` for fits that raise. It never raises itself.
  - `ibner_frame(triangle) -> tuple[pd.DataFrame, list[str]]`: columns `origin_year, ibner_factor`, with notes on failure.
  - `claims_summary(claims) -> dict[str, pd.DataFrame]`:
    - `"by_year"`: `modelling_year, claim_count, capped_incurred`.
    - `"top_claims"`: the top 10 by latest capped incurred, columns `claim_id, modelling_year, capped_incurred, status`.
    - `"status_counts"`: `status, count`.
  - `results_summary(results: PricingResults) -> dict[str, Any]`, with keys `total_ceded_incurred_by_layer: dict[str, float]` (keyed by layer_name), `mean_loss_ratio: float | None` and `year_range: tuple[int, int] | None`.

- [ ] **Step 1: Write failing tests** on the demo CSVs:
  - Every frame has the stated columns and is non-empty.
  - The `latest_diagonal` values equal `Triangle.from_claims(...).get_latest_diagonal()`.
  - `test_curve_fit_frame_insufficient_data_note`: a 1-dev-period triangle returns an empty frame plus notes, and does not raise.
  - The `results_summary` values on `run_pricing` match a hand sum over `by_layer_year`.
- [ ] **Step 2:** Run `pytest tests/test_diagnostics.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Add no panel or hvplot import.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat(app): diagnostics data frames`.

### Task 5: Shared Tabulator helper and read-only table migration

**Files:**
- Create: `app/tables.py`, `tests/test_tables.py`
- Modify: `app/pages/results.py`, `app/pages/model_library.py`, `app/pages/compare.py`, `app/pages/contract_config.py` (the layers table stays read-only here; Task 6 makes it editable)

**Interfaces:**
- Produces: `tables.make_table(df: pd.DataFrame, *, name: str, editable: Iterable[str] = (), titles: dict | None = None, formatters: dict | None = None, page_size: int = 20) -> pn.widgets.Tabulator`.
  - It sets `show_index=False`, `pagination="local"`, `header_filters=True` and `layout="fit_data_table"`.
  - `editors={col: None for col not in editable}`, and `disabled=not editable`.
  - It keeps every existing `name`, title and formatter.

- [ ] **Step 1: Write failing tests:**
  - `make_table(df, name="X")` has `disabled is True` and `name == "X"`.
  - `make_table(df, name="X", editable={"b"})` has `disabled is False`, `editors["a"] is None` and `"b" not in` the None-editors.
  - The existing `tests/test_pages_state_seeding.py` still finds the `"Layers"` table.
- [ ] **Step 2:** Run `pytest tests/test_tables.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement, then replace the 6 direct `pn.widgets.Tabulator(...)` constructions with `make_table`.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `refactor(app): shared Tabulator helper`.

### Task 6: Editable claims, exposures and layers tables

**Files:**
- Modify: `app/pages/data_loading.py`, `app/pages/contract_config.py`, `tests/test_pages_state_seeding.py`
- Test: `tests/test_editable_pages.py`

**Interfaces:**
- Consumes: Task 2 (`apply_*_edit`, the state fields and methods), Task 5 (`make_table`).
- Produces:
  - **Data loading page.** Tables named `"Claims data"` and `"Exposures data"`, with editable columns from Task 2, are shown once data is loaded. Every load path calls `state.set_loaded_data(...)`.
  - **Layers table.** `"Layers"` on the contract page becomes editable (`LAYERS_EDITABLE`) and shows every `RILayer.field_names()` column. Editing a layer cell before it's first edited copies the current layers into `state.original_layers`.
  - **Edit handling.**
    - Each table's `on_edit` callback calls the matching `apply_*_edit`.
    - On success it updates the state's working copy and frame, appends the record, sets `results_stale = True`, and highlights edited cells. Highlighting uses `table.style.apply`, with gold `#C9A076` at 35% alpha as the background on `(row, column)` pairs found in `edit_log`.
    - On `KeyError`, `ValueError` or `TypeError` it resets the cell from the frame and sets the page Alert to `alert_type="danger"` with `f"Edit rejected: {exc}"`.
  - **Revert button.** A `"Revert all edits"` button on the data-loading page calls `state.revert_all_edits()` and refreshes all three tables. Its visibility follows `state.has_edits()`.
  - **Callback testability.** Tests can't easily synthesise Tabulator `TableEditEvent`s, so the page modules expose `_handle_claims_edit(state, row, column, value) -> str | None` (the error message or None), plus `_handle_exposures_edit` and `_handle_layer_edit`. The `on_edit` callbacks call these, and the tests do too.

- [ ] **Step 1: Write failing tests:**
  - `test_tables_appear_after_demo_load`: the page has tables named `"Claims data"` and `"Exposures data"` whose `.value` equals `claims_to_frame(...)`.
  - `test_valid_edit_updates_state`: through `_handle_claims_edit`, `state.claims` reflects the edit, `state.results_stale` is True and `len(state.edit_log) == 1`.
  - `test_rejected_edit_message`: a negative exposure limit returns a message containing `"limit cannot be negative"`, and `edit_log` stays empty.
  - `test_layer_edit_sets_original_layers`.
  - `test_revert_restores_original`.
- [ ] **Step 2:** Run `pytest tests/test_editable_pages.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat(app): editable data and layer tables with audit`.

### Task 7: Results page — stale guard, audited save, summary strip, Excel edit log

**Files:**
- Modify: `app/pages/results.py`
- Test: `tests/test_results_audit.py`

**Interfaces:**
- Consumes: Task 2 state, Task 3 `save_version(..., original=, edit_log=)`, and Task 4 `results_summary`.
- Produces:
  - **Run.** A successful Run sets `results_stale = False`. While stale, the status Alert shows the exact stale text from Global Constraints and Save refuses with that same text.
  - **Save.** Builds `original = ModelSnapshot(state.original_claims or claims, state.original_exposures or exposures, contract_metadata, state.original_layers or layers)` and passes `edit_log=state.edit_log`.
  - **Summary strip.** Above the tables, a `pn.Row` of `pn.indicators.Number` widgets: `"Total ceded incurred"` (the sum across layers), `"Mean loss ratio"` (format `"{value:.1%}"`) and `"Years"` (`f"{y0}–{y1}"` via a `pn.pane.Markdown`).
  - **Export.** When `state.edit_log` is non-empty, it adds an `"EditLog"` sheet via `pyre.io_excel._workbook.write_table`. The headers are the `EditRecord` field names.
  - **Testability.** It exposes `_save_current(state, label) -> int | str`, returning the new id or the refusal text, which the button callback and the tests both use.
  - **Run hook.** `build_results_page(state, on_save=None, on_run=None)` gains an `on_run: Optional[Callable[[], None]]` parameter, called after every successful Run. Task 9 uses it to rebuild the Diagnostics tab.

- [ ] **Step 1: Write failing tests:**
  - `test_save_blocked_when_stale`.
  - `test_save_persists_original_and_log`: `load_original` gives the pre-edit claim value, and `edit_log_for` gives 1 record.
  - `test_resave_inherits_original_and_log`: save v1 with 2 edits, load v1 into state, then make 1 more edit, run and save v2. Then `load_original(v2) == load_original(v1)` field-wise, the `edit_log_for(v2)` length is 3 in order, and `parent_id == v1`.
  - `test_export_has_editlog_sheet`: openpyxl sheetnames include `"EditLog"`.
- [ ] **Step 2:** Run `pytest tests/test_results_audit.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Point `DB_PATH` at a temp DB in the tests via `unittest.mock.patch("app.pages.results.DB_PATH", tmp)`.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat(app): audited saves, stale guard and results summary`.

### Task 8: Saved Models — edits column, log viewer, load restores audit state

**Files:**
- Modify: `app/pages/model_library.py`
- Test: `tests/test_model_library_audit.py`

**Interfaces:**
- Consumes: Task 3 (`load_original`, `edit_log_for`, `edit_counts`), Task 2 state.
- Produces:
  - **Catalog.** Gains an `"edits"` column from `edit_counts`.
  - **Log view.** Selecting a version fills a read-only `make_table` named `"Edit log"` from `edit_log_for`. Its columns are the `EditRecord` fields, with old/new values shown as their JSON text.
  - **Original vs edited.** An `"Original vs edited"` read-only table named `"Original vs edited"` shows, for each logged `(entity, record_key, field)`, the original value from `load_original` beside the current value from `load_version`.
  - **Load.** Load now also sets `state.original_claims`/`original_exposures`/`original_layers` from `load_original`, sets the frames from the loaded working copy, sets `state.edit_log` from `edit_log_for`, and sets `results_stale = False`. Cached results are shown as before.
  - **Testability.** It exposes `_load_into_state(state, version_id) -> None`.

- [ ] **Step 1: Write failing tests:**
  - `test_load_restores_original_and_log`.
  - `test_catalog_has_edits_column`: the value is 2 for a version saved with 2 edits.
  - `test_original_vs_edited_rows`: one row per logged field, with the correct original and current values.
- [ ] **Step 2:** Run `pytest tests/test_model_library_audit.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit:** `feat(app): saved-model edit log and original-vs-edited view`.

### Task 9: Diagnostics tab, dependency and docs

**Files:**
- Create: `app/pages/diagnostics.py`, `tests/test_diagnostics_page.py`
- Modify: `app/main.py` (a new tab, `"6. Diagnostics"`, that rebuilds when the editable tabs rebuild and after a run), `pyproject.toml` (`hvplot>=0.10` in the `panel` extra and the `panel` hatch env), `CLAUDE.md` (module map lines for `app/frames.py`, `app/audit.py`, `app/diagnostics.py`, `app/tables.py`, `app/pages/diagnostics.py`; the db row mentions `original_inputs_blob` and `pricing_edit_log`)

**Interfaces:**
- Consumes: Task 4 frames, `PALETTE`.
- Produces: `build_diagnostics_page(state) -> pn.Column`.
  - With no data, it shows a `pn.pane.Alert("Load data and run pricing to see diagnostics.", alert_type="info")`.
  - Otherwise it shows these hvPlot charts, each `responsive=True`, `height=320`, using `PALETTE`, with notes rendered as `pn.pane.Alert(..., alert_type="warning")`:
    - A triangle heatmap (`hvplot.heatmap(x="dev_period", y="origin_year", C="value")`), with a `pn.widgets.RadioButtonGroup(options=["incurred", "paid"])` toggle bound via `pn.bind`.
    - Average age-to-age factors as bars, with fitted curves overlaid as lines.
    - The IBNER pattern as a line.
    - Claims count and capped incurred by year as bars.
    - Exposures written vs earned as bars, from `state.results.exposures_by_year`.
    - Ceded incurred by layer and year as grouped bars.
    - Loss ratio by year per layer as lines.

- [ ] **Step 1: Write failing tests:**
  - `test_empty_state_alert`.
  - `test_demo_state_builds_all_charts`: demo data plus a run. The page contains ≥7 `pn.pane.HoloViews` objects, found by walking with `page.select(pn.pane.HoloViews)`.
  - `test_single_period_shows_note`.
- [ ] **Step 2:** Install with `.venv-dev/Scripts/python -m pip install "hvplot>=0.10"`, then run `pytest tests/test_diagnostics_page.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement, wire up the tab, and update `pyproject.toml` and `CLAUDE.md`.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass.
- [ ] **Step 5: Visual check.** Serve with `panel serve app/main.py --port 5077`, with `PYTHONPATH="src;."`. Load the demo data, run pricing, and screenshot the Diagnostics tab in light and dark mode. Confirm every chart renders with Freyja colours. Record the result in the report.
- [ ] **Step 6: Commit:** `feat(app): diagnostics tab with hvPlot charts`.
