// Import: choose a claims or exposures file, match its columns to the workbench's fields,
// see every problem before anything is saved, then load it as one change (Undo takes it
// back). The check runs again whenever the match or the options change.

import { AlertTriangle, CircleAlert, FileUp, Upload } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { formatValue } from "../components/Chart";
import {
  ApiError, importer, type ImportCheck, type ImportLayout, type ImportRequest,
} from "../lib/api";
import { formatAmount } from "../lib/format";
import { useRouter } from "../lib/router";
import { useStore } from "../lib/store";

type Entity = "claims" | "exposures";

const LAYOUT: Record<Entity, string> = {
  claims: "One row per claim and development month: each claim's paid and incurred to date at 12, 24, 36 months and so on. A claim's own details (currency, limit, dates) are read from its first row.",
  exposures: "One row per exposure: its period, currency and value (premium or sum insured).",
};

function entityFromSearch(): Entity {
  return new URLSearchParams(window.location.search).get("entity") === "exposures" ? "exposures" : "claims";
}

export function Import() {
  const store = useStore();
  const { navigate } = useRouter();
  const [entity, setEntity] = useState<Entity>(entityFromSearch);
  const [layout, setLayout] = useState<ImportLayout | null>(null);
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [dayfirst, setDayfirst] = useState(true);
  const [decimalComma, setDecimalComma] = useState(false);
  const [check, setCheck] = useState<ImportCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reading, setReading] = useState(false);
  const [loading, setLoading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const read = async (file: File) => {
    setReading(true);
    setError(null);
    setCheck(null);
    try {
      const l = await importer.upload(entity, file);
      setLayout(l);
      setMapping(l.mapping);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
      setLayout(null);
    }
    setReading(false);
  };

  const relayout = async (sheet: string, header: number | null) => {
    if (!layout) return;
    try {
      const l = await importer.layout(layout.id, sheet, header);
      setLayout({ ...l, id: layout.id });
      setMapping(l.mapping);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };

  const body = (): ImportRequest | null => layout && ({
    id: layout.id, sheet: layout.sheet, header_row: layout.header_row, mapping,
    dayfirst, decimal_comma: decimalComma,
  });

  // Check again shortly after the match or the options change.
  useEffect(() => {
    const request = body();
    if (!request) return;
    let live = true;
    setChecking(true);
    const timer = window.setTimeout(() => {
      importer.check(request)
        .then((c) => { if (live) { setCheck(c); setError(null); } })
        .catch((e) => live && setError(e instanceof ApiError ? e.message : String(e)))
        .finally(() => live && setChecking(false));
    }, 250);
    return () => { live = false; window.clearTimeout(timer); };
  }, [layout, mapping, dayfirst, decimalComma]); // eslint-disable-line react-hooks/exhaustive-deps

  const load = async () => {
    const request = body();
    if (!request) return;
    setLoading(true);
    try {
      const r = await importer.load(request);
      store.accept(r.state);
      store.toast(r.text, "success", { label: "Undo", run: store.undo });
      navigate(entity);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
    setLoading(false);
  };

  const noun = entity === "claims" ? "claims" : "exposures";
  const count = check?.counts.claims ?? check?.counts.exposures;
  const errors = check?.problems.filter((p) => p.severity === "error") ?? [];
  const warnings = check?.problems.filter((p) => p.severity === "warning") ?? [];
  const columnsByName = new Map(layout?.columns.map((c) => [c.name, c]) ?? []);

  return (
    <div className="page page--wide import">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">Inputs</div>
          <h1>Import {noun}</h1>
          <p className="page__intro">{LAYOUT[entity]} Nothing is saved until the check finds no problems and you load it.</p>
        </div>
        {!layout && (
          <div className="page__actions">
            <div className="segmented" role="group" aria-label="What to import">
              {(["claims", "exposures"] as const).map((e) => (
                <button key={e} className={`segmented__option${entity === e ? " segmented__option--on" : ""}`}
                        aria-pressed={entity === e}
                        onClick={() => { setEntity(e); window.history.replaceState(null, "", `/import?entity=${e}`); }}>
                  {e === "claims" ? "Claims" : "Exposures"}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {error && <div className="callout callout--danger import__error" role="alert"><CircleAlert size={16} aria-hidden="true" /><div className="callout__body">{error}</div></div>}

      {!layout ? (
        <div className={`dropzone${dragging ? " dropzone--over" : ""}`}
             onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
             onDragLeave={() => setDragging(false)}
             onDrop={(e) => {
               e.preventDefault();
               setDragging(false);
               const file = e.dataTransfer.files[0];
               if (file) read(file);
             }}>
          <FileUp size={28} aria-hidden="true" className="dropzone__icon" />
          <p className="dropzone__title">{reading ? "Reading the file" : `Drop a ${noun} file here`}</p>
          <p className="muted">A .csv or .xlsx file, up to 50 MB.</p>
          <button className="button button--primary" onClick={() => fileInput.current?.click()} disabled={reading}>
            <Upload size={16} aria-hidden="true" /> Choose a file
          </button>
          <input ref={fileInput} type="file" accept=".csv,.txt,.tsv,.xlsx,.xlsm" className="visually-hidden"
                 aria-label={`Choose a ${noun} file`} tabIndex={-1}
                 onChange={(e) => { const f = e.target.files?.[0]; if (f) read(f); e.target.value = ""; }} />
        </div>
      ) : (
        <div className="import__body">
          <section className="panel import__match" aria-labelledby="match-title">
            <div className="import__file">
              <div>
                <h2 id="match-title">Match the columns</h2>
                <p className="muted">{layout.filename}: {layout.rows.toLocaleString("en-GB")} rows under the column names.</p>
              </div>
              <button className="button button--small button--quiet" onClick={() => { setLayout(null); setCheck(null); }}>
                Choose another file
              </button>
            </div>
            <div className="import__options">
              {layout.sheets.length > 1 && (
                <label className="form-field">
                  <span className="form-field__label">Sheet</span>
                  <select className="input" value={layout.sheet} onChange={(e) => relayout(e.target.value, null)}>
                    {layout.sheets.map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                </label>
              )}
              <label className="form-field">
                <span className="form-field__label">Column names are on row</span>
                <input className="input import__row" type="number" min={layout.first_row} max={layout.last_row}
                       defaultValue={layout.header_row} key={`${layout.sheet}-${layout.header_row}`}
                       onBlur={(e) => { const n = Number(e.target.value); if (n && n !== layout.header_row) relayout(layout.sheet, n); }}
                       onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} />
              </label>
              <label className="form-field">
                <span className="form-field__label">Dates are written</span>
                <select className="input" value={dayfirst ? "day" : "month"} onChange={(e) => setDayfirst(e.target.value === "day")}>
                  <option value="day">Day first, as 31/12/2024</option>
                  <option value="month">Month first, as 12/31/2024</option>
                </select>
              </label>
              <label className="form-field">
                <span className="form-field__label">Numbers are written</span>
                <select className="input" value={decimalComma ? "comma" : "point"} onChange={(e) => setDecimalComma(e.target.value === "comma")}>
                  <option value="point">1,234.56</option>
                  <option value="comma">1.234,56</option>
                </select>
              </label>
            </div>

            <table className="table import__fields">
              <thead><tr>
                <th className="table__head" scope="col">Field</th>
                <th className="table__head" scope="col">Column in the file</th>
                <th className="table__head" scope="col">First values</th>
              </tr></thead>
              <tbody>
                {layout.fields.map((f) => {
                  const chosen = mapping[f.key] ?? "";
                  const col = chosen ? columnsByName.get(chosen) : undefined;
                  const missing = f.required && !chosen;
                  const fieldErrors = errors.filter((p) => p.field === f.key).length;
                  return (
                    <tr key={f.key} className={missing || fieldErrors ? "import__field--problem" : undefined}>
                      <th scope="row" className="table__cell import__field">
                        <span className="import__field-label">{f.label}</span>
                        {f.required ? <span className="import__needed">Needed</span>
                          : <span className="import__optional">If missing: {f.default || "blank"}</span>}
                        {f.help && <span className="import__help">{f.help}</span>}
                      </th>
                      <td className="table__cell">
                        <select className="input import__select" value={chosen} aria-label={`Column for ${f.label}`}
                                aria-invalid={missing || undefined}
                                onChange={(e) => setMapping({ ...mapping, [f.key]: e.target.value || null })}>
                          <option value="">{f.required ? "Choose a column" : "Not in the file"}</option>
                          {layout.columns.map((c) => (
                            <option key={c.index} value={c.name}>Column {c.letter}: {c.name}</option>
                          ))}
                        </select>
                      </td>
                      <td className="table__cell import__samples">{col ? col.samples.join(", ") : ""}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </section>

          <aside className="panel import__check" aria-labelledby="check-title" aria-busy={checking}>
            <h2 id="check-title">Check and load</h2>
            {!check ? <p className="muted">Checking the file.</p> : (
              <>
                <p className="import__summary">
                  {check.counts.rows.toLocaleString("en-GB")} rows
                  {count !== undefined && <>, {count.toLocaleString("en-GB")} {count === 1 ? noun.slice(0, -1) : noun}</>}
                  {check.counts.total !== undefined && <>, {formatAmount(check.counts.total, store.prefs.scale)} in all</>}.
                </p>
                <p className={`import__verdict${check.errors ? " import__verdict--bad" : " import__verdict--ok"}`}>
                  {check.errors
                    ? `${check.errors.toLocaleString("en-GB")} problem${check.errors === 1 ? "" : "s"} to fix before loading.`
                    : "No problems stop it loading."}
                  {check.warnings > 0 && ` ${check.warnings} to look at.`}
                </p>
                {check.problems.length > 0 && (
                  <ol className="problems" aria-label="Problems found">
                    {[...errors, ...warnings].map((p, i) => (
                      <li key={i} className={`problem problem--${p.severity}`}>
                        {p.severity === "error" ? <CircleAlert size={14} aria-label="Must be fixed" /> : <AlertTriangle size={14} aria-label="To look at" />}
                        <span>
                          {p.row !== null && <strong>Row {p.row}. </strong>}
                          {p.message}
                          {p.column && <span className="problem__where"> Column {columnsByName.get(p.column)?.letter ?? ""} ({p.column}).</span>}
                        </span>
                      </li>
                    ))}
                    {check.more > 0 && <li className="problem problem--more">And {check.more.toLocaleString("en-GB")} more.</li>}
                  </ol>
                )}
                {check.replaces && (
                  <p className="form-field__help">
                    Loading replaces the {check.replaces.records.toLocaleString("en-GB")} {noun} in the project
                    {check.replaces.edits > 0 && <>, and their {check.replaces.edits} edit{check.replaces.edits === 1 ? "" : "s"} stop applying</>}.
                    Undo brings them back.
                  </p>
                )}
                <button className="button button--primary import__load" disabled={!check.ok || loading || checking}
                        onClick={load}>
                  {check.ok ? `Load ${count?.toLocaleString("en-GB") ?? ""} ${count === 1 ? noun.slice(0, -1) : noun}` : "Fix the problems to load"}
                </button>
              </>
            )}
          </aside>

          {check?.preview && (
            <section className="import__preview" aria-labelledby="preview-title">
              <h2 id="preview-title">How the first rows read</h2>
              <div className="table-wrap">
                <table className="table">
                  <thead><tr>
                    <th className="table__head" scope="col">Row</th>
                    {check.preview.columns.map((c) => (
                      <th key={c.key} className={`table__head${c.kind === "number" || c.kind === "integer" ? " table__cell--num" : ""}`} scope="col">{c.label}</th>
                    ))}
                  </tr></thead>
                  <tbody>
                    {check.preview.rows.map((row, i) => (
                      <tr key={i}>
                        <td className="table__cell muted">{check.preview!.file_rows[i]}</td>
                        {row.map((v, k) => {
                          const kind = check.preview!.columns[k].kind;
                          return (
                            <td key={k} className={`table__cell${kind === "number" || kind === "integer" ? " table__cell--num" : ""}`}>
                              {v === null ? <span className="muted">blank</span>
                                : kind === "number" ? formatAmount(v as number, "units")
                                : kind === "date" ? formatValue(v, "date")
                                : kind === "bool" ? (v ? "Yes" : "No") : String(v)}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
