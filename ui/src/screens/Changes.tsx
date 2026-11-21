// Every change to the project, newest first: what changed, from what to what, by whom and
// when, and whether it is still in effect.

import { RotateCcw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api, type Change } from "../lib/api";
import { formatTimestamp } from "../lib/format";
import { useStore } from "../lib/store";

const STATUS_LABEL: Record<string, string> = {
  active: "In effect", undone: "Undone", reverted: "Reverted", superseded: "Replaced",
};
const STATUS_CHIP: Record<string, string> = {
  active: "chip--edited", undone: "chip--neutral", reverted: "chip--neutral",
  superseded: "chip--neutral",
};
const KIND_LABEL: Record<string, string> = {
  set: "Edit", load_dataset: "Load", add_layer: "Add layer", remove_layer: "Remove layer",
  setting: "Setting", revert_cell: "Revert", revert_all: "Revert all", undo: "Undo",
  redo: "Redo", restore_version: "Restore version",
};

type Filter = "all" | "active" | "inactive";

/** ``250000.0`` -> ``250,000``; other text as it is. */
function value(text: string): string {
  if (text === "" || text === null || text === undefined) return "";
  const n = Number(text);
  if (/^-?\d+(\.\d+)?$/.test(String(text).trim()) && Number.isFinite(n)) {
    return n.toLocaleString("en-GB", { maximumFractionDigits: 4 });
  }
  return String(text);
}

export function Changes() {
  const store = useStore();
  const [changes, setChanges] = useState<Change[] | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const cursor = store.snapshot?.project?.cursor;

  useEffect(() => {
    let live = true;
    api.changes(1000).then((c) => live && setChanges(c)).catch(() => live && setChanges([]));
    return () => { live = false; };
  }, [cursor]);

  const shown = useMemo(() => (changes ?? []).filter((c) => {
    if (filter === "active") return c.status === "active";
    if (filter === "inactive") return c.status !== "active" && c.status !== "";
    return true;
  }), [changes, filter]);

  const edits = store.snapshot?.project?.edits ?? 0;
  const revertAll = () => {
    store.run(() => api.revertAll()).then((r) => {
      if (!r) return;
      store.accept(r.state);
      if (r.changed) store.toast("Reverted every edit.", "success", { label: "Undo", run: store.undo });
    });
  };

  return (
    <div className="page">
      <div className="page__header">
        <div className="page__title-block">
          <h1>Changes</h1>
          <p className="muted" style={{ marginTop: 4 }}>
            Every change is kept, including ones that were undone. The originals are never overwritten.
          </p>
        </div>
        <div className="page__actions">
          <div className="segmented" role="radiogroup" aria-label="Show">
            {(["all", "active", "inactive"] as Filter[]).map((f) => (
              <button key={f} role="radio" aria-checked={filter === f}
                      className={`segmented__option${filter === f ? " segmented__option--on" : ""}`}
                      onClick={() => setFilter(f)}>
                {f === "all" ? "All" : f === "active" ? "In effect" : "Undone or reverted"}
              </button>
            ))}
          </div>
          {edits > 0 && (
            <button className="button button--small" onClick={revertAll}>
              <RotateCcw size={14} aria-hidden="true" /> Revert all edits
            </button>
          )}
        </div>
      </div>

      {changes === null ? <p className="muted">Loading the changes.</p> : shown.length === 0 ? (
        <p className="muted">No changes to show.</p>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th className="table__head">When</th>
                <th className="table__head">Who</th>
                <th className="table__head">Change</th>
                <th className="table__head">Record</th>
                <th className="table__head">Field</th>
                <th className="table__head" style={{ textAlign: "right" }}>Original</th>
                <th className="table__head" style={{ textAlign: "right" }}>Before</th>
                <th className="table__head" style={{ textAlign: "right" }}>After</th>
                <th className="table__head">Status</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((c) => (
                <tr key={c.seq} className={c.status && c.status !== "active" ? "table__row--inactive" : undefined}>
                  <td className="table__cell" style={{ whiteSpace: "nowrap" }}>{formatTimestamp(c.ts)}</td>
                  <td className="table__cell">{c.user}</td>
                  <td className="table__cell table__what">{KIND_LABEL[c.kind] ?? c.kind} {c.entity}</td>
                  <td className="table__cell">{c.record_label}</td>
                  <td className="table__cell">{c.field_label}</td>
                  <td className="table__cell table__cell--num">{value(c.original)}</td>
                  <td className="table__cell table__cell--num">{value(c.before)}</td>
                  <td className="table__cell table__cell--num">{value(c.after)}</td>
                  <td className="table__cell">
                    {c.status && <span className={`chip ${STATUS_CHIP[c.status] ?? "chip--neutral"}`}>{STATUS_LABEL[c.status] ?? c.status}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
