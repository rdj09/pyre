"""Versions, Compare and the report for the new front end.

Panel-free. Versions are checkpoints of the project's change history (``app.persistence``
saves, restores and copies them; nothing is deleted). Compare puts any two of: the data
as loaded ("as original"), the working copy, or a saved version side by side -- the
headline figures of every model, the inputs (``app.db.diff_snapshots``), the experience
results by layer and year, and the notes. The report is ``app.report``'s, never waiting
for a simulation.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional

from app.api.editors import FIELD_LABELS, display_field
from app.db import ModelSnapshot, diff_snapshots
from app.frames import frame_from_payload
from app.models_service import MODEL_KEYS, ModelOutput
from app.notes import NOTE_SECTIONS

# Headline metrics in words: (label, unit); ``[name]`` metrics name a layer.
METRICS: dict[str, tuple[str, str]] = {
    "experience.total_ceded_incurred": ("Ceded incurred, all years", "amount"),
    "experience.ceded_incurred": ("Ceded incurred", "amount"),
    "experience.mean_loss_ratio": ("Average loss ratio", "percent"),
    "burn_cost.weighted_burn_cost": ("Weighted burn cost", "percent"),
    "burn_cost.cape_cod_elr": ("Cape Cod ELR", "percent"),
    "freq_sev.claim_count": ("Claims", "count"),
    "freq_sev.mean_frequency": ("Claims a year", "number"),
    "freq_sev.mean_severity": ("Average claim", "amount"),
    "freq_sev.severity_aic": ("Claim size fit AIC", "number"),
    "freq_sev.frequency_aic": ("Claim count fit AIC", "number"),
    "exposure.total_rating_cost": ("Exposure rating cost", "amount"),
    "exposure.rating_cost": ("Exposure rating cost", "amount"),
    "exposure.fit_r_squared": ("Fit R²", "number"),
    "aggregate.required_premium_programme": ("Required premium, programme", "amount"),
    "aggregate.loss_cost": ("Simulated loss cost", "amount"),
    "aggregate.required_premium": ("Required premium", "amount"),
    "aggregate.reinstatement_premium_factor": ("Reinstatement premium", "percent"),
}
MODEL_NAMES = {"experience": "Experience", "burn_cost": "Burn cost",
               "freq_sev": "Frequency and severity", "exposure": "Exposure rating",
               "aggregate": "Simulation"}
_LAYER_METRIC = re.compile(r"^(?P<base>[a-z_]+)\[(?P<layer>.+)\]$")


def metric_label(metric: str) -> tuple[str, str, str]:
    """``(model name, label, unit)`` of a ``model.metric`` key."""
    model, _, name = metric.partition(".")
    match = _LAYER_METRIC.match(name)
    base, layer = (match.group("base"), match.group("layer")) if match else (name, "")
    label, unit = METRICS.get(f"{model}.{base}", (base.replace("_", " ").capitalize(), "number"))
    return MODEL_NAMES.get(model, model), f"{label}, {layer}" if layer else label, unit


def _metric_order(metric: str) -> tuple[int, int, int, str]:
    """Model by model; each model's own figures in their screen's order, then per layer."""
    model, _, name = metric.partition(".")
    match = _LAYER_METRIC.match(name)
    base = match.group("base") if match else name
    order = list(METRICS)
    rank = order.index(f"{model}.{base}") if f"{model}.{base}" in order else len(order)
    return (MODEL_KEYS.index(model) if model in MODEL_KEYS else 99, 1 if match else 0, rank,
            metric)


def _finite(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _metrics(outputs: Mapping[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for key in MODEL_KEYS:
        output = outputs.get(key)
        headline = output.headline if isinstance(output, ModelOutput) else (
            (output or {}).get("outputs", {}).get("headline", {}))
        for name, value in (headline or {}).items():
            v = _finite(value)
            if v is not None:
                out[f"{key}.{name}"] = v
    return out


# -- versions -----------------------------------------------------------------------------------


def _headline_of(runs: Mapping[str, Any]) -> list[dict[str, Any]]:
    picks = (("aggregate", "required_premium_programme"), ("burn_cost", "weighted_burn_cost"),
             ("exposure", "total_rating_cost"), ("experience", "total_ceded_incurred"))
    out = []
    for model, name in picks:
        value = _finite(((runs.get(model) or {}).get("outputs") or {}).get("headline", {})
                        .get(name))
        if value is not None:
            _model, label, unit = metric_label(f"{model}.{name}")
            out.append({"key": f"{model}.{name}", "label": label, "unit": unit, "value": value})
    return out


def versions_view(state: Any) -> dict[str, Any]:
    session = state.project
    store = session.store
    pending = store.pending_results()
    versions = store.list_versions()
    labels = {v.id: v.label for v in versions}
    rows = []
    for info in versions:
        runs = store.version_results(info.id)
        rs = store.version_state(info.id)
        rows.append({
            "id": info.id, "label": info.label, "final": info.is_final,
            "parent": None if info.parent_id is None else {
                "id": info.parent_id, "label": labels.get(info.parent_id, "")},
            "created_at": info.created_at, "created_by": info.created_by,
            "edits": sum(1 for e in rs.active if e.entity != "settings"),
            "settings": sum(1 for e in rs.active if e.entity == "settings"),
            "models": [MODEL_NAMES.get(k, k) for k in MODEL_KEYS if k in runs],
            "pending": [MODEL_NAMES.get(k, k) for k in pending.get(info.id, {})],
            "notes": bool(store.notes(info.id)),
            "folder": info.export_dir,
            "current": state.project_version_id == info.id,
            "headline": _headline_of(runs),
        })
    saving = [{"id": vid, "text": save.text(), "done": save.done, "ok": save.ok}
              for vid, save in sorted(state.version_saves.items()) if not save.done]
    return {"versions": rows, "saving": saving, "ready": state.is_ready_to_price(),
            "folder": str(store.versions_dir), "working": _working_copy(state)}


def _working_copy(state: Any) -> dict[str, Any]:
    """What the working copy is: changes since the restored or last saved version."""
    rs = state.project.state
    return {"edits": len(rs.active), "from": state.project_version_id}


def version_changes(state: Any, version_id: int) -> list[dict[str, Any]]:
    """The edits a version holds, against the data as loaded, in words."""
    rs = state.project.store.version_state(version_id)
    out = []
    for rec in rs.edit_records():
        out.append({
            "entity": rec.entity, "record": _record_label(rec.entity, rec.record_key),
            "field": FIELD_LABELS.get(rec.field, rec.field.replace("_", " ").capitalize()),
            "before": _shown(rec.field, rec.old_value), "after": _shown(rec.field, rec.new_value),
            "by": rec.edited_by, "at": rec.edited_at,
        })
    return out


def _record_label(entity: str, key: str) -> str:
    if entity == "claims" and "|" in key:
        claim, month = key.rsplit("|", 1)
        return f"{claim} at {month} months"
    if entity == "layers":
        return f"Layer {key}"
    if entity == "contract":
        return "Contract"
    return key


def _shown(field: str, value: Any) -> str:
    special = display_field(field, value)
    if special is not None:
        return special
    if value is None or value == "":
        return "blank"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.4g}"
    if isinstance(value, dict) and "layer_name" in value:
        return str(value["layer_name"])
    return str(value)


# -- compare ------------------------------------------------------------------------------------


def _side(state: Any, which: str) -> dict[str, Any]:
    """One side of a comparison: ``original``, ``current`` or a version id."""
    session = state.project
    if which == "current":
        rows = []
        if state.results is not None and not state.results.by_layer_year.empty:
            rows = state.results.by_layer_year.to_dict("records")
        return {
            "label": "Working copy", "key": "current",
            "snapshot": ModelSnapshot(state.claims, state.exposures, state.contract_metadata,
                                      list(state.layers)),
            "rows": rows, "outputs": dict(state.model_outputs),
            "notes": {k: v for k, v in state.notes.items() if v},
            "updating": [k for k in MODEL_KEYS if state.calc.status(k).updating],
        }
    if which == "original":
        rs = session.state
        outputs = state.calc.outputs("original") if state.calc.has_edits() \
            else dict(state.model_outputs)
        rows = []
        exp = outputs.get("experience")
        if exp is not None and "by_layer_year" in exp.frames:
            rows = exp.frames["by_layer_year"].to_dict("records")
        updating = [k for k in MODEL_KEYS if state.calc.status(k, "original").updating] \
            if state.calc.has_edits() else []
        return {
            "label": "As loaded", "key": "original",
            "snapshot": ModelSnapshot(rs.original_claims, rs.original_exposures,
                                      rs.original_contract, list(rs.original_layers)),
            "rows": rows, "outputs": outputs, "notes": {}, "updating": updating,
        }
    try:
        version_id = int(which)
    except ValueError as exc:
        raise KeyError(which) from exc
    store = session.store
    info = store.version(version_id)
    rs = store.version_state(version_id)
    runs = store.version_results(version_id)
    rows = []
    frames = (runs.get("experience") or {}).get("outputs", {}).get("frames", {})
    if "by_layer_year" in frames:
        try:
            rows = frame_from_payload(frames["by_layer_year"]).to_dict("records")
        except ValueError:
            rows = []
    return {
        "label": f"#{info.id} {info.label}", "key": str(info.id),
        "snapshot": ModelSnapshot(rs.claims, rs.exposures, rs.contract_metadata, list(rs.layers)),
        "rows": rows, "outputs": runs,
        "notes": {k: n.markdown for k, n in store.notes(version_id).items()},
        "updating": [MODEL_NAMES.get(k, k) for k in store.pending_results().get(version_id, {})],
    }


def compare_view(state: Any, a: str, b: str) -> dict[str, Any]:
    old, new = _side(state, a), _side(state, b)
    runs_old = {k: {"outputs": {"headline": v.headline}} if isinstance(v, ModelOutput) else v
                for k, v in old["outputs"].items()}
    runs_new = {k: {"outputs": {"headline": v.headline}} if isinstance(v, ModelOutput) else v
                for k, v in new["outputs"].items()}
    diff = diff_snapshots(old["snapshot"], new["snapshot"], old["rows"], new["rows"],
                          runs_old=runs_old, runs_new=runs_new,
                          notes_old=old["notes"], notes_new=new["notes"])
    m_old, m_new = _metrics(old["outputs"]), _metrics(new["outputs"])
    figures = []
    for metric in sorted(m_old.keys() | m_new.keys(), key=_metric_order):
        model, label, unit = metric_label(metric)
        before, after = m_old.get(metric), m_new.get(metric)
        change = None if before is None or after is None else after - before
        figures.append({
            "key": metric, "model": model, "label": label, "unit": unit,
            "a": before, "b": after, "change": change,
            "change_pct": (change / before) if change is not None and before else None,
        })
    names_old = {lyr.layer_id: lyr.layer_name for lyr in old["snapshot"].layers}
    names_new = {lyr.layer_id: lyr.layer_name for lyr in new["snapshot"].layers}
    inputs = [
        {"label": "Claims", "unit": "count", "a": diff.claims_count_old,
         "b": diff.claims_count_new},
        {"label": "Claims incurred", "unit": "amount", "a": diff.claims_total_incurred_old,
         "b": diff.claims_total_incurred_new},
        {"label": "Exposures", "unit": "count", "a": diff.exposures_count_old,
         "b": diff.exposures_count_new},
        {"label": "Exposure", "unit": "amount", "a": diff.exposures_total_value_old,
         "b": diff.exposures_total_value_new},
    ]
    layers = [
        {"layer": names_new.get(c.layer_id) or names_old.get(c.layer_id) or f"Layer {c.layer_id}",
         "field": FIELD_LABELS.get(c.field, c.field.replace("_", " ").capitalize()),
         "a": _shown(c.field, _plain(c.old_value)), "b": _shown(c.field, _plain(c.new_value))}
        for c in diff.layer_changes
    ]
    meta_old, meta_new = old["snapshot"].contract_metadata, new["snapshot"].contract_metadata
    contract = []
    if meta_old is not None and meta_new is not None:
        d_old, d_new = meta_old.to_dict(), meta_new.to_dict()
        for key in sorted(d_old.keys() | d_new.keys()):
            if _plain(d_old.get(key)) != _plain(d_new.get(key)):
                contract.append({"field": FIELD_LABELS.get(key, key.replace("_", " ")),
                                 "a": _shown(key, _plain(d_old.get(key))),
                                 "b": _shown(key, _plain(d_new.get(key)))})
    results = [
        {"layer": r.layer_name, "year": r.modelling_year,
         "a": _finite(r.ceded_incurred_old), "b": _finite(r.ceded_incurred_new),
         "lr_a": _finite(r.loss_ratio_old), "lr_b": _finite(r.loss_ratio_new)}
        for r in diff.results_changes
    ]
    return {
        "a": {"key": old["key"], "label": old["label"], "updating": old["updating"]},
        "b": {"key": new["key"], "label": new["label"], "updating": new["updating"]},
        "figures": figures, "inputs": inputs, "layers": layers, "contract": contract,
        "layers_added": [names_new.get(i, f"Layer {i}") for i in diff.layers_added],
        "layers_removed": [names_old.get(i, f"Layer {i}") for i in diff.layers_removed],
        "results": results,
        "notes": [NOTE_SECTIONS[k].title if k in NOTE_SECTIONS else k
                  for k in diff.notes_changed],
    }


def _plain(value: Any) -> Any:
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return name
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def compare_options(state: Any) -> list[dict[str, str]]:
    store = state.project.store
    return [{"value": "original", "label": "As loaded"},
            {"value": "current", "label": "Working copy"},
            *({"value": str(v.id), "label": f"#{v.id} {v.label}" + (" (final)" if v.is_final
                                                                     else "")}
              for v in store.list_versions())]
