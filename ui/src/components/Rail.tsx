import {
  Activity, ArrowUpRight, Calculator, ChartColumn, FileText, Flame, GitCompare, History,
  Layers, LayoutDashboard, LineChart, Sheet, Sigma, Table2, type LucideIcon,
} from "lucide-react";
import { CLASSIC_URL, useRouter, type Route } from "../lib/router";
import { useStore } from "../lib/store";

interface Item {
  label: string;
  icon: LucideIcon;
  route?: Route;
  count?: number;
}

const CLASSIC_HINT = "Opens in the classic workbench (same project) until this screen is rebuilt";

export function Rail() {
  const { route, navigate } = useRouter();
  const { snapshot } = useStore();
  const edits = snapshot?.data.edits ?? {};
  const totalEdits = snapshot?.project?.edits ?? 0;

  const groups: { label?: string; items: Item[] }[] = [
    { items: [{ label: "Overview", icon: LayoutDashboard, route: "overview" }] },
    { label: "Inputs", items: [
      { label: "Claims", icon: Table2, route: "claims", count: edits.claims },
      { label: "Exposures", icon: Sheet, route: "exposures", count: edits.exposures },
      { label: "Contract and layers", icon: Layers },
    ] },
    { label: "Analysis", items: [
      { label: "Experience", icon: ChartColumn },
      { label: "Burn cost", icon: Flame },
      { label: "Frequency / severity", icon: Sigma },
      { label: "Exposure rating", icon: LineChart },
      { label: "Simulation", icon: Activity },
    ] },
    { label: "Review", items: [
      { label: "Changes", icon: History, route: "changes", count: totalEdits },
      { label: "Versions", icon: Calculator },
      { label: "Compare", icon: GitCompare },
      { label: "Report", icon: FileText },
    ] },
  ];

  return (
    <nav className="rail" aria-label="Workbench">
      {groups.map((group, gi) => (
        <div key={gi} className={group.label ? "rail__group" : undefined}
             role="group" aria-label={group.label ?? "Home"}>
          {group.label && <div className="rail__group-label" aria-hidden="true">{group.label}</div>}
          {group.items.map((item) => {
            const Icon = item.icon;
            if (!item.route) {
              return (
                <a key={item.label} className="rail__item" href={CLASSIC_URL} title={CLASSIC_HINT}>
                  <Icon size={18} className="rail__item-icon" aria-hidden="true" />
                  <span className="rail__item-text">{item.label}</span>
                  <span className="rail__item-trail" aria-label="opens the classic workbench">
                    <ArrowUpRight size={14} />
                  </span>
                </a>
              );
            }
            const active = route === item.route;
            return (
              <button key={item.label} className={`rail__item${active ? " rail__item--active" : ""}`}
                      aria-current={active ? "page" : undefined}
                      onClick={() => navigate(item.route!)} title={item.label}>
                <Icon size={18} className="rail__item-icon" aria-hidden="true" />
                <span className="rail__item-text">{item.label}</span>
                {!!item.count && (
                  <span className="rail__count" aria-label={`${item.count} edits`}>{item.count}</span>
                )}
              </button>
            );
          })}
        </div>
      ))}
      <p className="rail__note">
        <ArrowUpRight size={12} aria-hidden="true" /> Opens in the classic workbench, on the same
        project, until that screen is rebuilt.
      </p>
    </nav>
  );
}
