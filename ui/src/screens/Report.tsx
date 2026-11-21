// Report: the pricing report of the working copy, as it will be downloaded -- one
// self-contained HTML page, or the same content as an Excel workbook. While a simulation
// runs, the report holds the years simulated so far and says it is provisional.

import { Download, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError, versions } from "../lib/api";
import { useRouter } from "../lib/router";
import { useStore } from "../lib/store";

export function Report() {
  const { snapshot } = useStore();
  const { navigate } = useRouter();
  const cursor = snapshot?.project?.cursor;
  const busy = snapshot?.calc.busy;
  const [info, setInfo] = useState<{ provisional: boolean; html: string; xlsx: string; updating: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stamp, setStamp] = useState(0);

  useEffect(() => {
    let live = true;
    versions.report()
      .then((r) => { if (live) { setInfo(r); setError(null); setStamp(Date.now()); } })
      .catch((e) => live && setError(e instanceof ApiError ? e.message : String(e)));
    return () => { live = false; };
  }, [cursor, busy]);

  return (
    <div className="page page--full report-page">
      <div className="page__header">
        <div className="page__title-block">
          <div className="page__eyebrow">Review</div>
          <h1>Report</h1>
        </div>
        {info && (
          <div className="page__actions">
            <a className="button button--small" href="/api/report/download?format=xlsx" download={info.xlsx}>
              <Download size={14} aria-hidden="true" /> Download Excel
            </a>
            <a className="button button--small button--primary" href="/api/report/download?format=html" download={info.html}>
              <Download size={14} aria-hidden="true" /> Download HTML
            </a>
          </div>
        )}
      </div>

      {error && (
        <div className="callout callout--warning" role="alert">
          <div className="callout__body">{error}</div>
          <div className="callout__actions">
            <button className="button button--small" onClick={() => navigate("contract")}>Contract and layers</button>
          </div>
        </div>
      )}
      {info?.provisional && (
        <div className="callout report-note" role="status">
          <RefreshCw size={16} aria-hidden="true" />
          <div className="callout__body">
            Provisional: {info.updating.join(", ") || "the simulation"} is still running, so the
            report holds the years simulated so far and says so. It is final once the
            simulation finishes; this preview follows.
          </div>
        </div>
      )}
      {info && (
        <iframe key={stamp} className="report-frame" title="The pricing report"
                src={`/api/report/view?t=${stamp}`} sandbox="" />
      )}
    </div>
  );
}
