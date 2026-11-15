# Freyja local-first workbench — implementation plan

Spec: `docs/superpowers/specs/2026-11-15-freyja-local-first-design.md` (section numbers below refer to it).
Integration branch: `feature/freyja-local-first`. Each workstream runs on its own branch and
git worktree, then merges back. Order: **A and C in parallel → B → D → independent review.**

## Workstream A — project storage and edit event log (spec §3) · branch `fl/storage`

1. `app/project/store.py`: create/open a project folder, schema v1 with append-only triggers,
   WAL, `project.lock`; `ProjectStore` API: `create`, `open`, `load_dataset`, `append_event`,
   `events`, `datasets`, `save_version`, `list_versions`, `notes`, `changes_frame`,
   `cell_history`, `close`.
2. `app/project/events.py`: pure `replay()` with the §3.3 rules; exhaustive unit tests for
   set / undo / redo / redo-cleared-by-new-change / revert_cell / revert_all /
   load_dataset supersedes / restore_version / settings changes.
3. Wire edits: every accepted edit goes `audit.apply_*_edit` (validate) → `append_event`
   (commit) → state update. Crash test: edit, drop the store without saving, reopen, edit present.
4. `app/project/bundle.py` + `__main__.py`: version export folder (§3.1, atomic), export/import
   CLI, `README.txt`; round-trip test (same replay result and sha256s).
5. `app/project/migrate.py`: import legacy `workbench.db`; test against a db built with `app.db`.
6. `WorkbenchState.project`, `edit_log` from active events; pages: project picker, Undo, Redo,
   Changes table with Revert selected / Revert all; versions save/load/copy via the store.
7. Docs: `docs/workbench.md` (projects, file format, undo), new `docs/project_format.md`,
   `CLAUDE.md` module map lines.

Done when: all §3 behaviours tested, full suite green, report lists any changed legacy test.

## Workstream C — engine (spec §4) · branch `fl/engine`

1. Rust: `GroundUp` + `simulate_ground_up` + `simulate_ground_up_chunk` + `chunk_seed`;
   property test that chunks concatenate exactly; `simulate_ceded_losses` unchanged for defaults.
2. Rust: `LayerTerms` (occurrence + aggregate attachment/limit, reinstatements, rates, cession)
   and `apply_layers` implementing §4.2 steps 1–5; unit tests with hand-computed numbers for XoL
   with AAD, AL, 1 and 2 reinstatements at 100% and 50%, stop loss, QS with cession 0.4,
   franchise, surplus.
3. PyO3 bindings + `_core.pyi` + `GroundUpLosses`; Python `Simulation.from_ground_up`,
   `SimulationResults.reinstatement_premium_factor`, closed-form required premium (§4.2).
4. Experience: aggregate terms in `summarize_by_layer_year`; QS cession in per-loss function.
5. `ExperienceModelData` caching + `BurnCostModel` single read (§4.3) with the call-count test.
6. Docs: `docs/treaty.md` (annual terms, stop loss, reinstatement formula),
   `docs/models.md` (simulation API, required premium), benchmarks entry for apply_layers.

Done when: `cargo test --workspace` and full pytest green, golden parity untouched, every
formula in §4.2 has a hand-checked test.

## Workstream B — reactive graph and worker (spec §5) · branch `fl/calc` (after A and C merge)

1. `app/calc/graph.py`: keyed memo graph, LRU, `recompute_log`, disk cache hook; unit tests.
2. `app/calc/pricing_graph.py`: the §5.2 DAG over `ReplayState` inputs and the engine APIs from C;
   the four invalidation tests in §5.2 as written.
3. `app/calc/worker.py`: process worker, chunked progressive simulation, generation counter and
   cancellation; tests for streaming order, cancellation and seeded determinism
   (progressive result after all chunks == one-shot chunked result).
4. Wire into `WorkbenchState` and pages: auto recalculation on every material change,
   freshness badges, "Recalculate now", "As original vs current" panel; replace `results_stale`.
5. Timing tests for §5.3 budgets (generous thresholds, skipped if the machine is slow).
6. Docs: `docs/workbench.md` reactivity section, `CLAUDE.md`.

## Workstream D — desktop, offline, reports (spec §6) · branch `fl/desktop` (after B)

1. `desktop/launcher.py`, single-instance guard, `desktop` extra.
2. Local JS/CSS resources and the offline acceptance test.
3. `app/report.py` HTML + Excel from graph results; export button; report content test.
4. `desktop/freyja.spec`, `desktop/build_windows.ps1`, `desktop/README.md`.

## Review (after D)

A fresh agent reviews the merged branch against the spec: runs `cargo test --workspace`,
full `pytest`, mypy on `src/pyre`, checks every §4.2 formula against an independent
hand calculation, and the offline test. Findings are fixed before delivery.
