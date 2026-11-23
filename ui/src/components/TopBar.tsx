import {
  Check, ChevronDown, FolderOpen, Keyboard, Monitor, Moon, PanelRight, Redo2, Search, Sun,
  Undo2, X,
} from "lucide-react";
import { api } from "../lib/api";
import { CLASSIC_URL, useRouter } from "../lib/router";
import { useStore, type Theme } from "../lib/store";
import type { Scale } from "../lib/format";
import { Popover } from "./Popover";

export function CalcPill() {
  const { snapshot } = useStore();
  if (!snapshot?.project) return null;
  const { calc, ready } = snapshot;
  let text = "All results current";
  let kind = "fresh";
  if (!ready) {
    text = "Waiting for inputs";
    kind = "idle";
  } else if (calc.error) {
    text = "A calculation failed";
    kind = "failed";
  } else if (calc.updating.length) {
    text = calc.progress
      ? `Simulating ${calc.progress.done.toLocaleString("en-GB")} of ` +
        `${calc.progress.total.toLocaleString("en-GB")} years`
      : "Updating results";
    kind = "updating";
  }
  return (
    <span className={`calc-pill calc-pill--${kind}`} role="status" aria-live="polite">
      <span className="calc-pill__dot" aria-hidden="true" />
      {text}
    </span>
  );
}

export function TopBar() {
  const store = useStore();
  const { snapshot, undo, redo, prefs, setPref } = store;
  const { navigate } = useRouter();
  const project = snapshot?.project ?? null;

  const closeProject = () => {
    store.run(api.closeProject).then((next) => {
      if (next) {
        store.accept(next);
        navigate("start");
      }
    });
  };

  const themes: { value: Theme; label: string; icon: JSX.Element }[] = [
    { value: "system", label: "Match the system", icon: <Monitor size={16} /> },
    { value: "light", label: "Light", icon: <Sun size={16} /> },
    { value: "dark", label: "Dark", icon: <Moon size={16} /> },
  ];
  const scales: { value: Scale; label: string }[] = [
    { value: "units", label: "Full amounts" },
    { value: "thousands", label: "Thousands (k)" },
    { value: "millions", label: "Millions (m)" },
  ];

  return (
    <header className="topbar">
      <div className="topbar__brand">
        <img className="topbar__wordmark" src="/assets/brand/freyja-wordmark-offwhite.svg"
             alt="Freyja Consulting" />
        <span className="topbar__product">Pricing workbench</span>
      </div>

      {project && (
        <div className="topbar__project">
          <Popover id="project-menu" label="Project" trigger={({ open, toggle, id }) => (
            <button className="chrome-button" aria-haspopup="menu" aria-expanded={open}
                    aria-controls={id} onClick={toggle} title={project.path}>
              <span className="project-name">{project.name}</span>
              <ChevronDown size={16} aria-hidden="true" />
            </button>
          )}>
            {(close) => (
              <>
                <div className="menu__label">Project</div>
                <div className="menu__item" style={{ cursor: "default" }}>
                  <span className="menu__sub" title={project.path}>{project.path}</span>
                </div>
                <div className="menu__sep" />
                <button className="menu__item" role="menuitem"
                        onClick={() => { close(); navigate("start"); }}>
                  <FolderOpen size={16} aria-hidden="true" /> Switch project
                </button>
                <a className="menu__item" role="menuitem" href={CLASSIC_URL}>
                  Open in the classic workbench
                </a>
                <div className="menu__sep" />
                <button className="menu__item" role="menuitem"
                        onClick={() => { close(); closeProject(); }}>
                  <X size={16} aria-hidden="true" /> Close project
                </button>
              </>
            )}
          </Popover>
          <span className="topbar__chips" style={{ display: "inline-flex", gap: 6 }}>
            <span className="chip chip--chrome"
                  title={project.version ? `Restored from version ${project.version.id}` : undefined}>
              {project.version
                ? `Based on ${project.version.label || `version ${project.version.id}`}`
                : "Working copy"}
            </span>
            {project.edits > 0 && (
              <button className="chip chip--edits" style={{ border: 0 }}
                      onClick={() => navigate("changes")}
                      title="Edits in effect: open Changes">
                {project.edits === 1 ? "1 edit" : `${project.edits} edits`}
              </button>
            )}
          </span>
        </div>
      )}

      <div className="topbar__spacer" />

      {project && (
        <>
          <CalcPill />
          <div className="topbar__group" role="group" aria-label="Undo and redo">
            <button className="chrome-button chrome-button--icon" onClick={undo}
                    disabled={!project.can_undo}
                    title={project.undo_label ? `Undo: ${project.undo_label} (Ctrl+Z)` : "Undo"}
                    aria-label={project.undo_label ? `Undo ${project.undo_label}` : "Undo"}>
              <Undo2 size={18} />
            </button>
            <button className="chrome-button chrome-button--icon" onClick={redo}
                    disabled={!project.can_redo}
                    title={project.redo_label ? `Redo: ${project.redo_label} (Ctrl+Shift+Z)` : "Redo"}
                    aria-label={project.redo_label ? `Redo ${project.redo_label}` : "Redo"}>
              <Redo2 size={18} />
            </button>
          </div>
        </>
      )}

      <button className="chrome-button chrome-button--search"
              onClick={() => store.setPaletteOpen(true)} aria-label="Search or run a command">
        <Search size={16} aria-hidden="true" />
        <span className="chrome-button__text">Search or run a command</span>
        <span className="chrome-button__kbd" aria-hidden="true">Ctrl K</span>
      </button>

      <Popover id="display-menu" label="Display" align="right" trigger={({ open, toggle, id }) => (
        <button className="chrome-button chrome-button--icon" aria-haspopup="menu"
                aria-expanded={open} aria-controls={id} onClick={toggle}
                aria-label="Display settings" title="Display settings">
          {prefs.theme === "dark" ? <Moon size={18} /> : <Sun size={18} />}
        </button>
      )}>
        {(close) => (
          <>
            <div className="menu__label">Theme</div>
            {themes.map((t) => (
              <button key={t.value} role="menuitemradio" aria-checked={prefs.theme === t.value}
                      className={`menu__item${prefs.theme === t.value ? " menu__item--checked" : ""}`}
                      onClick={() => { setPref("theme", t.value); close(); }}>
                {t.icon} {t.label}
                {prefs.theme === t.value && <Check size={16} className="menu__item-hint" />}
              </button>
            ))}
            <div className="menu__sep" />
            <div className="menu__label">Amounts</div>
            {scales.map((s) => (
              <button key={s.value} role="menuitemradio" aria-checked={prefs.scale === s.value}
                      className={`menu__item${prefs.scale === s.value ? " menu__item--checked" : ""}`}
                      onClick={() => { setPref("scale", s.value); close(); }}>
                {s.label}
                {prefs.scale === s.value && <Check size={16} className="menu__item-hint" />}
              </button>
            ))}
            <div className="menu__sep" />
            <div className="menu__label">Rows</div>
            {(["comfortable", "compact"] as const).map((d) => (
              <button key={d} role="menuitemradio" aria-checked={prefs.density === d}
                      className={`menu__item${prefs.density === d ? " menu__item--checked" : ""}`}
                      onClick={() => { setPref("density", d); close(); }}>
                {d === "comfortable" ? "Comfortable" : "Compact"}
                {prefs.density === d && <Check size={16} className="menu__item-hint" />}
              </button>
            ))}
          </>
        )}
      </Popover>

      <button className="chrome-button chrome-button--icon" onClick={() => store.setShortcutsOpen(true)}
              aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)">
        <Keyboard size={18} />
      </button>
      {project && (
        <button className="chrome-button chrome-button--icon"
                onClick={() => store.setInspectorOpen(!store.inspectorOpen)}
                aria-pressed={store.inspectorOpen} aria-label="Show the side panel"
                title="Side panel: notes and history">
          <PanelRight size={18} />
        </button>
      )}
    </header>
  );
}
