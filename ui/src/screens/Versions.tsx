// Versions: save the working copy as a named checkpoint, and restore, copy, compare or mark
// final the ones saved before. Restoring is undoable and nothing is ever deleted.

import { ChevronDown, ChevronRight, Copy, GitCompare, History, Star } from "lucide-react";
import { useEffect, useState } from "react";
import { formatValue } from "../components/Chart";
import { ApiError, versions, type VersionChange, type VersionList, type VersionRow } from "../lib/api";
import { formatAmount, formatTimestamp } from "../lib/format";
import { useRouter } from "../lib/router";
import { useStore } from "../lib/store";

export function Versions() {
  const store = useStore();
  const { snapshot } = store;
  const cursor = snapshot?.project?.cursor;
  const count = snapshot?.project?.versions;
  const busy = snapshot?.calc.busy;
  const [list, setList] = useState<VersionList | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    versions.list()
      .then((l) => { if (live) { setList(l); setError(null); } })
      .catch((e) => live && setError(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [cursor, count, busy]);

  if (error) return <div className="page"><div className="callout callout--danger">{error}</div></div>;
  if (!list) return <div className="page"><p className="muted">Loading the versions.</p></div>;

  return (
    <div className="page">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">Review</div>
          <h1>Versions</h1>
          <p className="page__intro">Checkpoints of this project. Restoring one makes it the
            working copy again, and Undo goes back; nothing is ever deleted. Each version also
            has a readable folder with its data and report.</p>
        </div>
      </div>

      <SaveForm list={list} />

      {list.saving.map((s) => (
        <div key={s.id} className="callout version-saving" role="status">
          <span className="calc-pill__dot" aria-hidden="true" />
          <div className="callout__body">{s.text}</div>
        </div>
      ))}

      {list.versions.length === 0 ? (
        <p className="muted versions__empty">No versions yet. Save the working copy to keep this
          pricing as it is now.</p>
      ) : (
        <ol className="versions" aria-label="Saved versions, newest first">
          {list.versions.map((v) => <VersionItem key={v.id} version={v} />)}
        </ol>
      )}
      <p className="muted versions__folder">The folders are under <code>{list.folder}</code>.</p>
    </div>
  );
}

function SaveForm({ list }: { list: VersionList }) {
  const store = useStore();
  const [label, setLabel] = useState("");
  const [final, setFinal] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const save = async () => {
    setSaving(true);
    try {
      const r = await versions.save(label, final);
      store.accept(r.state);
      store.toast(r.text, "success");
      setLabel("");
      setFinal(false);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
    setSaving(false);
  };
  return (
    <form className="panel version-save" onSubmit={(e) => { e.preventDefault(); save(); }}>
      <div className="version-save__head">
        <h2>Save the working copy</h2>
        <span className="muted">
          {list.working.edits === 0 ? "No changes to the data as loaded."
            : `${list.working.edits} change${list.working.edits === 1 ? "" : "s"} to the data as loaded.`}
        </span>
      </div>
      <div className="version-save__row">
        <label className="form-field version-save__name">
          <span className="form-field__label">Name</span>
          <input className="input" value={label} onChange={(e) => setLabel(e.target.value)}
                 placeholder="For example: Renewal quote, revised limit" maxLength={120}
                 aria-invalid={error ? true : undefined} disabled={!list.ready} />
        </label>
        <label className="choice version-save__final">
          <input type="checkbox" checked={final} onChange={(e) => setFinal(e.target.checked)} disabled={!list.ready} />
          Mark as final
        </label>
        <button type="submit" className="button button--primary" disabled={saving || !list.ready}>
          Save version
        </button>
      </div>
      {!list.ready && <p className="form-field__help">Versions can be saved once there are claims, exposures and a contract with a layer.</p>}
      {error && <div className="form-field__error" role="alert">{error}</div>}
    </form>
  );
}

function VersionItem({ version: v }: { version: VersionRow }) {
  const store = useStore();
  const { navigate } = useRouter();
  const [open, setOpen] = useState(false);
  const [changes, setChanges] = useState<VersionChange[] | null>(null);

  useEffect(() => {
    if (!open) return;
    let live = true;
    versions.detail(v.id).then((d) => live && setChanges(d.changes)).catch(() => live && setChanges([]));
    return () => { live = false; };
  }, [open, v.id]);

  const restore = () => {
    store.run(() => versions.restore(v.id)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Restored version #${v.id}, ${v.label}.${r.problems.length ? ` ${r.problems.join(" ")}` : ""}`,
        r.problems.length ? "danger" : "success", { label: "Undo", run: store.undo });
    });
  };
  const copy = () => {
    store.run(() => versions.copy(v.id)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(`Copied #${v.id} to version #${r.id}.`, "success");
    });
  };
  const final = () => {
    store.run(() => versions.final(v.id, !v.final)).then((r) => {
      if (!r) return;
      store.accept(r.state);
      store.toast(v.final ? `#${v.id} is no longer final.` : `#${v.id} marked final.`, "success");
    });
  };
  const detailsId = `version-${v.id}-changes`;

  return (
    <li className={`version${v.current ? " version--current" : ""}`}>
      <div className="version__main">
        <div className="version__title">
          <span className="version__id">#{v.id}</span>
          <h3>{v.label}</h3>
          {v.final && <span className="chip chip--success">Final</span>}
          {v.current && <span className="chip chip--neutral" title="The working copy started from this version">Base of the working copy</span>}
        </div>
        <div className="version__meta">
          Saved by {v.created_by}, {formatTimestamp(v.created_at)}
          {v.parent && <>; based on #{v.parent.id} {v.parent.label}</>}
        </div>
        <div className="version__facts">
          {v.headline.map((h) => (
            <div key={h.key} className="version__fact">
              <span className="fact__label">{h.label}</span>
              <span className="fact__value num">
                {h.unit === "amount" ? formatAmount(h.value as number, store.prefs.scale) : formatValue(h.value, h.unit)}
              </span>
            </div>
          ))}
        </div>
        <div className="version__counts">
          {v.edits === 0 ? "The data as loaded" : `${v.edits} edit${v.edits === 1 ? "" : "s"} to the data`}
          {v.settings > 0 && `, ${v.settings} setting${v.settings === 1 ? "" : "s"} changed`}
          {v.notes && ", with notes"}
          {v.pending.length > 0 && `; ${v.pending.join(", ")} still simulating`}
        </div>
        {v.edits > 0 && (
          <button className="version__toggle" aria-expanded={open} aria-controls={detailsId}
                  onClick={() => setOpen(!open)}>
            {open ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
            {open ? "Hide its edits" : "Show its edits"}
          </button>
        )}
        {open && (
          <div id={detailsId} className="version__changes">
            {changes === null ? <p className="muted">Loading.</p> : (
              <table className="table">
                <thead><tr>
                  <th className="table__head" scope="col">What</th>
                  <th className="table__head" scope="col">Field</th>
                  <th className="table__head table__cell--num" scope="col">As loaded</th>
                  <th className="table__head table__cell--num" scope="col">In this version</th>
                </tr></thead>
                <tbody>
                  {changes.map((c, i) => (
                    <tr key={i}>
                      <td className="table__cell">{c.record}</td>
                      <td className="table__cell">{c.field}</td>
                      <td className="table__cell table__cell--num">{c.before}</td>
                      <td className="table__cell table__cell--num">{c.after}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
      </div>
      <div className="version__actions">
        <button className="button button--small" onClick={restore}>
          <History size={14} aria-hidden="true" /> Restore
        </button>
        <button className="button button--small button--quiet" onClick={() => navigate("compare", false, `?a=${v.id}&b=current`)}>
          <GitCompare size={14} aria-hidden="true" /> Compare with the working copy
        </button>
        <button className="button button--small button--quiet" onClick={copy}>
          <Copy size={14} aria-hidden="true" /> Copy
        </button>
        <button className="button button--small button--quiet" onClick={final} aria-pressed={v.final}>
          <Star size={14} aria-hidden="true" /> {v.final ? "Not final" : "Mark final"}
        </button>
      </div>
    </li>
  );
}
