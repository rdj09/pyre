// Claims and exposures: the editable grid with its toolbar. Edits go straight to the
// project; the pricing summary above updates as soon as the calculation does.

import { RotateCcw, Search, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { DataGrid, type CellTarget, type DataGridHandle } from "../components/DataGrid";
import { ChartGrid, type ChartSpec } from "../components/Chart";
import { api, ApiError, models, type Grid, type GridRow } from "../lib/api";
import { useRouter } from "../lib/router";
import { useStore } from "../lib/store";

/** ``grid`` with ``field`` set to ``value`` on row ``key`` (on every row of the claim for a
 * claim-level field), marked as edited. */
export function patchGrid(grid: Grid, key: string, field: string, value: unknown): Grid {
  const column = grid.columns.find((c) => c.key === field);
  const claim = key.split("|")[0];
  const hit = (row: GridRow) => row.key === key ||
    (column?.level === "claim" && String(row.values.claim_id) === claim);
  const patch = (row: GridRow): GridRow => {
    const children = row.children?.map(patch);
    if (!hit(row)) return children ? { ...row, children } : row;
    const mark = row.edited[field] ?? { original: row.values[field], by: "you", at: new Date().toISOString(), seq: -1 };
    return { ...row, values: { ...row.values, [field]: value }, edited: { ...row.edited, [field]: mark },
      ...(children ? { children } : {}) };
  };
  return { ...grid, rows: grid.rows.map(patch) };
}

interface Props {
  entity: "claims" | "exposures";
  focusKey?: string | null;
  onFocused?: () => void;
}

export function DataScreen({ entity, focusKey, onFocused }: Props) {
  const store = useStore();
  const { navigate } = useRouter();
  const { snapshot, prefs } = store;
  const [view, setView] = useState<"by_claim" | "by_row">("by_claim");
  const [mode, setMode] = useState<"grid" | "charts">("grid");
  const [grid, setGrid] = useState<Grid | null>(null);
  const [filter, setFilter] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);
  const gridRef = useRef<DataGridHandle>(null);
  const dataKey = snapshot?.data.keys?.[entity] ?? null;
  const title = entity === "claims" ? "Claims" : "Exposures";

  useEffect(() => {
    let live = true;
    api.grid(entity, entity === "claims" ? view : "by_row")
      .then((g) => { if (live) { setGrid(g); setLoadError(null); } })
      .catch((e) => live && setLoadError(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [entity, view, dataKey]);

  useEffect(() => {
    store.select(null);
    return () => store.select(null);
  }, [entity]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (focusKey && grid) {
      setFilter("");
      window.setTimeout(() => { gridRef.current?.focusRow(focusKey); onFocused?.(); }, 0);
    }
  }, [focusKey, grid, onFocused]);

  const onEdit = useCallback(async (key: string, field: string, value: unknown) => {
    try {
      const result = await api.setCell(entity, key, field, value);
      // Show the saved value at once; the re-fetched grid (its data key moved) follows.
      setGrid((current) => current && patchGrid(current, key, field, value));
      store.accept(result.state);
      return null;
    } catch (e) {
      return e instanceof ApiError ? e.message : String(e);
    }
  }, [entity, store]);

  const onPaste = useCallback((cells: { key: string; field: string; value: unknown }[], size: string) => {
    store.run(() => api.setCells(entity, cells)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(r.changed ? `Pasted ${r.changed.toLocaleString("en-GB")} cells (${size}) as one change.`
        : "The pasted values match what is there: nothing changed.",
      r.changed ? "success" : "info", r.changed ? { label: "Undo", run: store.undo } : undefined);
    });
  }, [entity, store]);

  const toCell = useCallback((t: CellTarget | null) => t && ({ entity, ...t }), [entity]);

  const onRevert = useCallback((t: CellTarget) => {
    store.run(() => api.revertCell(entity, t.key, t.field)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Reverted ${t.rowLabel} ${t.label} to its original value.`, "success",
        { label: "Undo", run: store.undo });
    });
  }, [entity, store]);

  const revertAll = () => {
    store.run(() => api.revertAll(entity)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      if (r.changed) {
        store.toast(`Reverted every ${entity === "claims" ? "claim" : "exposure"} edit.`,
          "success", { label: "Undo", run: store.undo });
      }
    });
  };

  const edits = snapshot?.data.edits[entity] ?? 0;
  const health = entity === "claims" ? snapshot?.data.claims : snapshot?.data.exposures;
  const shown = grid?.rows.length ?? 0;

  return (
    <div className="page page--full">
      <div className="page__header">
        <div className="page__title-block">
          <h1>{title}</h1>
        </div>
        <div className="page__actions">
          {edits > 0 && (
            <button className="button button--small" onClick={revertAll}>
              <RotateCcw size={14} aria-hidden="true" /> Revert {edits === 1 ? "the edit" : `all ${edits} edits`}
            </button>
          )}
          <button className="button button--small" onClick={() => navigate("import", false, `?entity=${entity}`)}>
            <Upload size={14} aria-hidden="true" /> Import {entity}
          </button>
        </div>
      </div>

      {entity === "claims" && (
        <div className="segmented data-mode" role="tablist" aria-label="Show the claims as">
          {(["grid", "charts"] as const).map((m) => (
            <button key={m} role="tab" aria-selected={mode === m}
                    className={`segmented__option${mode === m ? " segmented__option--on" : ""}`}
                    onClick={() => setMode(m)}>
              {m === "grid" ? "Data" : "Charts"}
            </button>
          ))}
        </div>
      )}

      {mode === "charts" ? <ClaimCharts /> : (<>
      <div className="grid-toolbar">
        {entity === "claims" && (
          <div className="segmented" role="radiogroup" aria-label="Rows">
            <button role="radio" aria-checked={view === "by_claim"}
                    className={`segmented__option${view === "by_claim" ? " segmented__option--on" : ""}`}
                    onClick={() => setView("by_claim")}>One row per claim</button>
            <button role="radio" aria-checked={view === "by_row"}
                    className={`segmented__option${view === "by_row" ? " segmented__option--on" : ""}`}
                    onClick={() => setView("by_row")}>One row per development point</button>
          </div>
        )}
        <label className="grid-search">
          <Search size={16} className="grid-search__icon" aria-hidden="true" />
          <span className="visually-hidden">Filter {entity}</span>
          <input className="input grid-search__input" type="search" value={filter}
                 placeholder={entity === "claims" ? "Filter by claim, status, date…" : "Filter exposures…"}
                 onChange={(e) => setFilter(e.target.value)} />
        </label>
        <span className="grid-legend"><span className="grid-legend__swatch" aria-hidden="true" /> Edited value</span>
      </div>

      {loadError && <div className="callout callout--danger" role="alert">{loadError}</div>}
      {grid && (
        <DataGrid ref={gridRef} grid={grid} scale={prefs.scale} density={prefs.density}
                  filter={filter} onEdit={onEdit} onRevert={onRevert}
                  onSelect={(t) => store.select(toCell(t))}
                  onShowHistory={(t) => { store.select(toCell(t)); store.setInspectorOpen(true); }}
                  onPaste={onPaste} onPasteError={(m) => store.toast(`Nothing was pasted. ${m}`, "danger")}
                  label={title} />
      )}
      <div className="grid__footer">
        <span>
          {health && entity === "claims" && "rows" in health
            ? `${health.count.toLocaleString("en-GB")} claims, ${health.rows.toLocaleString("en-GB")} development points`
            : health ? `${health.count.toLocaleString("en-GB")} exposures` : ""}
          {filter && grid ? `, filtered` : ""}
        </span>
        <span>{shown ? "Double-click or press Enter to edit. Ctrl+V pastes a block from Excel. Right-click for the history." : ""}</span>
      </div>
      </>)}
    </div>
  );
}

/** The claims' charts: triangles, years, largest claims, paid against incurred, status. */
function ClaimCharts() {
  const { snapshot } = useStore();
  const key = snapshot?.data.keys.claims;
  const [charts, setCharts] = useState<ChartSpec[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    models.charts("claims")
      .then((r) => live && setCharts(r.charts))
      .catch((e) => live && setError(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [key]);
  if (error) return <div className="callout callout--danger" role="alert">{error}</div>;
  if (!charts) return <p className="muted">Loading the charts.</p>;
  return <div className="data-charts"><ChartGrid charts={charts} /></div>;
}
