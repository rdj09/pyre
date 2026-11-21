// Contract and layers: the contract's terms and each layer's, edited in place. Each field
// saves on its own (one change, undoable); the reinstatement schedule saves as one change;
// adding and removing a layer can be undone too.

import { AlertTriangle, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Field, type SaveResult } from "../components/Field";
import {
  ApiError, forms, type ContractDetail, type FormField, type LayerDetail, type Snapshot,
} from "../lib/api";
import { formatDate, formatTimestamp } from "../lib/format";
import { useStore } from "../lib/store";

type Selection = "contract" | "new" | number;

const ORDINAL = ["1st", "2nd", "3rd"];
const ordinal = (n: number) => ORDINAL[n - 1] ?? `${n}th`;

function groups(fields: FormField[]): [string, FormField[]][] {
  const out: [string, FormField[]][] = [];
  for (const field of fields) {
    const name = field.group ?? "";
    const last = out[out.length - 1];
    if (last && last[0] === name) last[1].push(field);
    else out.push([name, [field]]);
  }
  return out;
}

export function useSaver() {
  const store = useStore();
  return useCallback(async (command: () => Promise<{ state: Snapshot }>): Promise<SaveResult> => {
    try {
      const result = await command();
      store.accept(result.state);
      return null;
    } catch (error) {
      return error instanceof ApiError ? error.message : String(error);
    }
  }, [store]);
}

export function Contract() {
  const store = useStore();
  const { snapshot } = store;
  const cursor = snapshot?.project?.cursor;
  const [detail, setDetail] = useState<ContractDetail | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [selection, setSelection] = useState<Selection>("contract");

  useEffect(() => {
    let live = true;
    forms.contract()
      .then((d) => { if (live) { setDetail(d); setFailed(null); } })
      .catch((e) => live && setFailed(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [cursor]);

  // A new selection starts at the top of its form.
  useEffect(() => {
    document.getElementById("main")?.scrollTo({ top: 0 });
  }, [selection]);

  // A selected layer that has gone (undo of an add, a removal) falls back to the contract.
  useEffect(() => {
    if (detail && typeof selection === "number" && !detail.layers.some((l) => l.id === selection)) {
      setSelection("contract");
    }
  }, [detail, selection]);

  if (failed) return <div className="page"><div className="callout callout--danger">{failed}</div></div>;
  if (!detail || !snapshot) return <div className="page"><p className="muted">Loading the contract.</p></div>;

  const shorthand = new Map(snapshot.layers.map((l) => [l.id, l.shorthand]));
  const layer = typeof selection === "number" ? detail.layers.find((l) => l.id === selection) : undefined;
  const contract = snapshot.contract;

  return (
    <div className="page">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">Inputs</div>
          <h1>Contract and layers</h1>
        </div>
      </div>

      <div className="editor">
        <nav className="editor__list" aria-label="Contract and layers">
          <button className={`editor__item${selection === "contract" ? " editor__item--active" : ""}`}
                  aria-current={selection === "contract" ? "true" : undefined}
                  onClick={() => setSelection("contract")}>
            <span className="editor__item-name">{contract ? contract.id : "Contract"}</span>
            <span className="editor__item-meta">
              {contract
                ? `${formatDate(contract.inception)} to ${formatDate(contract.expiration)}`
                : "Not set up yet"}
            </span>
            {detail.contract?.fields.some((f) => f.edited) && <span className="grid__dot" aria-label="edited" />}
          </button>

          <div className="editor__group-label" id="layers-label">Layers</div>
          <ul className="editor__layers" aria-labelledby="layers-label">
            {detail.layers.map((l) => {
              const edits = l.fields.filter((f) => f.edited).length;
              return (
                <li key={l.id}>
                  <button className={`editor__item${selection === l.id ? " editor__item--active" : ""}`}
                          aria-current={selection === l.id ? "true" : undefined}
                          onClick={() => setSelection(l.id)}>
                    <span className="editor__item-name">{l.name}</span>
                    <span className="editor__item-meta">{shorthand.get(l.id) ?? l.type_label}</span>
                    <span className="editor__item-trail">
                      {l.warnings.length > 0 && (
                        <AlertTriangle size={14} className="editor__warn" aria-label={`${l.warnings.length} to check`} />
                      )}
                      {l.added && <span className="chip chip--edited">Added</span>}
                      {!l.added && edits > 0 && <span className="grid__dot" aria-label={`${edits} edited`} />}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          {detail.layers.length === 0 && <p className="muted editor__none">No layers yet.</p>}
          <button className={`button button--small editor__add${selection === "new" ? " editor__add--active" : ""}`}
                  disabled={!detail.contract}
                  title={detail.contract ? undefined : "Set up the contract first"}
                  onClick={() => setSelection("new")}>
            <Plus size={14} aria-hidden="true" /> Add a layer
          </button>

          {detail.removed.length > 0 && <Removed detail={detail} />}

          {detail.tower.map((note) => (
            <div key={note} className="callout callout--warning editor__note">
              <AlertTriangle size={16} aria-hidden="true" />
              <div className="callout__body">{note}</div>
            </div>
          ))}
        </nav>

        <section className="panel editor__form" aria-live="polite">
          {selection === "contract" && (detail.contract
            ? <ContractForm fields={detail.contract.fields} />
            : <NewContract fields={detail.new_contract!.fields} />)}
          {selection === "new" && (
            <NewLayer detail={detail} onAdded={(id) => setSelection(id)}
                      onCancel={() => setSelection(detail.layers[0]?.id ?? "contract")} />
          )}
          {layer && <LayerForm key={layer.id} layer={layer} currency={detail.currency} />}
        </section>
      </div>
    </div>
  );
}

function Removed({ detail }: { detail: ContractDetail }) {
  const store = useStore();
  const restore = (id: number, name: string) => {
    store.run(() => forms.restoreLayer(id)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Restored ${name}.`, "success", { label: "Undo", run: store.undo });
    });
  };
  return (
    <div className="editor__removed">
      <div className="editor__group-label">Removed</div>
      <ul className="editor__layers">
        {detail.removed.map((r) => (
          <li key={r.id} className="editor__removed-item">
            <span className="editor__removed-name">{r.name}</span>
            <button className="button button--quiet button--small" onClick={() => restore(r.id, r.name)}
                    title={`Removed by ${r.by}, ${formatTimestamp(r.at)}`}>
              <RotateCcw size={14} aria-hidden="true" /> Restore
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function FieldGroups({ fields, render }: {
  fields: FormField[];
  render: (field: FormField) => React.ReactNode;
}) {
  return (
    <>
      {groups(fields).map(([name, items]) => (
        <fieldset key={name} className="form-group">
          {name && <legend className="form-group__legend">{name}</legend>}
          <div className="form-group__fields">{items.map(render)}</div>
        </fieldset>
      ))}
    </>
  );
}

function ContractForm({ fields }: { fields: FormField[] }) {
  const store = useStore();
  const saver = useSaver();
  const revert = (field: FormField) => {
    store.run(() => forms.revert("contract", "contract", field.key)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Reverted the ${field.label.toLowerCase()}.`, "success", { label: "Undo", run: store.undo });
    });
  };
  const focus = (field: FormField) => store.select({
    entity: "contract", key: "contract", field: field.key, label: field.label, rowLabel: "Contract",
  });
  return (
    <>
      <div className="editor__form-head"><h2>Contract</h2></div>
      <div className="editor__form-body">
        <FieldGroups fields={fields} render={(field) => {
          if (field.kind === "fx") {
            return <FxField key={field.key} field={field}
                            onSave={(value) => saver(() => forms.setContractField(field.key, value))}
                            onRevert={() => revert(field)} />;
          }
          return (
            <Field key={field.key} field={field} disabled={field.applies === false}
                   onFocus={() => focus(field)}
                   onSave={(value) => saver(() => forms.setContractField(field.key, value))}
                   onRevert={() => revert(field)}
                   footer={field.applies === false && field.reason
                     ? <div className="form-field__help">{field.reason}</div> : undefined} />
          );
        }} />
      </div>
    </>
  );
}

/** Local form state for a form that is sent whole (a new contract, a new layer). */
function useDraft(initial: Record<string, unknown>) {
  const [values, setValues] = useState(initial);
  const set = useCallback(async (key: string, value: unknown): Promise<SaveResult> => {
    setValues((v) => ({ ...v, [key]: value }));
    return null;
  }, []);
  return [values, set, setValues] as const;
}

function NewContract({ fields }: { fields: FormField[] }) {
  const store = useStore();
  const initial = useMemo(() => Object.fromEntries(fields.map((f) => [f.key, f.value])), [fields]);
  const [values, set] = useDraft(initial);
  const [error, setError] = useState<string | null>(null);
  const create = async () => {
    try {
      const r = await forms.createContract(values);
      store.accept(r.state);
      store.toast("Contract created. Add its layers next.", "success");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const clause = values.indexation_clause;
  return (
    <form onSubmit={(e) => { e.preventDefault(); create(); }}>
      <div className="editor__form-head">
        <h2>Set up the contract</h2>
      </div>
      <div className="editor__form-body">
        <p className="muted editor__intro">Its period sets the base year for trending; its layers
          come next.</p>
        <FieldGroups fields={fields} render={(field) => {
          const live = { ...field, value: values[field.key] };
          if (field.kind === "fx") {
            return <FxField key={field.key} field={live} onSave={(v) => set(field.key, v)} />;
          }
          const off = field.key === "indexation_margin" && clause === "FULL_INDEXATION";
          return <Field key={field.key} field={live} disabled={off}
                        onSave={(v) => set(field.key, v)} />;
        }} />
        {error && <div className="callout callout--danger" role="alert">{error}</div>}
      </div>
      <div className="editor__form-foot">
        <button type="submit" className="button button--primary">Create the contract</button>
      </div>
    </form>
  );
}

function NewLayer({ detail, onAdded, onCancel }: {
  detail: ContractDetail;
  onAdded: (id: number) => void;
  onCancel: () => void;
}) {
  const store = useStore();
  const [values, set] = useDraft(detail.suggested);
  const [error, setError] = useState<string | null>(null);
  const type = String(values.layer_type ?? "EXCESS_OF_LOSS");
  const fields = detail.new_layer[type] ?? [];
  const add = async () => {
    const sent: Record<string, unknown> = {};
    for (const f of fields) sent[f.key] = values[f.key] ?? f.value;
    try {
      const r = await forms.addLayer(sent);
      store.accept(r.state);
      store.toast(`Added ${String(sent.layer_name || "the layer")}.`, "success",
        { label: "Undo", run: store.undo });
      onAdded(r.id);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  return (
    <form onSubmit={(e) => { e.preventDefault(); add(); }}>
      <div className="editor__form-head">
        <h2>Add a layer</h2>
        <button type="button" className="button button--quiet button--small editor__head-action"
                onClick={onCancel} aria-label="Cancel adding a layer"><X size={16} /></button>
      </div>
      <div className="editor__form-body">
        <p className="muted editor__intro">It starts on top of the highest layer. Reinstatements are
          set once it is added.</p>
        <FieldGroups fields={fields} render={(field) => (
          <Field key={field.key} field={{ ...field, value: values[field.key] ?? field.value }}
                 onSave={(v) => set(field.key, v)} />
        )} />
        {error && <div className="callout callout--danger" role="alert">{error}</div>}
      </div>
      <div className="editor__form-foot">
        <button type="submit" className="button button--primary">Add the layer</button>
        <button type="button" className="button" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function LayerForm({ layer, currency }: { layer: LayerDetail; currency: string }) {
  const store = useStore();
  const saver = useSaver();
  const byKey = new Map(layer.fields.map((f) => [f.key, f]));
  const revert = (field: FormField) => {
    store.run(() => forms.revert("layers", String(layer.id), field.key)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Reverted ${layer.name} ${field.label.toLowerCase()}.`, "success",
        { label: "Undo", run: store.undo });
    });
  };
  const remove = () => {
    store.run(() => forms.removeLayer(layer.id)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Removed ${layer.name}.`, "info", { label: "Undo", run: store.undo });
    });
  };
  const focus = (field: FormField) => store.select({
    entity: "layers", key: String(layer.id), field: field.key, label: field.label, rowLabel: layer.name,
  });
  const save = (field: FormField) => (value: unknown) =>
    saver(() => forms.setLayerField(layer.id, field.key, value));
  const shown = layer.fields.filter((f) => f.key !== "reinstatement_cost");

  return (
    <>
      <div className="editor__form-head">
        <h2>{layer.name}</h2>
        <span className="chip chip--neutral">{layer.type_label}</span>
        {layer.added && <span className="chip chip--edited">Added</span>}
        <button className="button button--quiet button--small button--danger editor__head-action"
                onClick={remove}>
          <Trash2 size={14} aria-hidden="true" /> Remove the layer
        </button>
      </div>
      <div className="editor__form-body">
        {layer.warnings.map((w) => (
          <div key={w} className="callout callout--warning">
            <AlertTriangle size={16} aria-hidden="true" />
            <div className="callout__body">{w}</div>
          </div>
        ))}
        <FieldGroups fields={shown} render={(field) => {
          if (field.key === "number_of_reinstatements") {
            return <Reinstatements key={field.key} layer={layer} count={field}
                                   rates={byKey.get("reinstatement_cost")!}
                                   onRevert={revert} onFocus={focus} />;
          }
          return (
            <Field key={field.key} field={field} onSave={save(field)} onRevert={() => revert(field)}
                   onFocus={() => focus(field)}
                   suffix={field.kind === "amount" && currency ? `(${currency})` : undefined} />
          );
        }} />
        {layer.unused.length > 0 && (
          <p className="editor__unused">
            Not used by {articled(layer.type_label)}: {layer.unused.join(", ").toLowerCase()}.
          </p>
        )}
        {layer.capacity !== null && (
          <p className="editor__unused">
            The most this layer pays in a year: <strong className="num">{layer.capacity.toLocaleString("en-GB")}</strong>.
          </p>
        )}
      </div>
    </>
  );
}

function articled(label: string): string {
  return /^[aeiou]/i.test(label) ? `an ${label.toLowerCase()}` : `a ${label.toLowerCase()}`;
}

/** The number of reinstatements and the rate of each, saved together as one change. */
function Reinstatements({ layer, count, rates, onRevert, onFocus }: {
  layer: LayerDetail;
  count: FormField;
  rates: FormField;
  onRevert: (field: FormField) => void;
  onFocus: (field: FormField) => void;
}) {
  const saver = useSaver();
  const n = Number(count.value ?? 0);
  const schedule = (rates.value ?? {}) as Record<string, number>;
  const saveCount = (value: unknown) => {
    const next = Number(value ?? 0);
    const kept: Record<string, number> = {};
    for (let i = 1; i <= next; i++) kept[String(i)] = schedule[String(i)] ?? 1;  // new: 100%
    return saver(() => forms.setLayerFields(layer.id, {
      number_of_reinstatements: next, reinstatement_cost: kept,
    }));
  };
  const saveRate = (i: number) => (value: unknown) => {
    const next = { ...schedule };
    if (value === null) delete next[String(i)];
    else next[String(i)] = value as number;
    return saver(() => forms.setLayerFields(layer.id, { reinstatement_cost: next }));
  };
  return (
    <div className="reinstatements">
      <Field field={count} onSave={saveCount} onRevert={() => onRevert(count)}
             onFocus={() => onFocus(count)} />
      {n > 0 && (
        <div className="reinstatements__rates" role="group" aria-label="Reinstatement rates">
          {Array.from({ length: n }, (_, k) => k + 1).map((i) => (
            <Field key={i} compact
                   field={{
                     key: `rate-${i}`, label: `${ordinal(i)} at`, kind: "percent",
                     value: schedule[String(i)] ?? null, placeholder: "free",
                   }}
                   onFocus={() => onFocus(rates)}
                   onSave={saveRate(i)} />
          ))}
          <div className="form-field__help reinstatements__help">{rates.help}</div>
          {rates.edited && (
            <div className="form-field__was">
              Rates were {describeRates(rates.edited.original)}.
              <button type="button" className="form-field__revert" onClick={() => onRevert(rates)}>
                <RotateCcw size={12} aria-hidden="true" /> Revert
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function describeRates(value: unknown): string {
  const entries = Object.entries((value ?? {}) as Record<string, number>);
  if (!entries.length) return "all free";
  return entries.sort(([a], [b]) => Number(a) - Number(b))
    .map(([k, v]) => `${ordinal(Number(k))} ${+(v * 100).toFixed(4)}%`).join(", ");
}

/** Exchange rates: a currency and its rate per row, saved whole once every row is complete. */
function FxField({ field, onSave, onRevert }: {
  field: FormField;
  onSave: (value: Record<string, number>) => Promise<SaveResult>;
  onRevert?: () => void;
}) {
  const fromValue = () => Object.entries((field.value ?? {}) as Record<string, number>)
    .map(([code, rate]) => ({ code, rate: String(rate) }));
  const [rows, setRows] = useState(fromValue);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { setRows(fromValue()); }, [JSON.stringify(field.value)]); // eslint-disable-line react-hooks/exhaustive-deps

  const commit = async (next = rows) => {
    if (next.some((r) => !r.code.trim() || !r.rate.trim())) return;  // wait for the row
    const value: Record<string, number> = {};
    for (const r of next) {
      const rate = Number(r.rate.replace(/,/g, ""));
      if (!Number.isFinite(rate)) {
        setError(`Enter a number for the ${r.code.toUpperCase()} rate.`);
        return;
      }
      value[r.code.trim().toUpperCase()] = rate;
    }
    if (JSON.stringify(value) === JSON.stringify(field.value)) {
      setError(null);
      return;
    }
    setError(await onSave(value));
  };
  const update = (i: number, part: "code" | "rate", text: string) =>
    setRows((rs) => rs.map((r, k) => (k === i ? { ...r, [part]: text } : r)));

  return (
    <div className={`form-field form-field--wide${field.edited ? " form-field--edited" : ""}`}>
      <div className="form-field__label" id={`fx-${field.key}`}>{field.label}</div>
      <table className="fx" aria-labelledby={`fx-${field.key}`}>
        <thead><tr><th scope="col">Currency</th><th scope="col">Rate</th><th /></tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              <td><input className="input fx__code" value={r.code} maxLength={3} aria-label="Currency code"
                         onChange={(e) => update(i, "code", e.target.value)} onBlur={() => commit()} /></td>
              <td><input className="input fx__rate" value={r.rate} inputMode="decimal" aria-label={`Rate for ${r.code || "this currency"}`}
                         onChange={(e) => update(i, "rate", e.target.value)} onBlur={() => commit()}
                         onKeyDown={(e) => { if (e.key === "Enter") commit(); }} /></td>
              <td>
                {rows.length > 1 && (
                  <button type="button" className="button button--quiet button--small"
                          aria-label={`Remove ${r.code || "this currency"}`}
                          onClick={() => { const next = rows.filter((_, k) => k !== i); setRows(next); commit(next); }}>
                    <X size={14} />
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="button button--quiet button--small fx__add"
              onClick={() => setRows((rs) => [...rs, { code: "", rate: "" }])}>
        <Plus size={14} aria-hidden="true" /> Add a currency
      </button>
      {error && <div className="form-field__error" role="alert">{error}</div>}
      {field.edited && onRevert && (
        <div className="form-field__was">
          Was {Object.entries((field.edited.original ?? {}) as Record<string, number>)
            .map(([k, v]) => `${k} ${v}`).join(", ")}.
          <button type="button" className="form-field__revert" onClick={onRevert}>
            <RotateCcw size={12} aria-hidden="true" /> Revert
          </button>
        </div>
      )}
      {field.help && <div className="form-field__help">{field.help}</div>}
    </div>
  );
}
