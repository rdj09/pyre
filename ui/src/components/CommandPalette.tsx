// Ctrl+K: go to any screen, run any action, or find a claim or exposure by its ID.

import { Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Grid } from "../lib/api";
import { CLASSIC_URL, SCREENS, useRouter, type Route } from "../lib/router";

const KEYWORDS: Partial<Record<Route, string>> = {
  overview: "home programme layers tower", claims: "data losses triangle",
  exposures: "data premium", contract: "layers terms reinstatements cedent attachment limit",
  experience: "loss ratio ceded by year erosion waterfall", "burn-cost": "development chain ladder bf cape cod trend",
  "freq-sev": "frequency severity distribution fit pareto lognormal poisson",
  "exposure-rating": "curve mbbefd riebesell ilf", simulation: "aggregate monte carlo capital premium tvar",
  changes: "audit history edits log", versions: "save saved snapshot final restore",
  compare: "difference as original", report: "export html excel download print",
};
import { useStore } from "../lib/store";

interface Command {
  id: string;
  group: string;
  label: string;
  hint?: string;
  keywords?: string;
  run: () => void;
}

interface Props {
  onFind: (entity: "claims" | "exposures", key: string) => void;
}

export function CommandPalette({ onFind }: Props) {
  const store = useStore();
  const { navigate } = useRouter();
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [records, setRecords] = useState<{ entity: "claims" | "exposures"; key: string; label: string }[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const project = store.snapshot?.project;
  const close = () => store.setPaletteOpen(false);

  useEffect(() => {
    inputRef.current?.focus();
    if (!project) return;
    Promise.all([api.grid("claims", "by_claim"), api.grid("exposures", "by_row")])
      .then(([claims, exposures]: Grid[]) => setRecords([
        ...claims.rows.map((r) => ({ entity: "claims" as const, key: r.key,
          label: `${r.values.claim_id}${r.values.status ? `, ${r.values.status}` : ""}` })),
        ...exposures.rows.map((r) => ({ entity: "exposures" as const, key: r.key,
          label: `${r.values.exposure_id}, ${r.values.exposure_name ?? ""}` })),
      ]))
      .catch(() => setRecords([]));
  }, [project]);

  const commands = useMemo<Command[]>(() => {
    const go = (route: Route, label: string, keywords = ""): Command => ({
      id: `go-${route}`, group: "Go to", label, keywords, run: () => navigate(route),
    });
    const list: Command[] = [];
    if (project) {
      list.push(
        ...SCREENS.map((s) => go(s.route, s.label, KEYWORDS[s.route] ?? "")),
        { id: "import-claims", group: "Actions", label: "Import claims", hint: "From a .csv or .xlsx file",
          keywords: "load upload file excel csv loss run bordereau", run: () => navigate("import", false, "?entity=claims") },
        { id: "import-exposures", group: "Actions", label: "Import exposures", hint: "From a .csv or .xlsx file",
          keywords: "load upload file excel csv premium sum insured", run: () => navigate("import", false, "?entity=exposures") },
        { id: "classic", group: "Go to", label: "Classic workbench", hint: "The previous screens",
          keywords: "old panel diagnostics",
          run: () => { window.location.href = CLASSIC_URL; } },
      );
      list.push(
        { id: "undo", group: "Actions", label: project.undo_label ? `Undo: ${project.undo_label}` : "Undo",
          hint: "Ctrl Z", run: store.undo },
        { id: "redo", group: "Actions", label: project.redo_label ? `Redo: ${project.redo_label}` : "Redo",
          hint: "Ctrl Shift Z", run: store.redo },
        { id: "recalc", group: "Actions", label: "Recalculate now", hint: "F9",
          keywords: "run pricing refresh", run: store.recalculate },
        { id: "inspector", group: "Actions", label: store.inspectorOpen ? "Hide the side panel" : "Show the side panel",
          run: () => store.setInspectorOpen(!store.inspectorOpen) },
      );
    }
    list.push(
      { id: "switch", group: "Project", label: project ? "Switch project" : "Open a project",
        keywords: "open new create recent", run: () => navigate("start") },
      { id: "demo", group: "Project", label: "Open the demo project", run: () => {
        store.run(api.openDemo).then((s) => { if (s) { store.accept(s); navigate("overview"); } });
      } },
      { id: "theme-light", group: "Display", label: "Light theme", run: () => store.setPref("theme", "light") },
      { id: "theme-dark", group: "Display", label: "Dark theme", run: () => store.setPref("theme", "dark") },
      { id: "theme-system", group: "Display", label: "Theme matches the system", run: () => store.setPref("theme", "system") },
      { id: "scale-units", group: "Display", label: "Show full amounts", run: () => store.setPref("scale", "units") },
      { id: "scale-k", group: "Display", label: "Show amounts in thousands", run: () => store.setPref("scale", "thousands") },
      { id: "scale-m", group: "Display", label: "Show amounts in millions", run: () => store.setPref("scale", "millions") },
      { id: "shortcuts", group: "Help", label: "Keyboard shortcuts", hint: "?", run: () => store.setShortcutsOpen(true) },
    );
    return list;
  }, [project, navigate, store]);

  const results = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matched = q
      ? commands.filter((c) => `${c.label} ${c.group} ${c.keywords ?? ""}`.toLowerCase().includes(q))
      : commands;
    const found: Command[] = q.length >= 2 ? records
      .filter((r) => r.label.toLowerCase().includes(q))
      .slice(0, 8)
      .map((r) => ({ id: `find-${r.entity}-${r.key}`, group: r.entity === "claims" ? "Claims" : "Exposures",
        label: r.label, run: () => onFind(r.entity, r.key) })) : [];
    return [...found, ...matched];
  }, [query, commands, records, onFind]);

  useEffect(() => { setIndex(0); }, [query]);

  const choose = (command: Command | undefined) => {
    if (!command) return;
    close();
    command.run();
  };

  const onKey = (event: React.KeyboardEvent) => {
    if (event.key === "ArrowDown") { event.preventDefault(); setIndex((i) => Math.min(results.length - 1, i + 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setIndex((i) => Math.max(0, i - 1)); }
    else if (event.key === "Enter") { event.preventDefault(); choose(results[index]); }
    else if (event.key === "Escape") { event.preventDefault(); close(); }
  };

  let lastGroup = "";
  return (
    <div className="scrim" onMouseDown={close}>
      <div className="dialog" role="dialog" aria-modal="true" aria-label="Search or run a command"
           onMouseDown={(e) => e.stopPropagation()}>
        <div className="palette__field">
          <Search size={18} className="palette__icon" aria-hidden="true" />
          <input ref={inputRef} className="palette__input" value={query}
                 onChange={(e) => setQuery(e.target.value)} onKeyDown={onKey}
                 placeholder="Search screens, actions, claims and exposures"
                 role="combobox" aria-expanded="true" aria-controls="palette-list"
                 aria-activedescendant={results[index] ? `palette-${results[index].id}` : undefined} />
        </div>
        {results.length ? (
          <ul className="palette__list" id="palette-list" role="listbox">
            {results.map((c, i) => {
              const header = c.group !== lastGroup ? c.group : null;
              lastGroup = c.group;
              return (
                <li key={c.id} role="presentation">
                  {header && <div className="palette__group" role="presentation">{header}</div>}
                  <div id={`palette-${c.id}`} role="option" aria-selected={i === index}
                       className={`menu__item${i === index ? " menu__item--active" : ""}`}
                       onMouseEnter={() => setIndex(i)} onClick={() => choose(c)}>
                    {c.label}
                    {c.hint && <span className="menu__item-hint">{c.hint}</span>}
                  </div>
                </li>
              );
            })}
          </ul>
        ) : <p className="palette__empty">Nothing matches “{query}”.</p>}
      </div>
    </div>
  );
}
