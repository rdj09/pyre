import { useCallback, useEffect, useState } from "react";
import { CommandPalette } from "./components/CommandPalette";
import { Inspector } from "./components/Inspector";
import { PricingSummary } from "./components/PricingSummary";
import { Rail } from "./components/Rail";
import { ShortcutsDialog } from "./components/ShortcutsDialog";
import { StatusBar } from "./components/StatusBar";
import { Toasts } from "./components/Toasts";
import { TopBar } from "./components/TopBar";
import { MODEL_OF, screenLabel, useRouter, type Route } from "./lib/router";
import { useStore } from "./lib/store";
import { Changes } from "./screens/Changes";
import { Compare } from "./screens/Compare";
import { Contract } from "./screens/Contract";
import { DataScreen } from "./screens/DataScreen";
import { Import } from "./screens/Import";
import { ModelScreen } from "./screens/ModelScreen";
import { Overview } from "./screens/Overview";
import { Report } from "./screens/Report";
import { Start } from "./screens/Start";
import { Versions } from "./screens/Versions";

/** Ctrl+1 to Ctrl+9, then Ctrl+0 for Changes. */
export const NUMBERED: Route[] = ["overview", "claims", "exposures", "contract", "experience",
  "burn-cost", "freq-sev", "exposure-rating", "simulation", "changes"];

function typingIn(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  return el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName);
}

export function App() {
  const store = useStore();
  const { snapshot, connection } = store;
  const { route, navigate } = useRouter();
  const [focus, setFocus] = useState<{ entity: "claims" | "exposures"; key: string } | null>(null);
  const project = snapshot?.project ?? null;

  // Where to land: Start without a project, Overview with one.
  useEffect(() => {
    if (!snapshot) return;
    if (!project && route !== "start") navigate("start", true);
    else if (project && route === null) navigate("overview", true);
  }, [snapshot, project, route, navigate]);

  useEffect(() => {
    document.title = [screenLabel(route) || null, project?.name, "Freyja"].filter(Boolean).join(" – ");
  }, [route, project?.name]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const ctrl = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();
      if (ctrl && key === "k") {
        event.preventDefault();
        store.setPaletteOpen(true);
        return;
      }
      if (event.key === "F9" && project) {
        event.preventDefault();
        store.recalculate();
        return;
      }
      if (typingIn(event.target) || store.paletteOpen) return;
      if (ctrl && key === "z" && project) {
        event.preventDefault();
        if (event.shiftKey) store.redo();
        else store.undo();
      } else if (ctrl && key === "y" && project) {
        event.preventDefault();
        store.redo();
      } else if (ctrl && /^[0-9]$/.test(event.key) && project) {
        event.preventDefault();
        navigate(NUMBERED[event.key === "0" ? 9 : Number(event.key) - 1]);
      } else if (event.key === "?" && !ctrl) {
        event.preventDefault();
        store.setShortcutsOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [store, project, navigate]);

  const onFind = useCallback((entity: "claims" | "exposures", key: string) => {
    setFocus({ entity, key });
    navigate(entity);
  }, [navigate]);
  const clearFocus = useCallback(() => setFocus(null), []);

  if (!snapshot) {
    return (
      <div className="start" style={{ gridTemplateColumns: "1fr" }}>
        <main className="start__work" aria-busy="true">
          <p className="muted">{connection === "lost" ? "Waiting for Freyja to start." : "Opening Freyja."}</p>
        </main>
      </div>
    );
  }

  const overlays = (
    <>
      {store.paletteOpen && <CommandPalette onFind={onFind} />}
      {store.shortcutsOpen && <ShortcutsDialog />}
      <Toasts />
    </>
  );

  if (!project || route === "start") {
    return <>{<Start />}{overlays}</>;
  }

  let screen = <Overview />;
  if (route === "claims" || route === "exposures") {
    screen = <DataScreen key={route} entity={route}
                         focusKey={focus?.entity === route ? focus.key : null} onFocused={clearFocus} />;
  } else if (route === "changes") {
    screen = <Changes />;
  } else if (route === "contract") {
    screen = <Contract />;
  } else if (route === "import") {
    screen = <Import key={window.location.search} />;
  } else if (route && MODEL_OF[route]) {
    screen = <ModelScreen key={route} route={route} model={MODEL_OF[route]!} />;
  } else if (route === "versions") {
    screen = <Versions />;
  } else if (route === "compare") {
    screen = <Compare />;
  } else if (route === "report") {
    screen = <Report />;
  }

  return (
    <div className={`shell${store.inspectorOpen && project ? " shell--inspector" : ""}`}>
      <a className="visually-hidden" href="#main">Skip to the content</a>
      <TopBar />
      <Rail />
      <div className="main">
        <PricingSummary />
        <div className="main__scroll" id="main" tabIndex={-1}>
          {screen}
        </div>
      </div>
      <Inspector />
      <StatusBar />
      {overlays}
    </div>
  );
}
