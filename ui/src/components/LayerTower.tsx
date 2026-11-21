// The layer tower: each layer drawn to scale by attachment and limit, with the cedent's
// retention below and the layer's headline figures beside it.

import type { Layer, LayerSummary } from "../lib/api";
import { compact, formatAmount, formatPercent, type Scale } from "../lib/format";

interface Props {
  layers: Layer[];
  summary: LayerSummary[];
  scale: Scale;
  height?: number;
}

const NICE = [1, 2, 2.5, 5, 10];

function niceStep(max: number, ticks: number): number {
  const raw = max / ticks;
  const power = 10 ** Math.floor(Math.log10(raw));
  return (NICE.find((n) => n * power >= raw) ?? 10) * power;
}

export function LayerTower({ layers, summary, scale, height = 340 }: Props) {
  const xol = layers.filter((l) => l.limit > 0 || l.attachment > 0);
  if (!xol.length) {
    return <p className="muted">Proportional layers have no attachment to draw; their figures are in the summary above.</p>;
  }
  const lowest = Math.min(...xol.map((l) => l.attachment));
  const topOf = (l: Layer) => (l.limit > 0 ? l.attachment + l.limit : l.attachment * 1.5 || 1);
  const highest = Math.max(...xol.map(topOf));
  const step = niceStep(highest * 1.08, 5);
  const max = Math.ceil((highest * 1.08) / step) * step;
  const y = (amount: number) => height - (amount / max) * height;
  const ticks: number[] = [];
  for (let t = 0; t <= max + 1e-9; t += step) ticks.push(t);
  const byId = new Map(summary.map((s) => [s.id, s]));

  return (
    <div className="tower" role="img"
         aria-label={`Layer tower: ${xol.map((l) => `${l.name}, ${l.shorthand}`).join("; ")}`}>
      <div className="tower__axis" style={{ height }} aria-hidden="true">
        {ticks.map((t) => (
          <span key={t} className="tower__tick" style={{ bottom: `${(t / max) * 100}%` }}>{compact(t) || "0"}</span>
        ))}
      </div>
      <div className="tower__column" style={{ height }}>
        {lowest > 0 && (
          <div className="tower__retained" style={{ height: height - y(lowest) }}>
            Retained by the cedent up to {compact(lowest)}
          </div>
        )}
        {xol.map((layer) => {
          const top = y(topOf(layer));
          const bandHeight = y(layer.attachment) - top - 2;
          return (
            <div key={layer.id} className={`tower__band${layer.limit > 0 ? "" : " tower__band--open"}`}
                 style={{ top, height: Math.max(bandHeight, 28) }}>
              {bandHeight >= 40 && <span className="tower__band-name">{layer.name}</span>}
              <span className="tower__band-terms">{layer.shorthand}</span>
            </div>
          );
        })}
      </div>
      <div className="tower__figures" style={{ height }} aria-hidden="false">
        {xol.map((layer) => {
          const top = y(topOf(layer));
          const bandHeight = Math.max(y(layer.attachment) - top - 2, 28);
          const figures = (byId.get(layer.id)?.figures ?? [])
            .filter((f) => ["ceded_incurred", "rating_cost", "loss_cost", "required_premium", "rate_on_line"].includes(f.key));
          return (
            <div key={layer.id} className="tower__figure-block" style={{ top, minHeight: bandHeight }}>
              {figures.map((f) => (
                <div key={f.key} className="tower__figure-row">
                  <span className="tower__figure-label">{f.label}</span>
                  <span className="tower__figure-value">
                    {f.unit === "percent" ? formatPercent(f.value) : formatAmount(f.value, scale)}
                  </span>
                </div>
              ))}
              {layer.reinstatements > 0 && (
                <div className="tower__figure-row">
                  <span className="tower__figure-label">Reinstatements</span>
                  <span className="tower__figure-value">{layer.reinstatements}</span>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
