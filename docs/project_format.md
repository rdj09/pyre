# Project file format

A Freyja **project** is a folder you own, `<name>.freyja/`. Everything in it is plain
SQLite or plain UTF-8 text/JSON, readable without Freyja or pyre. This page documents
schema version **1** (`PRAGMA user_version = 1`). The code lives in `app/project/`
(`store.py`, `events.py`, `session.py`, `bundle.py`, `migrate.py`).

```
<name>.freyja/
  README.txt            explains every file in plain English
  project.db            SQLite: the source of truth
  project.lock          who has the project open (pid, host, user, opened_at; while open)
  versions/0003-final-renewal/
    manifest.json       what the version is; pyre/schema versions, seeds, sha256s of the
                        files fixed when it was saved (the five below)
    inputs.json         the inputs the version prices (pyre to_dict, schema 1)
    original_inputs.json  the untouched originals those inputs derive from
    edits.jsonl         the edits in effect, one JSON object per line
    settings.json       model assumptions (defaults + changes)
    notes.json          the latest note per section
    results_manifest.json  sha256s of the files below, final or pending, which inputs
    results.json        saved model results ("pending" for a model still simulating)
    report.html         the pricing report (self-contained page), once results are final
    report.xlsx         the same report as a workbook, once results are final
  cache/                derived calculation results; safe to delete
    calc/<k2>/<key>.json     distribution fits of the calculation graph (key = SHA-256)
    calc/<k2>/<key>.parquet  simulated ground-up losses (columns year, loss; n_years)
```

`project.lock` is JSON `{"pid", "host", "user", "opened_at"}`. A lock naming another host
blocks opening (`ProjectLockedElsewhere`, naming that host, user and time) unless the
caller forces it (`force=True`, `--force`, **Open anyway**), which takes the lock over. On
the same host a lock of a live process is kept (with a warning) and a dead process's lock
is taken over.

Projects are created under `~/Documents/Freyja Projects/` by default
(`FREYJA_PROJECTS_DIR` overrides it) and never inside the code repository. The recent
list is `~/.freyja/recent.json` (`FREYJA_HOME` overrides the folder).

## `project.db`

SQLite with `journal_mode=WAL`, `synchronous=FULL` and `foreign_keys=ON`. Every structured
value is JSON **text** in one canonical form — compact, keys sorted, UTF-8, no NaN — checked
with `json_valid`; there are no BLOBs or pickles. `datasets`, `edit_events` and `notes` are
**append-only**: `BEFORE UPDATE` / `BEFORE DELETE` triggers abort with
`"<table> is append-only"`, and a `BEFORE INSERT` trigger refuses a key already taken (so an
`INSERT OR REPLACE` cannot rewrite a row in place either). Each change is one transaction,
committed before the workbench shows it.

| Table | Columns | Notes |
|---|---|---|
| `meta` | `key`, `value` | `schema_version`, `project_id` (uuid4), `name`, `created_at`, `created_by`, `pyre_version_created` (+ `imported_at`, `imported_from` after an import). |
| `datasets` | `id`, `entity`, `sha256`, `payload`, `source`, `loaded_at`, `loaded_by` | Immutable **originals**. `entity` ∈ `claims`, `exposures`, `contract`, `layers`; `payload` is the pyre `to_dict()` JSON (a list of layer dicts for `layers`); `sha256` is the SHA-256 of the `payload` text. Identical content is stored once. |
| `edit_events` | `seq`, `ts`, `user`, `kind`, `entity`, `record_key`, `field`, `old_value`, `new_value`, `target_seq`, `dataset_id`, `version_id` | The change log, in `seq` order. Values are JSON text (NULL when absent). |
| `versions` | `id`, `label`, `parent_id`, `is_final`, `created_at`, `created_by`, `event_cursor`, `pyre_version`, `export_dir` | A version is a checkpoint: the state after event `event_cursor`. `parent_id` is the version it was copied from. Only `is_final` and `export_dir` are ever updated. |
| `notes` | `seq`, `version_id`, `section_key`, `markdown`, `edited_at`, `edited_by` | Every note revision; `version_id` NULL = the working notes. The latest row per section wins. |
| `version_results` | `version_id`, `model_key`, `settings_json`, `outputs_json`, `inputs_hash`, `ran_at`, `pyre_version` | Results saved with a version. `inputs_hash` = SHA-256 of `{"inputs": <inputs.json>, "settings": <that model's settings>}`. `outputs_json` = `{"pending":true}`: the model was still being simulated when the version was saved; the row is filled in (`outputs_json`, `ran_at`, `pyre_version`) once the simulation of exactly those inputs finishes — only while it is pending and only for the same `inputs_hash` — and every other version pending with that `inputs_hash` and the same `event_cursor` (a copy) gets the same result. (`inputs_hash` alone is not enough: a simulation also depends on other models' settings, e.g. the burn-cost claim trend the fits use.) |

### Event kinds

| `kind` | Meaning | Fields used |
|---|---|---|
| `load_dataset` | Make `dataset_id` the entity's active original. Earlier edits of that entity become `superseded`. | `entity`, `dataset_id`, `old_value` (previous dataset), `new_value` (`source`, `sha256`) |
| `set` | Set one cell (see *Record keys* below). `target_seq` is NULL, or names the first `set` of a *group* (below). | `entity`, `record_key`, `field`, `old_value`, `new_value`, `dataset_id` (the original it edits), `target_seq` |
| `add_layer` / `remove_layer` | Add (`new_value` = layer dict) or remove (`old_value` = layer dict) a layer; `field` is `__added__` / `__removed__`. | `record_key` = layer id |
| `setting` | Change one model assumption. | `entity` = `settings`, `record_key` = model key, `field`, `old_value`, `new_value` |
| `revert_cell` | Set one cell back to its original value (deactivates that cell's edits). | as `set`; `old_value` = value before, `new_value` = original |
| `revert_all` | Deactivate every active edit (of `entity`, or all when NULL — model settings included). | `entity` |
| `restore_version` | Reset the working state to version `version_id`'s state (`target_seq` = its `event_cursor`; 0 = empty). | `target_seq`, `version_id`, `new_value` (label) |
| `undo` / `redo` | Undo the latest change / redo the latest undone change (`target_seq` names it). | `target_seq` |

**Groups.** Several `set` events can make one change -- a block pasted from Excel, or a
layer's number of reinstatements with their rates. The first is an ordinary `set` (its
`target_seq` NULL); each of the others names the first in `target_seq` and directly
follows it (or another member of the same group) in `seq` order. Undo, redo, replay and
a cell's history treat the group as one change; anything else is a `ReplayError`. A
workbench from before groups existed reads each member as its own change, and refuses a
project in which a group was undone or redone (that `undo` names the first member, not the
last change it knows).

**Record keys.** Claims cells are keyed by claim id and development month joined with a
vertical bar, e.g. `CLM001|12`; a claim-level column (dates, limit, status, ...) applies to
every development row of that claim. Exposures are keyed by `exposure_id`, layers by
`layer_id`, the contract by the constant `contract`, and settings by the model key
(`burn_cost`, `freq_sev`, `exposure`, `aggregate`).

### Replay (how current data is computed)

Current data = **active originals + active edits**, computed by the pure function
`app.project.events.replay(datasets, events)` — linear undo, like a text editor:

1. Walk the events in `seq` order keeping an undo stack and a redo stack. Every kind except
   `undo`/`redo` is a *change* (a group of `set` events is one): it is pushed on the undo
   stack and clears the redo stack.
   `undo` moves the top of the undo stack to the redo stack; `redo` moves it back.
2. Apply the undo stack's changes in order: edits (`set`, `add_layer`, `remove_layer`,
   `setting`) become active; `load_dataset` swaps the entity's original and supersedes its
   edits; `revert_cell` / `revert_all` deactivate edits; `restore_version` replaces
   everything by the state at its cursor.
3. Apply the active edits to the active originals.

Each change event has a status: `active`, `undone` (undone, or its redo was cleared by a
newer change), `reverted` (deactivated by a revert or a restore) or `superseded` (its
original was replaced). Nothing is ever deleted.

## Version folders

Written on **Save Version** (and Copy / Mark final, and when late results arrive) into a
temporary sibling folder that is then renamed, so a crash never leaves a half-written
folder and a reader never sees old and new files mixed. JSON files use `indent=2`,
`sort_keys=True`, UTF-8. `inputs.json` / `original_inputs.json` have the same shape as the
legacy database's snapshots: `{"schema": 1, "claims", "exposures", "contract_metadata",
"layers"}`.

A version folder has **two manifests**, because a version is saved at once even while its
simulation is still running and its results arrive later:

- `manifest.json` covers what is fixed at Save Version. It holds `format`
  (`freyja-version`), `schema_version`, the project id and name, the version row,
  `pyre_version`, the model `seeds`, `inputs_sha256` / `original_inputs_sha256` (per input,
  of its canonical JSON), the active `datasets` (id, sha256, source) and `files_sha256` of
  `inputs.json`, `original_inputs.json`, `edits.jsonl`, `settings.json` and `notes.json`.
  Late results never change it.
- `results_manifest.json` covers what can come later: `format`
  (`freyja-version-results`), `project_id`, `version_id`, `inputs_sha256` (the inputs the
  results belong to), `status` (`final`, or `pending` while a model is still simulating),
  `pending_models`, and `files_sha256` of `results.json` and — once every result is final —
  `report.html` and `report.xlsx` (sha256 of the bytes). In `results.json` a pending model
  is `{"status": "pending", "settings", "inputs_hash"}`.

**Checking a version folder** (`app.project.bundle.read_version_export` does this): every
file `manifest.json` lists must match its sha256; `results_manifest.json`'s `version_id`,
`project_id` and `inputs_sha256` must equal `manifest.json`'s (results of other inputs are
refused); every file it lists must match its sha256. A file that neither manifest lists is
not part of the version. When the results arrive the folder is rewritten as a whole with a
new results manifest (status `final`, the reports added); Mark final and Copy keep a
folder's reports only if they still match its results manifest. If a folder could not be
rewritten (e.g. a report open in another program), it keeps saying `pending` and is
rewritten the next time the project is opened, from `project.db` (the source of truth).
Folders written before results manifests existed list `results.json` in `manifest.json`
and are still read.

## Export, import, info

```bash
python -m app.project info   <project>
python -m app.project export <project> <folder>        # the whole project as plain files
python -m app.project import <folder> <new project>    # an identical project
python -m app.project import-legacy data/workbench.db <new project> [--name NAME]
```

An export folder holds `README.txt`, `manifest.json` (counts, dataset sha256s and the
sha256 of every file), `meta.json`, `datasets/NNNN-<entity>.json` (pretty JSON with the
payload and its sha256), `events.jsonl`, `versions.json`, `version_results.jsonl`,
`notes.jsonl` and every version folder (without its reports: they are derived; pending
results travel as pending rows and are completed when the imported project is opened).
Import reads only the files the manifest lists
(plain relative paths inside the folder; every file the project is rebuilt from must be
listed), checks each file and every payload against its sha256 before writing anything,
and keeps every id and `seq`, so the new project replays to exactly the same state with
the same sha256s.

## Legacy `data/workbench.db`

`import-legacy` (or **Import legacy database** in the workbench's project bar) turns each
legacy version, oldest first, into datasets + events + a version: a version saved from a
loaded parent restores that parent and replays only its new edits; any other starts from
its own originals; edits keep their original time and user; differences the legacy log
did not record (e.g. contract changes) become edits by `legacy import`; model settings
become `setting` events; results and every note revision are copied. Each imported version
replays to the legacy saved inputs. Saved chart data and widget view settings are not
imported — charts are redrawn from the results. The legacy file is only read: the import
copies it (with any `-wal`, `-shm` or `-journal` file beside it) to a temporary folder and
upgrades and reads the copy, so the old database keeps its bytes and modification time.
