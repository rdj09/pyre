// The chart kit: grouped columns, lines (linear or log x), histograms, triangles as shaded
// tables, and plain tables -- all from the specs app/api/charts.py builds. Thin marks,
// one y-axis, hairline grid, a legend for two or more series, a hover readout that also
// answers keyboard focus, and a table view of every chart (the same rows). Colours are
// the validated --fx-chart-N palette, assigned by series order and never by rank.

import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { compact, formatAmount, formatDate, formatPercent } from "../lib/format";

export interface ChartColumn { key: string; label: string; unit: string }
export interface ChartTable { columns: ChartColumn[]; rows: unknown[][] }
export interface ChartSeries {
  name: string;
  points?: [number | string, number | null][];
  bins?: [number, number, number][];
  dots?: boolean;
}
export interface ChartSpec {
  key: string;
  title: string;
  subtitle?: string;
  kind: "bar" | "line" | "histogram" | "heatmap" | "table";
  x: { label?: string; type?: "category" | "linear" | "log"; unit?: string };
  y: { label?: string; unit?: string };
  series: ChartSeries[];
  reference?: { value: number; label: string }[];
  table: ChartTable;
  grid?: { rows: number[]; cols: number[]; values: (number | null)[][] };
  empty?: string;
  group?: string;
}

const COLORS = 6;
const color = (i: number) => `var(--fx-chart-${(i % COLORS) + 1})`;
const PLOT_H = 240;
const M = { top: 16, right: 20, bottom: 44, left: 64 };

// -- numbers ---------------------------------------------------------------------------------

export function formatValue(value: unknown, unit?: string): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (unit === "date") return formatDate(value);
  if (typeof value !== "number") return String(value);
  switch (unit) {
    case "amount": return formatAmount(value);
    case "percent": return formatPercent(value, Math.abs(value) < 0.1 ? 2 : 1);
    case "factor": return value.toLocaleString("en-GB", { maximumFractionDigits: 4, minimumFractionDigits: 2 });
    case "int": case "count": return Math.round(value).toLocaleString("en-GB");
    case "year": return String(value);
    case "probability": return formatPercent(value, 1);
    default: return value.toLocaleString("en-GB", { maximumFractionDigits: 4 });
  }
}

function tickText(value: number, unit?: string): string {
  if (unit === "percent" || unit === "probability") {
    return `${+(value * 100).toFixed(Math.abs(value) < 0.1 ? 1 : 0)}%`;
  }
  if (unit === "amount" || unit === "count") {
    if (Math.abs(value) >= 10_000) return value < 0 ? `-${compact(-value)}` : compact(value);
    return value.toLocaleString("en-GB", { maximumFractionDigits: 2 });
  }
  return value.toLocaleString("en-GB", { maximumFractionDigits: 3 });
}

function niceTicks(lo: number, hi: number, count = 5): number[] {
  if (!(hi > lo)) { hi = lo + (lo === 0 ? 1 : Math.abs(lo) * 0.1); }
  const raw = (hi - lo) / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 2.5, 5, 10].find((n) => n * power >= raw) ?? 10) * power;
  const start = Math.floor(lo / step) * step;
  const ticks: number[] = [];
  for (let t = start; t <= hi + step * 1e-9; t += step) ticks.push(+t.toPrecision(12));
  if (ticks[ticks.length - 1] < hi) ticks.push(+(ticks[ticks.length - 1] + step).toPrecision(12));
  return ticks;
}

function logTicks(lo: number, hi: number): number[] {
  const out: number[] = [];
  const a = Math.floor(Math.log10(lo)), b = Math.ceil(Math.log10(hi));
  const multiples = b - a <= 2 ? [1, 2, 5] : [1];
  for (let p = a; p <= b; p++) for (const m of multiples) {
    const v = m * 10 ** p;
    if (v >= lo * 0.999 && v <= hi * 1.001) out.push(v);
  }
  return out;
}

function useWidth(): [React.RefObject<HTMLDivElement>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(280, Math.floor(entry.contentRect.width))));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

// -- the card -------------------------------------------------------------------------------

export function ChartCard({ spec, wide }: { spec: ChartSpec; wide?: boolean }) {
  const [view, setView] = useState<"chart" | "table">(spec.kind === "table" ? "table" : "chart");
  const titleId = useId();
  const plotted = spec.kind !== "table";
  const toggle = plotted && spec.kind !== "heatmap" && !spec.empty;  // a triangle is its own table
  const legend = (spec.kind === "bar" || spec.kind === "line" || spec.kind === "histogram")
    && (spec.series.length >= 2 || (spec.reference?.length ?? 0) > 0);
  return (
    <figure className={`chart${wide ? " chart--wide" : ""}`} aria-labelledby={titleId}>
      <figcaption className="chart__head">
        <div className="chart__titles">
          <h3 id={titleId} className="chart__title">{spec.title}</h3>
          {spec.subtitle && <p className="chart__subtitle">{spec.subtitle}</p>}
        </div>
        {toggle && (
          <div className="segmented chart__toggle" role="group" aria-label={`${spec.title}: show as`}>
            {(["chart", "table"] as const).map((v) => (
              <button key={v} className={`segmented__option${view === v ? " segmented__option--on" : ""}`}
                      aria-pressed={view === v} onClick={() => setView(v)}>
                {v === "chart" ? "Chart" : "Table"}
              </button>
            ))}
          </div>
        )}
      </figcaption>
      {spec.empty ? (
        <p className="chart__empty">{spec.empty}</p>
      ) : view === "table" || !plotted ? (
        <DataTable table={spec.table} caption={spec.title} />
      ) : (
        <>
          {legend && <Legend spec={spec} />}
          {spec.kind === "bar" && <Columns spec={spec} />}
          {spec.kind === "line" && <Lines spec={spec} />}
          {spec.kind === "histogram" && <Histogram spec={spec} />}
          {spec.kind === "heatmap" && <Triangle spec={spec} />}
        </>
      )}
    </figure>
  );
}

function Legend({ spec }: { spec: ChartSpec }) {
  const asLine = spec.kind === "line" || (spec.kind === "histogram" && spec.series.length > 1);
  const series = spec.series.length >= 2 ? spec.series : [];  // one series: the title names it
  return (
    <ul className="chart__legend" aria-label="Legend">
      {(spec.reference ?? []).map((r) => (
        <li key={`ref-${r.label}`} className="chart__legend-item chart__legend-item--reference">
          <svg width="16" height="10" aria-hidden="true">
            <line x1="1" x2="15" y1="5" y2="5" className="chart__legend-reference" />
          </svg>
          {r.label} <strong className="num">{formatValue(r.value, spec.y.unit)}</strong>
        </li>
      ))}
      {series.map((s, i) => (
        <li key={s.name} className="chart__legend-item">
          <svg width="16" height="10" aria-hidden="true">
            {asLine
              ? (s.dots
                ? <circle cx="8" cy="5" r="4" fill={color(i)} />
                : <line x1="1" x2="15" y1="5" y2="5" stroke={color(i)} strokeWidth="2" strokeLinecap="round" />)
              : <rect x="2" y="0" width="12" height="10" rx="2" fill={color(i)} />}
          </svg>
          {s.name}
        </li>
      ))}
    </ul>
  );
}

function Tooltip({ x, y, width, title, rows }: {
  x: number; y: number; width: number; title: string;
  rows: { name: string; value: string; i: number; line?: boolean }[];
}) {
  const left = Math.min(Math.max(x + 14, 0), width - 200);
  return (
    <div className="chart__tooltip" style={{ left, top: Math.max(y - 10, 0) }} role="status">
      <div className="chart__tooltip-title">{title}</div>
      {rows.map((r) => (
        <div key={r.name} className="chart__tooltip-row">
          <svg width="12" height="8" aria-hidden="true">
            <line x1="1" x2="11" y1="4" y2="4" stroke={color(r.i)} strokeWidth="3" strokeLinecap="round" />
          </svg>
          <strong className="chart__tooltip-value">{r.value}</strong>
          <span className="chart__tooltip-name">{r.name}</span>
        </div>
      ))}
    </div>
  );
}

function YAxis({ ticks, y, width, unit, right = M.right }: {
  ticks: number[]; y: (v: number) => number; width: number; unit?: string; right?: number;
}) {
  return (
    <g className="chart__axis">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={M.left} x2={width - right} y1={y(t)} y2={y(t)} className={t === 0 ? "chart__zero" : "chart__grid"} />
          <text x={M.left - 8} y={y(t)} dy="0.32em" textAnchor="end">{tickText(t, unit)}</text>
        </g>
      ))}
    </g>
  );
}

function AxisTitles({ spec, width, right = M.right }: { spec: ChartSpec; width: number; right?: number }) {
  return (
    <g className="chart__axis-title">
      {spec.x.label && <text x={(M.left + width - right) / 2} y={M.top + PLOT_H + 38} textAnchor="middle">{spec.x.label}</text>}
      {spec.y.label && <text transform={`translate(14 ${M.top + PLOT_H / 2}) rotate(-90)`} textAnchor="middle">{spec.y.label}</text>}
    </g>
  );
}

/** Reference lines (a weighted burn cost, "exhausted"): a hairline across the plot,
 * named in the legend rather than on the plot, where a label would sit on the marks. */
function References({ spec, y, width, right = M.right }: {
  spec: ChartSpec; y: (v: number) => number; width: number; right?: number;
}) {
  return (
    <g className="chart__reference">
      {(spec.reference ?? []).map((r) => (
        <line key={r.label} x1={M.left} x2={width - right} y1={y(r.value)} y2={y(r.value)}>
          <title>{r.label} {formatValue(r.value, spec.y.unit)}</title>
        </line>
      ))}
    </g>
  );
}

/** A column with a 4px rounded data end and a square baseline. */
function columnPath(x: number, w: number, y0: number, y1: number): string {
  const up = y1 < y0;
  const top = Math.min(y0, y1), bottom = Math.max(y0, y1);
  const h = bottom - top;
  const r = Math.min(4, w / 2, h);
  if (h <= 0) return "";
  if (up) {
    return `M${x},${bottom}V${top + r}Q${x},${top} ${x + r},${top}H${x + w - r}Q${x + w},${top} ${x + w},${top + r}V${bottom}Z`;
  }
  return `M${x},${top}V${bottom - r}Q${x},${bottom} ${x + r},${bottom}H${x + w - r}Q${x + w},${bottom} ${x + w},${bottom - r}V${top}Z`;
}

function categoriesOf(series: ChartSeries[]): (number | string)[] {
  const seen: (number | string)[] = [];
  for (const s of series) for (const [x] of s.points ?? []) if (!seen.includes(x)) seen.push(x);
  if (seen.every((v) => typeof v === "number")) (seen as number[]).sort((a, b) => a - b);
  return seen;
}

// -- columns --------------------------------------------------------------------------------

function Columns({ spec }: { spec: ChartSpec }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const cats = useMemo(() => categoriesOf(spec.series), [spec]);
  const values = spec.series.map((s) => new Map((s.points ?? []).map(([x, y]) => [x, y])));
  const all = values.flatMap((m) => [...m.values()].filter((v): v is number => v !== null));
  const refs = (spec.reference ?? []).map((r) => r.value);
  const ticks = niceTicks(Math.min(0, ...all, ...refs), Math.max(0, ...all, ...refs));
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const y = (v: number) => M.top + PLOT_H - ((v - lo) / (hi - lo)) * PLOT_H;
  const band = (width - M.left - M.right) / Math.max(cats.length, 1);
  const n = spec.series.length;
  const barW = Math.max(2, Math.min(24, (band * 0.72 - 2 * (n - 1)) / n));
  const groupW = barW * n + 2 * (n - 1);
  const every = Math.ceil(cats.length / Math.max(1, Math.floor((width - M.left - M.right) / 56)));
  const label = (c: number | string) => typeof c === "number" ? String(c) : String(c);

  return (
    <div className="chart__plot" ref={ref} onMouseLeave={() => setHover(null)}>
      <svg width={width} height={M.top + PLOT_H + M.bottom} role="img"
           aria-label={`${spec.title}. Column chart; the table view lists every value.`}>
        <YAxis ticks={ticks} y={y} width={width} unit={spec.y.unit} />
        {cats.map((c, ci) => {
          const x0 = M.left + ci * band + (band - groupW) / 2;
          return (
            <g key={String(c)}>
              {spec.series.map((s, si) => {
                const v = values[si].get(c);
                if (v === null || v === undefined) return null;
                return <path key={s.name} d={columnPath(x0 + si * (barW + 2), barW, y(0), y(v))}
                             fill={color(si)} className={hover === ci ? "chart__mark chart__mark--hover" : "chart__mark"} />;
              })}
              {ci % every === 0 && (
                <text className="chart__tick" x={M.left + ci * band + band / 2} y={M.top + PLOT_H + 16} textAnchor="middle">{label(c)}</text>
              )}
              <rect className="chart__hit" x={M.left + ci * band} y={M.top} width={band} height={PLOT_H}
                    tabIndex={0} aria-label={`${label(c)}: ${spec.series.map((s, si) => `${s.name} ${formatValue(values[si].get(c), spec.y.unit)}`).join(", ")}`}
                    onMouseEnter={() => setHover(ci)} onFocus={() => setHover(ci)} onBlur={() => setHover(null)} />
            </g>
          );
        })}
        <References spec={spec} y={y} width={width} />
        <AxisTitles spec={spec} width={width} />
      </svg>
      {hover !== null && (
        <Tooltip x={M.left + hover * band + band / 2} y={M.top} width={width} title={label(cats[hover])}
                 rows={spec.series.map((s, si) => ({ name: s.name, i: si, value: formatValue(values[si].get(cats[hover]), spec.y.unit) }))} />
      )}
    </div>
  );
}

// -- lines ----------------------------------------------------------------------------------

function Lines({ spec }: { spec: ChartSpec }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const category = spec.x.type === "category";
  const log = spec.x.type === "log";
  const cats = useMemo(() => (category ? categoriesOf(spec.series) : []), [spec, category]);
  const xs = useMemo(() => {
    const set = new Set<number>();
    for (const s of spec.series) for (const [x] of s.points ?? []) if (typeof x === "number" && (!log || x > 0)) set.add(x);
    return [...set].sort((a, b) => a - b);
  }, [spec, log]);
  const pts = spec.series.map((s) => (s.points ?? []).filter(([x, v]) => v !== null && (!log || (x as number) > 0)) as [number | string, number][]);
  const all = pts.flat().map(([, v]) => v);
  const refs = (spec.reference ?? []).map((r) => r.value);
  const yLo = Math.min(...all, ...refs), yHi = Math.max(...all, ...refs);
  const factor = spec.y.unit === "factor";
  const ticks = niceTicks(factor ? Math.min(yLo, 1) : Math.min(0, yLo), yHi);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const y = (v: number) => M.top + PLOT_H - ((v - lo) / (hi - lo)) * PLOT_H;
  // Two to four series are also labelled at their line ends, unless the ends crowd
  // together (then the legend carries them alone).
  const ends = spec.series.length >= 2 && spec.series.length <= 4 && width > 560
    ? endLabels(spec.series, pts, y) : [];
  const R = ends.length ? 112 : M.right;
  const innerW = width - M.left - R;
  let x: (v: number | string) => number;
  let xTicks: { v: number | string; label: string }[];
  if (category) {
    const band = innerW / Math.max(cats.length, 1);
    x = (v) => M.left + cats.indexOf(v) * band + band / 2;
    const every = Math.ceil(cats.length / Math.max(1, Math.floor(innerW / 56)));
    xTicks = cats.filter((_, i) => i % every === 0).map((v) => ({ v, label: String(v) }));
  } else if (log) {
    const a = Math.log10(xs[0] ?? 1), b = Math.log10(xs[xs.length - 1] ?? 10);
    const span = b - a || 1;
    x = (v) => M.left + ((Math.log10(v as number) - a) / span) * innerW;
    xTicks = logTicks(xs[0] ?? 1, xs[xs.length - 1] ?? 10).map((v) => ({ v, label: tickText(v, spec.x.unit) }));
  } else {
    const t = niceTicks(Math.min(...xs), Math.max(...xs), Math.max(2, Math.floor(innerW / 90)));
    const a = Math.min(xs[0] ?? 0, t[0]), b = Math.max(xs[xs.length - 1] ?? 1, t[t.length - 1]);
    x = (v) => M.left + (((v as number) - a) / ((b - a) || 1)) * innerW;
    xTicks = t.filter((v) => v >= a && v <= b).map((v) => ({ v, label: tickText(v, spec.x.unit) }));
  }
  const positions = category ? cats : xs;
  const nearest = (px: number) => {
    let best = 0, dist = Infinity;
    positions.forEach((p, i) => { const d = Math.abs(x(p) - px); if (d < dist) { dist = d; best = i; } });
    return best;
  };
  const at = (si: number, pos: number | string) => {
    const hit = pts[si].find(([px]) => px === pos);
    return hit ? hit[1] : null;
  };

  return (
    <div className="chart__plot" ref={ref}
         onMouseMove={(e) => {
           const box = e.currentTarget.getBoundingClientRect();
           const px = e.clientX - box.left;
           setHover(px >= M.left - 8 && px <= width - R + 8 && positions.length ? nearest(px) : null);
         }}
         onMouseLeave={() => setHover(null)}>
      <svg width={width} height={M.top + PLOT_H + M.bottom} role="img"
           aria-label={`${spec.title}. Line chart; the table view lists every value.`}>
        <YAxis ticks={ticks} y={y} width={width} unit={spec.y.unit} right={R} />
        {xTicks.map((t) => (
          <text key={String(t.v)} className="chart__tick" x={x(t.v)} y={M.top + PLOT_H + 16} textAnchor="middle">{t.label}</text>
        ))}
        <References spec={spec} y={y} width={width} right={R} />
        {hover !== null && <line className="chart__crosshair" x1={x(positions[hover])} x2={x(positions[hover])} y1={M.top} y2={M.top + PLOT_H} />}
        {spec.series.map((s, si) => {
          const p = pts[si];
          if (s.dots) {
            return (
              <g key={s.name}>
                {p.map(([px, v], k) => <circle key={k} cx={x(px)} cy={y(v)} r={4} fill={color(si)} className="chart__dot" />)}
              </g>
            );
          }
          const d = p.map(([px, v], k) => `${k ? "L" : "M"}${x(px).toFixed(1)},${y(v).toFixed(1)}`).join("");
          return (
            <g key={s.name}>
              <path d={d} fill="none" stroke={color(si)} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
              {p.length <= 1 && p.map(([px, v], k) => <circle key={k} cx={x(px)} cy={y(v)} r={4} fill={color(si)} className="chart__dot" />)}
            </g>
          );
        })}
        {hover !== null && spec.series.map((s, si) => {
          const v = at(si, positions[hover]);
          return v === null ? null : <circle key={s.name} cx={x(positions[hover])} cy={y(v)} r={4.5} fill={color(si)} className="chart__dot" />;
        })}
        {ends.map((e) => {
          const last = pts[e.i][pts[e.i].length - 1];
          return <text key={e.name} className="chart__end-label" x={x(last[0]) + 8} y={e.y} dy="0.32em">{e.name}</text>;
        })}
        <AxisTitles spec={spec} width={width} right={R} />
        {positions.map((p, i) => (
          <rect key={String(p)} className="chart__hit chart__hit--thin" x={x(p) - 1} y={M.top} width={2} height={PLOT_H}
                tabIndex={i === 0 || i === positions.length - 1 || positions.length <= 24 ? 0 : -1}
                aria-label={`${category ? p : tickText(p as number, spec.x.unit)}: ${spec.series.map((s, si) => `${s.name} ${formatValue(at(si, p), spec.y.unit)}`).join(", ")}`}
                onFocus={() => setHover(i)} onBlur={() => setHover(null)} />
        ))}
      </svg>
      {hover !== null && (
        <Tooltip x={x(positions[hover])} y={M.top} width={width}
                 title={`${spec.x.label ? `${spec.x.label}: ` : ""}${category ? positions[hover] : tickText(positions[hover] as number, spec.x.unit)}`}
                 rows={spec.series.map((s, si) => ({ name: s.name, i: si, value: formatValue(at(si, positions[hover]), spec.y.unit) }))
                   .filter((r) => r.value !== "—")} />
      )}
    </div>
  );
}

/** End labels where the series end far enough apart; none when two would collide. */
function endLabels(series: ChartSeries[], pts: [number | string, number][][], y: (v: number) => number) {
  const out = series.map((s, i) => {
    const last = pts[i][pts[i].length - 1];
    return last && !s.dots ? { name: s.name, i, y: y(last[1]) } : null;
  }).filter((e): e is { name: string; i: number; y: number } => e !== null && e.name.length <= 16);
  const sorted = [...out].sort((a, b) => a.y - b.y);
  for (let k = 1; k < sorted.length; k++) if (sorted[k].y - sorted[k - 1].y < 14) return [];
  return out;
}

// -- histogram ------------------------------------------------------------------------------

function Histogram({ spec }: { spec: ChartSpec }) {
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<{ si: number; k: number } | null>(null);
  const bins = spec.series.map((s) => s.bins ?? []);
  const flat = bins.flat();
  const xLo = Math.min(...flat.map((b) => b[0])), xHi = Math.max(...flat.map((b) => b[1]));
  const ticks = niceTicks(0, Math.max(...flat.map((b) => b[2]), 1));
  const hi = ticks[ticks.length - 1];
  const innerW = width - M.left - M.right;
  const x = (v: number) => M.left + ((v - xLo) / ((xHi - xLo) || 1)) * innerW;
  const y = (v: number) => M.top + PLOT_H - (v / hi) * PLOT_H;
  const xt = niceTicks(xLo, xHi, Math.max(2, Math.floor(innerW / 90))).filter((t) => t >= xLo && t <= xHi);
  const single = spec.series.length === 1;
  const total = (si: number) => bins[si].reduce((a, b) => a + b[2], 0);

  return (
    <div className="chart__plot" ref={ref} onMouseLeave={() => setHover(null)}>
      <svg width={width} height={M.top + PLOT_H + M.bottom} role="img"
           aria-label={`${spec.title}. Histogram; the table view lists every bin.`}>
        <YAxis ticks={ticks} y={y} width={width} unit={spec.y.unit} />
        {xt.map((t) => <text key={t} className="chart__tick" x={x(t)} y={M.top + PLOT_H + 16} textAnchor="middle">{tickText(t, spec.x.unit)}</text>)}
        {spec.series.map((s, si) => single ? (
          <g key={s.name}>
            {bins[si].map(([l, r, c], k) => (
              <path key={k} d={columnPath(x(l) + 1, Math.max(1, x(r) - x(l) - 2), y(0), y(c))} fill={color(si)}
                    className={hover?.k === k ? "chart__mark chart__mark--hover" : "chart__mark"} />
            ))}
          </g>
        ) : (
          <path key={s.name} fill="none" stroke={color(si)} strokeWidth={2} strokeLinejoin="round"
                d={bins[si].map(([l, r, c], k) => `${k ? "L" : "M"}${x(l)},${y(c)}H${x(r)}`).join("")} />
        ))}
        <AxisTitles spec={spec} width={width} />
        {bins[0]?.map(([l, r], k) => (
          <rect key={k} className="chart__hit" x={x(l)} y={M.top} width={Math.max(1, x(r) - x(l))} height={PLOT_H}
                tabIndex={k % 5 === 0 ? 0 : -1}
                aria-label={`${tickText(l, spec.x.unit)} to ${tickText(r, spec.x.unit)}: ${spec.series.map((s, si) => `${s.name} ${bins[si][k]?.[2] ?? 0}`).join(", ")}`}
                onMouseEnter={() => setHover({ si: 0, k })} onFocus={() => setHover({ si: 0, k })} onBlur={() => setHover(null)} />
        ))}
      </svg>
      {hover && bins[0][hover.k] && (
        <Tooltip x={x(bins[0][hover.k][1])} y={M.top} width={width}
                 title={`${formatValue(bins[0][hover.k][0], spec.x.unit)} to ${formatValue(bins[0][hover.k][1], spec.x.unit)}`}
                 rows={spec.series.map((s, si) => {
                   const c = bins[si][hover.k]?.[2] ?? 0;
                   return { name: s.name, i: si, value: `${c.toLocaleString("en-GB")} (${formatPercent(c / (total(si) || 1))})` };
                 })} />
      )}
    </div>
  );
}

// -- triangle -------------------------------------------------------------------------------

function Triangle({ spec }: { spec: ChartSpec }) {
  const grid = spec.grid!;
  const all = grid.values.flat().filter((v): v is number => v !== null);
  const max = Math.max(...all, 1);
  return (
    <div className="table-wrap chart__triangle">
      <table className="table">
        <caption className="visually-hidden">{spec.title}: cumulative amounts by origin year (rows) and development month (columns)</caption>
        <thead>
          <tr>
            <th className="table__head" scope="col">Origin year</th>
            {grid.cols.map((c) => <th key={c} className="table__head table__cell--num" scope="col">{c} months</th>)}
          </tr>
        </thead>
        <tbody>
          {grid.rows.map((r, ri) => (
            <tr key={r}>
              <th className="table__cell chart__row-head" scope="row">{r}</th>
              {grid.values[ri].map((v, ci) => (
                <td key={ci} className="table__cell table__cell--num"
                    style={v === null ? undefined : { background: `color-mix(in srgb, var(--fx-chart-1) ${Math.round(6 + (v / max) * 30)}%, var(--fx-surface))` }}>
                  {v === null ? "" : formatAmount(v)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// -- tables ---------------------------------------------------------------------------------

const NUMERIC = new Set(["amount", "percent", "factor", "int", "count", "probability"]);

export function DataTable({ table, caption, limit = 200 }: { table: ChartTable; caption?: string; limit?: number }) {
  const [all, setAll] = useState(false);
  const rows = all ? table.rows : table.rows.slice(0, limit);
  if (!table.rows.length) return <p className="chart__empty">No rows.</p>;
  return (
    <div className="table-wrap chart__table">
      <table className="table">
        {caption && <caption className="visually-hidden">{caption}</caption>}
        <thead>
          <tr>{table.columns.map((c) => (
            <th key={c.key} scope="col" className={`table__head${NUMERIC.has(c.unit) ? " table__cell--num" : ""}`}>{c.label}</th>
          ))}</tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {row.map((v, k) => (
                <td key={k} className={`table__cell${NUMERIC.has(table.columns[k]?.unit) ? " table__cell--num" : ""}`}>
                  {formatValue(v, table.columns[k]?.unit)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {table.rows.length > limit && !all && (
        <button className="button button--quiet button--small chart__more" onClick={() => setAll(true)}>
          Show all {table.rows.length.toLocaleString("en-GB")} rows
        </button>
      )}
    </div>
  );
}

export function ChartGrid({ charts, children }: { charts: ChartSpec[]; children?: ReactNode }) {
  return (
    <div className="chart-grid">
      {charts.map((c) => <ChartCard key={c.key} spec={c} wide={c.kind === "heatmap" || c.kind === "table"} />)}
      {children}
    </div>
  );
}
