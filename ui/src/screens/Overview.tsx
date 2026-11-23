import { useEffect, useState } from "react";
import { LayerTower } from "../components/LayerTower";
import { api, type Change } from "../lib/api";
import { formatAmount, formatDate, formatTimestamp, yearsText } from "../lib/format";
import { useRouter } from "../lib/router";
import { useStore } from "../lib/store";
import { LEGAL_LINE } from "../lib/brand";

function num(text: string): string {
  const n = Number(text);
  return text !== "" && Number.isFinite(n) ? n.toLocaleString("en-GB", { maximumFractionDigits: 4 })
    : text || "blank";
}

function describe(change: Change): string {
  if (change.kind === "set") {
    return `${change.record_label} ${change.field_label}: ${num(change.before)} to ${num(change.after)}`;
  }
  if (change.kind === "load_dataset") return `Loaded ${change.entity}: ${change.after}`;
  if (change.kind === "undo") return "Undo";
  if (change.kind === "redo") return "Redo";
  return `${change.kind.replace(/_/g, " ")} ${change.entity}`.trim();
}

export function Overview() {
  const { snapshot, prefs } = useStore();
  const { navigate } = useRouter();
  const [changes, setChanges] = useState<Change[]>([]);
  const cursor = snapshot?.project?.cursor;

  useEffect(() => {
    let live = true;
    api.changes(5).then((c) => live && setChanges(c)).catch(() => {});
    return () => { live = false; };
  }, [cursor]);

  if (!snapshot?.project) return null;
  const { contract, layers, data, summary } = snapshot;
  const claims = data.claims;
  const exposures = data.exposures;

  return (
    <div className="page">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">{contract?.cedent || "No cedent yet"}</div>
          <h1>{contract?.description || contract?.id || snapshot.project.name}</h1>
          {contract && (
            <div className="contract-facts">
              <div><div className="fact__label">Contract</div><div className="fact__value">{contract.id}</div></div>
              <div><div className="fact__label">Period</div><div className="fact__value">{formatDate(contract.inception)} to {formatDate(contract.expiration)}</div></div>
              <div><div className="fact__label">Basis</div><div className="fact__value">{contract.trigger}</div></div>
              {snapshot.currency && <div><div className="fact__label">Currency</div><div className="fact__value">{snapshot.currency}</div></div>}
            </div>
          )}
        </div>
        <div className="page__actions">
          <button className="button button--small" onClick={() => navigate("contract")}>Edit contract and layers</button>
        </div>
      </div>

      {!contract && (
        <div className="callout callout--warning" style={{ marginBottom: 20 }}>
          <div className="callout__body">This project has no contract yet. Set one up, with at
            least one layer, to see the pricing.</div>
          <button className="button button--small" onClick={() => navigate("contract")}>Set up the contract</button>
        </div>
      )}

      <div className="overview">
        <section className="panel" aria-labelledby="tower-title">
          <div className="panel__head">
            <h2 id="tower-title">Programme</h2>
            {summary.programme.required_premium !== null && (
              <span className="muted" style={{ marginLeft: "auto" }}>
                Required premium for the programme{" "}
                <strong className="num" style={{ color: "var(--fx-text)" }}>
                  {formatAmount(summary.programme.required_premium, prefs.scale)}
                </strong>
              </span>
            )}
          </div>
          <div className="panel__body">
            {layers.length
              ? <LayerTower layers={layers} summary={summary.layers} scale={prefs.scale} />
              : <p className="muted">No layers yet.</p>}
          </div>
        </section>

        <div className="overview__side">
          <section className="panel" aria-labelledby="data-title">
            <div className="panel__head"><h2 id="data-title">Data</h2></div>
            <div className="panel__body health">
              <div>
                <div className="health__value">{claims ? claims.count.toLocaleString("en-GB") : "None"}</div>
                <div className="health__label">claims, {claims ? yearsText(claims.years) : "not loaded"}</div>
                {claims
                  ? <button className="health__link" onClick={() => navigate("claims")}>Open claims</button>
                  : <button className="health__link" onClick={() => navigate("import", false, "?entity=claims")}>Import claims</button>}
              </div>
              <div>
                <div className="health__value">{claims ? claims.open.toLocaleString("en-GB") : "—"}</div>
                <div className="health__label">open claims</div>
              </div>
              <div>
                <div className="health__value">{claims ? formatAmount(claims.largest, prefs.scale) : "—"}</div>
                <div className="health__label">largest incurred</div>
              </div>
              <div>
                <div className="health__value">{exposures ? exposures.count.toLocaleString("en-GB") : "None"}</div>
                <div className="health__label">exposures, {exposures ? yearsText(exposures.years) : "not loaded"}</div>
                {exposures
                  ? <button className="health__link" onClick={() => navigate("exposures")}>Open exposures</button>
                  : <button className="health__link" onClick={() => navigate("import", false, "?entity=exposures")}>Import exposures</button>}
              </div>
            </div>
          </section>

          <section className="panel" aria-labelledby="changes-title">
            <div className="panel__head">
              <h2 id="changes-title">Recent changes</h2>
              <button className="panel__link" onClick={() => navigate("changes")}>All changes</button>
            </div>
            <div className="panel__body">
              {changes.length ? (
                <ul className="change-list">
                  {changes.map((c) => (
                    <li key={c.seq} className="change-list__item">
                      <span className="change-list__what">{describe(c)}</span>
                      <span className="change-list__when">{formatTimestamp(c.ts)}</span>
                    </li>
                  ))}
                </ul>
              ) : <p className="muted">Nothing has changed in this project yet.</p>}
            </div>
          </section>
        </div>
      </div>
      <p className="legal">{LEGAL_LINE}</p>
    </div>
  );
}
