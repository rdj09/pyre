// A small history router: the app has a handful of top-level screens and no nesting.

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

export type Route =
  | "start" | "overview" | "claims" | "exposures" | "import" | "contract" | "experience" | "burn-cost"
  | "freq-sev" | "exposure-rating" | "simulation" | "changes" | "versions" | "compare" | "report";

/** Every screen, in the rail's order (``app/api/server.py`` APP_ROUTES serves them). */
export const SCREENS: { route: Route; label: string; group: string }[] = [
  { route: "overview", label: "Overview", group: "" },
  { route: "claims", label: "Claims", group: "Inputs" },
  { route: "exposures", label: "Exposures", group: "Inputs" },
  { route: "contract", label: "Contract and layers", group: "Inputs" },
  { route: "experience", label: "Experience", group: "Analysis" },
  { route: "burn-cost", label: "Burn cost", group: "Analysis" },
  { route: "freq-sev", label: "Frequency and severity", group: "Analysis" },
  { route: "exposure-rating", label: "Exposure rating", group: "Analysis" },
  { route: "simulation", label: "Simulation", group: "Analysis" },
  { route: "changes", label: "Changes", group: "Review" },
  { route: "versions", label: "Versions", group: "Review" },
  { route: "compare", label: "Compare", group: "Review" },
  { route: "report", label: "Report", group: "Review" },
];
/** Screens reached from others rather than from the rail. */
export const ROUTES: Route[] = ["start", "import", ...SCREENS.map((s) => s.route)];

/** The model behind each analysis screen (``app/models_service.py`` MODEL_KEYS). */
export const MODEL_OF: Partial<Record<Route, string>> = {
  experience: "experience", "burn-cost": "burn_cost", "freq-sev": "freq_sev",
  "exposure-rating": "exposure", simulation: "aggregate",
};

export function screenLabel(route: Route | null): string {
  if (route === "start") return "Start";
  if (route === "import") return "Import data";
  return SCREENS.find((s) => s.route === route)?.label ?? "";
}

function routeOf(pathname: string): Route | null {
  const name = pathname.replace(/^\/+|\/+$/g, "");
  return (ROUTES as string[]).includes(name) ? (name as Route) : null;
}

interface RouterValue {
  route: Route | null;
  /** ``search``: e.g. ``?a=1&b=current`` for Compare. */
  navigate: (route: Route, replace?: boolean, search?: string) => void;
}

const RouterContext = createContext<RouterValue>({ route: null, navigate: () => {} });

export function RouterProvider({ children }: { children: ReactNode }) {
  const [route, setRoute] = useState<Route | null>(() => routeOf(window.location.pathname));

  useEffect(() => {
    const onPop = () => setRoute(routeOf(window.location.pathname));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const navigate = useCallback((next: Route, replace = false, search = "") => {
    const url = `/${next}${search}`;
    if (replace) window.history.replaceState(null, "", url);
    else if (window.location.pathname + window.location.search !== url) {
      window.history.pushState(null, "", url);
    }
    setRoute(next);
    window.dispatchEvent(new Event("freyja:navigate"));
  }, []);

  return <RouterContext.Provider value={{ route, navigate }}>{children}</RouterContext.Provider>;
}

export function useRouter(): RouterValue {
  return useContext(RouterContext);
}

/** The classic (Panel) workbench, for screens not rebuilt yet. Same project, same state. */
export const CLASSIC_URL = "/classic";
