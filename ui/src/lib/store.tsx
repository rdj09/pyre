// Workbench state on the client: the latest snapshot (kept current by long polling the
// local API), preferences, toasts and the cell the inspector follows.

import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
  type ReactNode,
} from "react";
import { api, ApiError, type Snapshot } from "./api";
import type { Scale } from "./format";

export type Theme = "system" | "light" | "dark";
export type Density = "comfortable" | "compact";
export type Connection = "connecting" | "live" | "lost";

export interface Toast {
  id: number;
  text: string;
  kind: "info" | "success" | "danger";
  action?: { label: string; run: () => void };
}

export interface CellRef {
  entity: string;
  key: string;
  field: string;
  label: string;
  rowLabel: string;
}

interface Preferences {
  theme: Theme;
  scale: Scale;
  density: Density;
}

interface StoreValue {
  snapshot: Snapshot | null;
  connection: Connection;
  prefs: Preferences;
  setPref: <K extends keyof Preferences>(key: K, value: Preferences[K]) => void;
  accept: (snapshot: Snapshot) => void;
  toasts: Toast[];
  toast: (text: string, kind?: Toast["kind"], action?: Toast["action"]) => void;
  dismiss: (id: number) => void;
  /** Run a command; an ``ApiError`` becomes a toast. Resolves to undefined on failure. */
  run: <T>(command: () => Promise<T>) => Promise<T | undefined>;
  undo: () => void;
  redo: () => void;
  recalculate: () => void;
  selected: CellRef | null;
  select: (cell: CellRef | null) => void;
  inspectorOpen: boolean;
  setInspectorOpen: (open: boolean) => void;
  /** The inspector's tab: the user's notes, or the history of the selected value. */
  inspectorTab: "notes" | "history";
  setInspectorTab: (tab: "notes" | "history") => void;
  paletteOpen: boolean;
  setPaletteOpen: (open: boolean) => void;
  shortcutsOpen: boolean;
  setShortcutsOpen: (open: boolean) => void;
}

const StoreContext = createContext<StoreValue | null>(null);
const PREFS_KEY = "freyja-prefs-v2";
const THEME_KEY = "freyja-theme-v2";

function loadPrefs(): Preferences {
  const fallback: Preferences = { theme: "system", scale: "units", density: "comfortable" };
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY) ?? "{}");
    return { ...fallback, ...saved };
  } catch {
    return fallback;
  }
}

function savePrefs(prefs: Preferences): void {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    if (prefs.theme === "system") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, prefs.theme);
  } catch {
    // Storage can be unavailable (private window): preferences last for this visit.
  }
}

export function StoreProvider({ children }: { children: ReactNode }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [prefs, setPrefs] = useState<Preferences>(loadPrefs);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [selected, setSelected] = useState<CellRef | null>(null);
  const [inspectorTab, setInspectorTab] = useState<"notes" | "history">("notes");
  const select = useCallback((cell: CellRef | null) => {
    setSelected(cell);
    if (cell) setInspectorTab("history");
  }, []);
  const [inspectorOpen, setInspectorOpen] = useState(() => window.innerWidth >= 1680);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const revRef = useRef(-1);
  const toastId = useRef(0);

  const accept = useCallback((next: Snapshot) => {
    if (next.rev >= revRef.current) {
      revRef.current = next.rev;
      setSnapshot(next);
    }
  }, []);

  // Long poll: always one request waiting for the next change.
  useEffect(() => {
    let stopped = false;
    const controller = new AbortController();
    async function loop() {
      let delay = 500;
      while (!stopped) {
        try {
          const after = revRef.current < 0 ? undefined : revRef.current;
          const next = await api.state(after, controller.signal);
          if (after !== undefined && next.rev < after) revRef.current = -1;  // server restarted
          accept(next);
          setConnection("live");
          delay = 500;
        } catch (error) {
          if (stopped) return;
          setConnection("lost");
          await new Promise((resolve) => setTimeout(resolve, delay));
          delay = Math.min(delay * 2, 5000);
        }
      }
    }
    loop();
    return () => {
      stopped = true;
      controller.abort();
    };
  }, [accept]);

  useEffect(() => {
    const root = document.documentElement;
    if (prefs.theme === "system") delete root.dataset.theme;
    else root.dataset.theme = prefs.theme;
    root.dataset.density = prefs.density;
  }, [prefs.theme, prefs.density]);

  const setPref = useCallback(<K extends keyof Preferences>(key: K, value: Preferences[K]) => {
    setPrefs((current) => {
      const next = { ...current, [key]: value };
      savePrefs(next);
      return next;
    });
  }, []);

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((t) => t.id !== id));
  }, []);

  const toast = useCallback((text: string, kind: Toast["kind"] = "info",
                             action?: Toast["action"]) => {
    const id = ++toastId.current;
    setToasts((current) => [...current.slice(-3), { id, text, kind, action }]);
    window.setTimeout(() => dismiss(id), kind === "danger" ? 9000 : 5000);
  }, [dismiss]);

  const run = useCallback(async <T,>(command: () => Promise<T>): Promise<T | undefined> => {
    try {
      return await command();
    } catch (error) {
      const message = error instanceof ApiError ? error.message : String(error);
      toast(message, "danger");
      return undefined;
    }
  }, [toast]);

  const undo = useCallback(() => {
    run(api.undo).then((result) => {
      if (!result) return;
      accept(result.state);
      toast(result.done, "info", { label: "Redo", run: () => {
        run(api.redo).then((r) => r && accept(r.state));
      } });
    });
  }, [run, accept, toast]);

  const redo = useCallback(() => {
    run(api.redo).then((result) => {
      if (!result) return;
      accept(result.state);
      toast(result.done, "info");
    });
  }, [run, accept, toast]);

  const recalculate = useCallback(() => {
    run(api.recalculate).then((next) => {
      if (!next) return;
      accept(next);
      toast("Recalculated every result.", "success");
    });
  }, [run, accept, toast]);

  const value = useMemo<StoreValue>(() => ({
    snapshot, connection, prefs, setPref, accept, toasts, toast, dismiss, run, undo, redo,
    recalculate, selected, select, inspectorOpen, setInspectorOpen, inspectorTab,
    setInspectorTab, paletteOpen, setPaletteOpen, shortcutsOpen, setShortcutsOpen,
  }), [snapshot, connection, prefs, setPref, accept, toasts, toast, dismiss, run, undo, redo,
    recalculate, selected, select, inspectorOpen, inspectorTab, paletteOpen, shortcutsOpen]);

  return <StoreContext.Provider value={value}>{children}</StoreContext.Provider>;
}

export function useStore(): StoreValue {
  const value = useContext(StoreContext);
  if (!value) throw new Error("useStore outside StoreProvider");
  return value;
}
