import type { Route } from "../lib/router";

export function ModelScreen({ route, model }: { route: Route; model: string }) {
  return <div className="page"><h1>{route} {model}</h1></div>;
}
