// The inspector follows the selection: a cell's original and current value, its history
// and Revert; with nothing selected, the model notes for the project.

import { RotateCcw, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type CellHistory } from "../lib/api";
import { formatTimestamp } from "../lib/format";
import { useStore } from "../lib/store";

const KIND_LABEL: Record<string, string> = {
  load_dataset: "Loaded", set: "Edited", revert_cell: "Reverted", revert_all: "Reverted all",
  restore_version: "Version restored", undo: "Undone", redo: "Redone",
};

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "blank";
  if (typeof value === "number") return value.toLocaleString("en-GB", { maximumFractionDigits: 4 });
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

export function Inspector() {
  const store = useStore();
  const { snapshot, selected, inspectorOpen, setInspectorOpen } = store;
  const [history, setHistory] = useState<CellHistory | null>(null);
  const cursor = snapshot?.project?.cursor;

  useEffect(() => {
    if (!selected || cursor === undefined) {
      setHistory(null);
      return;
    }
    let live = true;
    api.cellHistory(selected.entity, selected.key, selected.field)
      .then((h) => live && setHistory(h))
      .catch(() => live && setHistory(null));
    return () => { live = false; };
  }, [selected, cursor]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!snapshot?.project) return null;

  const edited = history !== null && JSON.stringify(history.original) !==
    JSON.stringify(history.current);

  const revert = () => {
    if (!selected) return;
    store.run(() => api.revertCell(selected.entity, selected.key, selected.field))
      .then((r) => {
        if (!r) return;
        store.accept(r.state);
        store.toast(`Reverted ${selected.rowLabel} ${selected.label} to its original value.`,
          "success", { label: "Undo", run: store.undo });
      });
  };

  const notes = Object.entries(snapshot.models)
    .flatMap(([, m]) => m.notes.map((n) => ({ title: m.title, note: n })));

  return (
    <aside className={`inspector${inspectorOpen ? "" : " inspector--closed"}`}
           aria-label="Inspector">
      <div className="inspector__head">
        <span className="inspector__title">{selected ? "Selected cell" : "Model notes"}</span>
        <button className="button button--quiet button--small inspector__close"
                onClick={() => setInspectorOpen(false)} aria-label="Close the inspector">
          <X size={16} />
        </button>
      </div>

      {selected ? (
        <>
          <div className="inspector__section">
            <div className="inspector__section-title">{selected.rowLabel}, {selected.label}</div>
            {history ? (
              <div className="compare">
                <span className="compare__label">Current</span>
                <span className="compare__value">{show(history.current)}</span>
                <span className="compare__label">Original</span>
                <span className="compare__value">{show(history.original)}</span>
              </div>
            ) : <p className="muted">Loading the history of this cell.</p>}
            {edited && (
              <button className="button button--small" style={{ marginTop: 12 }} onClick={revert}>
                <RotateCcw size={14} aria-hidden="true" /> Revert to original
              </button>
            )}
          </div>
          <div className="inspector__section">
            <div className="inspector__section-title">History</div>
            {history && history.history.length ? (
              <ol className="timeline">
                {[...history.history].reverse().map((h, i) => (
                  <li key={h.seq} className={`timeline__item${i === 0 ? " timeline__item--current" : ""}`}>
                    <div className="timeline__value">{show(h.value)}</div>
                    <div className="timeline__meta">
                      {KIND_LABEL[h.kind] ?? h.kind} by {h.user}, {formatTimestamp(h.ts)}
                    </div>
                  </li>
                ))}
              </ol>
            ) : <p className="muted">No changes to this cell.</p>}
          </div>
        </>
      ) : notes.length ? (
        <div className="inspector__section">
          <ul className="note-list">
            {notes.map((n, i) => (
              <li key={i} className="note-list__item"><strong>{n.title}:</strong> {n.note}</li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="inspector__empty">
          Select a cell in Claims or Exposures to see its original value and every change to it.
        </p>
      )}
    </aside>
  );
}
