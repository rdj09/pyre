# Workbench diagnostics, editable tables and an edit audit trail

## Context

The Panel workbench (`app/`) prices a treaty but gives the user no visual check of the data
or the results. There are no charts. Claims and exposures are never shown as tables,
only as counts. Every table that does exist is a read-only `pn.widgets.Tabulator`
(`disabled=True`). Rhys wants three things:

1. **Diagnostics and summary charts** in the app.
2. **Tabulator as the standard table everywhere**, editable wherever editing makes sense.
3. **Edits saved to the database without touching the original data.** The data as loaded is
   kept unchanged, the edited copy is saved alongside it, and every edit is recorded so it can
   be traced afterwards.

**Sequencing (Rhys's call): finish the Rust plan first.** That means resuming
`docs/superpowers/plans/2026-11-07-rust-core.md` at Task 10 and running it through Task 16.
This feature is then built on `feature/rust-core`, on top of Task 15's JSON save format
(`to_dict`/`from_dict`, `{"schema": 1, ...}`), so both the original and the edited copy are
stored as version-neutral JSON from the start.

Rhys skipped the design questions, so every design choice below marked **(my call)** is mine
to defend and his to overturn.

## Goals / non-goals

Goals
- A new **Diagnostics** tab with charts of data quality and development, and a summary strip
  of headline numbers on the Results tab.
- Claims, exposures and layers shown in editable Tabulators. Results, the saved-model catalog
  and compare tables stay read-only Tabulators.
- An immutable **original** copy and a **working (edited)** copy of the inputs for every saved
  version, plus a per-cell **edit log**. The log is visible in the app and copied with
  "Copy version".

Non-goals
- No user accounts or logins. The audit records the OS user name (`getpass.getuser()`)
  (my call).
- Editing results tables. Results are always recomputed, never hand-edited.
- Adding or deleting claim and exposure rows in v1. Only cell edits are supported (my call,
  to keep the audit trail simple). Layers keep their existing add-layer form.
- Simulation charts. `SimulationResults` exposes only summary numbers, not per-sim arrays.

Anti-goals
- An edit must never change the original data, in memory or in the DB.
- Any edit that would make a pyRE object invalid is rejected and reverted, with a message.
  Examples: a negative limit, or an exposure end date before its start.

## Design

### Charts (my call: hvPlot, built on the Bokeh the app already uses)
Add `hvplot>=0.10` (which brings in holoviews) to the `panel` extra in `pyproject.toml`.
Core `dependencies = []` is untouched.

New pure-Python module `app/diagnostics.py` (no `import panel`, unit-testable). It builds
DataFrames from pyRE objects:
- `claims_to_frame(claims)` and `exposures_to_frame(exposures)` produce the long format
  `parse_claims_csv` reads. They feed the editable tables too. No such function exists today.
- `triangle_frames(claims, value_type)` uses `Triangle.from_claims` and returns the cumulative
  triangle, age-to-age factors, simple and volume average factors, and the latest diagonal.
- `curve_fit_frame(triangle)` runs `Triangle.fit_curve` for each `CurveType`, returning fitted
  vs observed factors and `r_squared`. A fit that raises (e.g. too few factors) becomes a
  "not enough data" note, not a crash.
- `ibner_frame(triangle)` uses `IBNERPatternExtractor.get_IBNER_pattern`.
- `claims_summary(claims)` gives count and total capped incurred by modelling year, the top 10
  claims by incurred, and status counts.
- `results_summary(results: PricingResults)` returns the headline numbers: total ceded
  incurred per layer, the mean loss ratio, and the year range.

New page `app/pages/diagnostics.py` (a "Diagnostics" tab) with hvPlot charts:
- An incurred/paid triangle heatmap, with an incurred/paid toggle.
- Average age-to-age factors (bars), with the fitted curves overlaid as lines.
- The IBNER pattern (line).
- Claim count and incurred by year (bars).
- Exposures written vs earned by year (bars).
- Ceded incurred by layer and year (grouped bars).
- Loss ratio by year per layer (lines).

Charts redraw when `state.claims`, `state.exposures` or `state.results` change. Empty state
shows an "Load data / run pricing first" Alert. Colours come from the Freyja palette already
in `app/theme.py` / `app/assets/freyja.css`.

### Tabulator as the default (my call on which columns are editable)
One helper, `app/tables.py::make_table(df, *, name, editable: set[str] = frozenset(), formatters=None)`,
returns a configured `pn.widgets.Tabulator` with the existing options: `show_index=False`,
Bokeh `NumberFormatter`s, pagination, header filters. Columns not in `editable` are locked
through `editors={col: None}`. All six existing tables switch to it.

| Table | Page | Editable columns |
|---|---|---|
| Claims (long format) | `data_loading.py` (new table) | `paid`, `incurred`, `loss_date`, `report_date`, `policy_inception_date`, `contract_limit`, `contract_deductible`, `claim_in_xs_of_deductible`, `line_of_business`, `status`. Not `claim_id`, `currency` or `development_month`, which are keys. |
| Exposures | `data_loading.py` (new table) | `exposure_value`, `attachment_point`, `limit`, `exposure_period_start`, `exposure_period_end`, `exposure_type`, `line_of_business`. Not `exposure_id` or `currency`. |
| Layers | `contract_config.py` | Every field except `layer_id`. |
| Results, catalog, compare | `results.py`, `model_library.py`, `compare.py` | none (read-only) |

An edit triggers the table's `on_edit` callback, which:
1. Applies the edit to the **working** copy only, rebuilding the affected `Claim`, `Exposure` or
   `RILayer` through `service.parse_*` / `build_layer`. Rebuilding runs pyRE's validation.
2. On a validation error, puts the old value back in the cell and shows the error in an Alert.
3. On success, appends an `EditRecord` to `state.edit_log` and highlights edited cells (Tabulator
   `style`). It also marks `state.results` stale: the Results tab shows "inputs changed — re-run",
   and Save is blocked until the user runs again (my call).
4. A **Revert all edits** button resets the working copy to the original and clears the log.

### State
`app/state.py::WorkbenchState` gains:
- `original_claims` and `original_exposures`: set once when data is loaded and never mutated.
  The original layers are taken when a version is first saved.
- `edit_log: list[EditRecord]`.
- `results_stale: bool`.

`EditRecord(entity: Literal["claims","exposures","layers"], record_key: str, field: str, old_value: Any, new_value: Any, edited_at: str (ISO UTC), edited_by: str)`.
The `record_key` is `claim_id|development_month`, `exposure_id`, or `layer_id`.

### Database (`app/db.py`, after Rust Task 15)
- `pricing_versions` gains **`original_inputs_blob`** (nullable BLOB holding the JSON snapshot of the
  data as first loaded). `inputs_blob` stays the working (edited) inputs that pricing used.
  `init_db` adds the column with `ALTER TABLE ... ADD COLUMN` if it is missing, so existing DBs
  upgrade in place.
- New table **`pricing_edit_log`**:
  - Columns: `id` PK, `version_id` (FK, `ON DELETE CASCADE`), `seq`, `entity`, `record_key`,
    `field`, `old_value` (JSON text), `new_value` (JSON text), `edited_at`, `edited_by`.
  - Rows are insert-only: no update or delete path exists apart from the version cascade.
- `save_version(path, snapshot, label, parent_id=None, is_final=False, *, original: ModelSnapshot | None = None, edit_log: list[EditRecord] = [])`:
  - Writes both blobs and the log in one transaction.
  - When `original` is `None`, there were no edits, and `original_inputs_blob = inputs_blob`.
- `load_version` → `(snapshot, original_snapshot, edit_log, by_layer_year, exposures_by_year)`.
  Every caller gets updated (`model_library.py`, `compare.py`, `results.py`, tests).
- Saving after editing a *loaded* version keeps the lineage. It creates a new version with
  `parent_id` set to the loaded version, carries the loaded version's original blob forward,
  and stores the cumulative log (inherited rows first, then new ones). Original data is never
  overwritten, because every save is an INSERT, as today.
- `copy_version` copies `original_inputs_blob` and the log rows.
- `diff_versions` is unchanged, plus a new `edit_log_for(path, version_id)` for display.

### Audit visibility
- The Saved Models tab gets an **"Edits"** column showing how many edits each version has.
  Selecting a version shows its edit log in a read-only Tabulator, with an "original vs edited"
  view.
- The Excel export (`results.py`, which uses `pyre.io_excel`) adds an "Edit log" sheet when the
  log isn't empty. It is written with openpyxl inside the app's export code, so no `pyre.io_excel`
  API changes.

## Files
- New: `app/diagnostics.py`, `app/tables.py`, `app/pages/diagnostics.py`,
  `tests/test_diagnostics.py`, `tests/test_tables.py`, `tests/test_edit_audit.py`
- Modified:
  - Pages: `app/main.py` (Diagnostics tab), `app/pages/data_loading.py`,
    `app/pages/contract_config.py`, `app/pages/results.py`, `app/pages/model_library.py`,
    `app/pages/compare.py`
  - Core app modules: `app/state.py`, `app/db.py`, `app/service.py` (row-level rebuild helpers)
  - Packaging and tests: `pyproject.toml` (the `panel` extra), `tests/test_db.py`,
    `tests/test_pages_state_seeding.py`
  - Docs: `CLAUDE.md` (module map lines for the new files)
- Reuse: `service.parse_claims_csv`/`parse_exposures_csv`/`build_layer` (rebuilding plus
  validation), `Triangle`/`IBNERPatternExtractor`/`CurveType` (`src/pyre/claims/triangles.py`),
  `summarize_by_layer_year` (`experience_preparer.py:295`), and the existing Tabulator formatter
  dicts in `results.py:32-53`. Page tests use the same widget-walking pattern as
  `tests/test_pages_state_seeding.py`.

## Process
After approval, resume the Rust plan at Task 10 and finish it through Task 16, with the final
review. Then commit this as `docs/superpowers/specs/2026-11-07-workbench-diagnostics-audit-design.md`,
write its task plan with superpowers:writing-plans, and execute it with subagent-driven
development on `feature/rust-core`.

## Verification
- Unit tests (no server):
  - `diagnostics.py` frames run on the demo CSVs.
  - `claims_to_frame` → `parse_claims_csv` round-trips to an identical result.
  - A rejected edit is reverted and leaves no log entry.
  - The original stays byte-identical after edits.
  - `save_version`/`load_version`/`copy_version` keep both blobs and the log.
  - An old DB without the new column upgrades on `init_db`.
- Full `pytest -q` green. No new mypy/ruff errors (Ruling 9 baseline).
- Manual smoke test via `python run_app.py`:
  - Load the demo data, then edit one claim's incurred and one layer's limit. Edited cells are
    highlighted and results are marked stale.
  - Re-run, then save. The Saved Models tab shows 2 edits, and the edit log and original vs
    edited view are correct.
  - Load that version, edit again, then save. The new version has a parent and an inherited
    log of 3 edits.
  - Copy the version, then export to Excel. The file has an Edit log sheet.
  - The Diagnostics tab renders every chart on the demo data, in light and dark mode.
- Use panel-live-server screenshots to check that the charts render before handing over.
