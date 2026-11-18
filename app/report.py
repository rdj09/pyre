"""Pricing report (spec §6): one self-contained HTML page and an Excel workbook (Panel-free).

A report is assembled from two parts: a ``CalcResult`` (``app.calc.live``: the pricing of
the current data and of the originals, from the reactive graph's memoised values) and a
``ReportContext`` (what is not calculated: notes, changes, provenance of the inputs).

* ``report_now(state)`` -- the workbench's export. Never waits: ``ReportPending`` while a
  simulation is running; with ``provisional=True`` the report of the years simulated so
  far, marked provisional (``ReportData.provisional``) in every format.
* ``version_report(store, version_id, result)`` -- the report of a saved project version
  (its own notes, changes and inputs), from the result of its snapshot; ``report_files``
  gives the bytes ``app.project.bundle`` puts into the version folder.
* ``build_report(state)`` -- the same as ``report_now`` after finishing any running
  simulation (``calc.settle``): it waits, so scripts and tests only.

``render_html(report)`` is a single page that loads nothing from anywhere: the CSS is
inline, the Freyja fonts and wordmark are data URIs from ``app/assets/``, and the charts
are inline SVG drawn here (no plotting library). ``write_excel(report, path)`` writes the
same content as one sheet per table with ``pyre.io_excel``'s table writer.

Sections, in order: contract and layers (with reinstatement terms), assumptions, results
by layer and year (with the burn cost by year, its Cape Cod ELR and weighted-burn-cost year
selections and the ELR), simulation percentiles, required premium and reinstatement premium
factor, as original vs current, notes, changes, provenance.
"""

from __future__ import annotations

import base64
import html
import io
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Iterable, Mapping, Optional, Sequence

import pandas as pd

from app.chart_cache import ChartBundle
from app.diagnostics import PALETTE
from app.models_service import (
    BY_YEAR_COLUMNS,
    MODEL_KEYS,
    MODEL_TITLES,
    ModelOutput,
    burn_cost_selection_summary,
)
from app.notes import NOTE_SECTIONS, safe_markdown
from app.project.bundle import input_hashes, seeds
from app.project.events import CHANGE_COLUMNS, change_rows
from app.project.store import current_user

if TYPE_CHECKING:
    from app.calc.live import CalcResult
    from app.project.store import ProjectStore
    from app.state import WorkbenchState

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
REPORT_HTML = "report.html"
REPORT_XLSX = "report.xlsx"
FONT_WEIGHTS = (400, 500, 600, 700)

SECTIONS: list[tuple[str, str]] = [
    ("contract", "Contract and layers"),
    ("assumptions", "Assumptions"),
    ("results", "Results by layer and year"),
    ("simulation", "Simulation percentiles"),
    ("premium", "Required premium and reinstatement premium factor"),
    ("comparison", "As original vs current"),
    ("notes", "Notes"),
    ("changes", "Changes"),
    ("provenance", "Provenance"),
]
BY_LAYER_YEAR_COLUMNS = [
    "layer_id", "layer_name", "modelling_year", "ceded_paid", "ceded_incurred", "claim_count",
    "earned_premium", "loss_ratio",
]
SIMULATION_COLUMNS = [
    "layer_id", "layer_name", "n", "loss_cost", "std_error", "required_capital",
    "required_premium", "reinstatement_premium_factor", "investment_return",
    "profit_commission",
]
LAYER_COLUMNS = [
    "layer_id", "layer_name", "layer_type", "occurrence_attachment", "occurrence_limit",
    "aggregate_attachment", "aggregate_limit", "aggregate_capacity",
    "number_of_reinstatements", "reinstatement_terms", "cession", "written_line",
    "signed_line", "sum_insured",
]
COMPARISON_COLUMNS = ["model", "metric", "as_original", "current", "change", "change_pct"]
# The burn cost's by-year table in the HTML (the workbook's BurnCostByYear has every column).
BURN_COST_COLUMNS = [
    "modelling_year", "method", "earned", "latest_incurred_after_terms", "dev_factor",
    "ultimate", "burn_cost", "weight", "in_weighted_burn_cost", "in_cape_cod_elr",
    "cape_cod_elr",
]
LABELS = {
    "layer_id": "Layer ID", "layer_name": "Layer", "layer_type": "Type",
    "occurrence_attachment": "Occurrence attachment", "occurrence_limit": "Occurrence limit",
    "aggregate_attachment": "Aggregate attachment", "aggregate_limit": "Aggregate limit",
    "aggregate_capacity": "Annual capacity", "number_of_reinstatements": "Reinstatements",
    "reinstatement_terms": "Reinstatement premium", "cession": "Cession",
    "written_line": "Written line", "signed_line": "Signed line", "sum_insured": "Sum insured",
    "modelling_year": "Modelling year", "ceded_paid": "Ceded paid",
    "ceded_incurred": "Ceded incurred", "claim_count": "Claims",
    "earned_premium": "Earned premium", "loss_ratio": "Loss ratio", "written": "Written",
    "earned": "Earned", "n": "Simulations", "loss_cost": "Loss cost",
    "std_error": "Std error", "required_capital": "Required capital",
    "required_premium": "Required premium",
    "reinstatement_premium_factor": "Reinstatement premium factor",
    "investment_return": "Investment return", "profit_commission": "Profit commission",
    "model": "Model", "metric": "Metric", "as_original": "As original", "current": "Current",
    "change": "Change", "change_pct": "Change %", "percentile": "Percentile",
    "value": "Value", "origin_year": "Origin year",
    "method": "Method", "latest_incurred_after_terms": "Reported after terms",
    "dev_factor": "Development factor", "ultimate": "Ultimate", "burn_cost": "Burn cost",
    "weight": "Weight", "in_weighted_burn_cost": "In weighted burn cost",
    "in_cape_cod_elr": "In Cape Cod ELR", "cape_cod_elr": "Cape Cod ELR",
}
_RATIO_COLUMNS = {"loss_ratio", "cession", "written_line", "signed_line"}
_FACTOR_COLUMNS = {"reinstatement_premium_factor", "dev_factor"}
_XOL_FAMILY = {"EXCESS_OF_LOSS", "FRANCHISE_DEDUCTIBLE"}
MAX_CHANGE_ROWS = 500  # in the HTML; the workbook lists every change


class ReportNotReady(ValueError):  # noqa: N818 - reads as a state, like calc.NotReady
    """There is nothing to report yet (no data, contract or layer)."""


class ReportPending(Exception):  # noqa: N818 - reads as a state
    """A simulation is still running: no final report yet (``progress``: how far)."""

    def __init__(self, message: str, progress: Any = None):
        super().__init__(message)
        self.progress = progress


# -- the data -------------------------------------------------------------------------------


@dataclass
class ReportData:
    title: str
    subtitle: str
    generated_at: str
    contract: dict[str, Any]
    layers: list[dict[str, Any]]
    settings: dict[str, dict[str, Any]]
    headline: dict[str, float]
    models: dict[str, ModelOutput]
    simulation: dict[str, Any]
    triangles: dict[str, dict[str, dict[str, Optional[float]]]]
    comparison: pd.DataFrame
    has_edits: bool
    notes: dict[str, str]  # section key -> Markdown, non-empty only, in NOTE_SECTIONS order
    changes: pd.DataFrame  # CHANGE_COLUMNS
    charts: dict[str, pd.DataFrame]  # chart key -> its data (app.chart_cache)
    provenance: dict[str, Any]
    # None: final. Else {"n_done", "n_total"} simulated years of the current data (and
    # "original": the same for the originals) when the report was taken.
    provisional: Optional[dict[str, Any]] = None

    @property
    def provisional_text(self) -> str:
        """E.g. ``"provisional · 4,000 / 10,000 simulated years"`` (``""`` when final)."""
        if self.provisional is None:
            return ""
        return f"provisional · {_years(self.provisional)} simulated years"

    def frame(self, model: str, name: str) -> pd.DataFrame:
        output = self.models.get(model)
        if output is None or name not in output.frames:
            return pd.DataFrame()
        return output.frames[name]

    @property
    def by_layer_year(self) -> pd.DataFrame:
        return self.frame("experience", "by_layer_year")

    @property
    def exposures_by_year(self) -> pd.DataFrame:
        return self.frame("experience", "exposures_by_year")

    @property
    def programme_premium(self) -> Optional[float]:
        return self.headline.get("aggregate.required_premium_programme")

    def simulation_frame(self) -> pd.DataFrame:
        """Per layer: simulations, loss cost, capital, required premium, RPF, ..."""
        layers = self.simulation.get("layers", {})
        rows = [layers[key] for key in sorted(layers, key=int)]
        return pd.DataFrame(rows).reindex(columns=SIMULATION_COLUMNS)

    def percentiles_frame(self) -> pd.DataFrame:
        """Long form: ``layer_id, layer_name, percentile, value``."""
        rows = []
        layers = self.simulation.get("layers", {})
        for key in sorted(layers, key=int):
            result = layers[key]
            for percentile, value in result.get("percentiles", []):
                rows.append({"layer_id": result.get("layer_id"),
                             "layer_name": result.get("layer_name"),
                             "percentile": float(percentile), "value": value})
        return pd.DataFrame(rows, columns=["layer_id", "layer_name", "percentile", "value"])

    def assumption_rows(self) -> list[tuple[str, str, Any]]:
        """``(model, setting, value)``: every model's settings, then the selected fits."""
        rows: list[tuple[str, str, Any]] = []
        for key in MODEL_KEYS:
            for name, value in sorted(self.settings.get(key, {}).items()):
                rows.append((MODEL_TITLES.get(key, key), name, value))
        for kind in ("frequency_fit", "severity_fit"):
            fit = self.simulation.get(kind)
            if fit:
                label = f"selected {kind.replace('_fit', '')} distribution"
                rows.append(("Simulation", label, fit.get("distribution")))
                for name, value in sorted((fit.get("parameters") or {}).items()):
                    rows.append(("Simulation", f"{label}: {name}", value))
        return rows

    def headline_rows(self) -> list[tuple[str, str, float]]:
        """``(model, metric, value)`` of every model's headline figures."""
        return [
            (MODEL_TITLES.get(key.split(".", 1)[0], key), key.split(".", 1)[1], value)
            for key, value in self.headline.items()
        ]

    def change_counts(self) -> pd.DataFrame:
        if self.changes.empty:
            return pd.DataFrame(columns=["entity", "status", "count"])
        counts = self.changes.groupby(["entity", "status"]).size()
        return counts.rename("count").reset_index()

    def provenance_rows(self) -> list[tuple[str, Any]]:
        """``(item, value)`` flattened for tables."""
        prov = self.provenance
        rows: list[tuple[str, Any]] = [
            ("pyre version", prov.get("pyre_version")),
            ("Generated at (UTC)", self.generated_at),
            ("Generated by", prov.get("generated_by")),
            ("Report status", self.provisional_text or "final"),
        ]
        for key, value in (prov.get("project") or {}).items():
            rows.append((f"project {key}", value))
        rows += [
            ("simulations (n)", prov.get("n_simulations")),
            ("simulation chunk size", prov.get("chunk_size")),
        ]
        rows += [(f"seed {name}", value) for name, value in prov.get("seeds", {}).items()]
        for which in ("inputs_sha256", "original_inputs_sha256"):
            label = "input" if which == "inputs_sha256" else "original input"
            for entity, digest in prov.get(which, {}).items():
                rows.append((f"{label} sha256: {entity}", digest))
        for entity, info in prov.get("datasets", {}).items():
            rows.append((f"dataset {entity}", f"#{info['id']} {info['sha256']} ({info['source']})"))
        for name, key in prov.get("calculation_keys", {}).items():
            rows.append((f"calculation key {name}", key))
        return rows


def _years(marks: Mapping[str, Any]) -> str:
    done, total = marks.get("n_done"), marks.get("n_total")
    return f"{int(done or 0):,} / {int(total or 0):,}"


@dataclass
class ReportContext:
    """What a report shows that is not calculated: the project and version, the notes, the
    changes, and the inputs whose sha256s go into the provenance."""

    project: dict[str, Any]  # name, path, version (or "legacy version"); {} if none
    project_name: Optional[str]
    notes: dict[str, str]  # section key -> Markdown, non-empty only, NOTE_SECTIONS first
    changes: pd.DataFrame  # CHANGE_COLUMNS
    inputs: dict[str, Any]  # schema-1 payload of the current inputs
    original_inputs: dict[str, Any]
    datasets: dict[str, dict[str, Any]]  # entity -> id, sha256, source
    frozen_bundle: Optional[ChartBundle] = None  # a loaded legacy version's saved charts


def _ordered_notes(notes: Mapping[str, str]) -> dict[str, str]:
    return {
        key: notes[key].strip()
        for key in [*NOTE_SECTIONS, *sorted(set(notes) - set(NOTE_SECTIONS))]
        if (notes.get(key) or "").strip()
    }


def state_context(state: "WorkbenchState") -> ReportContext:
    """The context of the workbench's current session (what an export shows)."""
    current = _payload(state.claims, state.exposures, state.contract_metadata, state.layers)
    original_contract = (state.contract_metadata if state.project is None
                         else state.project.state.original_contract)
    original = _payload(
        state.original_claims if state.original_claims is not None else state.claims,
        state.original_exposures if state.original_exposures is not None else state.exposures,
        original_contract,
        state.original_layers if state.original_layers is not None else state.layers,
    )
    project: dict[str, Any] = {}
    datasets: dict[str, dict[str, Any]] = {}
    if state.project is not None:
        session = state.project
        project = {"name": session.name, "path": str(session.path),
                   "version": state.project_version_id}
        datasets = {entity: {"id": ds.id, "sha256": ds.sha256, "source": ds.source}
                    for entity, ds in sorted(session.state.datasets.items())}
    elif state.loaded_version_id is not None:
        project = {"legacy version": state.loaded_version_id}
    return ReportContext(
        project=project,
        project_name=None if state.project is None else state.project.name,
        notes=_ordered_notes(state.notes),
        changes=_changes(state),
        inputs=current,
        original_inputs=original,
        datasets=datasets,
        frozen_bundle=state.frozen_bundle,
    )


def version_context(store: "ProjectStore", version_id: int) -> ReportContext:
    """The context of a saved project version: its own notes, the changes up to its
    cursor and its inputs (equal to ``state_context`` at the moment it was saved)."""
    info = store.version(version_id)
    state = store.version_state(version_id)
    events = [e for e in store.events() if e.seq <= info.event_cursor]
    changes = pd.DataFrame(change_rows(store.datasets(), events, state), columns=CHANGE_COLUMNS)
    return ReportContext(
        project={"name": store.name, "path": str(store.path), "version": version_id},
        project_name=store.name,
        notes=_ordered_notes({k: n.markdown for k, n in store.notes(version_id).items()}),
        changes=changes,
        inputs=state.inputs_payload(),
        original_inputs=state.original_inputs_payload(),
        datasets={entity: {"id": ds.id, "sha256": ds.sha256, "source": ds.source}
                  for entity, ds in sorted(state.datasets.items())},
    )


def assemble_report(
    context: ReportContext, result: "CalcResult", *, generated_at: Optional[str] = None
) -> ReportData:
    """The report of ``result`` (a ``CalcResult``) in ``context``. ``ReportNotReady`` when
    there is nothing to report (incomplete inputs, or a pricing that failed)."""
    raw = result.report
    if raw is None:
        raise ReportNotReady(
            f"the pricing failed ({result.report_error})" if result.report_error else
            "load claims and exposures and configure a contract with a layer"
        )
    generated_at = generated_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    contract = dict(raw.get("contract") or {})
    simulation = dict(raw.get("simulation") or {})
    bundle = context.frozen_bundle or result.bundle
    frames = bundle.frames if bundle is not None else {}
    return ReportData(
        title=_title(contract),
        subtitle=_subtitle(contract, context.project_name),
        generated_at=generated_at,
        contract=contract,
        layers=[_layer_terms(layer) for layer in raw.get("layers", [])],
        settings={k: dict(v) for k, v in (raw.get("settings") or {}).items()},
        headline=dict(raw.get("headline") or {}),
        models={k: ModelOutput.from_dict(v) for k, v in (raw.get("models") or {}).items()},
        simulation=simulation,
        triangles=dict(raw.get("triangles") or {}),
        comparison=result.comparison.reindex(columns=COMPARISON_COLUMNS),
        has_edits=result.has_edits,
        notes=dict(context.notes),
        changes=context.changes,
        charts={key: frame for key, frame in frames.items() if key in _CHART_KEYS},
        provenance=_provenance(context, raw, simulation),
        provisional=result.provisional,
    )


def report_now(
    state: "WorkbenchState", *, provisional: bool = False, generated_at: Optional[str] = None
) -> ReportData:
    """The report of the current pricing; never waits for the simulation.

    ``ReportPending`` while a simulation is running for the current data or the
    originals -- unless ``provisional``: then the report of the years simulated so far,
    marked provisional (still ``ReportPending`` before the first years are in). When the
    simulation is done the two are the same final report. ``ReportNotReady`` if there
    is nothing to report."""
    from app.calc.live import NotFinal

    try:
        result = (state.calc.provisional_result() if provisional
                  else state.calc.result_now())
    except NotFinal as exc:
        raise ReportPending(str(exc), exc.progress) from exc
    return assemble_report(state_context(state), result, generated_at=generated_at)


def build_report(state: "WorkbenchState", *, generated_at: Optional[str] = None) -> ReportData:
    """The final report of ``state``, finishing any running simulation first -- this
    waits (``calc.settle``): scripts and tests only; the workbench uses ``report_now``.
    ``ReportNotReady`` if there are no complete inputs yet."""
    state.calc.settle()
    return report_now(state, generated_at=generated_at)


def version_report(
    store: "ProjectStore", version_id: int, result: "CalcResult", *,
    generated_at: Optional[str] = None,
) -> ReportData:
    """The report of a saved project version from its snapshot's (final) result."""
    return assemble_report(version_context(store, version_id), result,
                           generated_at=generated_at)


def _title(contract: Mapping[str, Any]) -> str:
    parts = [p for p in (contract.get("cedent_name"), contract.get("contract_id")) if p]
    return "Pricing report" + (f" — {' · '.join(str(p) for p in parts)}" if parts else "")


def _subtitle(contract: Mapping[str, Any], project_name: Optional[str]) -> str:
    bits = []
    if contract.get("contract_description"):
        bits.append(str(contract["contract_description"]))
    if contract.get("inception_date"):
        bits.append(f"{contract['inception_date']} to {contract.get('expiration_date') or '?'}")
    if project_name is not None:
        bits.append(f"project {project_name}")
    return " · ".join(bits)


def _layer_terms(layer: Mapping[str, Any]) -> dict[str, Any]:
    """The layer's terms plus its annual capacity and reinstatement terms in words."""
    from pyre import RILayer

    out = dict(layer)
    try:
        capacity: Optional[float] = float(RILayer.from_dict(dict(layer)).aggregate_capacity)
    except Exception:  # an incomplete layer: show the terms as given
        capacity = None
    out["aggregate_capacity"] = None if capacity is None or math.isinf(capacity) else capacity
    out["reinstatement_terms"] = reinstatement_terms(layer)
    return out


def reinstatement_terms(layer: Mapping[str, Any]) -> str:
    """E.g. ``"2: 1st at 100%, 2nd at 50%"``; "none" or "n/a" (not an XoL layer)."""
    k = int(layer.get("number_of_reinstatements") or 0)
    if layer.get("layer_type") not in _XOL_FAMILY:
        return "n/a" if k else "none"
    if k == 0:
        return "none"
    rates = {int(j): float(r) for j, r in (layer.get("reinstatement_cost") or {}).items()}
    terms = [
        f"{_ordinal(j)} at {rates[j]:.0%}" if j in rates else f"{_ordinal(j)} free"
        for j in range(1, k + 1)
    ]
    return f"{k}: " + ", ".join(terms)


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _changes(state: "WorkbenchState") -> pd.DataFrame:
    if state.project is not None:
        return state.project.changes_frame().reindex(columns=CHANGE_COLUMNS)
    rows = [
        {"seq": i, "ts": rec.edited_at, "user": rec.edited_by, "kind": "set",
         "entity": rec.entity, "record_key": rec.record_key, "field": rec.field,
         "original": rec.old_value, "before": rec.old_value, "after": rec.new_value,
         "status": "active"}
        for i, rec in enumerate(state.edit_log, start=1)
    ]
    return pd.DataFrame(rows, columns=CHANGE_COLUMNS)


def _payload(claims: Any, exposures: Any, contract: Any, layers: Iterable[Any]) -> dict[str, Any]:
    return {
        "claims": claims.to_dict() if claims is not None else None,
        "exposures": exposures.to_dict() if exposures is not None else None,
        "contract_metadata": contract.to_dict() if contract is not None else None,
        "layers": [layer.to_dict() for layer in layers],
    }


def _provenance(
    context: ReportContext, raw: Mapping[str, Any], simulation: Mapping[str, Any]
) -> dict[str, Any]:
    raw_prov = raw.get("provenance") or {}
    prov: dict[str, Any] = {
        "pyre_version": raw_prov.get("pyre_version"),
        "generated_by": current_user(),
        "n_simulations": simulation.get("n_simulations"),
        "chunk_size": simulation.get("chunk_size"),
        "seeds": seeds(raw.get("settings") or {}),
        "inputs_sha256": input_hashes(context.inputs),
        "original_inputs_sha256": input_hashes(context.original_inputs),
        "datasets": dict(context.datasets),
        "calculation_keys": {**raw_prov.get("input_keys", {}), **raw_prov.get("node_keys", {})},
    }
    if context.project:
        prov["project"] = dict(context.project)
    return prov


# -- HTML -----------------------------------------------------------------------------------


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def fmt_amount(value: Any) -> str:
    return "—" if _missing(value) else f"{float(value):,.0f}"


def fmt_ratio(value: Any, signed: bool = False) -> str:
    return "—" if _missing(value) else f"{float(value):{'+' if signed else ''}.1%}"


def fmt_factor(value: Any) -> str:
    return "—" if _missing(value) else f"{float(value):.3f}"


def fmt_value(value: Any) -> str:
    """Numbers readably (thousands separators, 4 significant digits when small)."""
    if _missing(value):
        return "—"
    if isinstance(value, bool) or pd.api.types.is_bool(value):  # numpy's bool too
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.4g}"
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, default=str) if value else "—"
    return str(value)


def _missing(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def _cell(column: str, value: Any) -> str:
    if column in _RATIO_COLUMNS:
        return fmt_ratio(value)
    if column in _FACTOR_COLUMNS:
        return fmt_factor(value)
    if column in {"layer_id", "modelling_year", "origin_year", "number_of_reinstatements"}:
        return "—" if _missing(value) else str(int(value))
    if column in {"n", "claim_count"}:
        return "—" if _missing(value) else f"{int(value):,}"
    if column in {"aggregate_limit", "aggregate_capacity"} and _missing(value):
        return "unlimited"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return fmt_amount(value) if abs(float(value)) >= 100 else fmt_value(value)
    return fmt_value(value)


def _table(
    headers: Sequence[str], rows: Iterable[Sequence[Any]], *, numeric: Sequence[bool] = (),
    css: str = "",
) -> str:
    head = "".join(
        f'<th{" class=num" if i < len(numeric) and numeric[i] else ""}>{_esc(h)}</th>'
        for i, h in enumerate(headers)
    )
    body = []
    for row in rows:
        cells = "".join(
            f'<td{" class=num" if i < len(numeric) and numeric[i] else ""}>{_esc(v)}</td>'
            for i, v in enumerate(row)
        )
        body.append(f"<tr>{cells}</tr>")
    if not body:
        return '<p class="empty">None.</p>'
    cls = f' class="{css}"' if css else ""
    return (f'<div class="tbl"><table{cls}><thead><tr>{head}</tr></thead>'
            f"<tbody>{''.join(body)}</tbody></table></div>")


def _frame_table(frame: pd.DataFrame, columns: Sequence[str]) -> str:
    if frame is None or frame.empty:
        return '<p class="empty">None.</p>'
    frame = frame.reindex(columns=list(columns))
    numeric = [pd.api.types.is_numeric_dtype(frame[c]) and not pd.api.types.is_bool_dtype(frame[c])
               and c != "layer_name" for c in columns]
    rows = [[_cell(c, v) for c, v in zip(columns, row, strict=True)]
            for row in frame.itertuples(index=False)]
    return _table([LABELS.get(c, c) for c in columns], rows, numeric=numeric)


def _kv_table(rows: Iterable[tuple[str, Any]]) -> str:
    return _table(["Item", "Value"], [(k, fmt_value(v)) for k, v in rows], css="kv")


def _data_uri(path: Path, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _fonts_css() -> str:
    faces = []
    for weight in FONT_WEIGHTS:
        uri = _data_uri(ASSETS_DIR / "fonts" / f"Montserrat-{weight}.woff2", "font/woff2")
        faces.append(
            f'@font-face{{font-family:"Montserrat";font-style:normal;font-weight:{weight};'
            f'font-display:swap;src:url("{uri}") format("woff2");}}'
        )
    return "\n".join(faces)


def _brand_variables() -> str:
    """The light-mode ``--freyja-*`` colours and font, as defined in ``app/assets/freyja.css``."""
    css = (ASSETS_DIR / "freyja.css").read_text(encoding="utf-8")
    block = css[css.index("{") + 1:css.index("}")]
    return "\n".join(m.group(0) for m in re.finditer(r"--freyja-[\w-]+\s*:\s*[^;]+;", block))


_CSS = """
*{box-sizing:border-box}
body{margin:0;background:var(--freyja-offwhite);color:var(--freyja-navy);
  font-family:var(--freyja-font);font-size:14px;line-height:1.45}
header.report{background:var(--freyja-navy);color:var(--freyja-offwhite);padding:20px 32px;
  display:flex;align-items:center;justify-content:space-between;gap:24px}
header.report h1{margin:0;font-weight:600;font-size:24px}
header.report p{margin:4px 0 0;color:var(--freyja-gold)}
header.report .mark{background:var(--freyja-offwhite);border-radius:var(--freyja-radius);
  padding:8px 12px}
header.report .mark img{height:28px;display:block}
nav.toc{padding:12px 32px;background:var(--freyja-white);border-bottom:2px solid var(--freyja-gold)}
nav.toc a{color:var(--freyja-navy);margin-right:16px;text-decoration:none;font-weight:500}
main{padding:8px 32px 32px;max-width:1200px}
section{margin-top:28px;page-break-inside:avoid}
h2{font-weight:600;font-size:19px;border-bottom:2px solid var(--freyja-gold);padding-bottom:4px}
h3{font-weight:600;font-size:15px;margin:18px 0 6px}
.tbl{overflow-x:auto;max-width:100%}
table{border-collapse:collapse;margin:6px 0 12px;background:var(--freyja-white);font-size:13px}
th,td{padding:5px 10px;border-bottom:1px solid var(--freyja-navy-10);text-align:left;
  vertical-align:top}
th{background:var(--freyja-navy-10);font-weight:600}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
table.kv td:first-child{color:var(--freyja-slate-deep)}
table.kv td{word-break:break-all}
.kpis{display:flex;gap:16px;flex-wrap:wrap;margin:12px 0}
.kpi{background:var(--freyja-white);border-left:4px solid var(--freyja-gold);padding:8px 14px}
.kpi .v{font-size:20px;font-weight:600}
.kpi .l{font-size:12px;color:var(--freyja-slate-deep)}
.note{background:var(--freyja-white);padding:4px 14px;border-left:4px solid var(--freyja-lightblue)}
.empty,.muted{color:var(--freyja-slate-deep)}
.provisional{background:var(--freyja-white);border:2px solid var(--freyja-gold);
  padding:10px 14px;margin:16px 0}
.provisional-tag{font-size:13px;font-weight:600;color:var(--freyja-slate-deep);
  border:1px solid var(--freyja-gold);border-radius:var(--freyja-radius);padding:1px 6px}
.charts{display:flex;flex-wrap:wrap;gap:12px}
svg.chart{background:var(--freyja-white);font-family:var(--freyja-font)}
svg.chart text{fill:var(--freyja-navy);font-size:11px}
svg.chart .title{font-size:13px;font-weight:600}
svg.chart .grid{stroke:var(--freyja-navy-10)}
svg.chart .axis{stroke:var(--freyja-slate)}
footer{padding:16px 32px;color:var(--freyja-slate-deep);font-size:12px;
  border-top:1px solid var(--freyja-navy-10)}
@media print{nav.toc{display:none}body{background:var(--freyja-white)}}
"""


def render_html(report: ReportData) -> str:
    """The report as one self-contained HTML page (no external URL is loaded)."""
    mark = _data_uri(ASSETS_DIR / "brand" / "freyja-wordmark-navy.svg", "image/svg+xml")
    toc = "".join(f'<a href="#{key}">{i}. {_esc(title)}</a>'
                  for i, (key, title) in enumerate(SECTIONS, start=1))
    renderers: dict[str, Callable[[ReportData], str]] = {
        "contract": _contract_html, "assumptions": _assumptions_html,
        "results": _results_html, "simulation": _simulation_html, "premium": _premium_html,
        "comparison": _comparison_html, "notes": _notes_html, "changes": _changes_html,
        "provenance": _provenance_html,
    }
    def heading(i: int, key: str, title: str) -> str:
        tag = ""
        if report.provisional is not None and key in _SIMULATED_SECTIONS:
            tag = f' <span class="provisional-tag">{_esc(report.provisional_text)}</span>'
        return f"<h2>{i}. {_esc(title)}{tag}</h2>"

    sections = "\n".join(
        f'<section id="{key}" data-section="{key}">{heading(i, key, title)}'
        f"{renderers[key](report)}</section>"
        for i, (key, title) in enumerate(SECTIONS, start=1)
    )
    version = report.provenance.get("pyre_version") or "?"
    status = "provisional" if report.provisional is not None else "final"
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<meta name="generator" content="pyRE {_esc(version)}">'
        f'<meta name="freyja-report-status" content="{status}">'
        f"<title>{'Provisional: ' if report.provisional is not None else ''}"
        f"{_esc(report.title)}</title>"
        f"<style>{_fonts_css()}\n:root{{{_brand_variables()}}}\n{_CSS}</style></head><body>"
        f'<header class="report"><div><h1>{_esc(report.title)}</h1>'
        f"<p>{_esc(report.subtitle)}</p></div>"
        f'<div class="mark"><img src="{mark}" alt="Freyja"></div></header>'
        f'<nav class="toc">{toc}</nav><main>{_provisional_banner(report)}{_kpis(report)}'
        f"{sections}</main>"
        f"<footer>Generated {_esc(report.generated_at)} by "
        f"{_esc(report.provenance.get('generated_by'))}"
        f" with pyRE {_esc(version)} (Freyja Pricing Workbench). All figures are model output;"
        " see Assumptions and Provenance."
        f"{' PROVISIONAL: exported while the simulation was running.' if status != 'final' else ''}"
        "</footer></body></html>\n"
    )


# Sections whose figures come from the simulation (marked in a provisional report).
_SIMULATED_SECTIONS = ("simulation", "premium", "comparison")


def _provisional_banner(report: ReportData) -> str:
    marks = report.provisional
    if marks is None:
        return ""
    original = marks.get("original")
    also = (f" The original data had {_years(original)} simulated years (its simulated "
            "figures in section 6 are as far as that went)." if original else "")
    return (
        '<div class="provisional" role="note"><strong>Provisional report.</strong> Exported '
        f"while the simulation was running, after {_years(marks)} simulated years.{also} "
        "The simulated figures -- required premium, loss cost, capital, percentiles and "
        "the simulation's headline figures (sections 4-6) -- are estimates from those years "
        "and will change; export again once the simulation has finished for the final "
        "report.</div>"
    )


def _kpis(report: ReportData) -> str:
    items = []
    if report.programme_premium is not None:
        label = "Required premium (programme)"
        if report.provisional is not None:
            label += f" -- {report.provisional_text}"
        items.append((label, fmt_amount(report.programme_premium)))
    total = report.headline.get("experience.total_ceded_incurred")
    if total is not None:
        items.append(("Total ceded incurred (experience)", fmt_amount(total)))
    lr = report.headline.get("experience.mean_loss_ratio")
    if lr is not None:
        items.append(("Mean loss ratio", fmt_ratio(lr)))
    if report.simulation.get("n_simulations"):
        items.append(("Simulations", f"{int(report.simulation['n_simulations']):,}"))
    return '<div class="kpis">' + "".join(
        f'<div class="kpi"><div class="v">{_esc(v)}</div><div class="l">{_esc(label)}</div></div>'
        for label, v in items
    ) + "</div>"


def _contract_html(report: ReportData) -> str:
    contract_rows = [
        (key.replace("_", " "), ", ".join(f"{c} {r}" for c, r in value.items())
         if isinstance(value, dict) else value)
        for key, value in report.contract.items()
    ]
    layers = pd.DataFrame(report.layers).reindex(columns=LAYER_COLUMNS)
    return (
        "<h3>Contract</h3>" + _kv_table(contract_rows)
        + "<h3>Layers</h3>" + _frame_table(layers, LAYER_COLUMNS)
        + '<p class="muted">Annual capacity: the aggregate limit, or the occurrence limit × '
        "(1 + reinstatements) for an XoL layer with reinstatements; reinstatement premium "
        "is pro rata as to amount.</p>"
    )


def _assumptions_html(report: ReportData) -> str:
    rows = [(model, name.replace("_", " "), fmt_value(value))
            for model, name, value in report.assumption_rows()]
    return _table(["Model", "Setting", "Value"], rows)


def _results_html(report: ReportData) -> str:
    parts = ["<h3>Ceded loss by layer and modelling year (experience rating)</h3>",
             _frame_table(report.by_layer_year, BY_LAYER_YEAR_COLUMNS),
             "<h3>Exposures by modelling year</h3>",
             _frame_table(report.exposures_by_year, ["modelling_year", "written", "earned"]),
             "<h3>Every model's headline figures</h3>",
             _table(["Model", "Metric", "Value"],
                    [(m, k, fmt_value(v)) for m, k, v in report.headline_rows()],
                    numeric=[False, False, True]),
             _burn_cost_html(report)]
    charts = [chart_by_layer_year(report.charts.get("layer.by_layer_year", report.by_layer_year)),
              chart_burn_cost(report.charts.get("layer.burn_cost",
                                                report.frame("burn_cost", "by_year")))]
    parts.append('<div class="charts">' + "".join(c for c in charts if c) + "</div>")
    incurred = report.triangles.get("incurred") or {}
    if incurred:
        devs = sorted({int(d) for row in incurred.values() for d in row})
        rows = [[origin, *(fmt_amount(incurred[origin].get(str(d))) for d in devs)]
                for origin in sorted(incurred, key=int)]
        parts += ["<h3>Claims triangle (incurred)</h3>",
                  _table(["Origin year", *(f"{d} m" for d in devs)], rows,
                         numeric=[False] + [True] * len(devs))]
    return "".join(parts)


def _burn_cost_html(report: ReportData) -> str:
    """The burn cost by year with its two year selections -- the Cape Cod ELR's and the
    weighted burn cost's -- and the resulting ELR (``""`` without a burn cost)."""
    frame = report.frame("burn_cost", "by_year")
    if frame.empty:
        return ""
    summary = burn_cost_selection_summary(report.models.get("burn_cost"))
    return ("<h3>Burn cost by modelling year</h3>"
            + (markdown_html(summary) if summary else "")
            + _frame_table(frame, BURN_COST_COLUMNS))


def _simulation_html(report: ReportData) -> str:
    frame = report.percentiles_frame()
    if frame.empty:
        return '<p class="empty">No simulation results.</p>'
    wide = frame.pivot_table(index="percentile", columns="layer_name", values="value",
                             sort=False)
    names = list(dict.fromkeys(frame["layer_name"]))
    rows = [[f"{p:.1%}", *(fmt_amount(wide.loc[p, n]) for n in names)] for p in wide.index]
    sim = report.simulation
    fits = ", ".join(
        f"{kind}: {(sim.get(f'{kind}_fit') or {}).get('distribution', '?')}"
        for kind in ("frequency", "severity")
    )
    charts = [chart_percentiles(frame)] + [
        chart_histogram(report.charts.get("fits.sim_histogram", pd.DataFrame()), lid, name)
        for lid, name in dict.fromkeys(zip(frame["layer_id"], frame["layer_name"], strict=True))
    ]
    return (
        f'<p class="muted">Annual ceded loss per layer over {fmt_value(sim.get("n_simulations"))} '
        f"simulated years (seed {fmt_value(sim.get('random_seed'))}; {_esc(fits)}).</p>"
        + _table(["Percentile", *names], rows, numeric=[False] + [True] * len(names))
        + '<div class="charts">' + "".join(c for c in charts if c) + "</div>"
    )


def _premium_html(report: ReportData) -> str:
    frame = report.simulation_frame()
    parts = [_frame_table(frame, SIMULATION_COLUMNS)]
    if report.programme_premium is not None:
        parts.append(f"<p><strong>Required premium, whole programme: "
                     f"{fmt_amount(report.programme_premium)}</strong></p>")
    parts.append(
        '<p class="muted">Reinstatement premium factor: the expected reinstatement premium '
        "as a share of the deposit premium (0 when the layer has no paid reinstatements).</p>"
    )
    return "".join(parts)


def _comparison_html(report: ReportData) -> str:
    if report.comparison.empty:
        return '<p class="empty">Nothing to compare.</p>'
    intro = ("No edits to the claims, exposures, contract or layers: as original = current."
             if not report.has_edits else
             "The original datasets priced with the current assumptions, against the current "
             "(edited) data.")
    rows = [
        [row.model, row.metric, fmt_value(row.as_original), fmt_value(row.current),
         "—" if _missing(row.change) else f"{float(row.change):+,.4g}",
         fmt_ratio(row.change_pct, signed=True)]
        for row in report.comparison.itertuples(index=False)
    ]
    return (f'<p class="muted">{_esc(intro)}</p>'
            + _table([LABELS[c] for c in COMPARISON_COLUMNS], rows,
                     numeric=[False, False, True, True, True, True]))


def _notes_html(report: ReportData) -> str:
    if not report.notes:
        return '<p class="empty">No notes.</p>'
    parts = []
    for key, text in report.notes.items():
        section = NOTE_SECTIONS.get(key)
        parts.append(f"<h3>{_esc(section.title if section else key)}</h3>"
                     f'<div class="note">{markdown_html(text)}</div>')
    return "".join(parts)


def markdown_html(text: str) -> str:
    """A note as HTML: raw HTML escaped (as in the workbench), and images turned into
    links, so a note can never make the report load something."""
    safe = safe_markdown(text)
    try:
        import markdown
    except ImportError:  # pragma: no cover - markdown comes with Panel
        return f"<pre>{safe}</pre>"
    rendered = markdown.markdown(safe, extensions=["tables", "fenced_code"])
    return re.sub(r"<img\b[^>]*>", _image_link, rendered)


def _image_link(match: re.Match[str]) -> str:
    tag = match.group(0)
    src = re.search(r'src="([^"]*)"', tag)
    alt = re.search(r'alt="([^"]*)"', tag)
    label = f"image: {alt.group(1) if alt else 'untitled'}"
    if src is None or src.group(1).startswith("data:"):
        return tag if src is not None else label
    return f'<a href="{src.group(1)}">[{label}]</a>'


def _changes_html(report: ReportData) -> str:
    changes = report.changes
    if changes.empty:
        return '<p class="empty">No changes: every input is as loaded.</p>'
    active = int((changes["status"] == "active").sum())
    shown = changes.tail(MAX_CHANGE_ROWS)
    more = (f'<p class="muted">The last {MAX_CHANGE_ROWS} of {len(changes)} changes; the Excel '
            "report lists them all.</p>" if len(changes) > MAX_CHANGE_ROWS else "")
    rows = [[row.seq, row.ts, row.user, row.kind, row.entity, row.record_key, row.field,
             fmt_value(row.before), fmt_value(row.after), row.status]
            for row in shown.itertuples(index=False)]
    return (
        f"<p>{len(changes)} change(s), {active} in effect.</p>"
        + _table(["Entity", "Status", "Count"],
                 [tuple(r) for r in report.change_counts().itertuples(index=False)],
                 numeric=[False, False, True])
        + more
        + _table(["#", "When", "Who", "Kind", "Entity", "Record", "Field", "Before", "After",
                  "Status"], rows)
    )


def _provenance_html(report: ReportData) -> str:
    return (_kv_table(report.provenance_rows())
            + '<p class="muted">Input sha256: of each input\'s canonical JSON (as in the '
            "project's version manifests). Calculation keys identify the cached graph "
            "results these figures come from.</p>")


# -- charts (inline SVG) --------------------------------------------------------------------

_W, _H = 600, 280
_LEFT, _RIGHT, _TOP, _BOTTOM = 64, 16, 34, 58


def _compact(value: float) -> str:
    a = abs(value)
    for size, suffix in ((1e9, "bn"), (1e6, "m"), (1e3, "k")):
        if a >= size:
            return f"{value / size:.3g}{suffix}"
    return f"{value:.3g}"


def _ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        hi = lo + 1.0
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if raw <= m * mag + 1e-12)
    start = math.floor(lo / step) * step
    count = int(math.ceil((hi - start) / step - 1e-9))
    return [start + i * step for i in range(count + 1)]


class _Plot:
    """Axes of one chart: value ``ticks`` on y, ``slots`` evenly spaced slots on x."""

    def __init__(self, title: str, lo: float, hi: float, slots: int,
                 fmt: Callable[[float], str] = _compact):
        self.title, self.fmt = title, fmt
        self.yt = _ticks(min(lo, 0.0), hi)
        self.lo, self.hi = self.yt[0], self.yt[-1]
        self.slots = max(slots, 1)
        self.pw = _W - _LEFT - _RIGHT
        self.ph = _H - _TOP - _BOTTOM
        self.parts: list[str] = []

    def y(self, value: float) -> float:
        return _TOP + self.ph * (1 - (value - self.lo) / ((self.hi - self.lo) or 1.0))

    def slot(self, i: int) -> tuple[float, float]:
        width = self.pw / self.slots
        return _LEFT + i * width, width

    def svg(self, x_labels: Sequence[tuple[float, str]], legend: Sequence[tuple[str, str]],
            label: str) -> str:
        grid = "".join(
            f'<line class="grid" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{self.y(t):.1f}" '
            f'y2="{self.y(t):.1f}"/><text x="{_LEFT - 6}" y="{self.y(t) + 4:.1f}" '
            f'text-anchor="end">{_esc(self.fmt(t))}</text>'
            for t in self.yt
        )
        xl = "".join(f'<text x="{x:.1f}" y="{_TOP + self.ph + 16}" text-anchor="middle">'
                     f"{_esc(text)}</text>" for x, text in x_labels)
        lg, x = [], float(_LEFT)
        for name, colour in legend:
            lg.append(f'<rect x="{x:.1f}" y="{_H - 18}" width="10" height="10" '
                      f'fill="{colour}"/><text x="{x + 14:.1f}" y="{_H - 9}">{_esc(name)}</text>')
            x += 24 + 7 * len(name)
        axis = (f'<line class="axis" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{self.y(0.0):.1f}" '
                f'y2="{self.y(0.0):.1f}"/>')
        return (
            f'<svg class="chart" role="img" aria-label="{_esc(self.title)}" width="{_W}" '
            f'height="{_H}" viewBox="0 0 {_W} {_H}"><title>{_esc(self.title)}</title>'
            f'<text class="title" x="{_LEFT}" y="20">{_esc(self.title)}</text>{grid}'
            f"{''.join(self.parts)}{axis}{xl}"
            f'<text x="{_W - _RIGHT}" y="20" text-anchor="end">{_esc(label)}</text>'
            f"{''.join(lg)}</svg>"
        )


def _every(labels: Sequence[str], keep: int = 12) -> list[tuple[int, str]]:
    step = max(1, math.ceil(len(labels) / keep))
    return [(i, text) for i, text in enumerate(labels) if i % step == 0]


def bar_chart(title: str, categories: Sequence[str], series: Mapping[str, Sequence[float]],
              *, label: str = "", fmt: Callable[[float], str] = _compact,
              edges: bool = False) -> str:
    """Grouped bars: one group per category, one bar per series (``edges``: a histogram,
    each category labels the left edge of its bin)."""
    values = [float(v) for vs in series.values() for v in vs if not _missing(v)]
    if not categories or not values:
        return ""
    plot = _Plot(title, min(values), max(values), len(categories), fmt)
    k = max(len(series), 1)
    for s, (name, vs) in enumerate(series.items()):
        colour = PALETTE[s % len(PALETTE)]
        for i, v in enumerate(vs):
            if _missing(v):
                continue
            x0, width = plot.slot(i)
            bar = width * (1.0 if edges else 0.8) / k
            x = x0 + (0 if edges else width * 0.1) + s * bar
            top, base = plot.y(max(float(v), 0.0)), plot.y(min(float(v), 0.0))
            plot.parts.append(
                f'<rect x="{x:.1f}" y="{top:.1f}" width="{max(bar - 1, 1):.1f}" '
                f'height="{max(base - top, 0.5):.1f}" fill="{colour}">'
                f"<title>{_esc(name)} {_esc(categories[i])}: {_esc(fmt_value(float(v)))}</title>"
                "</rect>"
            )
    labels = [(plot.slot(i)[0] + (0 if edges else plot.slot(i)[1] / 2), t)
              for i, t in _every(categories)]
    legend = [(n, PALETTE[s % len(PALETTE)]) for s, n in enumerate(series)] if k > 1 else []
    return plot.svg(labels, legend, label)


def line_chart(title: str, categories: Sequence[str], series: Mapping[str, Sequence[float]],
               *, label: str = "", fmt: Callable[[float], str] = _compact) -> str:
    """One line with markers per series over evenly spaced categories."""
    values = [float(v) for vs in series.values() for v in vs if not _missing(v)]
    if not categories or not values:
        return ""
    plot = _Plot(title, min(values), max(values), len(categories), fmt)
    for s, (name, vs) in enumerate(series.items()):
        colour = PALETTE[s % len(PALETTE)]
        points = [(plot.slot(i)[0] + plot.slot(i)[1] / 2, plot.y(float(v)), v)
                  for i, v in enumerate(vs) if not _missing(v)]
        path = " ".join(f"{x:.1f},{y:.1f}" for x, y, _v in points)
        plot.parts.append(f'<polyline points="{path}" fill="none" stroke="{colour}" '
                          'stroke-width="2"/>')
        plot.parts += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{colour}">'
                       f"<title>{_esc(name)}: {_esc(fmt_value(float(v)))}</title></circle>"
                       for x, y, v in points]
    labels = [(plot.slot(i)[0] + plot.slot(i)[1] / 2, t) for i, t in _every(categories)]
    legend = [(n, PALETTE[s % len(PALETTE)]) for s, n in enumerate(series)]
    return plot.svg(labels, legend, label)


def chart_by_layer_year(frame: pd.DataFrame) -> str:
    if frame is None or frame.empty or "ceded_incurred" not in frame:
        return ""
    wide = frame.pivot_table(index="modelling_year", columns="layer_name",
                             values="ceded_incurred", aggfunc="sum", sort=True)
    return bar_chart("Ceded incurred by modelling year", [str(y) for y in wide.index],
                     {str(c): list(wide[c]) for c in wide.columns}, label="ceded incurred")


def chart_burn_cost(frame: pd.DataFrame) -> str:
    if frame is None or frame.empty or "burn_cost" not in frame:
        return ""
    frame = frame.sort_values("modelling_year")
    return bar_chart("Burn cost by modelling year", [str(y) for y in frame["modelling_year"]],
                     {"burn cost": list(frame["burn_cost"])}, label="burn cost",
                     fmt=lambda v: f"{v:.0%}")


def chart_percentiles(frame: pd.DataFrame) -> str:
    if frame is None or frame.empty:
        return ""
    wide = frame.pivot_table(index="percentile", columns="layer_name", values="value",
                             sort=True)
    return line_chart("Simulated annual ceded loss by percentile",
                      [f"{p:.1%}" for p in wide.index],
                      {str(c): list(wide[c]) for c in wide.columns}, label="ceded loss")


def chart_histogram(frame: pd.DataFrame, layer_id: Any, layer_name: Any) -> str:
    if frame is None or frame.empty or "layer_id" not in frame:
        return ""
    bins = frame[frame["layer_id"] == layer_id].sort_values("bin_left")
    if bins.empty:
        return ""
    return bar_chart(f"Simulated annual ceded loss: {layer_name}",
                     [_compact(float(v)) for v in bins["bin_left"]],
                     {"simulated years": list(bins["count"])}, label="simulated years",
                     fmt=lambda v: f"{v:,.0f}", edges=True)


_CHART_KEYS = {"layer.by_layer_year", "layer.burn_cost", "fits.sim_histogram",
               "fits.sim_percentiles"}


# -- Excel ----------------------------------------------------------------------------------


def _xl(value: Any) -> Any:
    """A value openpyxl can store: numbers, text, booleans, empty for missing."""
    if _missing(value):
        return None
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, sort_keys=True, default=str)
    if isinstance(value, (str, bool, int, float)):
        return value
    if hasattr(value, "item"):  # numpy scalars
        return value.item()
    return str(value)


def _frame_rows(frame: pd.DataFrame, columns: Sequence[str]) -> list[list[Any]]:
    if frame is None or frame.empty:
        return []
    return [[_xl(v) for v in row]
            for row in frame.reindex(columns=list(columns)).itertuples(index=False, name=None)]


def excel_sheets(report: ReportData) -> dict[str, tuple[list[str], list[list[Any]]]]:
    """``{sheet name: (headers, rows)}`` of the Excel report, in order."""
    sheets: dict[str, tuple[list[str], list[list[Any]]]] = {
        "Summary": (["item", "value"], [
            ["title", report.title], ["subtitle", report.subtitle],
            ["generated_at", report.generated_at],
            ["status", report.provisional_text or "final"],
            ["required_premium_programme", _xl(report.programme_premium)],
        ]),
        "Contract": (["field", "value"],
                     [[k, _xl(v)] for k, v in report.contract.items()]),
        "Layers": (LAYER_COLUMNS, _frame_rows(pd.DataFrame(report.layers), LAYER_COLUMNS)),
        "Assumptions": (["model", "setting", "value"],
                        [[m, s, _xl(v)] for m, s, v in report.assumption_rows()]),
        "ByLayerYear": (BY_LAYER_YEAR_COLUMNS,
                        _frame_rows(report.by_layer_year, BY_LAYER_YEAR_COLUMNS)),
        "ExposuresByYear": (["modelling_year", "written", "earned"],
                            _frame_rows(report.exposures_by_year,
                                        ["modelling_year", "written", "earned"])),
        "ModelHeadlines": (["model", "metric", "value"],
                           [[m, k, _xl(v)] for m, k, v in report.headline_rows()]),
        "BurnCostByYear": (BY_YEAR_COLUMNS,
                           _frame_rows(report.frame("burn_cost", "by_year"), BY_YEAR_COLUMNS)),
        "Simulation": (SIMULATION_COLUMNS,
                       _frame_rows(report.simulation_frame(), SIMULATION_COLUMNS)),
        "Percentiles": (["layer_id", "layer_name", "percentile", "value"],
                        _frame_rows(report.percentiles_frame(),
                                    ["layer_id", "layer_name", "percentile", "value"])),
        "Comparison": (COMPARISON_COLUMNS, _frame_rows(report.comparison, COMPARISON_COLUMNS)),
        "Notes": (["section", "markdown"], [
            [NOTE_SECTIONS[k].title if k in NOTE_SECTIONS else k, text]
            for k, text in report.notes.items()
        ]),
        "Changes": (list(CHANGE_COLUMNS), _frame_rows(report.changes, CHANGE_COLUMNS)),
    }
    for kind in ("incurred", "paid"):
        tri = report.triangles.get(kind) or {}
        devs = sorted({int(d) for row in tri.values() for d in row})
        sheets[f"Triangle{kind.title()}"] = (
            ["origin_year", *(str(d) for d in devs)],
            [[int(o), *(_xl(tri[o].get(str(d))) for d in devs)] for o in sorted(tri, key=int)],
        )
    sheets["Provenance"] = (["item", "value"],
                            [[k, _xl(v)] for k, v in report.provenance_rows()])
    return sheets


def write_excel(report: ReportData, path: str | Path | BinaryIO) -> None:
    """The report as an .xlsx workbook, one sheet per table (``pyre.io_excel``'s writer)."""
    from pyre.io_excel._workbook import write_table

    for name, (headers, rows) in excel_sheets(report).items():
        write_table(headers=list(headers), rows=rows, path=path, sheet_name=name)


def html_bytes(report: ReportData) -> io.BytesIO:
    return io.BytesIO(render_html(report).encode("utf-8"))


def excel_bytes(report: ReportData) -> io.BytesIO:
    buffer = io.BytesIO()
    write_excel(report, buffer)
    buffer.seek(0)
    return buffer


def report_filename(
    state: "WorkbenchState", extension: str, *, provisional: bool = False
) -> str:
    """E.g. ``Acme-C-1-pricing-report.html`` (``...-pricing-report-provisional.html``)."""
    meta = state.contract_metadata
    parts = [] if meta is None else [meta.cedent_name, meta.contract_id]
    stem = "-".join(re.sub(r"[^A-Za-z0-9]+", "-", str(p)).strip("-") for p in parts if p)
    tail = "-provisional" if provisional else ""
    return f"{stem + '-' if stem else ''}pricing-report{tail}.{extension}"


def report_files(report: ReportData) -> dict[str, bytes]:
    """``{"report.html": ..., "report.xlsx": ...}``: the report as a version folder holds
    it (``app.project.bundle.write_version_export(..., reports=...)``)."""
    return {REPORT_HTML: render_html(report).encode("utf-8"),
            REPORT_XLSX: excel_bytes(report).getvalue()}
