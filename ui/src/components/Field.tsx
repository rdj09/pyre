// A form field that saves itself, with the grid's editing contract: Enter or leaving the
// field saves, Esc puts the value back and never saves, a value that cannot be read is
// refused with a message under the field and nothing is sent. An edited field carries the
// edit marker (gold tint and corner) and says what it was, with Revert.

import { RotateCcw } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import type { FormField } from "../lib/api";
import { formatAmount, formatDate, ParseError, parseInput } from "../lib/format";

export type SaveResult = string | null; // an error message, or null when saved

interface Props {
  field: FormField;
  onSave: (value: unknown) => Promise<SaveResult>;
  onRevert?: () => void;
  onFocus?: () => void;
  /** Shown after the label (e.g. a unit), and below the help (extra detail). */
  suffix?: string;
  footer?: ReactNode;
  disabled?: boolean;
  compact?: boolean;
  /** Keep the label for assistive technology only (a cell in a table). */
  hideLabel?: boolean;
  /** How the edit marker names the value it differs from: "Was" (an edit) or "Default". */
  wasPrefix?: string;
}

function percentText(value: number): string {
  return (value * 100).toLocaleString("en-GB", { maximumFractionDigits: 4, useGrouping: false });
}

export function displayValue(field: Pick<FormField, "kind" | "options" | "plain">, value: unknown): string {
  if (value === null || value === undefined || value === "") return "";
  switch (field.kind) {
    case "amount":
      return typeof value === "number" ? formatAmount(value) : String(value);
    case "percent":
      return typeof value === "number" ? `${percentText(value)}%` : String(value);
    case "integer":
      return typeof value === "number"
        ? value.toLocaleString("en-GB", { useGrouping: !field.plain }) : String(value);
    case "number":
      return typeof value === "number"
        ? value.toLocaleString("en-GB", { maximumFractionDigits: 6 }) : String(value);
    case "date":
      return formatDate(value);
    case "select":
      return field.options?.find((o) => o.value === value)?.label ?? String(value);
    case "bool":
      return value ? "Yes" : "No";
    default:
      return String(value);
  }
}

/** The text in the box, shown and edited alike (so focusing never rewrites what the user
 * is about to type over): amounts grouped, a percentage without its sign (the box shows it),
 * dates as the date input wants them. */
function inputText(field: FormField, value: unknown): string {
  if (value === null || value === undefined) return "";
  if (field.kind === "percent" && typeof value === "number") return percentText(value);
  if (field.kind === "date") return String(value);
  return displayValue(field, value);
}

/** What the user typed, as the value to send. */
export function parseField(field: Pick<FormField, "kind" | "required" | "label" | "maximum" | "minimum">,
                           text: string): unknown {
  const raw = text.trim();
  if (field.kind === "text") {
    if (field.required && !raw) throw new ParseError(`Enter a ${field.label.toLowerCase()}.`);
    return raw;
  }
  if (field.kind === "date") return parseInput(raw, "date");
  if (raw === "") {
    if (field.required) throw new ParseError(`Enter the ${field.label.toLowerCase()}.`);
    return null;
  }
  let n: number;
  if (field.kind === "percent") {
    const m = /^(-?[\d,]*\.?\d+)\s*%?$/.exec(raw.replace(/\s/g, ""));
    if (!m) throw new ParseError("Enter a percentage, for example 40 or 40%.");
    n = Number(m[1].replace(/,/g, "")) / 100;
  } else if (field.kind === "number") {
    const m = /^-?[\d,]*\.?\d+(e-?\d+)?$/i.exec(raw);
    if (!m) throw new ParseError("Enter a number.");
    n = Number(raw.replace(/,/g, ""));
  } else {
    n = parseInput(raw, field.kind === "integer" ? "int" : "amount") as number;
  }
  if (!Number.isFinite(n)) throw new ParseError("Enter a number.");
  if (field.minimum !== undefined && field.minimum !== null && n < field.minimum) {
    throw new ParseError(`The lowest it can be is ${displayValue(field, field.minimum)}.`);
  }
  if (field.maximum !== undefined && field.maximum !== null && n > field.maximum) {
    throw new ParseError(`The most it can be is ${displayValue(field, field.maximum)}.`);
  }
  return n;
}

export function Field({
  field, onSave, onRevert, onFocus, suffix, footer, disabled, compact, hideLabel, wasPrefix = "Was",
}: Props) {
  const id = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const startText = useRef("");
  const inputRef = useRef<HTMLInputElement>(null);
  // Esc then blur must never save, and a blur while a save is on its way must not save
  // again: both read refs, not the render's (stale) draft.
  const draftRef = useRef<string | null>(null);
  const busy = useRef(false);
  const setText = (text: string | null) => {
    draftRef.current = text;
    setDraft(text);
  };

  // A new value from the server (an undo, another window) ends a stale draft.
  useEffect(() => {
    if (draft === null) setError(null);
  }, [field.value]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = async (value: unknown) => {
    busy.current = true;
    setSaving(true);
    const problem = await onSave(value);
    busy.current = false;
    setSaving(false);
    if (problem) {
      setError(problem);
      return false;
    }
    setError(null);
    setText(null);
    return true;
  };

  const commit = async () => {
    const text = draftRef.current;
    if (text === null || busy.current) return;
    if (text === startText.current) {
      setText(null);
      setError(null);
      return;
    }
    let value: unknown;
    try {
      value = parseField(field, text);
    } catch (e) {
      setError(e instanceof ParseError ? e.message : String(e));
      return;
    }
    await save(value);
  };

  const cancel = () => {
    setText(null);
    setError(null);
  };

  const edited = !!field.edited;
  const describedBy = [field.help ? `${id}-help` : "", error ? `${id}-error` : "",
    edited ? `${id}-was` : ""].filter(Boolean).join(" ") || undefined;
  const className = [
    "form-field",
    edited ? "form-field--edited" : "",
    error ? "form-field--error" : "",
    compact ? "form-field--compact" : "",
  ].filter(Boolean).join(" ");

  let control: ReactNode;
  if (field.kind === "select" || field.kind === "bool") {
    const options = field.kind === "bool"
      ? [{ value: true, label: "Yes" }, { value: false, label: "No" }]
      : field.options ?? [];
    control = (
      <select id={id} className="input form-field__input" value={String(field.value)}
              disabled={disabled || saving} aria-describedby={describedBy}
              onFocus={onFocus}
              onChange={(e) => {
                const chosen = options.find((o) => String(o.value) === e.target.value);
                if (chosen) save(chosen.value);
              }}>
        {options.map((o) => <option key={String(o.value)} value={String(o.value)}>{o.label}</option>)}
      </select>
    );
  } else {
    const numeric = ["amount", "percent", "integer", "number"].includes(field.kind);
    const shown = draft ?? inputText(field, field.value);
    control = (
      <div className="form-field__box">
        <input id={id} ref={inputRef}
               className={`input form-field__input${numeric ? " form-field__input--num" : ""}`}
               type={field.kind === "date" ? "date" : "text"}
               inputMode={numeric ? "decimal" : undefined}
               value={shown} disabled={disabled || saving} aria-describedby={describedBy}
               aria-invalid={error ? true : undefined} placeholder={field.placeholder}
               autoComplete="off" spellCheck={field.kind === "text"}
               onFocus={() => {
                 if (draftRef.current === null) {
                   startText.current = inputText(field, field.value);
                   setText(startText.current);
                 }
                 onFocus?.();
               }}
               onChange={(e) => setText(e.target.value)}
               onBlur={() => { commit(); }}
               onKeyDown={(e) => {
                 if (e.key === "Enter") {
                   e.preventDefault();
                   commit();
                 } else if (e.key === "Escape") {
                   e.preventDefault();
                   e.stopPropagation();
                   cancel();
                   inputRef.current?.blur();
                 }
               }} />
        {field.kind === "percent" && <span className="form-field__unit" aria-hidden="true">%</span>}
      </div>
    );
  }

  const option = field.kind === "select" ? field.options?.find((o) => o.value === field.value) : null;

  return (
    <div className={className}>
      <label className={hideLabel ? "visually-hidden" : "form-field__label"} htmlFor={id}>
        {field.label}
        {suffix && <span className="form-field__suffix"> {suffix}</span>}
      </label>
      {control}
      {error && <div id={`${id}-error`} className="form-field__error" role="alert">{error}</div>}
      {edited && !hideLabel && (
        <div id={`${id}-was`} className="form-field__was">
          {wasPrefix} {displayValue(field, field.edited!.original) || "blank"}.
          {onRevert && (
            <button type="button" className="form-field__revert" onClick={onRevert}>
              <RotateCcw size={12} aria-hidden="true" /> {wasPrefix === "Was" ? "Revert" : "Reset"}
            </button>
          )}
        </div>
      )}
      {(option?.help || field.help) && !compact && !hideLabel && (
        <div id={`${id}-help`} className="form-field__help">{option?.help ?? field.help}</div>
      )}
      {footer}
    </div>
  );
}
