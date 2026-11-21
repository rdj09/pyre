// Number, date and value formatting for the workbench (en-GB, tabular figures in CSS).

import type { ColumnKind } from "./api";

export type Scale = "units" | "thousands" | "millions";

const SCALE_DIVISOR: Record<Scale, number> = { units: 1, thousands: 1e3, millions: 1e6 };
const SCALE_SUFFIX: Record<Scale, string> = { units: "", thousands: "k", millions: "m" };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
  "Dec"];

export function formatAmount(value: number | null | undefined, scale: Scale = "units"): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const scaled = value / SCALE_DIVISOR[scale];
  const digits = scale === "units" ? 0 : Math.abs(scaled) < 10 ? 2 : 1;
  const text = scaled.toLocaleString("en-GB", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  return text + SCALE_SUFFIX[scale];
}

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${(value * 100).toLocaleString("en-GB", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  })}%`;
}

export function formatInt(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return Math.round(value).toLocaleString("en-GB");
}

/** ``2022-03-01`` -> ``1 Mar 2022``. Anything else is shown as given. */
export function formatDate(value: unknown): string {
  if (typeof value !== "string" || !value) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!m) return value;
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}`;
}

/** ``2026-11-21T13:37:19+00:00`` -> ``21 Nov 2026, 13:37`` (local time). */
export function formatTimestamp(value: unknown): string {
  if (typeof value !== "string" || !value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}, ${hh}:${mm}`;
}

export function formatCell(value: unknown, kind: ColumnKind, scale: Scale = "units"): string {
  if (value === null || value === undefined || value === "") return "";
  switch (kind) {
    case "amount":
      return typeof value === "number" ? formatAmount(value, scale) : String(value);
    case "int":
      return typeof value === "number" ? formatInt(value) : String(value);
    case "date":
      return formatDate(value);
    case "bool":
      return value ? "Yes" : "No";
    default:
      return String(value);
  }
}

/** The text an editor starts from (full precision, no grouping). */
export function editText(value: unknown, kind: ColumnKind): string {
  if (value === null || value === undefined) return "";
  if (kind === "amount" || kind === "int") return String(value);
  if (kind === "bool") return value ? "Yes" : "No";
  return String(value);
}

export class ParseError extends Error {}

/**
 * The value to send for what the user typed. Amounts accept ``300,000``, ``300k``,
 * ``1.2m``; dates accept ``2022-03-01`` or ``01/03/2022`` (day first); yes/no for flags.
 */
export function parseInput(text: string, kind: ColumnKind): unknown {
  const raw = text.trim();
  if (kind === "text" || kind === "enum") return raw === "" ? null : raw;
  if (raw === "") {
    if (kind === "bool") return false;
    return null;
  }
  if (kind === "amount" || kind === "int") {
    const m = /^(-?[\d,]*\.?\d+)\s*([kKmMbB]|bn)?$/.exec(raw.replace(/[£$€\s]/g, ""));
    if (!m) throw new ParseError("Enter a number, for example 250,000 or 250k.");
    let n = Number(m[1].replace(/,/g, ""));
    const suffix = (m[2] ?? "").toLowerCase();
    if (suffix === "k") n *= 1e3;
    else if (suffix === "m") n *= 1e6;
    else if (suffix === "b" || suffix === "bn") n *= 1e9;
    if (!Number.isFinite(n)) throw new ParseError("Enter a number.");
    if (kind === "int" && !Number.isInteger(n)) throw new ParseError("Enter a whole number.");
    return n;
  }
  if (kind === "date") {
    let m = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(raw);
    if (m) return isoDate(Number(m[1]), Number(m[2]), Number(m[3]));
    m = /^(\d{1,2})[/.](\d{1,2})[/.](\d{4})$/.exec(raw);
    if (m) return isoDate(Number(m[3]), Number(m[2]), Number(m[1]));
    throw new ParseError("Enter a date as 2022-03-01 or 01/03/2022.");
  }
  if (kind === "bool") {
    const t = raw.toLowerCase();
    if (["yes", "y", "true", "1"].includes(t)) return true;
    if (["no", "n", "false", "0"].includes(t)) return false;
    throw new ParseError("Enter yes or no.");
  }
  return raw;
}

function isoDate(y: number, m: number, d: number): string {
  const date = new Date(Date.UTC(y, m - 1, d));
  if (date.getUTCFullYear() !== y || date.getUTCMonth() !== m - 1 || date.getUTCDate() !== d) {
    throw new ParseError("That date does not exist.");
  }
  return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

export function compact(value: number): string {
  if (value >= 1e9) return `${+(value / 1e9).toPrecision(3)}bn`;
  if (value >= 1e6) return `${+(value / 1e6).toPrecision(3)}m`;
  if (value >= 1e3) return `${+(value / 1e3).toPrecision(3)}k`;
  return `${value}`;
}

export function yearsText(years: number[]): string {
  if (!years.length) return "—";
  return years.length === 1 ? String(years[0]) : `${years[0]} to ${years[years.length - 1]}`;
}

/**
 * Rows of cells from the clipboard, as Excel and Google Sheets copy them: tab-separated,
 * one line per row, a quoted cell may hold tabs, new lines and doubled quotes. The final
 * line break Excel adds is dropped.
 */
export function parseClipboard(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  let i = 0;
  const src = text.replace(/\r\n?/g, "\n");
  while (i < src.length) {
    const ch = src[i];
    if (quoted) {
      if (ch === '"' && src[i + 1] === '"') { cell += '"'; i += 2; continue; }
      if (ch === '"') { quoted = false; i += 1; continue; }
      cell += ch; i += 1; continue;
    }
    if (ch === '"' && cell === "") { quoted = true; i += 1; continue; }
    if (ch === "\t") { row.push(cell); cell = ""; i += 1; continue; }
    if (ch === "\n") { row.push(cell); rows.push(row); row = []; cell = ""; i += 1; continue; }
    cell += ch; i += 1;
  }
  if (cell !== "" || row.length) { row.push(cell); rows.push(row); }
  return rows;
}
