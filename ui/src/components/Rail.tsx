import {
  Activity, ArrowUpRight, ChartColumn, FileText, Flame, GitCompare, History, Layers,
  LayoutDashboard, LineChart, Save, Sheet, Sigma, Table2, type LucideIcon,
} from "lucide-react";
import { CLASSIC_URL, MODEL_OF, SCREENS, useRouter, type Route } from "../lib/router";
import { useStore } from "../lib/store";

const ICONS: Record<string, LucideIcon> = {
  overview: LayoutDashboard, claims: Table2, exposures: Sheet, contract: Layers,
  experience: ChartColumn, "burn-cost": Flame, "freq-sev": Sigma, "exposure-rating": LineChart,
  simulation: Activity, changes: History, versions: Save, compare: GitCompare, report: FileText,
};

export function Rail() {
  const { route, navigate } = useRouter();
  const { snapshot } = useStore();
  const edits = snapshot?.data.edits ?? {};
  const counts: Partial<Record<Route, number>> = {
    claims: edits.claims, exposures: edits.exposures,
    contract: (edits.contract ?? 0) + (edits.layers ?? 0),
    changes: snapshot?.project?.edits ?? 0,
    versions: snapshot?.project?.versions ?? 0,
  };
  const groups: { label: string; items: typeof SCREENS }[] = [];
  for (const screen of SCREENS) {
    const last = groups[groups.length - 1];
    if (last && last.label === screen.group) last.items.push(screen);
    else groups.push({ label: screen.group, items: [screen] });
  }

  return (
    <nav className="rail" aria-label="Workbench">
      {groups.map((group) => (
        <div key={group.label || "home"} className={group.label ? "rail__group" : undefined}
             role="group" aria-label={group.label || "Home"}>
          {group.label && <div className="rail__group-label" aria-hidden="true">{group.label}</div>}
          {group.items.map((item) => {
            const Icon = ICONS[item.route] ?? LayoutDashboard;
            const active = route === item.route;
            const model = MODEL_OF[item.route];
            const status = model ? snapshot?.models[model]?.state : undefined;
            const count = counts[item.route];
            const countLabel = item.route === "versions" ? `${count} saved` : `${count} edits`;
            return (
              <button key={item.route} className={`rail__item${active ? " rail__item--active" : ""}`}
                      aria-current={active ? "page" : undefined}
                      onClick={() => navigate(item.route)} title={item.label}>
                <Icon size={18} className="rail__item-icon" aria-hidden="true" />
                <span className="rail__item-text">{item.label}</span>
                {status === "updating" && <span className="rail__busy" aria-label="updating" />}
                {status === "failed" && <span className="rail__failed" aria-label="did not run" />}
                {!!count && item.route !== "versions" && (
                  <span className="rail__count" aria-label={countLabel}>{count}</span>
                )}
              </button>
            );
          })}
        </div>
      ))}
      <a className="rail__classic" href={CLASSIC_URL}>
        <ArrowUpRight size={14} aria-hidden="true" />
        <span className="rail__item-text">Classic workbench</span>
      </a>
    </nav>
  );
}
