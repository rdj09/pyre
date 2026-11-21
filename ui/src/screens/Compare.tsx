// Compare: any two of the data as loaded, the working copy and the saved versions, side
// by side -- every model's headline figures, the inputs, the layer and contract terms, the
// experience results by layer and year, and which notes differ.

import { ArrowLeftRight } from "lucide-react";
import { useEffect, useState } from "react";
import { formatValue } from "../components/Chart";
import { ApiError, versions, type Comparison } from "../lib/api";
import { formatAmount, formatPercent } from "../lib/format";
import { useStore } from "../lib/store";

function fromSearch(): { a: string; b: string } {
  const params = new URLSearchParams(window.location.search);
  return { a: params.get("a") ?? "original", b: params.get("b") ?? "current" };
}

function signed(value: number | null, unit: string, scale: Parameters<typeof formatAmount>[1]): string {
  if (value === null) return "—";
  if (value === 0) return "no change";
  const sign = value > 0 ? "+" : "−";
  const abs = Math.abs(value);
  const text = unit === "amount" ? formatAmount(abs, scale)
    : unit === "percent" ? `${(abs * 100).toLocaleString("en-GB", { maximumFractionDigits: 2 })} pts`
    : formatValue(abs, unit === "number" ? "factor" : unit);
  return `${sign}${text}`;
}

export function Compare() {
  const store = useStore();
  const { snapshot, prefs } = store;
  const cursor = snapshot?.project?.cursor;
  const busy = snapshot?.calc.busy;
  const [sides, setSides] = useState(fromSearch);
  const [data, setData] = useState<Comparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [onlyChanged, setOnlyChanged] = useState(true);

  useEffect(() => {
    const onNav = () => setSides(fromSearch());
    window.addEventListener("popstate", onNav);
    window.addEventListener("freyja:navigate", onNav);
    return () => {
      window.removeEventListener("popstate", onNav);
      window.removeEventListener("freyja:navigate", onNav);
    };
  }, []);

  useEffect(() => {
    let live = true;
    versions.compare(sides.a, sides.b)
      .then((d) => { if (live) { setData(d); setError(null); } })
      .catch((e) => live && setError(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [sides, cursor, busy]);

  const show = (next: { a: string; b: string }) => {
    window.history.replaceState(null, "", `/compare?a=${encodeURIComponent(next.a)}&b=${encodeURIComponent(next.b)}`);
    setSides(next);
  };
  const choose = (side: "a" | "b", value: string) => show({ ...sides, [side]: value });

  const figures = (data?.figures ?? []).filter((f) => !onlyChanged || (f.change ?? 1) !== 0);
  const amount = (v: number | null, unit: string) =>
    unit === "amount" ? formatAmount(v, prefs.scale) : formatValue(v, unit === "number" ? "factor" : unit);
  const nothing = data && !data.figures.some((f) => f.change !== 0) && !data.layers.length &&
    !data.contract.length && !data.layers_added.length && !data.layers_removed.length &&
    data.inputs.every((i) => i.a === i.b) && !data.notes.length;

  return (
    <div className="page">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">Review</div>
          <h1>Compare</h1>
        </div>
      </div>

      <div className="compare-pick panel">
        <label className="form-field">
          <span className="form-field__label">From</span>
          <select className="input" value={sides.a} onChange={(e) => choose("a", e.target.value)}>
            {(data?.options ?? [{ value: sides.a, label: sides.a }]).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
        <button className="button button--quiet compare-pick__swap" aria-label="Swap the two sides"
                onClick={() => show({ a: sides.b, b: sides.a })}>
          <ArrowLeftRight size={16} />
        </button>
        <label className="form-field">
          <span className="form-field__label">To</span>
          <select className="input" value={sides.b} onChange={(e) => choose("b", e.target.value)}>
            {(data?.options ?? [{ value: sides.b, label: sides.b }]).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
      </div>

      {error && <div className="callout callout--danger" role="alert">{error}</div>}
      {data && (
        <>
          {[data.a, data.b].some((s) => s.updating.length) && (
            <div className="callout compare-note" role="status">
              <div className="callout__body">Still simulating: {[...new Set([...data.a.updating, ...data.b.updating])].join(", ")}. The figures update when the simulation finishes.</div>
            </div>
          )}
          {nothing && <p className="compare-same">{data.a.label} and {data.b.label} are the same.</p>}

          <section className="compare-section" aria-labelledby="cmp-figures">
            <div className="compare-section__head">
              <h2 id="cmp-figures">Results</h2>
              <label className="choice">
                <input type="checkbox" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} />
                Only figures that changed
              </label>
            </div>
            {figures.length ? (
              <div className="table-wrap">
                <table className="table">
                  <thead><tr>
                    <th className="table__head" scope="col">Model</th>
                    <th className="table__head" scope="col">Figure</th>
                    <th className="table__head table__cell--num" scope="col">{data.a.label}</th>
                    <th className="table__head table__cell--num" scope="col">{data.b.label}</th>
                    <th className="table__head table__cell--num" scope="col">Change</th>
                    <th className="table__head table__cell--num" scope="col">Change %</th>
                  </tr></thead>
                  <tbody>
                    {figures.map((f, i) => (
                      <tr key={f.key}>
                        <td className="table__cell">{i === 0 || figures[i - 1].model !== f.model ? f.model : ""}</td>
                        <td className="table__cell">{f.label}</td>
                        <td className="table__cell table__cell--num">{amount(f.a, f.unit)}</td>
                        <td className="table__cell table__cell--num">{amount(f.b, f.unit)}</td>
                        <td className="table__cell table__cell--num">{signed(f.change, f.unit, prefs.scale)}</td>
                        <td className="table__cell table__cell--num">
                          {f.change_pct === null || f.change === 0 ? "" : `${f.change_pct > 0 ? "+" : "−"}${formatPercent(Math.abs(f.change_pct))}`}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="muted">No figure differs.</p>}
          </section>

          <section className="compare-section" aria-labelledby="cmp-inputs">
            <h2 id="cmp-inputs">Inputs</h2>
            <div className="compare-grid">
              <div className="table-wrap">
                <table className="table">
                  <thead><tr>
                    <th className="table__head" scope="col">Data</th>
                    <th className="table__head table__cell--num" scope="col">{data.a.label}</th>
                    <th className="table__head table__cell--num" scope="col">{data.b.label}</th>
                  </tr></thead>
                  <tbody>
                    {data.inputs.map((r) => (
                      <tr key={r.label} className={r.a === r.b ? "table__row--inactive" : undefined}>
                        <td className="table__cell">{r.label}</td>
                        <td className="table__cell table__cell--num">{amount(r.a, r.unit)}</td>
                        <td className="table__cell table__cell--num">{amount(r.b, r.unit)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="table-wrap">
                <table className="table">
                  <thead><tr>
                    <th className="table__head" scope="col">Terms</th>
                    <th className="table__head" scope="col">Field</th>
                    <th className="table__head table__cell--num" scope="col">{data.a.label}</th>
                    <th className="table__head table__cell--num" scope="col">{data.b.label}</th>
                  </tr></thead>
                  <tbody>
                    {data.contract.map((c) => (
                      <tr key={`c-${c.field}`}>
                        <td className="table__cell">Contract</td>
                        <td className="table__cell">{c.field}</td>
                        <td className="table__cell table__cell--num">{c.a}</td>
                        <td className="table__cell table__cell--num">{c.b}</td>
                      </tr>
                    ))}
                    {data.layers.map((c, i) => (
                      <tr key={`l-${i}`}>
                        <td className="table__cell">{c.layer}</td>
                        <td className="table__cell">{c.field}</td>
                        <td className="table__cell table__cell--num">{c.a}</td>
                        <td className="table__cell table__cell--num">{c.b}</td>
                      </tr>
                    ))}
                    {data.layers_added.map((name) => (
                      <tr key={`a-${name}`}><td className="table__cell">{name}</td><td className="table__cell" colSpan={3}>Added</td></tr>
                    ))}
                    {data.layers_removed.map((name) => (
                      <tr key={`r-${name}`}><td className="table__cell">{name}</td><td className="table__cell" colSpan={3}>Removed</td></tr>
                    ))}
                    {!data.contract.length && !data.layers.length && !data.layers_added.length && !data.layers_removed.length && (
                      <tr><td className="table__cell muted" colSpan={4}>The contract and layer terms are the same.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          {data.results.length > 0 && (
            <section className="compare-section" aria-labelledby="cmp-results">
              <h2 id="cmp-results">Ceded incurred by layer and year</h2>
              <div className="table-wrap">
                <table className="table">
                  <thead><tr>
                    <th className="table__head" scope="col">Layer</th>
                    <th className="table__head" scope="col">Year</th>
                    <th className="table__head table__cell--num" scope="col">{data.a.label}</th>
                    <th className="table__head table__cell--num" scope="col">{data.b.label}</th>
                    <th className="table__head table__cell--num" scope="col">Change</th>
                    <th className="table__head table__cell--num" scope="col">Loss ratio, {data.a.label}</th>
                    <th className="table__head table__cell--num" scope="col">Loss ratio, {data.b.label}</th>
                  </tr></thead>
                  <tbody>
                    {data.results.map((r) => (
                      <tr key={`${r.layer}-${r.year}`} className={r.a === r.b ? "table__row--inactive" : undefined}>
                        <td className="table__cell">{r.layer}</td>
                        <td className="table__cell">{r.year}</td>
                        <td className="table__cell table__cell--num">{formatAmount(r.a, prefs.scale)}</td>
                        <td className="table__cell table__cell--num">{formatAmount(r.b, prefs.scale)}</td>
                        <td className="table__cell table__cell--num">{r.a === null || r.b === null ? "—" : signed(r.b - r.a, "amount", prefs.scale)}</td>
                        <td className="table__cell table__cell--num">{formatPercent(r.lr_a)}</td>
                        <td className="table__cell table__cell--num">{formatPercent(r.lr_b)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {data.notes.length > 0 && (
            <section className="compare-section" aria-labelledby="cmp-notes">
              <h2 id="cmp-notes">Notes that differ</h2>
              <p>{data.notes.join(", ")}.</p>
            </section>
          )}
        </>
      )}
    </div>
  );
}
