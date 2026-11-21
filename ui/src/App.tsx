import { useCallback, useEffect, useState } from "react";
import { CommandPalette } from "./components/CommandPalette";
import { Inspector } from "./components/Inspector";
import { PricingSummary } from "./components/PricingSummary";
import { Rail } from "./components/Rail";
import { ShortcutsDialog } from "./components/ShortcutsDialog";
import { StatusBar } from "./components/StatusBar";
import { Toasts } from "./components/Toasts";
import { TopBar } from "./components/TopBar";
import { useRouter, type Route } from "./lib/router";
import { useStore } from "./lib/store";
import { Changes } from "./screens/Changes";
import { DataScreen } from "./screens/DataScreen";
import { Overview } from "./screens/Overview";
import { Start } from "./screens/Start";

const NUMBERED: Route[] = ["overview", "claims", "exposures", "changes"];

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
    const titles: Record<Route, string> = { start: "Start", overview: "Overview", claims: "Claims",
      exposures: "Exposures", changes: "Changes" };
    document.title = [route ? titles[route] : null, project?.name, "Freyja"].filter(Boolean).join(" – ");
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
      } else if (ctrl && /^[1-4]$/.test(event.key) && project) {
        event.preventDefault();
        navigate(NUMBERED[Number(event.key) - 1]);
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
  }

  return (
    <div className="shell">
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
