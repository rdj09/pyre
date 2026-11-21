"""The contract and layers editor of the new front end: field schemas, views, checks.

Panel-free. Each field is described once -- label, kind, unit, help, which layer types it
applies to -- and the views the front end draws are built from that and the current
contract and layers. Edits go through the project session (one event per field, a
reinstatement schedule as one grouped change), so undo, revert, the Changes screen and
versions treat them like any other edit.

The rules here are the engine's own (``docs/treaty.md``): which terms a layer type reads,
and that an occurrence limit of 0 on an excess-of-loss layer cedes nothing. Checks that
the engine does not make (a negative limit, a line above 100%) are made here, before
anything is saved.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Mapping, Optional, Sequence

from app.audit import to_jsonable
from app.service import build_contract_metadata, build_layer

XOL_FAMILY = ("EXCESS_OF_LOSS", "FRANCHISE_DEDUCTIBLE")
LAYER_TYPES: tuple[tuple[str, str, str], ...] = (
    ("EXCESS_OF_LOSS", "Excess of loss",
     "Pays each loss above the attachment, up to the limit."),
    ("FRANCHISE_DEDUCTIBLE", "Franchise deductible",
     "Pays the whole loss, up to the limit, once it is above the franchise."),
    ("AGGREGATE_STOP_LOSS", "Aggregate stop loss",
     "Pays the year's total losses above the annual attachment, up to the annual limit."),
    ("QUOTA_SHARE", "Quota share", "Pays a fixed share of every loss."),
    ("SURPLUS_SHARE", "Surplus share",
     "Pays the share of each risk's sum insured above the retained line, up to the "
     "surplus limit."),
)
TYPE_LABELS = {key: label for key, label, _ in LAYER_TYPES}
ALL_TYPES = tuple(key for key, _, _ in LAYER_TYPES)

TRIGGERS = (
    ("LOD", "Losses occurring during", "A claim belongs to the year its loss happened."),
    ("RAD", "Risks attaching during", "A claim belongs to the year its policy incepted."),
    ("CMB", "Claims made", "A claim belongs to the year it was reported."),
)
INDEXATION = (
    ("FULL_INDEXATION", "Full indexation", "Attachment and limit move fully with the index."),
    ("FIC", "Franchise indexation clause",
     "Indexation applies only once the index moves by more than the margin."),
    ("SIC", "Severe inflation clause",
     "Indexation applies only to the movement beyond the margin."),
)


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    kind: str  # text | amount | percent | integer | date | select | rates | fx
    help: str = ""
    types: tuple[str, ...] = ALL_TYPES  # layer types that read the field
    labels: Mapping[str, str] = field(default_factory=dict)  # label by layer type
    helps: Mapping[str, str] = field(default_factory=dict)  # help by layer type
    group: str = ""
    required: bool = False
    maximum: Optional[float] = None


CONTRACT_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("contract_id", "Contract ID", "text", required=True, group="Details"),
    FieldSpec("contract_description", "Description", "text", group="Details"),
    FieldSpec("cedent_name", "Cedent", "text", group="Details"),
    FieldSpec("inception_date", "Inception", "date", required=True, group="Period",
              help="Its year is the base year claims and exposures are trended to, unless a "
                   "model sets its own."),
    FieldSpec("expiration_date", "Expiry", "date", required=True, group="Period"),
    FieldSpec("trigger_basis", "Trigger basis", "select", group="Terms",
              help="Which year a claim counts in. Recorded with the contract and in the "
                   "report; each claim's own year basis drives the models."),
    FieldSpec("indexation_clause", "Indexation clause", "select", group="Terms",
              help="Recorded with the contract and in the report; the pricing models do not "
                   "apply an indexation clause."),
    FieldSpec("indexation_margin", "Indexation margin", "percent", group="Terms",
              help="The index movement the clause ignores. Not used with full indexation."),
    FieldSpec("fx_rates", "Exchange rates", "fx", group="Currencies",
              help="Rates to the contract currency, recorded with the contract."),
)
CONTRACT_SPECS = {spec.key: spec for spec in CONTRACT_FIELDS}

LAYER_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("layer_name", "Name", "text", required=True, group="Layer"),
    FieldSpec("layer_type", "Type", "select", group="Layer"),
    FieldSpec("occurrence_attachment", "Attachment", "amount", group="Each loss",
              types=(*XOL_FAMILY, "SURPLUS_SHARE"),
              labels={"FRANCHISE_DEDUCTIBLE": "Franchise", "SURPLUS_SHARE": "Retained line"},
              helps={"EXCESS_OF_LOSS": "The part of each loss the cedent keeps.",
                     "FRANCHISE_DEDUCTIBLE": "A loss above this is paid in full, up to the "
                                             "limit; a loss below it is not paid.",
                     "SURPLUS_SHARE": "The part of each risk's sum insured the cedent keeps."}),
    FieldSpec("occurrence_limit", "Limit", "amount", group="Each loss",
              types=(*XOL_FAMILY, "SURPLUS_SHARE"),
              labels={"SURPLUS_SHARE": "Surplus limit"},
              helps={"EXCESS_OF_LOSS": "The most the layer pays for one loss. A limit of 0 "
                                       "pays nothing.",
                     "FRANCHISE_DEDUCTIBLE": "The most the layer pays for one loss.",
                     "SURPLUS_SHARE": "The most of each risk's sum insured the treaty takes."}),
    FieldSpec("sum_insured", "Sum insured", "amount", group="Each loss",
              types=("SURPLUS_SHARE",),
              help="Needed to work out each risk's share; without it the layer cannot be "
                   "priced."),
    FieldSpec("cession", "Cession", "percent", group="Each loss", types=("QUOTA_SHARE",),
              help="The share of every loss ceded.", maximum=1.0),
    FieldSpec("aggregate_attachment", "Annual deductible", "amount", group="Each year",
              labels={"AGGREGATE_STOP_LOSS": "Annual attachment"},
              help="Taken off the year's recoveries before the layer pays.",
              helps={"AGGREGATE_STOP_LOSS": "The year's total ground-up losses must pass this "
                                            "before the layer pays."}),
    FieldSpec("aggregate_limit", "Annual limit", "amount", group="Each year",
              help="The most the layer pays in a year. 0 means no annual limit."),
    FieldSpec("number_of_reinstatements", "Reinstatements", "integer", group="Each year",
              types=XOL_FAMILY, maximum=50,
              help="How many times the limit is restored in a year; the layer pays at most "
                   "the limit times one more than this."),
    FieldSpec("reinstatement_cost", "Reinstatement rates", "rates", group="Each year",
              types=XOL_FAMILY,
              help="The premium for each reinstatement, as a share of the deposit premium, "
                   "pro rata to the amount reinstated. A reinstatement with no rate is free."),
    FieldSpec("full_subject_premium", "Subject premium", "amount", group="Share and premium",
              help="The cedent's premium for the business the layer covers. Recorded with the "
                   "layer and in the report."),
    FieldSpec("written_line", "Written line", "percent", group="Share and premium",
              maximum=1.0, help="The share of the layer written."),
    FieldSpec("signed_line", "Signed line", "percent", group="Share and premium",
              maximum=1.0, help="Your final share of the layer; the gross-to-ceded chart "
                                "uses it."),
)
LAYER_SPECS = {spec.key: spec for spec in LAYER_FIELDS}
FIELD_LABELS = {**{s.key: s.label for s in CONTRACT_FIELDS},
                **{s.key: s.label for s in LAYER_FIELDS}}
PERCENT_FIELDS = frozenset(s.key for s in (*CONTRACT_FIELDS, *LAYER_FIELDS)
                           if s.kind == "percent")


def _lower(label: str) -> str:
    """``Contract ID`` -> ``contract ID``: a label inside a sentence."""
    return label if label[:2].isupper() else label[:1].lower() + label[1:]


class EditorError(ValueError):
    """A value the user can correct; the message says how."""


def _options(field_key: str) -> list[dict[str, str]]:
    table = {"layer_type": LAYER_TYPES, "trigger_basis": TRIGGERS,
             "indexation_clause": INDEXATION}.get(field_key, ())
    return [{"value": k, "label": label, "help": help_} for k, label, help_ in table]


def _enum_name(value: Any) -> Any:
    value = to_jsonable(value)
    return value.get("name", value) if isinstance(value, dict) else value


# -- validation --------------------------------------------------------------------------------


def _number(spec: FieldSpec, value: Any) -> float:
    if isinstance(value, bool):
        raise EditorError(f"Enter a number for {_lower(spec.label)}.")
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            raise EditorError(f"Enter a number for {_lower(spec.label)}.")
        lowered = text.lower()
        scale = 1.0
        for suffix, factor in (("%", 0.01), ("bn", 1e9), ("k", 1e3), ("m", 1e6)):
            if lowered.endswith(suffix):
                lowered, scale = lowered[: -len(suffix)].strip(), factor
                break
        try:
            out = float(lowered) * scale
        except ValueError as exc:
            raise EditorError(f"Enter a number for {_lower(spec.label)}.") from exc
    else:
        try:
            out = float(value)
        except (TypeError, ValueError) as exc:
            raise EditorError(f"Enter a number for {_lower(spec.label)}.") from exc
    if math.isnan(out) or math.isinf(out):
        raise EditorError(f"Enter a number for {_lower(spec.label)}.")
    return out


def clean_layer_value(key: str, value: Any) -> Any:
    """``value`` checked and in the engine's terms (percent fields as fractions), or
    ``EditorError`` saying what to enter instead."""
    spec = LAYER_SPECS.get(key)
    if spec is None:
        raise EditorError(f"{key.replace('_', ' ').capitalize()} cannot be edited here.")
    if spec.kind == "text":
        text = str(value or "").strip()
        if spec.required and not text:
            raise EditorError(f"Enter a {_lower(spec.label)}.")
        return text
    if spec.kind == "select":
        name = str(_enum_name(value) or "")
        if name not in ALL_TYPES:
            raise EditorError("Choose one of the layer types.")
        return name
    if spec.kind == "rates":
        return clean_rates(value)
    if key == "sum_insured" and (value is None or (isinstance(value, str) and not value.strip())):
        return None
    number = _number(spec, value)
    if number < 0:
        raise EditorError(f"{spec.label} cannot be negative.")
    if spec.kind == "integer":
        if number != int(number):
            raise EditorError(f"{spec.label} must be a whole number.")
        number = int(number)
    if spec.maximum is not None and number > spec.maximum:
        most = f"{spec.maximum:.0%}" if spec.kind == "percent" else f"{spec.maximum:g}"
        raise EditorError(f"{spec.label} can be at most {most}.")
    return number


def clean_rates(value: Any) -> dict[str, float]:
    """A reinstatement schedule ``{"1": 1.0, "2": 0.5}``: rates as fractions, at most 10."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise EditorError("Enter the reinstatement rates as a list, one per reinstatement.")
    out: dict[str, float] = {}
    for k, v in value.items():
        try:
            n = int(str(k))
        except ValueError as exc:
            raise EditorError(f"Reinstatement {k!r} is not a number.") from exc
        if n < 1:
            raise EditorError("Reinstatements are numbered from 1.")
        if v is None or (isinstance(v, str) and not v.strip()):
            continue  # a blank rate: a free reinstatement
        rate = _number(LAYER_SPECS["reinstatement_cost"], v)
        if rate < 0:
            raise EditorError(f"The rate for reinstatement {n} cannot be negative.")
        if rate > 10:
            raise EditorError(f"The rate for reinstatement {n} can be at most 1,000%.")
        out[str(n)] = rate
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def clean_contract_value(key: str, value: Any) -> Any:
    spec = CONTRACT_SPECS.get(key)
    if spec is None:
        raise EditorError(f"{key.replace('_', ' ').capitalize()} cannot be edited here.")
    if spec.kind == "text":
        text = str(value or "").strip()
        if spec.required and not text:
            raise EditorError(f"Enter a {_lower(spec.label)}.")
        return text
    if spec.kind == "select":
        name = str(_enum_name(value) or "")
        allowed = [k for k, _, _ in (TRIGGERS if key == "trigger_basis" else INDEXATION)]
        if name not in allowed:
            raise EditorError(f"Choose one of the {_lower(spec.label)} options.")
        return name
    if spec.kind == "date":
        try:
            return date.fromisoformat(str(value).strip()[:10]).isoformat()
        except ValueError as exc:
            raise EditorError(f"Enter the {_lower(spec.label)} date as a date.") from exc
    if spec.kind == "fx":
        return clean_fx(value)
    number = _number(spec, value)
    if number < 0 or number > 1:
        raise EditorError(f"{spec.label} must be between 0% and 100%.")
    return number


def clean_fx(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping) or not value:
        raise EditorError("Keep at least one currency with its rate.")
    out: dict[str, float] = {}
    for k, v in value.items():
        code = str(k).strip().upper()
        if not (len(code) == 3 and code.isalpha()):
            raise EditorError(f"{k!r} is not a three-letter currency code.")
        if code in out:
            raise EditorError(f"{code} is listed twice.")
        rate = _number(FieldSpec("fx", f"The rate for {code}", "amount"), v)
        if rate <= 0:
            raise EditorError(f"The rate for {code} must be above 0.")
        out[code] = rate
    return out


def contract_from(values: Mapping[str, Any], current: Optional[Mapping[str, Any]] = None) -> Any:
    """A checked ``RIContractMetadata`` from ``current`` (a ``to_dict``) with ``values``."""
    merged: dict[str, Any] = {
        "contract_id": "", "contract_description": "", "cedent_name": "",
        "trigger_basis": "LOD", "indexation_clause": "FULL_INDEXATION",
        "indexation_margin": 0.0, "fx_rates": {"USD": 1.0},
    }
    for key, value in (current or {}).items():
        if key in CONTRACT_SPECS:
            merged[key] = _enum_name(value)
    for key, value in values.items():
        merged[key] = clean_contract_value(key, value)
    for key in ("contract_id", "inception_date", "expiration_date"):
        if not merged.get(key):
            raise EditorError(f"Enter the {_lower(CONTRACT_SPECS[key].label)}.")
    merged["inception_date"] = clean_contract_value("inception_date", merged["inception_date"])
    merged["expiration_date"] = clean_contract_value("expiration_date", merged["expiration_date"])
    if merged["expiration_date"] <= merged["inception_date"]:
        raise EditorError("The expiry must be after the inception.")
    try:
        return build_contract_metadata(merged)
    except (KeyError, ValueError, TypeError) as exc:
        raise EditorError(f"That contract was not accepted ({exc}).") from exc


def new_layer(values: Mapping[str, Any], layers: Sequence[Any]) -> Any:
    """A checked ``RILayer`` from the add-layer form, with the next free ID."""
    ids = {layer.layer_id for layer in layers}
    form: dict[str, Any] = {"layer_id": max(ids, default=0) + 1}
    for key, value in values.items():
        if key == "layer_id":
            continue
        form[key] = clean_layer_value(key, value)
    form.setdefault("layer_name", f"Layer {form['layer_id']}")
    form.setdefault("layer_type", "EXCESS_OF_LOSS")
    try:
        return build_layer(form)
    except (KeyError, ValueError, TypeError) as exc:
        raise EditorError(f"That layer was not accepted ({exc}).") from exc


def suggested_layer(layers: Sequence[Any]) -> dict[str, Any]:
    """The add-layer form's starting values: the next layer up the tower."""
    next_id = max((layer.layer_id for layer in layers), default=0) + 1
    top = None
    for layer in layers:
        if _enum_name(layer.layer_type) in XOL_FAMILY and (
                top is None or layer.occurrence_attachment > top.occurrence_attachment):
            top = layer
    if top is None:
        return {"layer_name": f"Layer {next_id}", "layer_type": "EXCESS_OF_LOSS",
                "occurrence_attachment": 0.0, "occurrence_limit": 0.0,
                "full_subject_premium": float(layers[0].full_subject_premium) if layers else 0.0,
                "written_line": 1.0, "signed_line": 1.0}
    return {"layer_name": f"Layer {next_id}", "layer_type": "EXCESS_OF_LOSS",
            "occurrence_attachment": float(top.occurrence_attachment + top.occurrence_limit),
            "occurrence_limit": float(top.occurrence_limit),
            "full_subject_premium": float(top.full_subject_premium),
            "written_line": 1.0, "signed_line": 1.0}


def new_layer_forms(suggested: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The add-layer form's fields for each layer type, from the suggested values (the
    reinstatement schedule is set once the layer exists)."""
    out = {}
    for layer_type in ALL_TYPES:
        form = {**suggested, "layer_id": 0, "layer_type": layer_type}
        if layer_type == "SURPLUS_SHARE":
            form.setdefault("sum_insured", None)
        view = layer_view(build_layer(form), {})
        out[layer_type] = [f for f in view["fields"] if f["key"] not in
                           ("number_of_reinstatements", "reinstatement_cost")]
    return out


# -- views --------------------------------------------------------------------------------------


def _mark(edited: Mapping[tuple, Mapping[str, Any]], entity: str, key: str,
          field_key: str) -> Optional[dict[str, Any]]:
    mark = edited.get((entity, key, field_key))
    if mark is None:
        return None
    return {"original": _plain(field_key, mark.get("original")), "by": mark.get("by"),
            "at": mark.get("at")}


def _plain(field_key: str, value: Any) -> Any:
    value = _enum_name(value)
    if field_key == "reinstatement_cost" and isinstance(value, Mapping):
        return {str(k): v for k, v in value.items()}
    return value


def contract_view(meta: Any, edited: Mapping[tuple, Mapping[str, Any]]) -> dict[str, Any]:
    d = to_jsonable(meta.to_dict())
    clause = _enum_name(d.get("indexation_clause"))
    fields = []
    for spec in CONTRACT_FIELDS:
        applies = not (spec.key == "indexation_margin" and clause == "FULL_INDEXATION")
        fields.append({
            "key": spec.key, "label": spec.label, "kind": spec.kind, "group": spec.group,
            "help": spec.help, "required": spec.required,
            "value": _plain(spec.key, d.get(spec.key)), "options": _options(spec.key),
            "applies": applies,
            "reason": "" if applies else "Not used with full indexation.",
            "edited": _mark(edited, "contract", "contract", spec.key),
        })
    return {"fields": fields, "warnings": []}


def contract_view_defaults(latest_year: Optional[int] = None) -> dict[str, Any]:
    """The new-contract form: the year after the latest data, on losses occurring."""
    year = (latest_year + 1) if latest_year else date.today().year
    values = {"contract_id": "", "contract_description": "", "cedent_name": "",
              "inception_date": f"{year}-01-01", "expiration_date": f"{year}-12-31",
              "trigger_basis": "LOD", "indexation_clause": "FULL_INDEXATION",
              "indexation_margin": 0.0, "fx_rates": {"USD": 1.0}}
    fields = []
    for spec in CONTRACT_FIELDS:
        fields.append({
            "key": spec.key, "label": spec.label, "kind": spec.kind, "group": spec.group,
            "help": spec.help, "required": spec.required, "value": values[spec.key],
            "options": _options(spec.key),
            "applies": spec.key != "indexation_margin", "edited": None,
            "reason": "Not used with full indexation." if spec.key == "indexation_margin"
            else "",
        })
    return {"fields": fields, "warnings": []}


def layer_view(layer: Any, edited: Mapping[tuple, Mapping[str, Any]], *, added: bool = False
               ) -> dict[str, Any]:
    d = to_jsonable(layer.to_dict())
    key = str(d["layer_id"])
    layer_type = str(_enum_name(d.get("layer_type")))
    fields, unused = [], []
    for spec in LAYER_FIELDS:
        applies = layer_type in spec.types
        label = spec.labels.get(layer_type, spec.label)
        if not applies:
            unused.append(label)
            continue
        fields.append({
            "key": spec.key, "label": label, "kind": spec.kind, "group": spec.group,
            "help": spec.helps.get(layer_type, spec.help), "required": spec.required,
            "value": _plain(spec.key, d.get(spec.key)), "options": _options(spec.key),
            "applies": True, "maximum": spec.maximum,
            "edited": None if added else _mark(edited, "layers", key, spec.key),
        })
    return {
        "id": d["layer_id"], "name": d.get("layer_name"), "type": layer_type,
        "type_label": TYPE_LABELS.get(layer_type, layer_type), "added": added,
        "fields": fields, "unused": unused, "warnings": layer_warnings(d, layer_type),
        "capacity": _capacity(layer),
    }


def _capacity(layer: Any) -> Optional[float]:
    try:
        cap = float(layer.aggregate_capacity)
    except Exception:
        return None
    return None if math.isinf(cap) else cap


def layer_warnings(d: Mapping[str, Any], layer_type: str) -> list[str]:
    out = []
    if layer_type in XOL_FAMILY and float(d.get("occurrence_limit") or 0) <= 0:
        out.append("With a limit of 0 this layer pays nothing. Enter its limit.")
    if layer_type == "SURPLUS_SHARE" and not d.get("sum_insured"):
        out.append("Enter the sum insured: a surplus share cannot be priced without it.")
    if layer_type == "QUOTA_SHARE" and float(d.get("cession") or 0) <= 0:
        out.append("With a cession of 0% this layer pays nothing.")
    if float(d.get("signed_line") or 0) > float(d.get("written_line") or 0):
        out.append("The signed line is above the written line.")
    rates = d.get("reinstatement_cost") or {}
    count = int(d.get("number_of_reinstatements") or 0)
    if layer_type in XOL_FAMILY and any(int(k) > count for k in rates):
        out.append("Some reinstatement rates are beyond the number of reinstatements and are "
                   "not used.")
    return out


def tower_notes(layers: Sequence[Any]) -> list[str]:
    """Gaps and overlaps between the excess-of-loss layers, lowest first."""
    xol = sorted((lyr for lyr in layers if _enum_name(lyr.layer_type) in XOL_FAMILY
                  and lyr.occurrence_limit > 0), key=lambda lyr: lyr.occurrence_attachment)
    notes = []
    for low, high in zip(xol, xol[1:], strict=False):
        top = low.occurrence_attachment + low.occurrence_limit
        if high.occurrence_attachment > top + 1e-9:
            notes.append(f"There is a gap between {low.layer_name} (to {top:,.0f}) and "
                         f"{high.layer_name} (from {high.occurrence_attachment:,.0f}).")
        elif high.occurrence_attachment < top - 1e-9:
            notes.append(f"{low.layer_name} and {high.layer_name} overlap between "
                         f"{high.occurrence_attachment:,.0f} and {top:,.0f}.")
    return notes


def display_field(field_key: str, value: Any) -> Optional[str]:
    """A contract or layer value as the editor shows it, or ``None`` if not special."""
    if field_key in PERCENT_FIELDS and isinstance(value, (int, float)):
        return f"{value * 100:,.4g}%"
    if field_key in ("layer_type",):
        return TYPE_LABELS.get(str(_enum_name(value)), str(value))
    if field_key == "reinstatement_cost" and isinstance(value, Mapping):
        if not value:
            return "all free"
        return ", ".join(f"{float(v) * 100:g}%" for _, v in
                         sorted(value.items(), key=lambda kv: int(kv[0])))
    if field_key == "fx_rates" and isinstance(value, Mapping):
        return ", ".join(f"{k} {v:g}" for k, v in value.items())
    if field_key in ("trigger_basis", "indexation_clause"):
        table = TRIGGERS if field_key == "trigger_basis" else INDEXATION
        name = str(_enum_name(value))
        return next((label for k, label, _ in table if k == name), name)
    return None
