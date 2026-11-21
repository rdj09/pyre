// The first screen: recent projects, a new project, a project folder, or the demo.

import { ArrowLeft, FolderOpen, FolderPlus, PlaySquare } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError, type RecentProject, type Snapshot } from "../lib/api";
import { LEGAL_LINE } from "../lib/brand";
import { CLASSIC_URL, useRouter } from "../lib/router";
import { useStore } from "../lib/store";

function since(iso: string | null): string {
  if (!iso) return "";
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "";
  const days = Math.floor((Date.now() - then.getTime()) / 86_400_000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 30) return `${days} days ago`;
  return then.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

export function Start() {
  const store = useStore();
  const { navigate } = useRouter();
  const [recent, setRecent] = useState<RecentProject[] | null>(null);
  const [mode, setMode] = useState<"none" | "new" | "open">("none");
  const [name, setName] = useState("");
  const [folder, setFolder] = useState("");
  const [path, setPath] = useState("");
  const [problem, setProblem] = useState<{ text: string; locked?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const project = store.snapshot?.project ?? null;
  const message = store.snapshot?.message ?? null;

  useEffect(() => {
    api.recent().then(setRecent).catch(() => setRecent([]));
  }, [store.snapshot?.rev]);

  const opened = (next: Snapshot) => {
    store.accept(next);
    navigate("overview");
  };

  const attempt = async (command: () => Promise<Snapshot>) => {
    setBusy(true);
    setProblem(null);
    try {
      opened(await command());
    } catch (e) {
      if (e instanceof ApiError) {
        setProblem({ text: e.message, locked: typeof e.detail.locked === "string" ? e.detail.locked : undefined });
      } else {
        setProblem({ text: String(e) });
      }
    } finally {
      setBusy(false);
    }
  };

  const onCreate = (event: FormEvent) => {
    event.preventDefault();
    attempt(() => api.createProject(name.trim(), folder.trim() || undefined));
  };
  const onOpen = (event: FormEvent) => {
    event.preventDefault();
    attempt(() => api.openProject(path.trim()));
  };

  const locked = problem?.locked ?? message?.locked;
  const shownProblem = problem ?? (message && !project ? { text: message.text } : null);

  return (
    <div className="start">
      <section className="start__brand" aria-label="Freyja">
        <img className="start__wordmark" src="/assets/brand/freyja-wordmark-offwhite.svg" alt="Freyja Consulting" />
        <div className="start__product">Pricing workbench</div>
        <p className="start__line">
          In a complex market,
          <span className="start__line-quiet">keep it straightforward and simple.</span>
        </p>
        <div className="start__rule" aria-hidden="true" />
        <p className="start__legal">{LEGAL_LINE}</p>
      </section>

      <main className="start__work">
        <div className="start__inner">
          {project && (
            <button className="button button--quiet button--small" style={{ marginBottom: 16, paddingLeft: 0 }}
                    onClick={() => navigate("overview")}>
              <ArrowLeft size={16} aria-hidden="true" /> Back to {project.name}
            </button>
          )}
          <h1>Open a pricing project</h1>
          <p className="muted" style={{ marginTop: 6 }}>
            A project keeps the claims, exposures, contract and every change in one folder on
            this computer.
          </p>

          {shownProblem && (
            <div className={`callout ${locked ? "callout--warning" : "callout--danger"}`} role="alert" style={{ marginTop: 20 }}>
              <div className="callout__body">{shownProblem.text}</div>
              {locked && (
                <button className="button button--small" disabled={busy}
                        onClick={() => attempt(() => api.openProject(locked, true))}>
                  Open anyway
                </button>
              )}
            </div>
          )}

          <div className="start__actions">
            <button className="button button--primary" onClick={() => setMode(mode === "new" ? "none" : "new")}
                    aria-expanded={mode === "new"}>
              <FolderPlus size={16} aria-hidden="true" /> New project
            </button>
            <button className="button" onClick={() => setMode(mode === "open" ? "none" : "open")}
                    aria-expanded={mode === "open"}>
              <FolderOpen size={16} aria-hidden="true" /> Open a project folder
            </button>
            <button className="button" disabled={busy} onClick={() => attempt(api.openDemo)}>
              <PlaySquare size={16} aria-hidden="true" /> Open the demo project
            </button>
          </div>

          {mode === "new" && (
            <form className="start__form" onSubmit={onCreate}>
              <div style={{ display: "grid", gap: 12 }}>
                <label className="field">
                  <span className="field__label">Project name</span>
                  <input className="input" value={name} onChange={(e) => setName(e.target.value)}
                         placeholder="For example Acme property XoL 2027" autoFocus required />
                </label>
                <label className="field">
                  <span className="field__label">Folder</span>
                  <input className="input" value={folder} onChange={(e) => setFolder(e.target.value)}
                         placeholder="Documents\Freyja Projects" />
                  <span className="field__hint">Leave blank to use Documents\Freyja Projects.</span>
                </label>
              </div>
              <button className="button button--primary" type="submit" disabled={busy || !name.trim()}>
                Create project
              </button>
            </form>
          )}

          {mode === "open" && (
            <form className="start__form" onSubmit={onOpen}>
              <label className="field">
                <span className="field__label">Project folder</span>
                <input className="input" value={path} onChange={(e) => setPath(e.target.value)}
                       placeholder="C:\Users\you\Documents\Freyja Projects\Acme.freyja" autoFocus required />
              </label>
              <button className="button button--primary" type="submit" disabled={busy || !path.trim()}>
                Open project
              </button>
            </form>
          )}

          <section className="start__section" aria-labelledby="recent-title">
            <h2 id="recent-title" className="start__section-title">Recent projects</h2>
            {recent === null ? <p className="muted">Loading recent projects.</p> : recent.length === 0 ? (
              <div className="recent"><p className="recent__empty">No recent projects. Create one, or open the demo project to look around.</p></div>
            ) : (
              <ul className="recent">
                {recent.map((p) => (
                  <li key={p.path} className="recent__item">
                    <button className="recent__button" disabled={busy}
                            onClick={() => p.open ? navigate("overview") : attempt(() => api.openProject(p.path))}>
                      <FolderOpen size={20} className="recent__icon" aria-hidden="true" />
                      <span className="recent__name">{p.name}{p.open ? " (open)" : ""}</span>
                      <span className="recent__path" title={p.path}>{p.folder}</span>
                      <span className="recent__when">{since(p.modified)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <p className="muted" style={{ marginTop: 32, fontSize: 12 }}>
            Some screens are still in the <a href={CLASSIC_URL}>classic workbench</a>, which
            opens the same project.
          </p>
        </div>
      </main>
    </div>
  );
}
