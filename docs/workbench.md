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

## The new workbench

The desktop app opens the redesigned workbench: a front end in `ui/` (React and
TypeScript, built into `app/static/`) over a local JSON API (`app/api/`). It keeps the
Freyja brand and replaces the numbered tabs with one window:

- a Navy **top bar**: project switcher, "Working copy" or the version it is based on, the
  number of edits in effect, Undo and Redo (they name the change), the calculation status
  and search (**Ctrl+K**: screens, actions, claims and exposures);
- a **rail** grouped Overview, Inputs, Analysis and Review, with edit counts and a dot on
  a model that is updating;
- a **pricing summary** above every screen: each layer's ceded incurred, loss ratio,
  burn cost, exposure rating cost, simulated loss cost, required premium and rate on
  line, each marked while it is updating;
- a **side panel** with two tabs: **Notes** (this screen's note section, in Markdown,
  saved as you type, kept with every version and in the report) and **History** (the
  selected cell or field: its current and original value, every change to it, Revert);
- a **status bar**: saved to the project, offline, pyRE version.

### Screens

- **Start**: recent projects, a new project, open a folder, the demo project. A new
  project can **start from a previous one**: pick it (or **Start a new project from…**
  on a recent project), take its working copy or one of its saved versions, and choose
  what to carry over: the contract and layers, model settings, claims, exposures and
  notes. Ticking **Move the contract on a year** moves the inception and expiry (and the
  year in the contract ID) on by a year; the name is suggested the same way
  ("Acme XoL 2026" becomes "Acme XoL 2027"). The previous project is only read, never
  changed or locked, so it can stay open elsewhere; the new project's changes say where
  each part came from.
- **Import data**: claims or exposures from a .csv or .xlsx file (up to 50 MB), from
  the Claims or Exposures screen, the Overview's data health, or search. Choose the
  sheet and the row the column names are on; each field is matched to a column by its
  name (the workbench's own names first, then common alternatives such as "Incurred" or
  "Sum insured"), and every match can be changed, with the column's first values beside
  it. Say how dates (day or month first) and numbers (1,234.5 or 1.234,5) are written.
  The file is checked as you match: each problem names its file row, column and field
  (a number or date that cannot be read, a required field left empty, a month repeated
  for a claim, a limit of 0, an exposure ending before it starts) and warnings flag what
  may be wrong (paid above incurred, a claim whose limit differs between rows, several
  currencies). **Nothing is saved until the check finds no problems**; then Load
  replaces the project's claims or exposures as one change, and Undo takes it back.
- **Overview**: the contract, the layer tower drawn to scale with each layer's figures,
  data health and recent changes.
- **Claims** and **Exposures**: a fast editable grid. Edited cells carry a gold tint
  *and* a corner marker; hovering shows the original and who changed it. Claims show one
  row per claim with expandable development, or one row per development point, and a
  **Charts** view (incurred and paid triangles, claims by year, the largest claims, paid
  against incurred, status). **Ctrl+V** pastes a block copied from Excel at the selected
  cell: it is checked whole (refused whole, with the first problem named, if any cell
  cannot be read or edited) and saved as **one** change, so one Undo takes it back.
- **Contract and layers**: every field edits in place and saves on Enter or on leaving
  it, as one undoable change, with the edit marker and Revert. A layer shows only the
  terms its type uses (a quota share has a cession and no attachment; a surplus share a
  retained line, surplus limit and sum insured; a stop loss its annual attachment and
  limit) and says which it ignores. The number of reinstatements and their rates save
  together as one change. Values the engine would accept but that cannot be right (a
  negative limit, a line above 100%) are refused under the field; the screen warns about
  an excess-of-loss limit of 0 (it cedes nothing), a surplus share without a sum
  insured, and gaps or overlaps in the tower. Add a layer (it starts on top of the
  highest), remove one, restore a removed one; all undoable.
- **Experience**, **Burn cost**, **Frequency and severity**, **Exposure rating** and
  **Simulation**: each model's settings in plain terms (with units, help, and why a
  setting does not apply), its headline figures, the run's notes, its output tables and
  its charts. A setting saves on its own as an undoable change and the model
  recalculates; a setting that differs from its default is marked, with Reset. The burn
  cost's **per-year table** sets each year's method, a priori, weight, manual factor and
  whether it is in the Cape Cod ELR and the weighted burn cost, beside the year's
  results. While a model updates, its last results stay on screen, dimmed; the
  simulation shows its progress and running estimates.
- **Changes**: every change, newest first, in words.
- **Versions**: save the working copy under a name (optionally final) at once; a model
  still simulating is filled in when it finishes. Each saved version shows its headline
  figures, what it was based on and its edits; Restore it (undoable), Copy it, Compare
  it with the working copy, or mark it final. Nothing is ever deleted.
- **Compare**: any two of the data as loaded, the working copy and the saved versions:
  every model's headline figures with the change, the data, the contract and layer
  terms, ceded incurred by layer and year, and which notes differ.
- **Report**: the pricing report as it downloads, as HTML or Excel. While the simulation
  runs it holds the years simulated so far and says it is provisional.

Every chart has a table view, a legend when it has two or more series or a reference
line (a reference line is named in the legend with its value), and a readout on hover
that keyboard focus also opens. Chart colours come from a palette checked for
colour-vision separation in both themes (`CHART_PALETTE` in `app/brand_tokens.py`).

**Laptop screens.** The workbench is built for 1366×768 and up, and checked there
with the side panel shut and open (`TestLaptopScreen` in `tests/test_ui_e2e.py`): no
screen scrolls sideways and no label or figure is cut. From 1280px wide the side panel
takes its own column beside the page; with it open, screens with a settings column
(the models, the contract editor, import, compare, versions) stack, results first.
Below 1280px the panel opens over the page.

Keyboard: arrows, Enter or F2 to edit, Tab, Esc in the grid and in every field (Esc never
saves); Ctrl+Z / Ctrl+Shift+Z to undo and redo; F9 to recalculate; Ctrl+1 to Ctrl+9 for
the screens in the rail's order up to Simulation, Ctrl+0 for Changes; **?** lists them
all. Light, dark or system theme, amounts in full, thousands or millions, and
comfortable or compact rows are in the display menu.

How it is served: `python -m desktop` starts one server on `127.0.0.1` with the new
front end at `/`, its API at `/api/...` and the classic Panel workbench at `/classic`,
all over one shared `WorkbenchState`; the classic workbench stays one link away at the
foot of the rail. `python -m desktop --classic` serves the classic workbench alone, as
before. The API answers only requests addressed to this machine, every command needs
the `X-Freyja` header and a JSON body, and the report preview runs sandboxed with a
content security policy that lets nothing in it run or load. Developing the front end is
described in `ui/README.md`; the built bundle is committed, so Node.js is only needed to
change it.

## Desktop app

The same workbench in its own window, served from inside the app on `127.0.0.1`:

```bash
pip install -e ".[panel,excel,curve-fitting,desktop]"   # desktop = pywebview
python -m desktop                       # window titled "Freyja Pricing Workbench"
python -m desktop --project "~/Documents/Freyja Projects/Acme XoL 2027.freyja"
python -m desktop --browser --port 8765 # default browser instead, on a fixed port
python -m desktop --project PATH --force  # open it even though another computer has it open
```

- **Window, or browser.** `desktop/launcher.py` starts the Panel server on a background
  thread (a free port unless `--port`), waits until it answers, then opens a pywebview
  window. Without pywebview, a GUI toolkit (WebView2 via pythonnet on Windows, Cocoa on
  macOS, GTK/Qt on Linux) or a display it opens the default browser instead; the app then
  stops once its last tab has been closed for about half a minute, or on Ctrl+C.
- **Projects.** `--project PATH` opens that project (it becomes the most recently used
  one, which the workbench opens at start). It is refused if another Freyja window on
  this computer has the project open (its `project.lock` names a live process), and also
  if the lock names another computer (see [opening a project open
  elsewhere](#a-project-open-on-another-computer)) unless you add `--force`. Closing
  the window stops the server, which ends the session, closes the project and removes
  `project.lock`, and then stops the background simulation process.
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
- **Install and uninstall (Windows).** `desktop/build_and_install.cmd` builds and installs;
  `desktop/install.cmd` installs an existing build. `desktop/install_windows.ps1` installs
  per user, no administrator rights: the app in `%LOCALAPPDATA%\Programs\Freyja`, a Freyja
  shortcut on the Desktop and in the Start menu, the uninstaller beside the app, and an
  entry in Settings > Apps. Uninstall from Settings > Apps, `Uninstall Freyja.cmd` in the
  app folder, or `desktop/uninstall.cmd`; it removes the app, its shortcuts and its
  Settings entry, never projects or the legacy database (`-RemoveSettings` also removes
  `~/.freyja`'s recent list, window storage and logs; `-DryRun` only lists). See
  `desktop/README.md`.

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
| `desktop/` | Desktop shell (see "Desktop app" above): `launcher.py` (`python -m desktop`), `freyja.spec` + `build_windows.ps1` (Windows build), `install_windows.ps1` / `uninstall_windows.ps1` (+ `.cmd` launchers), `freyja.ico`, `README.md`. |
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
3. **Run pricing** — the results, always current (see
   [Reactivity](#reactivity-results-are-always-current)): ceded paid/incurred, claim
   counts, earned premium and loss ratio per layer and modelling year, the simulated
   pricing per layer (loss cost, capital, required premium, reinstatement premium
   factor) and the **As original vs current** panel. **Recalculate now** forces a full
   refresh; with a legacy version loaded, **Recalculate saved version** re-derives that
   version's stored results from its stored inputs. **Export report (HTML / Excel)**
   downloads the [pricing report](#pricing-report).
4. **Saved Models** — save a version, then Load / Copy / Delete / Mark final. With a
   project open, Load restores the version (undoable) and versions are never deleted.
5. **Compare** — diff two versions: inputs, results, rating-model headline
   figures and which notes changed.
6. **Diagnostics** — four groups of charts (claims, development &
   projection, layer & pricing, fits & simulation), each with its own notes.
7. **Rating models** — burn cost, frequency/severity, exposure rating and the
   aggregate simulation: set the assumptions, click **Run** to apply them, and review
   the headline figures, charts and tables. Every model is kept current as inputs
   change. The simulation uses a stored random seed, so a saved run can be reproduced
   exactly.
    - **Burn cost** takes annual claim and exposure trend rates and a base
      year (0 = the latest year); each past year is inflated by
      `(1 + rate) ** (base - year)` and the factors are shown per year. This trend
      is the **pricing trend**: by layer-year results, burn cost, the fits and the
      simulation all use the trended claims and exposures (the triangles and
      development pattern use the untrended claims). The default 0 leaves them
      un-trended. The layer's annual terms (aggregate deductible, capacity, stop
      loss) are applied to each year's reported loss *before* development: the
      by-year table shows `latest_incurred` (for a stop loss, the ground-up total)
      and `latest_incurred_after_terms`, the amount developed into `ultimate` — so a
      developed year can exceed the aggregate limit
      ([Models: burn cost](models.md#burn-cost)).
    - **Per-year method and a-priori** — a per-year cell showing the page-level
      **Method** or **A priori** follows it: change the dropdown or the input and those
      cells change at once, so the table always shows what **Run** will use. A cell you
      set to a different value is a per-year override and keeps it when the page-level
      setting changes; setting it back to the page-level value makes it follow again.
    - **Choosing the years** — the burn cost's per-year table has two tick columns, two
      independent selections; every year is ticked by default, and so is a year that
      arrives with new data. Untick, then **Run burn cost**: the line above the table shows
      the resulting Cape Cod ELR and each selection's years (so do the notes).
        - **In Cape Cod ELR**: the years the Cape Cod ELR is estimated from
          (`ELR = Σ C / Σ P / LDF` over the ticked years). Every year whose method is
          (generalised) Cape Cod is still projected with that ELR, ticked or not.
        - **In weighted burn cost**: the years averaged into the weighted burn cost
          (`Σ weight × burn cost / Σ weight` over the ticked years). An unticked year counts
          for nothing whatever its weight; a weight still scales a ticked year.
        - Changing one selection never moves the other: the Cape Cod ticks change the ELR
          and the Cape Cod years' burn costs (and so the weighted figure), never which years
          are averaged or their weights; the weighted ticks change only the weighted burn
          cost.
        - The by-year output shows `in_cape_cod_elr`, `in_weighted_burn_cost` and
          `cape_cod_elr` (the ELR each Cape Cod year is projected with), the headline
          `cape_cod_elr`. Unticking every year with exposure and claims from the ELR leaves
          the Cape Cod years without a burn cost, and a note asks for one.
        - The choices are stored as `cape_cod_excluded_years` / `weighted_excluded_years`
          (the unticked years; a year no longer in the data is kept, so reloading data does
          not lose it). With a project open each change is a setting change in **Changes**,
          undoable. The pricing report's burn-cost table and the workbook's
          `BurnCostByYear` sheet show both selections and the ELR.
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
    The by layer-year results do **not** apply development factors or IBNER (the
    Rating models tab's burn cost and fits do). They are trended only by the
    burn-cost trend rates, which default to 0 (factors of `1.0`): un-trended ceded
    losses over earned exposure.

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
  notes, reports, manifests with sha256s) — at once, even while the simulation runs (its
  results follow). **Load** restores a version as a new change.
- While no layer has been edited (and no version saved or restored) adding or removing a
  layer is still *setup* and changes the layers original, as without a project.
- `python -m app.project export <project> <folder>` writes the whole project as plain
  JSON files and `python -m app.project import <folder> <new project>` rebuilds it exactly.

### A project open on another computer

While a project is open its folder holds `project.lock` (process, computer, user and when it
was opened). If the lock names **another computer** — the project sits on a shared drive and
a colleague has it open, or that computer crashed — Freyja cannot check whether the other
copy is still running, so it does not open the project: the project bar says who has it
open, on which computer and since when, e.g. *"Acme.freyja is open on laptop-7 (by carol,
since 2026-11-17 08:05 UTC) …"*. Close it there first, or click **Open anyway** to take the
lock over (the workbench then warns that changes from two computers at once can conflict).
The same choice is `force=True` in `ProjectStore.open` / `ProjectSession.open`, `--force`
on `python -m app.project info|export` and on `python -m desktop --project PATH`. A lock of
this computer works as before: a project open in another live Freyja window warns (and the
desktop launcher refuses a second window), and the lock of a process that has exited is
taken over silently.

**Compare** diffs two versions of the open project. Without a project the workbench works
as before: edits live in memory and versions go to the legacy `data/workbench.db` (the
saved-charts tools below — Refresh from database, Recompute — work on legacy versions only).

## Reactivity: results are always current

There is no "run" step and no stale result: when a material input changes (a cell, a
CSV or demo load, a layer, the contract, a model setting, an undo or revert), every
result that depends on it is recalculated (R5), and nothing else.

- **A calculation graph** (`app/calc/`) holds each result as a node keyed by the
  SHA-256 of its name, version and the keys of what it depends on; inputs are keyed by
  their content. Editing one claim recomputes the trended and ceded claims, the
  aggregates, triangles, fits and simulation — not the exposures; changing layer 2's
  attachment re-prices layer 2 and the programme on the *same* simulated years — not
  layer 1, not the fits; a trend rate leaves the untrended triangles alone; a new seed
  or number of simulations re-simulates without refitting. Unchanged results come from
  memory, so undo is instant too.
- **Cheap results update at once** (target: under 100 ms at demo scale, under 500 ms at
  2,000 claims × 10 years × 3 layers). **The simulation runs in one background
  process** in chunks of 1,000 years once the inputs have been quiet for 150 ms. While
  it runs, the last good numbers stay on screen with a small
  **updating · 4,000 / 10,000** badge and running estimates (mean, standard error,
  99th percentile) — never a blocking spinner. A newer change cancels a simulation
  that is no longer needed. Results streamed chunk by chunk equal a one-shot run with
  the same seed exactly.
- **Recalculate now** forgets every result held in memory and recomputes them all at
  once (fits and simulations kept in the project's cache folder are read back; delete
  the folder to redo those too).
- **As original vs current** prices the original datasets (claims, exposures,
  contract, layers as loaded) with the current assumptions next to the current data,
  metric by metric: the impact of your edits.
- **Save Version** and **Export** never wait for a running simulation (see
  [Saving and exporting while the simulation runs](#saving-and-exporting-while-the-simulation-runs)).
- With a project open, the distribution fits and simulated ground-up losses are also
  kept in its `cache/calc/` folder (JSON and Parquet), so reopening a project does not
  redo them. The folder is safe to delete.
- In the browser the Diagnostics and Rating models tabs are redrawn when you next open
  them, so an edit only pays for what is on screen.

## Saving and exporting while the simulation runs

Nothing waits for the simulation — not even saving or exporting.

- **Save Version** saves at once: the version (its place in the change history, inputs,
  originals, edits, settings and notes) and every result that is already final. A model
  still being simulated (the aggregate / simulation pricing) is saved as *pending*; the
  results tab says *"Version #3: Aggregate / simulation results follow when the simulation
  of its inputs finishes · 4,000 / 10,000"*. Keep working: when the simulation of **that
  version's inputs** finishes, its results, `results.json` and the reports are added to the
  version and its folder. Edits made after saving do not touch them — the running
  simulation is handed over to the saved version (not restarted), and the live pricing
  simulates the edited inputs separately. A copy made in the meantime gets the same results.
  If Freyja is closed first, the version stays pending and is completed the next time the
  project is opened (from the cached fits and simulations where possible). Without a
  project, a version saved to the legacy database gets its simulation results the same
  way while the workbench stays open.
- **Export report (HTML / Excel)** downloads at once when the simulation is final. While it
  runs, the buttons read *"Report (HTML) ready when the simulation finishes · 4,000 /
  10,000"* and become downloadable by themselves when it is done. **Export now
  (provisional): HTML / Excel** downloads the report of the years simulated so far:
  marked *provisional* in the title, a banner, the simulation section headings and the
  workbook's Summary — its simulated figures are exactly those of a simulation of that many
  years, and change once the rest is in. The final report is identical to a report from a
  synchronous (one-shot) calculation of the same inputs.
- **Export to Excel** (the results tables) exports what is on screen at once; a model still
  simulating is marked *updating* in its ModelHeadlines sheet.

## Pricing report

**Export report (HTML)** and **Export report (Excel)** on the Run pricing tab download the
pricing report of the current results (`app/report.py`; see above while a simulation is
still running). With a project open, **Save Version** also writes `report.html` and
`report.xlsx` into the version's folder `versions/NNNN-label/` once every result of the
version is final.

The HTML report is one self-contained page that loads nothing from anywhere — it opens the
same offline, in any browser, years later: the CSS is inline, the Montserrat fonts and the
Freyja wordmark are embedded as data URIs from `app/assets/`, and the charts are inline SVG.
Note images are turned into links so a note cannot make the report load something. Its
sections:

1. **Contract and layers** — contract terms; per layer the occurrence and aggregate terms,
   annual capacity, reinstatements with their premium rates (e.g. "2: 1st at 100%, 2nd at
   50%"), cession and lines.
2. **Assumptions** — every rating model's settings and the selected frequency and severity
   distributions with their parameters.
3. **Results by layer and year** — ceded paid/incurred, claims, earned premium and loss
   ratio per layer and modelling year, exposures by year, every model's headline figures,
   charts and the incurred claims triangle.
4. **Simulation percentiles** — the annual ceded loss per layer at 50%–99.5%, a
   percentile chart and a histogram per layer.
5. **Required premium and reinstatement premium factor** — per layer loss cost, standard
   error, capital, required premium and reinstatement premium factor; the programme total.
6. **As original vs current** — the headline figures on the original data and on the
   current (edited) data.
7. **Notes** — the pricing notes (Markdown; raw HTML is shown as text).
8. **Changes** — counts by entity and status and the list of changes (the last 500; the
   workbook has all).
9. **Provenance** — pyre version, when and by whom it was generated, the project and
   version, simulations, chunk size and seeds, the sha256 of every current and original
   input (as in the version manifests), the project's datasets and the calculation keys.

The Excel report holds the same content, one sheet per table (Summary, Contract, Layers,
Assumptions, ByLayerYear, ExposuresByYear, ModelHeadlines, Simulation, Percentiles,
Comparison, Notes, Changes, TriangleIncurred, TrianglePaid, Provenance), written with
`pyre.io_excel`'s table writer. The older **Export to Excel** button still exports just
the results tables, the edit log, the model headlines and the notes.

## Notes & saved charts

Every rating model and diagnostics group has a Markdown **notes** editor
(Write / Preview) for commentary on key choices. Notes are commentary, not
inputs: editing one never triggers a recalculation. They are saved with
**Save Version**, or onto the loaded version with **Save notes to version**
(each save is a new revision; earlier revisions stay viewable). Raw HTML in
notes is shown as text.

**Save Version** also stores each model's settings and outputs, the full
dataset behind every chart, and the chart widget settings (paid vs incurred,
bins, layer filter, open groups). Loading a version draws those **saved
charts** exactly as they were, labelled "Saved charts from version #N".
Changing an input or a model's settings switches back to live charts.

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
