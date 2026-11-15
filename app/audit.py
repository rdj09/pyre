"""Panel-free edit-audit core: validated cell edits that rebuild pyRE objects and log changes.

The original (loaded) objects are never mutated. Each ``apply_*_edit`` works on a copy and
returns the new data plus an ``EditRecord`` (``None`` for a no-op edit).
"""

from __future__ import annotations

import copy
import getpass
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Callable, Optional

import numpy as np
import pandas as pd

from app.frames import claims_to_frame, exposures_to_frame
from app.service import claims_from_frame, exposures_from_frame
from pyre import Claims, Exposures
from pyre.enums import ContractType, ExposureBasis
from pyre.treaty import RILayer

CLAIMS_EDITABLE: frozenset[str] = frozenset(
    {
        "cumulative_paid",
        "cumulative_incurred",
        "loss_date",
        "report_date",
        "policy_inception_date",
        "contract_limit",
        "contract_deductible",
        "claim_in_xs_of_deductible",
        "line_of_business",
        "status",
    }
)
EXPOSURES_EDITABLE: frozenset[str] = frozenset(
    {
        "exposure_value",
        "attachment_point",
        "limit",
        "exposure_period_start",
        "exposure_period_end",
        "exposure_type",
        "line_of_business",
    }
)
LAYERS_EDITABLE: frozenset[str] = frozenset(RILayer.field_names()) - {"layer_id"}
# ``EditRecord.field`` for a layer added once layer edits are audited (Ruling L).
ADDED_FIELD = "__added__"
# ``EditRecord.field`` for a removed layer (project event log ``remove_layer``).
REMOVED_FIELD = "__removed__"

# Per-development-row columns; every other editable claims column is claim-level and is
# repeated on every row of the claim (claims_from_frame reads only the first row).
_CLAIMS_ROW_LEVEL = frozenset({"cumulative_paid", "cumulative_incurred"})
CLAIMS_ROW_LEVEL = _CLAIMS_ROW_LEVEL
_DATE_COLUMNS = frozenset(
    {
        "loss_date",
        "report_date",
        "policy_inception_date",
        "exposure_period_start",
        "exposure_period_end",
    }
)
_FLOAT_COLUMNS = frozenset(
    {
        "cumulative_paid",
        "cumulative_incurred",
        "contract_limit",
        "contract_deductible",
        "exposure_value",
        "attachment_point",
        "limit",
    }
)
_OPTIONAL_STR_COLUMNS = frozenset({"line_of_business", "status"})
_LAYER_JSON_FIELDS = frozenset(
    {
        "subject_lines_of_business",
        "subject_lob_exposure_amounts",
        "inures_to_benefit_of",
        "interlocking_classes",
        "reinstatement_cost",
    }
)
_LAYER_FLOAT_FIELDS = frozenset(
    {
        "occurrence_attachment",
        "occurrence_limit",
        "aggregate_attachment",
        "aggregate_limit",
        "full_subject_premium",
        "written_line",
        "signed_line",
        "cession",
    }
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _user() -> str:
    return getpass.getuser()


def _to_jsonable(value: Any) -> Any:
    if value is pd.NaT:  # NaT is a datetime subclass whose isoformat() is "NaT"
        return None
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):  # numpy scalar
        return _to_jsonable(value.item())
    return value


to_jsonable = _to_jsonable


@dataclass(frozen=True)
class EditRecord:
    """One accepted cell edit. ``entity`` is "claims", "exposures" or "layers"."""

    entity: str
    record_key: str
    field: str
    old_value: Any
    new_value: Any
    edited_at: str
    edited_by: str

    def to_row(self) -> dict:
        """Flat dict for persistence; old/new values are JSON text."""
        return {
            "entity": self.entity,
            "record_key": self.record_key,
            "field": self.field,
            "old_value": json.dumps(_to_jsonable(self.old_value)),
            "new_value": json.dumps(_to_jsonable(self.new_value)),
            "edited_at": self.edited_at,
            "edited_by": self.edited_by,
        }

    @classmethod
    def from_row(cls, d: dict) -> EditRecord:
        """Inverse of ``to_row``. Values come back JSON-decoded (dates stay ISO strings)."""
        return cls(
            entity=d["entity"],
            record_key=d["record_key"],
            field=d["field"],
            old_value=json.loads(d["old_value"]),
            new_value=json.loads(d["new_value"]),
            edited_at=d["edited_at"],
            edited_by=d["edited_by"],
        )


def _is_blank(value: Any) -> bool:
    if value is None or value is pd.NaT:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and value.strip() == ""


def _coerce_date(column: str, value: Any) -> date:
    try:
        parsed = pd.to_datetime(value)
        if pd.isna(parsed):
            raise ValueError("empty date")
        result: date = parsed.date()
        return result
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"Invalid date for {column}: {value!r}") from exc


def _coerce_bool(column: str, value: Any) -> bool:
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
    raise ValueError(f"Invalid boolean for {column}: {value!r}")


def _coerce_enum(column: str, enum_cls: type[Enum], value: Any) -> Enum:
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, str) and value.strip() in enum_cls.__members__:
        return enum_cls[value.strip()]
    raise TypeError(
        f"Invalid {column}: {value!r} (expected one of {', '.join(enum_cls.__members__)})"
    )


def _coerce_float(name: str, value: Any) -> float:
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"Invalid number for {name}: {value!r} (a true/false value)")
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid number for {name}: {value!r}") from exc
    if not math.isfinite(result):
        raise ValueError(f"Invalid number for {name}: {value!r} (must be a finite number)")
    return result


def _coerce_frame_value(column: str, value: Any) -> Any:
    """Coerce a user-supplied value to the type stored in a claims/exposures frame cell."""
    if column in _DATE_COLUMNS:
        return _coerce_date(column, value)
    if column in _FLOAT_COLUMNS:
        return _coerce_float(column, value)
    if column == "claim_in_xs_of_deductible":
        return _coerce_bool(column, value)
    if column == "exposure_type":
        return _coerce_enum(column, ExposureBasis, value).name
    if column in _OPTIONAL_STR_COLUMNS:
        return None if _is_blank(value) else str(value)
    raise KeyError(column)  # pragma: no cover - guarded by the editable sets


def _normalise_current(column: str, value: Any) -> Any:
    """Bring the existing cell value to the representation of a coerced new value."""
    if column in _OPTIONAL_STR_COLUMNS:
        return None if _is_blank(value) else str(value)
    if _is_blank(value):
        return None
    try:
        return _coerce_frame_value(column, value)
    except (ValueError, TypeError):
        return value


def _write_cells(frame: pd.DataFrame, targets: list, column: str, coerced: Any) -> None:
    """Write an already-coerced value into ``frame`` (in place) at the target labels."""
    if frame[column].dtype != object and not isinstance(coerced, (float, bool)):
        frame[column] = frame[column].astype(object)
    for t in targets:
        frame.at[t, column] = coerced


def _key_mask(frame: pd.DataFrame, entity: str, record_key: str, column: str) -> pd.Series:
    """Rows of ``frame`` a (record_key, column) cell covers (all rows of a claim for
    claim-level claims columns)."""
    if entity == "claims":
        claim_id, month = record_key.rsplit("|", 1)
        mask = frame["claim_id"].astype(str) == claim_id
        if column in _CLAIMS_ROW_LEVEL:
            mask &= frame["development_month"].astype(int) == int(month)
        return mask
    if entity == "exposures":
        return frame["exposure_id"].astype(str) == record_key
    raise KeyError(entity)


def set_frame_value(
    frame: pd.DataFrame, entity: str, record_key: str, column: str, value: Any
) -> None:
    """Write a stored (JSON-decoded) edit value into a claims/exposures frame, in place.

    The value is coerced exactly as ``apply_*_edit`` coerces user input, so replaying a
    stored edit reproduces the frame the live edit produced. ``KeyError`` when the column is
    not editable or the record is missing; ``ValueError``/``TypeError`` for a bad value.
    """
    editable = CLAIMS_EDITABLE if entity == "claims" else EXPOSURES_EDITABLE
    if column not in editable:
        raise KeyError(column)
    targets = list(frame.index[_key_mask(frame, entity, record_key, column)])
    if not targets:
        raise KeyError(f"{entity} record {record_key!r} not found")
    _write_cells(frame, targets, column, _coerce_frame_value(column, value))


def frame_cell_value(frame: pd.DataFrame, entity: str, record_key: str, column: str) -> Any:
    """The JSON-able value of one claims/exposures cell (``None`` if the record is missing)."""
    if column not in frame.columns:
        return None
    hit = frame[_key_mask(frame, entity, record_key, column)]
    if hit.empty:
        return None
    raw = hit.iloc[0][column]
    if column in CLAIMS_EDITABLE | EXPOSURES_EDITABLE:
        raw = _normalise_current(column, raw)
    return _to_jsonable(raw)


def _record_id(entity: str, record: Any) -> str:
    meta = record.claims_meta_data if entity == "claims" else record.exposure_meta
    return str(meta.claim_id if entity == "claims" else meta.exposure_id)


def rebuild_records(entity: str, frame: pd.DataFrame, base: Any, ids: Any) -> Any:
    """``claims_from_frame(frame)`` / ``exposures_from_frame(frame)``, rebuilding only ``ids``.

    ``base`` must be the collection built from ``frame`` before the records in ``ids`` were
    edited (same records, same order): every other record is reused as is, so the result
    equals a full rebuild at a fraction of its cost. Falls back to a full rebuild when
    ``base`` does not line up with ``frame``. Raises what the rebuild raises.
    """
    id_column = "claim_id" if entity == "claims" else "exposure_id"
    rebuild = claims_from_frame if entity == "claims" else exposures_from_frame
    if base is None:
        return rebuild(frame)
    items = list(base)
    frame_ids = frame[id_column].astype(str)
    if [_record_id(entity, x) for x in items] != list(pd.unique(frame_ids)):
        return rebuild(frame)
    wanted = {str(i) for i in ids}
    fresh = {_record_id(entity, x): x for x in rebuild(frame[frame_ids.isin(wanted)])}
    return type(base)([fresh.get(_record_id(entity, x), x) for x in items])


def _apply_frame_edit(
    frame: pd.DataFrame,
    row: int,
    column: str,
    new_value: Any,
    *,
    entity: str,
    editable: frozenset[str],
    key_of: Callable[[pd.DataFrame, Any], str],
    group_column: Optional[str],
    rebuild: Callable[[pd.DataFrame], Any],
    current: Any = None,
) -> tuple[pd.DataFrame, Any, Optional[EditRecord]]:
    if column not in editable:
        raise KeyError(column)
    if not 0 <= row < len(frame):
        raise IndexError(f"row {row} is out of range")

    coerced = _coerce_frame_value(column, new_value)
    label = frame.index[row]
    old = _normalise_current(column, frame.at[label, column])
    if old == coerced:
        return frame, rebuild(frame), None

    new_frame = frame.copy(deep=True)
    if group_column is not None and column not in _CLAIMS_ROW_LEVEL:
        same_claim = new_frame[group_column] == new_frame.at[label, group_column]
        targets = list(new_frame.index[same_claim])
    else:
        targets = [label]
    _write_cells(new_frame, targets, column, coerced)

    if current is not None:  # only the edited record is rebuilt (same result, much faster)
        record_id = str(new_frame.at[label, group_column or "exposure_id"])
        rebuilt = rebuild_records(entity, new_frame, current, [record_id])
    else:
        rebuilt = rebuild(new_frame)  # raises on an invalid value; the input frame is untouched
    record = EditRecord(
        entity=entity,
        record_key=key_of(frame, label),
        field=column,
        old_value=old,
        new_value=coerced,
        edited_at=_now(),
        edited_by=_user(),
    )
    return new_frame, rebuilt, record


def apply_claims_edit(
    frame: pd.DataFrame, row: int, column: str, new_value: Any, current: Optional[Claims] = None
) -> tuple[pd.DataFrame, Claims, Optional[EditRecord]]:
    """Edit one cell of the claims frame (positional ``row``).

    Claim-level columns are written to every row of that claim; ``cumulative_*`` only to the
    edited development row. Returns ``(new_frame, rebuilt_claims, record)``; ``record`` is
    ``None`` for a no-op. Raises ``KeyError`` for non-editable columns and ``ValueError`` /
    ``TypeError`` for invalid values (the input frame is never modified). Pass the claims
    built from ``frame`` as ``current`` to rebuild only the edited claim.
    """
    return _apply_frame_edit(
        frame,
        row,
        column,
        new_value,
        entity="claims",
        editable=CLAIMS_EDITABLE,
        key_of=lambda f, i: f"{f.at[i, 'claim_id']}|{int(f.at[i, 'development_month'])}",
        group_column="claim_id",
        rebuild=claims_from_frame,
        current=current,
    )


def apply_exposures_edit(
    frame: pd.DataFrame,
    row: int,
    column: str,
    new_value: Any,
    current: Optional[Exposures] = None,
) -> tuple[pd.DataFrame, Exposures, Optional[EditRecord]]:
    """Edit one cell of the exposures frame; same contract as ``apply_claims_edit``."""
    return _apply_frame_edit(
        frame,
        row,
        column,
        new_value,
        entity="exposures",
        editable=EXPOSURES_EDITABLE,
        key_of=lambda f, i: str(f.at[i, "exposure_id"]),
        group_column=None,
        rebuild=exposures_from_frame,
        current=current,
    )


def _coerce_layer_value(field: str, value: Any) -> Any:
    if field == "layer_type":
        return _coerce_enum(field, ContractType, value)
    if field in _LAYER_JSON_FIELDS:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON for {field}: {value!r} ({exc.msg})") from exc
        return value
    if field in _LAYER_FLOAT_FIELDS:
        return _coerce_float(field, value)
    if field == "number_of_reinstatements":
        as_float = _coerce_float(field, value)
        if as_float != int(as_float):
            raise ValueError(f"Invalid integer for {field}: {value!r}")
        return int(as_float)
    if field == "sum_insured":
        return None if _is_blank(value) else _coerce_float(field, value)
    return value


def apply_layer_edit(
    layers: list[RILayer], layer_id: int, field: str, new_value: Any
) -> tuple[list[RILayer], Optional[EditRecord]]:
    """Edit one field of the layer with ``layer_id``; returns a new list and the record.

    The target layer is deep-copied and the copy's (validating) setter is used, so the input
    layers are never mutated. List/dict fields also accept JSON text. ``layer_type`` accepts a
    member name. ``KeyError`` for non-editable fields, ``ValueError``/``TypeError`` for invalid
    values; the record is ``None`` for a no-op.
    """
    if field not in LAYERS_EDITABLE:
        raise KeyError(field)
    idx = next((i for i, lyr in enumerate(layers) if lyr.layer_id == layer_id), None)
    if idx is None:
        raise KeyError(f"layer_id {layer_id}")

    coerced = _coerce_layer_value(field, new_value)
    target = copy.deepcopy(layers[idx])
    old = getattr(target, field)
    setattr(target, field, coerced)  # validates
    new = getattr(target, field)
    if new == old:
        return list(layers), None

    new_layers = list(layers)
    new_layers[idx] = target
    record = EditRecord(
        entity="layers",
        record_key=str(layer_id),
        field=field,
        old_value=old,
        new_value=new,
        edited_at=_now(),
        edited_by=_user(),
    )
    return new_layers, record


def _claims_lookup(claims: Any, key: str, field: str) -> Any:
    frame = claims_to_frame(claims)
    claim_id, month = key.rsplit("|", 1)
    hit = frame[
        (frame["claim_id"].astype(str) == claim_id) & (frame["development_month"] == int(month))
    ]
    return None if hit.empty else hit.iloc[0][field]


def _exposures_lookup(exposures: Any, key: str, field: str) -> Any:
    frame = exposures_to_frame(exposures)
    hit = frame[frame["exposure_id"].astype(str) == key]
    return None if hit.empty else hit.iloc[0][field]


def _layers_lookup(layers: Any, key: str, field: str) -> Any:
    layer = next((lyr for lyr in layers if str(lyr.layer_id) == key), None)
    if layer is None:
        return None
    if field in (ADDED_FIELD, REMOVED_FIELD):  # the whole added / removed layer
        return layer.to_dict()
    return getattr(layer, field)


def _contract_lookup(metadata: Any, key: str, field: str) -> Any:
    return metadata.to_dict().get(field)


# Entity -> snapshot attribute holding its data.
_SNAPSHOT_ATTR = {
    "claims": "claims",
    "exposures": "exposures",
    "layers": "layers",
    "contract": "contract_metadata",
}


def original_vs_current_rows(original: Any, current: Any, edit_log: Any) -> list[dict]:
    """One row per logged (entity, record_key, field): original vs current value as JSON text.

    ``original`` / ``current`` are snapshots exposing ``claims``, ``exposures``, ``layers``
    (and optionally ``contract_metadata``). A record missing from a snapshot shows ``null``;
    records of other entities (e.g. model settings) are skipped.
    """
    lookups = {
        "claims": _claims_lookup,
        "exposures": _exposures_lookup,
        "layers": _layers_lookup,
        "contract": _contract_lookup,
    }
    seen: set[tuple[str, str, str]] = set()
    rows: list[dict] = []
    for rec in edit_log:
        ident = (rec.entity, rec.record_key, rec.field)
        if ident in seen or rec.entity not in lookups:
            continue
        seen.add(ident)
        values = []
        for snap in (original, current):
            data = getattr(snap, _SNAPSHOT_ATTR[rec.entity], None)
            value = None if data is None else lookups[rec.entity](data, rec.record_key, rec.field)
            values.append(json.dumps(_to_jsonable(value)))
        rows.append(
            {
                "entity": rec.entity,
                "record_key": rec.record_key,
                "field": rec.field,
                "original_value": values[0],
                "current_value": values[1],
            }
        )
    return rows
