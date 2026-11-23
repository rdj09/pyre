// The side panel: the user's notes for the screen (Markdown, saved as they type, kept with
// every version and in the report), and the history of the selected value -- its original,
// every change to it, and Revert.

import { RotateCcw, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, notes as notesApi, type CellHistory, type NoteSection } from "../lib/api";
import { formatTimestamp } from "../lib/format";
import { useRouter, type Route } from "../lib/router";
import { useStore } from "../lib/store";

const KIND_LABEL: Record<string, string> = {
  load_dataset: "Loaded", set: "Edited", revert_cell: "Reverted", revert_all: "Reverted all",
  restore_version: "Version restored", undo: "Undone", redo: "Redone",
};

/** The note section each screen opens on (the list offers every section). */
const SECTION_OF: Partial<Record<Route, string>> = {
  claims: "diag.claims", exposures: "diag.claims", contract: "diag.layer",
  experience: "experience", "burn-cost": "burn_cost", "freq-sev": "freq_sev",
  "exposure-rating": "exposure", simulation: "aggregate", overview: "experience", import: "diag.claims",
};

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "blank";
  if (typeof value === "number") return value.toLocaleString("en-GB", { maximumFractionDigits: 4 });
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function Inspector() {
  const store = useStore();
  const { snapshot, selected, inspectorOpen, setInspectorOpen, inspectorTab, setInspectorTab } = store;
  if (!snapshot?.project) return null;
  const tabs: { key: "notes" | "history"; label: string }[] = [
    { key: "notes", label: "Notes" }, { key: "history", label: "History" },
  ];
  return (
    <aside className={`inspector${inspectorOpen ? "" : " inspector--closed"}`} aria-label="Side panel">
      <div className="inspector__head">
        <div className="segmented" role="tablist" aria-label="Side panel">
          {tabs.map((t) => (
            <button key={t.key} role="tab" id={`inspector-tab-${t.key}`} aria-selected={inspectorTab === t.key}
                    aria-controls={`inspector-panel-${t.key}`}
                    className={`segmented__option${inspectorTab === t.key ? " segmented__option--on" : ""}`}
                    onClick={() => setInspectorTab(t.key)}>
              {t.label}
            </button>
          ))}
        </div>
        <button className="button button--quiet button--small inspector__close"
                onClick={() => setInspectorOpen(false)} aria-label="Close the side panel">
          <X size={16} />
        </button>
      </div>
      <div id={`inspector-panel-${inspectorTab}`} role="tabpanel" aria-labelledby={`inspector-tab-${inspectorTab}`}
           className="inspector__panel">
        {inspectorTab === "notes" ? <Notes /> : selected ? <History /> : (
          <p className="inspector__empty">
            Select a cell in Claims or Exposures, or a field of the contract or a layer, to see
            its original value and every change to it.
          </p>
        )}
      </div>
    </aside>
  );
}

function History() {
  const store = useStore();
  const { snapshot, selected } = store;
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
  }, [selected, cursor]);

  if (!selected) return null;
  const edited = history !== null && JSON.stringify(history.original) !== JSON.stringify(history.current);
  const revert = () => {
    store.run(() => api.revertCell(selected.entity, selected.key, selected.field)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Reverted ${selected.rowLabel} ${selected.label} to its original value.`,
        "success", { label: "Undo", run: store.undo });
    });
  };
  return (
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
        ) : <p className="muted">Loading the history.</p>}
        {edited && (
          <button className="button button--small" style={{ marginTop: 12 }} onClick={revert}>
            <RotateCcw size={14} aria-hidden="true" /> Revert to original
          </button>
        )}
      </div>
      <div className="inspector__section">
        <div className="inspector__section-title">Changes</div>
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
        ) : <p className="muted">No changes to this value.</p>}
      </div>
    </>
  );
}

function Notes() {
  const { route } = useRouter();
  const [sections, setSections] = useState<NoteSection[] | null>(null);
  const [key, setKey] = useState<string>(SECTION_OF[route ?? "overview"] ?? "experience");
  const [mode, setMode] = useState<"write" | "preview">("write");
  const [text, setText] = useState("");
  const [status, setStatus] = useState<"saved" | "saving" | "unsaved" | "failed">("saved");
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const pending = useRef<{ key: string; text: string } | null>(null);

  useEffect(() => {
    notesApi.all().then((r) => setSections(r.sections)).catch((e) =>
      setError(e instanceof ApiError ? e.message : String(e)));
  }, []);

  // Each screen opens its own section.
  useEffect(() => {
    const next = SECTION_OF[route ?? "overview"];
    if (next) setKey(next);
  }, [route]);

  const section = sections?.find((s) => s.key === key);
  useEffect(() => {
    if (section) setText(section.markdown);
  }, [key, sections === null]); // eslint-disable-line react-hooks/exhaustive-deps

  const flush = useCallback(async () => {
    window.clearTimeout(timer.current);
    const job = pending.current;
    if (!job) return;
    pending.current = null;
    setStatus("saving");
    try {
      const r = await notesApi.save(job.key, job.text);
      setSections((all) => all?.map((s) => (s.key === r.note.key ? r.note : s)) ?? null);
      setStatus(pending.current ? "unsaved" : "saved");
      setError(null);
    } catch (e) {
      setStatus("failed");
      setError(e instanceof ApiError ? e.message : String(e));
      pending.current = job;
    }
  }, []);

  // Save what is typed shortly after typing stops, and before switching section or closing.
  useEffect(() => () => { flush(); }, [key, flush]);

  const change = (value: string) => {
    setText(value);
    pending.current = { key, text: value };
    setStatus("unsaved");
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(flush, 800);
  };

  if (error && !sections) return <p className="inspector__empty">{error}</p>;
  if (!sections || !section) return <p className="inspector__empty">Loading the notes.</p>;

  const statusText = { saved: section.edited_at ? `Saved, ${section.edited_by}, ${formatTimestamp(section.edited_at)}` : "Saved",
    saving: "Saving", unsaved: "Not saved yet", failed: "Not saved" }[status];

  return (
    <div className="notes">
      <label className="form-field">
        <span className="form-field__label">Section</span>
        <select className="input" value={key} onChange={(e) => { flush(); setKey(e.target.value); }}>
          {sections.map((s) => (
            <option key={s.key} value={s.key}>{s.title}{s.markdown ? "" : " (empty)"}</option>
          ))}
        </select>
      </label>
      <div className="notes__bar">
        <div className="segmented" role="group" aria-label="Note view">
          {(["write", "preview"] as const).map((m) => (
            <button key={m} className={`segmented__option${mode === m ? " segmented__option--on" : ""}`}
                    aria-pressed={mode === m} onClick={() => { if (m === "preview") flush(); setMode(m); }}>
              {m === "write" ? "Write" : "Preview"}
            </button>
          ))}
        </div>
        <span className={`notes__status${status === "failed" ? " notes__status--failed" : ""}`} role="status">{statusText}</span>
      </div>
      {mode === "write" ? (
        <textarea className="input notes__text" value={text} placeholder={section.placeholder}
                  aria-label={`${section.title} note`} onChange={(e) => change(e.target.value)}
                  onBlur={() => flush()} spellCheck />
      ) : (
        section.html
          ? <div className="notes__preview" dangerouslySetInnerHTML={{ __html: section.html }} />
          : <p className="muted">Nothing written yet.</p>
      )}
      {error && <div className="form-field__error" role="alert">{error}</div>}
      <p className="form-field__help">Markdown: **bold**, *italic*, lists, tables. Notes are kept
        with every version you save and appear in the report.</p>
    </div>
  );
}
