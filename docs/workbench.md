# Treaty Pricing Workbench

A [Panel](https://panel.holoviz.org/) (HoloViz) dashboard, bundled at the top
level of the repository in `app/` — kept **outside** `src/pyre/` so the core
package stays dependency-free. It lets you configure a reinsurance
contract/layer, load claims and exposures data, run `pyre`'s experience
rating calculation, and view ceded-loss results by layer and modelling year.

v1 scope is deliberately narrow: a single-contract pricing workbench, not a
general data explorer or rate-monitoring dashboard.

## Install and run

```bash
pip install -e ".[panel]"       # installs panel>=1.4, pandas>=2.0
hatch run panel:serve           # panel serve app/main.py --static-dirs assets=app/assets --show --autoreload
# or, without Hatch:
python run_app.py
```

The app serves branding assets (fonts, wordmark, favicon) from `app/assets/`
at `./assets`. `run_app.py` passes this to `pn.serve()` directly; the
`panel:serve` Hatch script passes `--static-dirs` and also sets
`PYTHONPATH=.` — without it, `panel serve app/main.py` puts `app/` itself on
`sys.path` instead of the repo root, and `from app.pages import ...` fails
with `ModuleNotFoundError: No module named 'app'`. Running `panel serve` by
hand needs the same: `PYTHONPATH=. panel serve app/main.py --static-dirs assets=app/assets`.

## Desktop app

The same workbench in its own window, served from inside the app on `127.0.0.1`:

```bash
pip install -e ".[panel,excel,curve-fitting,desktop]"   # desktop = pywebview
python -m desktop                       # window titled "Freyja Pricing Workbench"
python -m desktop --project "~/Documents/Freyja Projects/Acme XoL 2027.freyja"
python -m desktop --browser --port 8765 # default browser instead, on a fixed port
```

- **Window, or browser.** `desktop/launcher.py` starts the Panel server on a background
  thread (a free port unless `--port`), waits until it answers, then opens a pywebview
  window. Without pywebview, a GUI toolkit (WebView2 via pythonnet on Windows, Cocoa on
  macOS, GTK/Qt on Linux) or a display it opens the default browser instead; the app then
  stops once its last tab has been closed for about half a minute, or on Ctrl+C.
- **Projects.** `--project PATH` opens that project (it becomes the most recently used
  one, which the workbench opens at start). It is refused if another Freyja window on
  this computer has the project open (its `project.lock` names a live process). Closing
  the window stops the server, which ends the session, closes the project and removes
  `project.lock`.
- **Offline.** Every script, stylesheet and font the page loads — BokehJS, Panel,
  Bootstrap, Font Awesome, Tabulator, the hvPlot/Bokeh charts, Montserrat — is served by
  the app itself; nothing comes from a CDN, so the app works with no network.
  `app/theme.py:use_local_resources()` (called by `app/main.py`) pins Bokeh's resource
  mode to `server` as a user-set value, which outranks `BOKEH_RESOURCES=cdn` or a Bokeh
  config file; in that mode Panel serves its bundled copies of every extension under
  `static/`. `tests/test_offline.py` starts the app (a demo project open, so charts and
  tables are on the page) with outbound network blocked, fetches the page, everything its
  HTML and Bokeh document reference and everything those stylesheets reference, and fails
  on any URL outside `127.0.0.1`/`localhost` or any CDN load in a script. Panel widgets
  with a named icon (`icon="..."`) would load the Tabler icon font from a CDN: use an SVG
  icon instead (the test checks).
- **Packaging.** `desktop/freyja.spec` (PyInstaller, one folder) and
  `desktop/build_windows.ps1` build `dist\Freyja\Freyja.exe` on a Windows machine; see
  `desktop/README.md`. The packaged app keeps the legacy database in
  `~/.freyja/workbench.db` (`FREYJA_LEGACY_DB` overrides it) and its log in
  `~/.freyja/logs/desktop.log`, never in its install folder.

## Layout

| Path | Purpose |
|---|---|
| `app/service.py` | Pure-Python core (no `import panel`) — CSV parsing into `Claims`/`Exposures`, form-dict → `RIContractMetadata`/`RILayer`, `run_pricing()` → `PricingResults` (pandas DataFrames). Unit-tested in `tests/test_app_service.py` without a running server. |
| `app/state.py` | Panel-free shared state (`WorkbenchState`): inputs, results, rating-model settings/outputs, frozen charts, view settings and notes; with a project open (`state.project`) these are derived from the project. |
| `app/project/` | Panel-free project storage — `store.py` (`project.db`), `events.py` (pure replay, undo/redo), `session.py` (validated commands), `bundle.py` (version folders, export/import), `migrate.py` (legacy DB import), `recent.py`, CLI `python -m app.project`. See [Project file format](project_format.md). |
| `app/models_service.py` | Panel-free runners for every rating model (experience, burn cost, frequency/severity, exposure, aggregate) — `run_model(key, settings, model_data)`. |
| `app/chart_cache.py` | Panel-free chart registry and `ChartBundle` (every chart's dataset), its DB encoding and recompute diff. |
| `app/notes.py`, `app/persistence.py` | Panel-free note sections/records, and save/load/refresh/recompute of model runs, charts, views and notes. |
| `app/db.py` | Legacy SQLite versioning (`data/workbench.db`, used when no project is open): inputs, results, edit log, model runs, frozen chart data, view state and insert-only notes per version. |
| `app/pages/` | Panel UI: data loading, contract, results, saved models, compare, `diagnostics.py` + `charts.py`, `models.py` (rating models tab), `notes.py` (notes editor), `project.py` (project bar: picker, Undo/Redo), `changes.py` (Changes tab). |
| `app/main.py` | Entrypoint (`panel serve app/main.py`). Not named `app.py` — Bokeh's script loader would otherwise register the running script as a module named `app`, shadowing the `app` package. |
| `app/theme.py` | Freyja Consulting branding (Panel-only — colours, type, header/footer, favicon). See "Branding" below. |
| `app/assets/` | Brand assets: `brand/` (wordmark + favicon SVGs), `fonts/` (self-hosted Montserrat woff2 + licence), `freyja.css` (component stylesheet), `freyja-page.css` (document-level stylesheet). |
| `desktop/` | Desktop shell (see "Desktop app" above): `launcher.py` (`python -m desktop`), `freyja.spec` + `build_windows.ps1` (Windows build), `README.md`. |
| `scripts/build_brand_assets.py` | Regenerates everything under `app/assets/` — run via `hatch run brand:build`. |
| `examples/panel_demo/` | Bundled demo CSVs loaded by the "Load demo data" button. |

## Branding

The workbench is styled to the Freyja Consulting brand — pyRE is the product,
Freyja is the endorser (header "Maintained by", footer legal line). All
colours come from the CSS custom properties defined once in
`app/assets/freyja.css`; don't introduce colours outside that file. The
wordmark and favicon are SVGs with text already converted to outlines, so
they render correctly even without Montserrat installed.

To rebuild the brand assets (e.g. after a brand-guide change):

```bash
hatch run brand:build
# or, without Hatch:
pip install fonttools brotli uharfbuzz
python scripts/build_brand_assets.py
```

This downloads Montserrat (SIL OFL 1.1) once into `.cache/montserrat/`
(gitignored) and regenerates the SVGs and woff2 subsets under
`app/assets/`. The SVG output is deterministic — rerunning the build should
produce no `git diff` for `app/assets/brand/*.svg`.

## Walkthrough

0. **Project** — the bar above the tabs shows the open project with **Undo** and
   **Redo**. Under **Projects**: create a new project, open one by folder, reopen a recent
   one, or import a legacy `data/workbench.db`. The last project reopens on start. See
   [Projects, changes and undo](#projects-changes-and-undo).
1. **Load data** — upload a claims CSV and an exposures CSV, or click
   "Load demo data" to use the bundled `examples/panel_demo/` files.
2. **Configure contract** — fill in contract metadata (cedent, trigger
   basis, indexation, dates) and add one or more layers. The layer-type
   selector intentionally **excludes `SURPLUS_SHARE`** — `loss_to_layer_fn`
   raises `NotImplementedError` for it (no `sum_insured` concept modelled
   yet; see [Treaty: layer loss-to-layer formulas](treaty.md#layer-loss-to-layer-formulas)).
3. **Run pricing** — runs `ExperienceModelData` under the hood and shows
   ceded paid/incurred, claim counts, earned premium, and loss ratio per
   layer and modelling year.
4. **Saved Models** — save a version, then Load / Copy / Delete / Mark final. With a
   project open, Load restores the version (undoable) and versions are never deleted.
5. **Compare** — diff two versions: inputs, results, rating-model headline
   figures and which notes changed.
6. **Diagnostics** — four groups of charts (claims, development &
   projection, layer & pricing, fits & simulation), each with its own notes.
7. **Rating models** — burn cost, frequency/severity, exposure rating and the
   aggregate simulation: set the assumptions, run, and review the headline
   figures, charts and tables. The simulation uses a stored random seed, so
   a saved run can be reproduced exactly.
    - **Burn cost** takes annual claim and exposure trend rates and a base
      year (0 = the latest year); each past year is inflated by
      `(1 + rate) ** (base - year)` and the factors are shown per year.
    - **Exposure rating** shows the implied increased limits factors
      (curve value relative to a base position). With *Parameter source* set
      to *fitted*, the selected curve type is fitted to the claims' empirical
      exposure curve (`E[min(X, p·MPL)] / E[min(X, MPL)]`, MPL defaulting to
      the largest claim) — this needs the `curve-fitting` extra; without it
      the manual parameters are used and a note says so.
8. **Changes** — every recorded change with its original, before and after values and
   status; select one to see its cell's full history, **Revert selected** or **Revert all**.

!!! note "What this calculation does (and doesn't) do"
    The workbench applies each layer's loss-to-layer function to trended
    claims and aggregates by modelling year — the same calculation
    documented in [Models: `ExperienceModelData`](models.md#experiencemodeldata-the-central-entry-point).
    It does **not** apply development factors, IBNER, or non-trivial trend
    factors (the Rating models tab's burn cost does) — `run_pricing()` builds `ExperienceModelData` with its
    default trend factors (all `1.0`), so burn costs are undeveloped,
    un-trended ceded losses over earned exposure. This also sidesteps the
    known `Trending.calculate_trend_factor` direction bug (see
    [Models: Trending](models.md#trending)), which only affects non-default
    trend factors.

## Projects, changes and undo

A **project** is a folder you own (`<name>.freyja/`, by default under
`~/Documents/Freyja Projects/`) whose `project.db` is the source of truth; its format is
documented in [Project file format](project_format.md). With a project open:

- **Originals are kept.** Loaded claims, exposures, the first saved contract and the
  configured layers are stored unchanged; every edit is an event on top of them.
- **Every change is saved first.** A cell edit, CSV/demo load, added or removed layer,
  contract save, model-setting change (on Run) or note is validated, committed to
  `project.db`, and only then shown. Closing or killing the app loses nothing; there is no
  "save" for edits.
- **Calculations use current data** = originals + active edits; the originals stay
  available for comparison. Edited cells are highlighted.
- **Undo / Redo** work like a text editor across everything above. **Revert selected**
  (Changes tab) sets cells back to their originals; **Revert all edits** deactivates every
  edit. Both are new changes, so Undo brings the edits back. Nothing is ever deleted.
- **Save Version** checkpoints the current state with its results and notes and writes a
  readable folder `versions/NNNN-label/` (inputs, originals, edits, settings, results,
  notes, manifest with sha256s). **Load** restores a version as a new change.
- While no layer has been edited (and no version saved or restored) adding or removing a
  layer is still *setup* and changes the layers original, as without a project.
- `python -m app.project export <project> <folder>` writes the whole project as plain
  JSON files and `python -m app.project import <folder> <new project>` rebuilds it exactly.

**Compare** diffs two versions of the open project. Without a project the workbench works
as before: edits live in memory and versions go to the legacy `data/workbench.db` (the
saved-charts tools below — Refresh from database, Recompute — work on legacy versions only).

## Notes & saved charts

Every rating model and diagnostics group has a Markdown **notes** editor
(Write / Preview) for commentary on key choices. Notes are commentary, not
inputs: editing one never marks results stale. They are saved with
**Save Version**, or onto the loaded version with **Save notes to version**
(each save is a new revision; earlier revisions stay viewable). Raw HTML in
notes is shown as text.

**Save Version** also stores each model's settings and outputs, the full
dataset behind every chart, and the chart widget settings (paid vs incurred,
bins, layer filter, open groups). Loading a version draws those **saved
charts** exactly as they were, labelled "Saved charts from version #N".
Changing an input or re-running a model switches back to live charts.

- **Refresh from database** reloads the version's charts, view settings,
  model runs and notes (it asks first if there are unsaved note edits).
- **Recompute from saved inputs** re-runs the version's saved model settings
  on its stored inputs and lists any charts that would change; nothing is
  written until you click **Update saved charts**.

## CSV formats

Both CSVs are long/row-per-datapoint format, matching `app/service.py`'s
`CLAIMS_REQUIRED_COLUMNS` / `EXPOSURES_REQUIRED_COLUMNS`.

**Claims** — one row per claim per development valuation, grouped by `claim_id`:

| Column | Notes |
|---|---|
| `claim_id` | Groups rows into one `Claim`'s development history. |
| `currency` | |
| `contract_limit` | **Required and must be > 0** — `ClaimsMetaData.contract_limit` defaults to `0.0`, which silently caps every ceded amount to zero. `parse_claims_csv` raises `ValueError` if missing or `<= 0`. |
| `loss_date` | ISO date; determines the claim's modelling (accident) year. |
| `development_month` | |
| `cumulative_paid`, `cumulative_incurred` | |

**Exposures** — one row per exposure:

| Column | Notes |
|---|---|
| `exposure_id`, `exposure_name` | |
| `exposure_period_start`, `exposure_period_end` | ISO dates. |
| `currency` | |
| `exposure_value` | |

## Demo data

`examples/panel_demo/claims_demo.csv` and `exposures_demo.csv` contain three
claims across 2022/2023 and a 200k xs 100k XOL layer, chosen to show three
cases: a claim within the layer, one that never reaches it, and one that
exhausts the limit. Expected results (also asserted by
`tests/test_app_service.py::TestRunPricing::test_run_pricing_matches_expected_ceded_loss`):

| Modelling year | Ceded paid | Ceded incurred | Loss ratio |
|---|---|---|---|
| 2022 | 0 | 150,000 | 15.0% |
| 2023 | 50,000 | 200,000 | 16.7% |

See `examples/panel_demo/README.md` for the full per-claim breakdown.
