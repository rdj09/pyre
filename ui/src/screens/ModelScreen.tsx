// A model's screen: its settings on the left (each saves on its own, undoable, and the
// model recalculates), its results on the right -- headline figures, the run's notes,
// the burn cost's per-year table, the charts and the output tables. While a model
// updates, the last results stay on screen, dimmed, with the progress.

import { AlertTriangle, Info, NotebookPen, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import { ChartGrid, DataTable, formatValue } from "../components/Chart";
import { Field } from "../components/Field";
import { ApiError, models, type FormField, type ModelPage, type YearTable } from "../lib/api";
import { formatAmount } from "../lib/format";
import { type Route, useRouter } from "../lib/router";
import { useStore } from "../lib/store";
import { useSaver } from "./Contract";

function groups(fields: FormField[]): [string, FormField[]][] {
  const out: [string, FormField[]][] = [];
  for (const f of fields) {
    const last = out[out.length - 1];
    if (last && last[0] === (f.group ?? "")) last[1].push(f);
    else out.push([f.group ?? "", [f]]);
  }
  return out;
}

export function ModelScreen({ model }: { route: Route; model: string }) {
  const store = useStore();
  const { navigate } = useRouter();
  const { snapshot } = store;
  const status = snapshot?.models[model];
  const cursor = snapshot?.project?.cursor;
  const [page, setPage] = useState<ModelPage | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    models.page(model)
      .then((p) => { if (live) { setPage(p); setFailed(null); } })
      .catch((e) => live && setFailed(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [model, cursor, status?.state, status?.badge]);

  if (failed) return <div className="page"><div className="callout callout--danger">{failed}</div></div>;
  if (!page || !snapshot) return <div className="page"><p className="muted">Loading.</p></div>;

  const updating = status?.state === "updating";
  const failedRun = status?.state === "failed";
  const progress = status?.progress;

  return (
    <div className="page page--wide">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">Analysis{page.layer ? `, for ${page.layer}` : ""}</div>
          <h1>{page.title}</h1>
          <p className="page__intro">{page.intro}</p>
        </div>
        <div className="page__actions">
          {updating && (
            <span className="calc-pill calc-pill--updating" role="status">
              <span className="calc-pill__dot" />
              {progress ? `Simulating ${progress.done.toLocaleString("en-GB")} of ${progress.total.toLocaleString("en-GB")} years` : "Updating"}
            </span>
          )}
          {failedRun && <span className="calc-pill calc-pill--failed" role="status"><span className="calc-pill__dot" />Did not run</span>}
          <button className="button button--small" onClick={() => { store.setInspectorTab("notes"); store.setInspectorOpen(true); }}>
            <NotebookPen size={14} aria-hidden="true" /> Notes
          </button>
        </div>
      </div>

      {!page.ready && (
        <div className="callout callout--warning model__callout">
          <AlertTriangle size={16} aria-hidden="true" />
          <div className="callout__body">The models run once there are claims, exposures and a contract with at least one layer.</div>
          <div className="callout__actions">
            <button className="button button--small" onClick={() => navigate("contract")}>Contract and layers</button>
          </div>
        </div>
      )}
      {page.frozen && (
        <div className="callout model__callout">
          <Info size={16} aria-hidden="true" />
          <div className="callout__body">The charts show the saved version you restored, as it was saved. A change to an input or setting brings them back to live.</div>
        </div>
      )}

      <div className={`model${page.settings.length ? "" : " model--no-settings"}`}>
        {page.settings.length > 0 && <Settings page={page} />}
        <div className={`model__results${updating ? " model__results--updating" : ""}`} aria-busy={updating}>
          {page.headline.length > 0 && (
            <div className="stat-row">
              {page.headline.map((h) => (
                <div key={h.key} className="stat">
                  <div className="stat__label">{h.label}</div>
                  <div className="stat__value">
                    {typeof h.value === "string" ? h.value
                      : h.unit === "amount" ? formatAmount(h.value, store.prefs.scale)
                      : formatValue(h.value, h.unit === "number" ? "factor" : h.unit)}
                  </div>
                </div>
              ))}
            </div>
          )}

          {page.running && page.running.length > 0 && (
            <section className="model__section" aria-label="Running estimates">
              <h2 className="model__heading">Running estimates</h2>
              <DataTable caption="Running estimates" table={{
                columns: [{ key: "layer", label: "Layer", unit: "text" },
                  { key: "mean", label: "Mean ceded loss a year", unit: "amount" },
                  { key: "std_error", label: "Standard error", unit: "amount" },
                  { key: "p99", label: "99th percentile", unit: "amount" }],
                rows: page.running.map((r) => [r.layer, r.mean, r.std_error, r.p99]),
              }} />
            </section>
          )}

          {page.notes.length > 0 && (
            <ul className="model__notes" aria-label="Notes from the run">
              {page.notes.map((n) => (
                <li key={n} className={`model__note${/fail|could not|unavailable|no weighted|undefined/i.test(n) ? " model__note--warn" : ""}`}>
                  {/fail|could not|unavailable|no weighted|undefined/i.test(n)
                    ? <AlertTriangle size={14} aria-hidden="true" /> : <Info size={14} aria-hidden="true" />}
                  <span>{n}</span>
                </li>
              ))}
            </ul>
          )}

          {page.years && page.years.rows.length > 0 && <Years table={page.years} />}

          {page.charts.length > 0 && <ChartGrid charts={page.charts} />}

          {page.tables.map((t) => (
            <section key={t.key} className="model__section" aria-labelledby={`table-${t.key}`}>
              <h2 id={`table-${t.key}`} className="model__heading">{t.title}</h2>
              <DataTable table={t.table} caption={t.title} />
            </section>
          ))}
        </div>
      </div>
    </div>
  );
}

function Settings({ page }: { page: ModelPage }) {
  const store = useStore();
  const saver = useSaver();
  const edited = page.settings.filter((f) => f.edited).length;
  const reset = (key?: string, label?: string) => {
    store.run(() => models.reset(page.key, key)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(key ? `Reset the ${label?.toLowerCase()} to its default.` : `Reset every ${page.title.toLowerCase()} setting to its default.`,
        "success", { label: "Undo", run: store.undo });
    });
  };
  return (
    <aside className="model__settings panel" aria-label={`${page.title} settings`}>
      <div className="model__settings-head">
        <h2>Settings</h2>
        {edited > 0 && (
          <button className="button button--quiet button--small" onClick={() => reset()}>
            <RotateCcw size={14} aria-hidden="true" /> Reset all
          </button>
        )}
      </div>
      {groups(page.settings).map(([name, fields]) => (
        <fieldset key={name} className="form-group model__group">
          {name && <legend className="form-group__legend">{name}</legend>}
          <div className="model__fields">
            {fields.map((f) => {
              const save = (value: unknown) => saver(() => models.set(page.key, f.key, value));
              const footer = f.applies === false && f.reason
                ? <div className="form-field__help">{f.reason}</div> : undefined;
              if (f.kind === "multi") {
                return <Choices key={f.key} field={f} onSave={save} onReset={() => reset(f.key, f.label)} />;
              }
              if (f.kind === "bool") {
                return <Toggle key={f.key} field={f} onSave={save} onReset={() => reset(f.key, f.label)} />;
              }
              const kind = f.kind === "year" ? "select" : f.kind;
              return (
                <Field key={f.key} field={{ ...f, kind: kind as FormField["kind"] }}
                       disabled={f.applies === false} wasPrefix="Default"
                       onSave={save} onRevert={() => reset(f.key, f.label)} footer={footer} />
              );
            })}
          </div>
        </fieldset>
      ))}
    </aside>
  );
}

function Choices({ field, onSave, onReset }: {
  field: FormField; onSave: (v: unknown) => Promise<string | null>; onReset: () => void;
}) {
  const chosen = (field.value as unknown[]) ?? [];
  const [error, setError] = useState<string | null>(null);
  const toggle = async (value: unknown, on: boolean) => {
    const next = (field.options ?? []).map((o) => o.value)
      .filter((v) => (v === value ? on : chosen.includes(v)));
    setError(await onSave(next));
  };
  return (
    <fieldset className={`choices${field.edited ? " choices--edited" : ""}`}>
      <legend className="form-field__label">{field.label}</legend>
      {(field.options ?? []).map((o) => (
        <label key={String(o.value)} className="choice">
          <input type="checkbox" checked={chosen.includes(o.value)}
                 onChange={(e) => toggle(o.value, e.target.checked)} />
          {o.label}
        </label>
      ))}
      {error && <div className="form-field__error" role="alert">{error}</div>}
      {field.edited && (
        <div className="form-field__was">
          Default {((field.edited.original as unknown[]) ?? []).map((v) => field.options?.find((o) => o.value === v)?.label ?? String(v)).join(", ")}.
          <button type="button" className="form-field__revert" onClick={onReset}><RotateCcw size={12} aria-hidden="true" /> Reset</button>
        </div>
      )}
      {field.help && <div className="form-field__help">{field.help}</div>}
    </fieldset>
  );
}

function Toggle({ field, onSave, onReset }: {
  field: FormField; onSave: (v: unknown) => Promise<string | null>; onReset: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  return (
    <div className={`toggle-field${field.edited ? " toggle-field--edited" : ""}`}>
      <label className="choice">
        <input type="checkbox" checked={!!field.value}
               onChange={async (e) => setError(await onSave(e.target.checked))} />
        <span className="form-field__label">{field.label}</span>
      </label>
      {error && <div className="form-field__error" role="alert">{error}</div>}
      {field.edited && (
        <div className="form-field__was">
          Default {field.edited.original ? "on" : "off"}.
          <button type="button" className="form-field__revert" onClick={onReset}><RotateCcw size={12} aria-hidden="true" /> Reset</button>
        </div>
      )}
      {field.help && <div className="form-field__help">{field.help}</div>}
    </div>
  );
}

/** The burn cost's per-year inputs, with each year's results beside them. */
function Years({ table }: { table: YearTable }) {
  const saver = useSaver();
  const save = (year: number, column: string) => (value: unknown) =>
    saver(() => models.setYear(year, column, value));
  const units: Record<string, string> = { percent: "percent", amount: "amount", factor: "factor" };
  return (
    <section className="model__section" aria-labelledby="years-title">
      <h2 id="years-title" className="model__heading">Each year</h2>
      <p className="model__lead">Set a year's method, a priori, weight or factor here; a gold cell is that year's own value. Untick a year to leave it out of the Cape Cod ELR or the weighted burn cost. Reported is the year's layer loss after the annual terms; To ultimate is its development factor.</p>
      <div className="table-wrap">
        <table className="table years">
          <thead>
            <tr>
              <th className="table__head" scope="col">Year</th>
              {table.columns.map((c) => <th key={c.key} className="table__head" scope="col">{c.label}</th>)}
              {table.results.map((c, i) => (
                <th key={c.key} className={`table__head table__cell--num${i === 0 ? " years__first-result" : ""}`} scope="col">{c.label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.rows.map((row) => (
              <tr key={row.year}>
                <th className="table__cell" scope="row">{row.year}</th>
                {table.columns.map((c) => {
                  const own = row.own.includes(c.key);
                  const disabled = row.disabled.includes(c.key);
                  const label = `${row.year} ${c.label.toLowerCase()}`;
                  if (c.kind === "bool") {
                    return (
                      <td key={c.key} className="table__cell years__check">
                        <input type="checkbox" aria-label={label} checked={!!row.values[c.key]}
                               onChange={(e) => save(row.year, c.key)(e.target.checked)} />
                      </td>
                    );
                  }
                  return (
                    <td key={c.key} className={`table__cell years__input${own ? " years__input--own" : ""}`}>
                      <div className="years__cell">
                        <Field compact hideLabel disabled={disabled}
                               field={{ key: c.key, label, kind: c.kind as FormField["kind"], value: row.values[c.key], options: c.options }}
                               onSave={save(row.year, c.key)} />
                        {own && c.key !== "weight" && c.key !== "manual_dev" && (
                          <button className="button button--quiet button--small years__reset" title="Use the default"
                                  aria-label={`${label}: use the default`} onClick={() => save(row.year, c.key)(null)}>
                            <RotateCcw size={12} />
                          </button>
                        )}
                      </div>
                    </td>
                  );
                })}
                {table.results.map((c, i) => (
                  <td key={c.key} className={`table__cell table__cell--num${i === 0 ? " years__first-result" : ""}`}>
                    {formatValue(row.results?.[c.key] ?? null, units[c.kind] ?? c.kind)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
