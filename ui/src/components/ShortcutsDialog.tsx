import { X } from "lucide-react";
import { useEffect, useRef } from "react";
import { useStore } from "../lib/store";

export const SHORTCUTS: [string[], string][] = [
  [["Ctrl", "K"], "Search screens, actions, claims and exposures"],
  [["Ctrl", "Z"], "Undo the last change"],
  [["Ctrl", "Shift", "Z"], "Redo (Ctrl+Y also works)"],
  [["F9"], "Recalculate every result now"],
  [["Ctrl", "1"], "Overview"],
  [["Ctrl", "2"], "Claims"],
  [["Ctrl", "3"], "Exposures"],
  [["Ctrl", "4"], "Contract and layers"],
  [["Ctrl", "5"], "Experience (Ctrl+6 to Ctrl+9: the other models, in the rail's order)"],
  [["Ctrl", "0"], "Changes"],
  [["Arrows"], "Move between cells in a grid"],
  [["Enter"], "Edit the cell, or save and move down"],
  [["Tab"], "Save and move right"],
  [["Ctrl", "V"], "Paste a block copied from Excel, from the selected cell (one undo step)"],
  [["Esc"], "Cancel the edit, or close a dialog"],
  [["?"], "Show this list"],
];

export function ShortcutsDialog() {
  const { setShortcutsOpen } = useStore();
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setShortcutsOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [setShortcutsOpen]);
  return (
    <div className="scrim" onMouseDown={() => setShortcutsOpen(false)}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="shortcuts-title"
           onMouseDown={(e) => e.stopPropagation()}>
        <div className="dialog__head">
          <h2 id="shortcuts-title">Keyboard shortcuts</h2>
          <button ref={closeRef} className="button button--quiet button--small" style={{ marginLeft: "auto" }}
                  onClick={() => setShortcutsOpen(false)} aria-label="Close">
            <X size={16} />
          </button>
        </div>
        <div className="dialog__body">
          <table className="shortcuts">
            <tbody>
              {SHORTCUTS.map(([keys, what]) => (
                <tr key={what} className="shortcuts__row">
                  <td className="shortcuts__keys">{keys.map((k) => <kbd key={k} className="kbd">{k}</kbd>)}</td>
                  <td>{what}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
