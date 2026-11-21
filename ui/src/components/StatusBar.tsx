import { useStore } from "../lib/store";

export function StatusBar() {
  const { snapshot, connection } = useStore();
  const project = snapshot?.project;
  const lost = connection === "lost";
  return (
    <footer className="statusbar">
      <span className="statusbar__item" role="status">
        <span className={`statusbar__dot${lost ? " statusbar__dot--lost" : ""}`} aria-hidden="true" />
        {lost ? "Reconnecting to Freyja" : project ? "Every change is saved to the project" : "Ready"}
      </span>
      {project && <span className="statusbar__item" title={project.path}>{project.path}</span>}
      <span className="statusbar__item">Runs on this computer, works offline</span>
      <span className="statusbar__item statusbar__item--right">
        pyRE {snapshot?.version || ""}{snapshot?.version ? " (beta)" : ""}
      </span>
    </footer>
  );
}
