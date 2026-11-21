// The pricing summary strip: headline figures for every layer, always in view, each with
// its freshness. A figure that changes flashes once so the effect of an edit is visible.

import { useEffect, useRef, useState } from "react";
import type { Figure } from "../lib/api";
import { formatAmount, formatPercent } from "../lib/format";
import { useStore } from "../lib/store";

function FigureCell({ figure }: { figure: Figure }) {
  const { prefs, snapshot } = useStore();
  const previous = useRef<number | null>(figure.value);
  const [flash, setFlash] = useState(false);

  useEffect(() => {
    if (previous.current !== figure.value && previous.current !== null && figure.value !== null) {
      setFlash(true);
      const t = window.setTimeout(() => setFlash(false), 900);
      previous.current = figure.value;
      return () => window.clearTimeout(t);
    }
    previous.current = figure.value;
    return undefined;
  }, [figure.value]);

  const text = figure.unit === "percent"
    ? formatPercent(figure.value)
    : formatAmount(figure.value, prefs.scale);
  const updating = figure.state === "updating";
  const failed = figure.state === "failed";
  const currency = figure.unit === "amount" && snapshot?.currency ? ` ${snapshot.currency}` : "";
  const badge = failed ? "Failed" : updating ? (figure.badge.replace(/^updating/, "Updating")
    || "Updating") : "";

  return (
    <div className={`figure${updating ? " figure--updating" : ""}${flash ? " figure--flash" : ""}`}
         title={`${figure.label}${currency ? ` (${currency.trim()})` : ""}`}>
      <span className="figure__label">{figure.label}</span>
      <span className={`figure__value${figure.value === null ? " figure__value--empty" : ""}`}>
        {text}
      </span>
      {badge && <span className="figure__badge" role="status">{badge}</span>}
    </div>
  );
}

export function PricingSummary() {
  const { snapshot } = useStore();
  if (!snapshot?.project) return null;
  const layers = snapshot.summary.layers;
  if (!snapshot.ready || !layers.length) {
    const missing = [
      !snapshot.data.claims && "claims",
      !snapshot.data.exposures && "exposures",
      !snapshot.contract && "a contract",
      !snapshot.layers.length && "a layer",
    ].filter(Boolean);
    return (
      <section className="summary" aria-label="Pricing summary">
        <p className="summary__empty">
          Headline figures appear here once the project has {missing.join(", ") || "its inputs"}.
        </p>
      </section>
    );
  }
  return (
    <section className="summary" aria-label="Pricing summary">
      {layers.map((layer) => (
        <div key={layer.id} className="summary__layer"
             style={{ ["--figures" as string]: layer.figures.length }}>
          <div className="summary__name">
            <span className="summary__layer-name">{layer.name}</span>
            <span className="summary__shorthand">{layer.shorthand}</span>
          </div>
          {layer.figures.map((figure) => <FigureCell key={figure.key} figure={figure} />)}
        </div>
      ))}
    </section>
  );
}
