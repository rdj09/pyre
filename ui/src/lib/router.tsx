// A small history router: the app has a handful of top-level screens and no nesting.

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

export type Route = "start" | "overview" | "claims" | "exposures" | "changes";
export const ROUTES: Route[] = ["start", "overview", "claims", "exposures", "changes"];

function routeOf(pathname: string): Route | null {
  const name = pathname.replace(/^\/+|\/+$/g, "");
  return (ROUTES as string[]).includes(name) ? (name as Route) : null;
}

interface RouterValue {
  route: Route | null;
  navigate: (route: Route, replace?: boolean) => void;
}

const RouterContext = createContext<RouterValue>({ route: null, navigate: () => {} });

export function RouterProvider({ children }: { children: ReactNode }) {
  const [route, setRoute] = useState<Route | null>(() => routeOf(window.location.pathname));

  useEffect(() => {
    const onPop = () => setRoute(routeOf(window.location.pathname));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const navigate = useCallback((next: Route, replace = false) => {
    const url = `/${next}`;
    if (replace) window.history.replaceState(null, "", url);
    else if (window.location.pathname !== url) window.history.pushState(null, "", url);
    setRoute(next);
  }, []);

  return <RouterContext.Provider value={{ route, navigate }}>{children}</RouterContext.Provider>;
}

export function useRouter(): RouterValue {
  return useContext(RouterContext);
}

/** The classic (Panel) workbench, for screens not rebuilt yet. Same project, same state. */
export const CLASSIC_URL = "/classic";
