// The first screen: recent projects, a new project, a project folder, or the demo.

import { ArrowLeft, CopyPlus, FolderOpen, FolderPlus, PlaySquare } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import {
  api, ApiError, previous, type FromPrevious, type PreviousProject, type RecentProject, type Snapshot,
} from "../lib/api";
import { formatDate } from "../lib/format";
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
  const [startFrom, setStartFrom] = useState<string>("");  // a previous project's folder, or "" for an empty project
  const [name, setName] = useState("");
  const [folder, setFolder] = useState("");
  const [path, setPath] = useState("");
  const [problem, setProblem] = useState<{ text: string; locked?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const project = store.snapshot?.project ?? null;
  const message = store.snapshot?.message ?? null;

  useEffect(() => {
    api.recent().then(setRecent).catch(() => setRecent([]));
  }, [project?.path]);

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
  const fromProject = (path: string) => {
    setMode("new");
    setStartFrom(path);
    setProblem(null);
    window.scrollTo({ top: 0 });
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

          {mode === "new" && startFrom && (
            <FromPreviousForm path={startFrom} recent={recent ?? []} busy={busy}
                              onPath={setStartFrom}
                              onCreate={(body) => attempt(() => previous.create(body))}
                              onEmpty={() => setStartFrom("")} />
          )}

          {mode === "new" && !startFrom && (
            <form className="start__form" onSubmit={onCreate}>
              <div style={{ display: "grid", gap: 12 }}>
                {(recent?.length ?? 0) > 0 && (
                  <div className="start__from" role="group" aria-label="Start with">
                    <span className="field__label">Start with</span>
                    <label className="choice"><input type="radio" name="start-from" checked readOnly /> An empty project</label>
                    <label className="choice">
                      <input type="radio" name="start-from" checked={false}
                             onChange={() => recent && recent[0] && setStartFrom(recent[0].path)} />
                      A previous project
                    </label>
                  </div>
                )}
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
                    <button className="button button--quiet button--small recent__from" disabled={busy}
                            title={`Start a new project from ${p.name}`}
                            aria-label={`Start a new project from ${p.name}`}
                            onClick={() => fromProject(p.path)}>
                      <CopyPlus size={16} aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <p className="muted" style={{ marginTop: 32, fontSize: 12 }}>
            The <a href={CLASSIC_URL}>classic workbench</a> is still available and opens the
            same project.
          </p>
        </div>
      </main>
    </div>
  );
}


/** A new project that starts from a previous one: which project, its working copy or a
 * saved version, what to carry over, and whether the contract moves on a year. */
function FromPreviousForm({ path, recent, busy, onPath, onCreate, onEmpty }: {
  path: string;
  recent: RecentProject[];
  busy: boolean;
  onPath: (path: string) => void;
  onCreate: (body: FromPrevious) => void;
  onEmpty: () => void;
}) {
  const [source, setSource] = useState<PreviousProject | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [version, setVersion] = useState<number | null>(null);
  const [carry, setCarry] = useState({ contract: true, settings: true, claims: true, exposures: true, notes: true });
  const [roll, setRoll] = useState(true);

  useEffect(() => {
    let live = true;
    setSource(null);
    setError(null);
    previous.read(path)
      .then((p) => { if (live) { setSource(p); setName(p.suggested_name); setVersion(null); } })
      .catch((e) => live && setError(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [path]);

  const options: { key: keyof typeof carry; label: string; detail: string; available: boolean }[] = source ? [
    { key: "contract", label: "Contract and layers",
      detail: source.contract ? `${source.contract.id}, ${source.layers.map((l) => l.shorthand).join("; ") || "no layers"}` : "none set up",
      available: !!source.contract },
    { key: "claims", label: "Claims", detail: source.claims === null ? "none loaded" : `${source.claims.toLocaleString("en-GB")} claims`, available: source.claims !== null },
    { key: "exposures", label: "Exposures", detail: source.exposures === null ? "none loaded" : `${source.exposures.toLocaleString("en-GB")} exposures`, available: source.exposures !== null },
    { key: "settings", label: "Model settings", detail: source.settings.length ? `changed in ${source.settings.join(", ")}` : "all at their defaults", available: source.settings.length > 0 },
    { key: "notes", label: "Notes", detail: source.notes.length ? source.notes.join(", ") : "none written", available: source.notes.length > 0 },
  ] : [];

  return (
    <form className="start__form" onSubmit={(e) => {
      e.preventDefault();
      onCreate({ name: name.trim(), path, version_id: version, roll_forward: roll, ...carry });
    }}>
      <div style={{ display: "grid", gap: 14 }}>
        <div className="start__from" role="group" aria-label="Start with">
          <span className="field__label">Start with</span>
          <label className="choice"><input type="radio" name="start-from" checked={false} onChange={onEmpty} /> An empty project</label>
          <label className="choice"><input type="radio" name="start-from" checked readOnly /> A previous project</label>
        </div>
        <label className="field">
          <span className="field__label">Previous project</span>
          <select className="input" value={path} onChange={(e) => onPath(e.target.value)}>
            {!recent.some((r) => r.path === path) && <option value={path}>{path}</option>}
            {recent.map((r) => <option key={r.path} value={r.path}>{r.name}</option>)}
          </select>
        </label>
        {error && <div className="callout callout--danger" role="alert"><div className="callout__body">{error}</div></div>}
        {!source && !error && <p className="muted">Reading the project.</p>}
        {source && (
          <>
            <label className="field">
              <span className="field__label">From</span>
              <select className="input" value={version ?? ""} onChange={(e) => setVersion(e.target.value ? Number(e.target.value) : null)}>
                <option value="">Its working copy, as it is now</option>
                {source.versions.map((v) => (
                  <option key={v.id} value={v.id}>Version #{v.id}, {v.label}{v.final ? " (final)" : ""}</option>
                ))}
              </select>
            </label>
            <fieldset className="start__carry">
              <legend className="field__label">Carry over</legend>
              {options.map((o) => (
                <label key={o.key} className={`choice${o.available ? "" : " choice--off"}`}>
                  <input type="checkbox" disabled={!o.available} checked={o.available && carry[o.key]}
                         onChange={(e) => setCarry({ ...carry, [o.key]: e.target.checked })} />
                  <span>{o.label} <span className="muted">({o.detail})</span></span>
                </label>
              ))}
            </fieldset>
            {source.contract && carry.contract && (
              <label className="choice">
                <input type="checkbox" checked={roll} onChange={(e) => setRoll(e.target.checked)} />
                <span>Move the contract on a year <span className="muted">
                  ({formatDate(source.contract.next_inception)} to {formatDate(source.contract.next_expiration)})</span></span>
              </label>
            )}
            <label className="field">
              <span className="field__label">New project name</span>
              <input className="input" value={name} onChange={(e) => setName(e.target.value)} required />
            </label>
            <p className="field__hint">The previous project is only read, never changed. What you carry over
              becomes the new project's starting point; settings and notes are set again in it.</p>
          </>
        )}
      </div>
      <button className="button button--primary" type="submit" disabled={busy || !source || !name.trim()}>
        Create project
      </button>
    </form>
  );
}
