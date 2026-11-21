// The editable data grid for claims and exposures.
//
// * Virtualised rows (thousands of claims scroll smoothly), sticky header, frozen key column.
// * Edited cells: gold tint plus a corner marker (never colour alone); hover shows the
//   original value, who changed it and when; right-click to revert or see the history.
// * Keyboard: arrows move, Enter or F2 edits, typing replaces, Enter saves and moves down,
//   Tab saves and moves right, Esc cancels. Enter on a claim's ID opens its development.
// * Every accepted edit is saved to the project before the grid shows it.

import { useVirtualizer } from "@tanstack/react-virtual";
import { ChevronDown, ChevronRight, Copy, History, RotateCcw } from "lucide-react";
import {
  forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState,
  type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent,
} from "react";
import type { Column, EditMark, Grid, GridRow } from "../lib/api";
import {
  editText, formatCell, formatTimestamp, ParseError, parseClipboard, parseInput, type Scale,
} from "../lib/format";

export interface DisplayRow {
  row: GridRow;
  kind: "claim" | "child" | "row";
  parentKey?: string;
}

export interface CellTarget {
  key: string;
  field: string;
  label: string;
  rowLabel: string;
}

export interface DataGridHandle {
  focusRow: (key: string) => void;
}

interface DataGridProps {
  grid: Grid;
  scale: Scale;
  density: "comfortable" | "compact";
  filter: string;
  onEdit: (key: string, field: string, value: unknown) => Promise<string | null>;
  onRevert: (target: CellTarget) => void;
  onSelect: (target: CellTarget | null) => void;
  onShowHistory: (target: CellTarget) => void;
  /** A paste of ``rows`` (already parsed by column) starting at the active cell. */
  onPaste: (cells: { key: string; field: string; value: unknown }[], size: string) => void;
  onPasteError: (message: string) => void;
  label: string;
}

const NUMERIC = new Set(["amount", "int"]);
const TOGGLE_WIDTH = 30;

function matches(row: GridRow, needle: string): boolean {
  return Object.values(row.values).some((v) => v !== null && v !== undefined &&
    String(v).toLowerCase().includes(needle));
}

function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export const DataGrid = forwardRef<DataGridHandle, DataGridProps>(function DataGrid(
  { grid, scale, density, filter, onEdit, onRevert, onSelect, onShowHistory, onPaste, onPasteError,
    label }, ref,
) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<HTMLInputElement>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [active, setActive] = useState<{ r: number; c: number } | null>(null);
  const [editing, setEditing] = useState<{ r: number; c: number; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // Esc, Enter and Tab move focus back to the grid, which blurs the editor: the blur must
  // not save again (Esc must not save at all).
  const skipBlur = useRef(false);
  const committing = useRef(false);
  const [hover, setHover] = useState<{ x: number; y: number; mark: EditMark; value: unknown;
    column: Column } | null>(null);
  const [menu, setMenu] = useState<{ x: number; y: number; r: number; c: number } | null>(null);

  const grouped = grid.view === "by_claim";
  const columns = grid.columns;
  const rowHeight = density === "compact" ? 30 : 36;
  const gutter = grouped ? TOGGLE_WIDTH : 0;
  const totalWidth = gutter + columns.reduce((sum, c) => sum + c.width, 0);

  const rows = useMemo<DisplayRow[]>(() => {
    const needle = filter.trim().toLowerCase();
    const out: DisplayRow[] = [];
    for (const row of grid.rows) {
      const children = row.children ?? [];
      if (needle && !matches(row, needle) && !children.some((c) => matches(c, needle))) continue;
      if (grouped) {
        out.push({ row, kind: "claim" });
        const claimId = String(row.values.claim_id);
        if (expanded.has(claimId)) {
          for (const child of children) out.push({ row: child, kind: "child", parentKey: row.key });
        }
      } else {
        out.push({ row, kind: "row" });
      }
    }
    return out;
  }, [grid.rows, grouped, expanded, filter]);

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => rowHeight,
    overscan: 16,
  });

  useEffect(() => { virtualizer.measure(); }, [rowHeight, virtualizer]);

  // Keep the active cell inside the table when rows change.
  useEffect(() => {
    setActive((a) => (a && a.r >= rows.length ? (rows.length ? { r: rows.length - 1, c: a.c } : null) : a));
  }, [rows.length]);

  const rowLabelOf = useCallback((display: DisplayRow, column: Column): string => {
    const v = display.row.values;
    if (grid.entity === "exposures") return String(v.exposure_id);
    if (column.level === "claim" || column.level === "key") return String(v.claim_id);
    return `${v.claim_id} at ${v.development_month} months`;
  }, [grid.entity]);

  const targetOf = useCallback((r: number, c: number): CellTarget | null => {
    const display = rows[r];
    const column = columns[c];
    if (!display || !column) return null;
    return { key: display.row.key, field: column.key, label: column.label,
      rowLabel: rowLabelOf(display, column) };
  }, [rows, columns, rowLabelOf]);

  const cellEditable = useCallback((display: DisplayRow | undefined, column: Column | undefined) => {
    if (!display || !column || !grid.editable || !column.editable) return false;
    if (display.kind === "child" && column.level === "claim") return false;
    return true;
  }, [grid.editable]);

  const scrollToCell = useCallback((r: number, c: number) => {
    virtualizer.scrollToIndex(r, { align: "auto" });
    const el = scrollRef.current;
    if (!el) return;
    const left = gutter + columns.slice(0, c).reduce((s, col) => s + col.width, 0);
    const right = left + columns[c].width;
    const frozen = gutter + columns[0].width;
    if (c > 0 && left < el.scrollLeft + frozen) el.scrollLeft = Math.max(0, left - frozen);
    else if (right > el.scrollLeft + el.clientWidth) el.scrollLeft = right - el.clientWidth;
  }, [virtualizer, columns, gutter]);

  const moveTo = useCallback((r: number, c: number) => {
    const nr = Math.max(0, Math.min(rows.length - 1, r));
    const nc = Math.max(0, Math.min(columns.length - 1, c));
    setActive({ r: nr, c: nc });
    scrollToCell(nr, nc);
    onSelect(targetOf(nr, nc));
  }, [rows.length, columns.length, scrollToCell, onSelect, targetOf]);

  useImperativeHandle(ref, () => ({
    focusRow: (key: string) => {
      const claimId = key.split("|")[0];
      const r = rows.findIndex((d) => d.row.key === key || String(d.row.values.claim_id) === claimId
        || String(d.row.values.exposure_id) === key);
      if (r < 0) return;
      moveTo(r, 0);
      scrollRef.current?.focus();
    },
  }), [rows, moveTo]);

  const toggle = useCallback((claimId: string) => {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(claimId)) next.delete(claimId);
      else next.add(claimId);
      return next;
    });
  }, []);

  const startEdit = useCallback((r: number, c: number, initial?: string) => {
    const display = rows[r];
    const column = columns[c];
    if (!cellEditable(display, column)) return false;
    setError(null);
    setEditing({ r, c, text: initial ?? editText(display.row.values[column.key], column.kind) });
    return true;
  }, [rows, columns, cellEditable]);

  useEffect(() => {
    if (editing) {
      const input = editorRef.current;
      input?.focus();
      if (input && editing.text.length > 1) input.select();
    }
  }, [editing?.r, editing?.c]); // eslint-disable-line react-hooks/exhaustive-deps

  const commit = useCallback(async (move: "down" | "right" | "none") => {
    if (!editing || saving || committing.current) return;
    const display = rows[editing.r];
    const column = columns[editing.c];
    let value: unknown;
    try {
      value = parseInput(editing.text, column.kind);
    } catch (e) {
      setError(e instanceof ParseError ? e.message : String(e));
      return;
    }
    const { r, c } = editing;
    if (sameValue(value, display.row.values[column.key])) {
      setEditing(null);
      setError(null);
    } else {
      committing.current = true;
      setSaving(true);
      const problem = await onEdit(display.row.key, column.key, value);
      setSaving(false);
      committing.current = false;
      if (problem) {
        setError(problem);
        editorRef.current?.focus();
        return;
      }
      setEditing(null);
      setError(null);
    }
    skipBlur.current = document.activeElement === editorRef.current;
    scrollRef.current?.focus();
    if (move === "down") moveTo(r + 1, c);
    else if (move === "right") moveTo(r, c + 1);
  }, [editing, saving, rows, columns, onEdit, moveTo]);

  const cancel = useCallback(() => {
    skipBlur.current = document.activeElement === editorRef.current;
    setEditing(null);
    setError(null);
    scrollRef.current?.focus();
  }, []);

  const onGridKey = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (editing || !rows.length) return;
    const a = active ?? { r: 0, c: 0 };
    const page = Math.max(1, Math.floor((scrollRef.current?.clientHeight ?? 400) / rowHeight) - 2);
    const display = rows[a.r];
    switch (event.key) {
      case "ArrowDown": moveTo(a.r + 1, a.c); break;
      case "ArrowUp": moveTo(a.r - 1, a.c); break;
      case "ArrowRight": moveTo(a.r, a.c + 1); break;
      case "ArrowLeft": moveTo(a.r, a.c - 1); break;
      case "PageDown": moveTo(a.r + page, a.c); break;
      case "PageUp": moveTo(a.r - page, a.c); break;
      case "Home": moveTo(event.ctrlKey ? 0 : a.r, 0); break;
      case "End": moveTo(event.ctrlKey ? rows.length - 1 : a.r, columns.length - 1); break;
      case "Tab":
        if (event.shiftKey ? a.c === 0 : a.c === columns.length - 1) return;
        moveTo(a.r, a.c + (event.shiftKey ? -1 : 1));
        break;
      case "Enter":
      case "F2":
        if (!startEdit(a.r, a.c) && display?.kind === "claim") toggle(String(display.row.values.claim_id));
        break;
      case "Backspace":
      case "Delete":
        if (!startEdit(a.r, a.c, "")) return;
        break;
      case "c":
        if (event.ctrlKey || event.metaKey) {
          const value = display?.row.values[columns[a.c].key];
          navigator.clipboard?.writeText(value === null || value === undefined ? "" : String(value));
          break;
        }
        if (!startEdit(a.r, a.c, event.key)) return;
        break;
      default:
        if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
          if (!startEdit(a.r, a.c, event.key)) return;
          break;
        }
        return;
    }
    event.preventDefault();
  };

  // Paste from Excel: the block lands with its top-left corner on the active cell, down the
  // rows as shown (filtered, expanded) and across the columns. Every value is checked first;
  // the whole block is then saved as one change (one undo step).
  const onGridPaste = (event: React.ClipboardEvent<HTMLDivElement>) => {
    if (editing || !active) return;
    const text = event.clipboardData.getData("text/plain");
    if (!text) return;
    event.preventDefault();
    const block = parseClipboard(text);
    const cells: { key: string; field: string; value: unknown }[] = [];
    for (let i = 0; i < block.length; i++) {
      const display = rows[active.r + i];
      if (!display) {
        onPasteError(`The pasted block has ${block.length} rows; only ${rows.length - active.r} fit below the selected cell.`);
        return;
      }
      for (let j = 0; j < block[i].length; j++) {
        const column = columns[active.c + j];
        if (!column) {
          onPasteError(`The pasted block is ${block[i].length} columns wide; only ${columns.length - active.c} fit to the right.`);
          return;
        }
        if (!cellEditable(display, column)) {
          onPasteError(`The pasted block covers ${column.label}, which cannot be edited${display.kind === "child" ? " on a development row" : ""}.`);
          return;
        }
        try {
          cells.push({ key: display.row.key, field: column.key,
            value: parseInput(block[i][j], column.kind) });
        } catch (e) {
          const where = rowLabelOf(display, column);
          onPasteError(`${where}, ${column.label}: ${e instanceof ParseError ? e.message : String(e)}`);
          return;
        }
      }
    }
    const width = Math.max(...block.map((r) => r.length));
    onPaste(cells, `${block.length} × ${width}`);
  };

  const onEditorKey = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    event.stopPropagation();
    if (event.key === "Enter") { event.preventDefault(); commit("down"); }
    else if (event.key === "Tab") { event.preventDefault(); commit("right"); }
    else if (event.key === "Escape") { event.preventDefault(); cancel(); }
  };

  const onCellMouseDown = (r: number, c: number) => {
    if (editing && (editing.r === r && editing.c === c)) return;  // clicking inside the editor
    setMenu(null);
    setActive({ r, c });
    onSelect(targetOf(r, c));
  };

  const onContextMenu = (event: ReactMouseEvent, r: number, c: number) => {
    event.preventDefault();
    setActive({ r, c });
    onSelect(targetOf(r, c));
    const box = scrollRef.current!.getBoundingClientRect();
    setMenu({ x: event.clientX - box.left + scrollRef.current!.scrollLeft,
      y: event.clientY - box.top + scrollRef.current!.scrollTop, r, c });
  };

  useEffect(() => {
    if (!menu) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent && e.key !== "Escape") return;
      setMenu(null);
    };
    window.addEventListener("mousedown", close);
    window.addEventListener("keydown", close);
    return () => {
      window.removeEventListener("mousedown", close);
      window.removeEventListener("keydown", close);
    };
  }, [menu]);

  const editedMark = (display: DisplayRow, column: Column): EditMark | undefined => {
    if (display.kind === "child" && column.level === "claim") return undefined;
    return display.row.edited[column.key];
  };

  const empty = grid.rows.length === 0;
  const visible = virtualizer.getVirtualItems();
  const activeTarget = active ? targetOf(active.r, active.c) : null;

  return (
    <div
      ref={scrollRef}
      className="grid"
      role="grid"
      aria-label={label}
      aria-rowcount={rows.length + 1}
      aria-colcount={columns.length}
      tabIndex={0}
      onKeyDown={onGridKey}
      onPaste={onGridPaste}
      onFocus={() => { if (!active && rows.length) setActive({ r: 0, c: 0 }); }}
      aria-activedescendant={active ? `cell-${active.r}-${active.c}` : undefined}
      style={{ ["--row" as string]: `${rowHeight}px` }}
    >
      <div className="grid__inner" style={{ width: totalWidth, height: virtualizer.getTotalSize() + 37 }}>
        <div className="grid__header" role="row" style={{ width: totalWidth }}>
          {grouped && <div className="grid__hcell grid__hcell--sticky" style={{ width: gutter }} aria-hidden="true" />}
          {columns.map((column, c) => (
            <div key={column.key} role="columnheader"
                 className={`grid__hcell${NUMERIC.has(column.kind) ? " grid__hcell--num" : ""}` +
                   `${c === 0 ? " grid__hcell--sticky" : ""}` +
                   `${!column.editable ? " grid__hcell--locked" : ""}`}
                 style={{ width: column.width, left: c === 0 ? gutter : undefined }}
                 title={column.editable ? undefined : `${column.label} cannot be edited`}>
              {column.label}
            </div>
          ))}
        </div>

        {visible.map((item) => {
          const display = rows[item.index];
          const r = item.index;
          const claimId = String(display.row.values.claim_id ?? "");
          const open = expanded.has(claimId);
          const hiddenEdits = display.kind === "claim" && !open &&
            (display.row.history_edited ?? []).some((f) => !display.row.edited[f]);
          return (
            <div key={`${display.kind}-${display.row.key}`} role="row" aria-rowindex={r + 2}
                 className={`grid__row${display.kind === "child" ? " grid__row--child" : ""}`}
                 style={{ top: 37 + item.start, height: rowHeight, width: totalWidth }}>
              {grouped && (
                <div className="grid__cell grid__cell--sticky" style={{ width: gutter, padding: 0, justifyContent: "center" }}>
                  {display.kind === "claim" && (display.row.children?.length ?? 0) > 1 && (
                    <button className="grid__toggle" tabIndex={-1} onClick={() => toggle(claimId)}
                            aria-label={`${open ? "Hide" : "Show"} the development of ${claimId}`}
                            aria-expanded={open}>
                      {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    </button>
                  )}
                </div>
              )}
              {columns.map((column, c) => {
                const mark = editedMark(display, column);
                const isActive = active?.r === r && active?.c === c;
                const isEditing = editing?.r === r && editing?.c === c;
                const hideValue = display.kind === "child" && (column.level === "claim" || column.key === "claim_id");
                const value = display.row.values[column.key];
                const text = hideValue ? "" : formatCell(value, column.kind, scale);
                const editable = cellEditable(display, column);
                const cls = ["grid__cell",
                  NUMERIC.has(column.kind) ? "grid__cell--num" : "",
                  c === 0 ? "grid__cell--sticky" : "",
                  !column.editable && c > 0 ? "grid__cell--readonly" : "",
                  mark ? "grid__cell--edited" : "",
                  isActive ? "grid__cell--active" : "",
                  isEditing && error ? "grid__cell--error" : ""].filter(Boolean).join(" ");
                return (
                  <div key={column.key} id={`cell-${r}-${c}`} role="gridcell"
                       aria-selected={isActive} aria-readonly={!editable}
                       aria-label={mark ? `${text}, edited, originally ${String(mark.original ?? "blank")}` : undefined}
                       className={cls}
                       style={{ width: column.width, left: c === 0 ? gutter : undefined }}
                       onMouseDown={() => onCellMouseDown(r, c)}
                       onDoubleClick={() => startEdit(r, c)}
                       onContextMenu={(e) => onContextMenu(e, r, c)}
                       onMouseEnter={mark ? (e) => setHover({ x: e.clientX, y: e.clientY, mark, value, column }) : undefined}
                       onMouseLeave={mark ? () => setHover(null) : undefined}>
                    {text}
                    {c === 0 && hiddenEdits && (
                      <span className="grid__dot" title="Earlier development has edits" />
                    )}
                    {isEditing && (
                      <input ref={editorRef}
                             className={`grid__editor${NUMERIC.has(column.kind) ? " grid__editor--num" : ""}`}
                             value={editing.text}
                             aria-label={`Edit ${column.label}`}
                             aria-invalid={!!error}
                             disabled={saving}
                             onChange={(e) => { setEditing({ ...editing, text: e.target.value }); setError(null); }}
                             onKeyDown={onEditorKey}
                             onBlur={() => {
                               if (skipBlur.current) { skipBlur.current = false; return; }
                               if (!error) void commit("none");
                             }} />
                    )}
                  </div>
                );
              })}
            </div>
          );
        })}

        {editing && error && (
          <div className="grid__error" role="alert" style={{
            top: 37 + (editing.r + 1) * rowHeight + 4,
            left: gutter + columns.slice(0, editing.c).reduce((s, col) => s + col.width, 0),
          }}>
            {error} Press Esc to cancel.
          </div>
        )}

        {menu && (() => {
          const target = targetOf(menu.r, menu.c);
          const display = rows[menu.r];
          const column = columns[menu.c];
          const mark = display && column ? editedMark(display, column) : undefined;
          if (!target) return null;
          return (
            <div className="menu" role="menu" style={{ top: menu.y, left: menu.x }}
                 onMouseDown={(e) => e.stopPropagation()}>
              <button className="menu__item" role="menuitem" disabled={!mark}
                      onClick={() => { setMenu(null); onRevert(target); }}>
                <RotateCcw size={16} aria-hidden="true" /> Revert to original
              </button>
              <button className="menu__item" role="menuitem"
                      onClick={() => { setMenu(null); onShowHistory(target); }}>
                <History size={16} aria-hidden="true" /> Show history
              </button>
              <button className="menu__item" role="menuitem"
                      onClick={() => {
                        setMenu(null);
                        const v = display.row.values[column.key];
                        navigator.clipboard?.writeText(v === null || v === undefined ? "" : String(v));
                      }}>
                <Copy size={16} aria-hidden="true" /> Copy value
                <span className="menu__item-hint">Ctrl C</span>
              </button>
            </div>
          );
        })()}
      </div>

      {empty && (
        <div className="grid__empty">
          <div className="grid__empty-title">No {grid.entity} in this project yet.</div>
          Load them in the classic workbench under Load data, or open the demo project from the
          Start screen.
        </div>
      )}

      {hover && (
        <div className="tooltip" style={{ left: hover.x + 14, top: hover.y + 14 }} role="tooltip">
          <div><span className="tooltip__strong">Original</span> {formatCell(hover.mark.original, hover.column.kind, "units") || "blank"}</div>
          <div><span className="tooltip__strong">Now</span> {formatCell(hover.value, hover.column.kind, "units") || "blank"}</div>
          <div>Edited by {hover.mark.by}, {formatTimestamp(hover.mark.at)}</div>
        </div>
      )}
      {activeTarget && <span className="visually-hidden" aria-live="polite">{activeTarget.rowLabel}, {activeTarget.label}</span>}
    </div>
  );
});
