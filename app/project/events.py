"""Pure replay of a project's edit event log (spec section 3.3). No I/O, no clock, no Panel.

``replay(datasets, events)`` turns the immutable original datasets plus the append-only
event log into the current working data (``ReplayState``). The same inputs always give the
same result; the optional ``MaterialCache`` only memoises objects rebuilt from frames.

Linear undo, like a text editor:

* a *change* event (``CHANGE_KINDS``) is pushed on the undo stack and clears the redo stack;
* a *group* (a paste) is one step: a ``set`` whose ``target_seq`` names an earlier ``set``
  (its *leader*) joins the leader's step instead of being pushed. Members follow their
  leader with nothing in between, and each touches its own cell. Undo and redo name the
  leader; every member is undone, redone and given a status with it;
* ``undo`` pops the latest change (its ``target_seq`` names it) onto the redo stack and
  ``redo`` pushes the latest undone change back;
* the working state is the in-order application of the undo stack's effects:

  - ``set`` / ``add_layer`` / ``remove_layer`` / ``setting`` become *active edits*;
  - ``load_dataset`` makes a dataset the entity's active original; that entity's earlier
    edits are ``superseded``;
  - ``revert_cell`` deactivates the active edits of one cell (it reads its original value);
  - ``revert_all`` deactivates every active edit (of one entity, or all when ``entity`` is
    ``None``);
  - ``restore_version`` replaces the whole state by the state at the version's event cursor
    (its ``target_seq``); later events apply on top.

Nothing is deleted: every change event keeps a ``status`` (``active``, ``undone``,
``reverted`` or ``superseded``) for the changes view.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

import pandas as pd

from app.audit import (
    ADDED_FIELD,
    CLAIMS_ROW_LEVEL,
    REMOVED_FIELD,
    EditRecord,
    apply_layer_edit,
    frame_cell_value,
    rebuild_records,
    set_frame_value,
    to_jsonable,
)
from app.frames import claims_to_frame, exposures_to_frame
from pyre import Claims, Exposures, RIContractMetadata, RILayer

DATA_ENTITIES: tuple[str, ...] = ("claims", "exposures", "contract", "layers")
EVENT_ENTITIES: tuple[str, ...] = ("claims", "exposures", "layers", "contract", "settings")
EDIT_KINDS = frozenset({"set", "add_layer", "remove_layer", "setting"})
CHANGE_KINDS = EDIT_KINDS | {"load_dataset", "revert_cell", "revert_all", "restore_version"}
KINDS = CHANGE_KINDS | {"undo", "redo"}

ACTIVE, UNDONE, REVERTED, SUPERSEDED = "active", "undone", "reverted", "superseded"
# ``record_key`` of contract-metadata edits (there is one contract per project).
CONTRACT_KEY = "contract"


class ReplayError(ValueError):
    """The event log cannot be applied (e.g. an edit that no longer fits its data)."""


@dataclass(frozen=True)
class Event:
    """One row of ``edit_events``. Values are JSON-decoded (dates as ISO text)."""

    seq: int
    kind: str
    entity: Optional[str] = None
    record_key: Optional[str] = None
    field: Optional[str] = None
    old_value: Any = None
    new_value: Any = None
    target_seq: Optional[int] = None
    dataset_id: Optional[int] = None
    version_id: Optional[int] = None
    ts: str = ""
    user: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "user": self.user,
            "kind": self.kind,
            "entity": self.entity,
            "record_key": self.record_key,
            "field": self.field,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "target_seq": self.target_seq,
            "dataset_id": self.dataset_id,
            "version_id": self.version_id,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Event:
        return cls(
            seq=int(d["seq"]),
            kind=d["kind"],
            entity=d.get("entity"),
            record_key=d.get("record_key"),
            field=d.get("field"),
            old_value=d.get("old_value"),
            new_value=d.get("new_value"),
            target_seq=d.get("target_seq"),
            dataset_id=d.get("dataset_id"),
            version_id=d.get("version_id"),
            ts=d.get("ts") or "",
            user=d.get("user") or "",
        )


def _decode(entity: str, payload: Any) -> Any:
    try:
        if entity == "claims":
            return Claims.from_dict(payload)
        if entity == "exposures":
            return Exposures.from_dict(payload)
        if entity == "contract":
            return RIContractMetadata.from_dict(payload)
        if entity == "layers":
            return [RILayer.from_dict(d) for d in payload]
    except Exception as exc:
        raise ReplayError(f"{entity} dataset cannot be read: {exc}") from exc
    raise ReplayError(f"unknown dataset entity {entity!r}")


@dataclass(eq=False)
class Dataset:
    """An immutable original (one row of ``datasets``); ``payload`` is the pyre ``to_dict()``."""

    id: int
    entity: str
    payload: Any
    sha256: str
    source: str = ""
    loaded_at: str = ""
    loaded_by: str = ""
    _memo: dict = field(default_factory=dict, repr=False)

    def obj(self) -> Any:
        """The decoded pyre object (cached; a fresh list of layer copies for ``layers``)."""
        if "obj" not in self._memo:
            self._memo["obj"] = _decode(self.entity, self.payload)
        value = self._memo["obj"]
        if self.entity == "layers":
            return [copy.deepcopy(layer) for layer in value]
        return value

    def frame(self) -> Optional[pd.DataFrame]:
        """The editable-table frame of a claims/exposures dataset (cached; never mutate it)."""
        if self.entity not in ("claims", "exposures"):
            return None
        if "frame" not in self._memo:
            obj = self.obj()
            to_frame = claims_to_frame if self.entity == "claims" else exposures_to_frame
            self._memo["frame"] = to_frame(obj)
        frame: pd.DataFrame = self._memo["frame"]
        return frame

    def summary(self) -> str:
        if self.entity == "claims":
            return f"{len(self.payload.get('claims', []))} claim(s)"
        if self.entity == "exposures":
            return f"{len(self.payload.get('exposures', []))} exposure(s)"
        if self.entity == "layers":
            return f"{len(self.payload)} layer(s)"
        return f"contract {self.payload.get('contract_id', '')}".strip()


class MaterialCache:
    """Small LRU of ``(entity, dataset_id, active edit seqs) -> (frame, rebuilt object)``."""

    def __init__(self, size: int = 16) -> None:
        self._size = size
        self._items: OrderedDict[tuple, tuple[pd.DataFrame, Any]] = OrderedDict()

    def get(self, key: tuple) -> Optional[tuple[pd.DataFrame, Any]]:
        hit = self._items.get(key)
        if hit is not None:
            self._items.move_to_end(key)
        return hit

    def put(self, key: tuple, value: tuple[pd.DataFrame, Any]) -> None:
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._size:
            self._items.popitem(last=False)

    def discard(self, key: tuple) -> None:
        self._items.pop(key, None)


def cell_identity(entity: Optional[str], record_key: Optional[str], field: Optional[str]) -> tuple:
    """The cell an edit addresses: a claim-level claims column is one cell per claim."""
    if (
        entity == "claims"
        and field not in CLAIMS_ROW_LEVEL
        and record_key is not None
        and "|" in record_key
    ):
        return (entity, record_key.rsplit("|", 1)[0], field, "claim")
    return (entity, record_key, field)


# ---------------------------------------------------------------------------------------
# Pass 1: the undo/redo stacks over time.


@dataclass
class _History:
    undo: list[int]  # steps: change seqs, a group by its leader
    redo: list[int]
    at_cursor: dict[int, tuple[int, ...]]
    after: dict[int, tuple[int, ...]]
    members: dict[int, tuple[int, ...]] = field(default_factory=dict)  # leader -> group

    def expand(self, steps: Iterable[int]) -> list[int]:
        """The change seqs of ``steps`` (a group's leader stands for all its members)."""
        out: list[int] = []
        for seq in steps:
            out.extend(self.members.get(seq, (seq,)))
        return out


GROUP_LEADER = -1  # draft ``target_seq`` of a group member: "the first draft of this commit"


def group_leaders(events: Sequence[Event]) -> dict[int, int]:
    """``{member seq: leader seq}`` for every grouped ``set`` (see the module docstring);
    ``ReplayError`` for a member that does not directly follow its group."""
    leaders: dict[int, int] = {}
    previous: Optional[Event] = None
    for ev in events:
        if ev.kind == "set" and ev.target_seq is not None:
            leader = ev.target_seq
            after_leader = (previous is not None and previous.seq == leader
                            and previous.kind == "set" and previous.target_seq is None)
            after_member = previous is not None and leaders.get(previous.seq) == leader
            if not (after_leader or after_member):
                raise ReplayError(
                    f"set #{ev.seq} is grouped with #{leader} but does not follow its group"
                )
            leaders[ev.seq] = leader
        previous = ev
    return leaders


def _history(events: Sequence[Event], capture_after: Iterable[int] = ()) -> _History:
    cursors = sorted(
        {e.target_seq for e in events if e.kind == "restore_version" and e.target_seq is not None}
    )
    capture = set(capture_after)
    leaders = group_leaders(events)
    members: dict[int, tuple[int, ...]] = {}
    undo: list[int] = []
    redo: list[int] = []
    at_cursor: dict[int, tuple[int, ...]] = {}
    after: dict[int, tuple[int, ...]] = {}
    ci = 0
    for ev in events:
        while ci < len(cursors) and cursors[ci] < ev.seq:
            at_cursor[cursors[ci]] = tuple(undo)
            ci += 1
        if ev.kind not in KINDS:
            raise ReplayError(f"event #{ev.seq} has unknown kind {ev.kind!r}")
        if ev.seq in leaders:  # joins its leader's step (the top of the undo stack)
            leader = leaders[ev.seq]
            members[leader] = members.get(leader, (leader,)) + (ev.seq,)
        elif ev.kind == "undo":
            if not undo:
                raise ReplayError(f"undo #{ev.seq} has nothing to undo")
            if ev.target_seq is not None and ev.target_seq != undo[-1]:
                raise ReplayError(
                    f"undo #{ev.seq} targets #{ev.target_seq} but the latest change is #{undo[-1]}"
                )
            redo.append(undo.pop())
        elif ev.kind == "redo":
            if not redo:
                raise ReplayError(f"redo #{ev.seq} has nothing to redo")
            if ev.target_seq is not None and ev.target_seq != redo[-1]:
                raise ReplayError(
                    f"redo #{ev.seq} targets #{ev.target_seq} but the latest undo is #{redo[-1]}"
                )
            undo.append(redo.pop())
        else:
            undo.append(ev.seq)
            redo.clear()
        if ev.seq in capture:
            after[ev.seq] = tuple(undo)
    while ci < len(cursors):
        at_cursor[cursors[ci]] = tuple(undo)
        ci += 1
    return _History(undo, redo, at_cursor, after, members)


# ---------------------------------------------------------------------------------------
# Pass 2: fold the undo stack's effects into the effective originals + active edits.


@dataclass
class _Effective:
    datasets: dict[str, int] = field(default_factory=dict)  # entity -> active dataset id
    loaded_by: dict[str, int] = field(default_factory=dict)  # entity -> its load_dataset seq
    edits: list[int] = field(default_factory=list)  # active edit seqs, in application order
    reasons: dict[int, str] = field(default_factory=dict)  # seq -> why it is inactive

    def clone(self) -> _Effective:
        return _Effective(
            dict(self.datasets), dict(self.loaded_by), list(self.edits), dict(self.reasons)
        )


class _Folder:
    def __init__(self, by_seq: Mapping[int, Event], at_cursor: Mapping[int, tuple[int, ...]],
                 members: Optional[Mapping[int, tuple[int, ...]]] = None):
        self.by_seq = by_seq
        self.at_cursor = at_cursor
        self.members = members or {}
        self._memo: dict[int, _Effective] = {}

    def fold(self, stack: Sequence[int]) -> _Effective:
        eff = _Effective()
        for step in stack:
            for seq in self.members.get(step, (step,)):
                self._apply(eff, self.by_seq[seq])
        return eff

    def _version_state(self, ev: Event) -> _Effective:
        cursor = ev.target_seq
        if cursor is None or cursor >= ev.seq:
            raise ReplayError(f"restore_version #{ev.seq} has an invalid cursor {cursor!r}")
        if cursor not in self._memo:
            self._memo[cursor] = self.fold(self.at_cursor.get(cursor, ()))
        return self._memo[cursor].clone()

    def _deactivate(self, eff: _Effective, hit: Callable[[Event], bool], reason: str) -> None:
        keep = []
        for seq in eff.edits:
            if hit(self.by_seq[seq]):
                eff.reasons[seq] = reason
            else:
                keep.append(seq)
        eff.edits = keep

    def _apply(self, eff: _Effective, ev: Event) -> None:
        kind = ev.kind
        if kind in EDIT_KINDS:
            eff.edits.append(ev.seq)
            eff.reasons.pop(ev.seq, None)
        elif kind == "load_dataset":
            entity = ev.entity
            if entity not in DATA_ENTITIES or ev.dataset_id is None:
                raise ReplayError(f"load_dataset #{ev.seq} needs a data entity and a dataset")
            self._deactivate(eff, lambda e: e.entity == entity, SUPERSEDED)
            previous = eff.loaded_by.get(entity)
            if previous is not None:
                eff.reasons[previous] = SUPERSEDED
            eff.datasets[entity] = ev.dataset_id
            eff.loaded_by[entity] = ev.seq
            eff.reasons.pop(ev.seq, None)
        elif kind == "revert_cell":
            self._deactivate(eff, _revert_cell_matcher(ev), REVERTED)
        elif kind == "revert_all":
            entity = ev.entity
            self._deactivate(eff, lambda e: entity is None or e.entity == entity, REVERTED)
        elif kind == "restore_version":
            base = self._version_state(ev)
            kept = set(base.edits)
            dropped = {s: REVERTED for s in eff.edits if s not in kept}
            dropped.update(
                {s: REVERTED for e, s in eff.loaded_by.items() if base.loaded_by.get(e) != s}
            )
            reasons = {**eff.reasons, **base.reasons, **dropped}
            for seq in [*base.edits, *base.loaded_by.values()]:
                reasons.pop(seq, None)
            eff.datasets, eff.loaded_by = base.datasets, base.loaded_by
            eff.edits, eff.reasons = base.edits, reasons
        else:  # pragma: no cover - undo/redo never reach the fold
            raise ReplayError(f"event #{ev.seq} ({kind}) is not a change")


def _revert_cell_matcher(ev: Event) -> Callable[[Event], bool]:
    if ev.entity == "layers" and ev.field == ADDED_FIELD:
        return lambda e: e.entity == "layers" and e.record_key == ev.record_key
    if ev.entity == "layers" and ev.field == REMOVED_FIELD:
        return lambda e: e.kind == "remove_layer" and e.record_key == ev.record_key
    ident = cell_identity(ev.entity, ev.record_key, ev.field)
    return lambda e: cell_identity(e.entity, e.record_key, e.field) == ident


# ---------------------------------------------------------------------------------------
# Pass 3: materialise the current pyre objects.


def _frame_entity(
    entity: str,
    ds: Optional[Dataset],
    edits: list[Event],
    cache: Optional[MaterialCache],
) -> tuple[Any, Optional[pd.DataFrame], Any]:
    """``(current, current_frame, original)`` of claims/exposures."""
    if ds is None:
        if edits:
            raise ReplayError(f"{len(edits)} {entity} edit(s) but no {entity} dataset is loaded")
        return None, None, None
    original = ds.obj()
    if not edits:
        return original, ds.frame(), original
    seqs = tuple(e.seq for e in edits)
    key = (entity, ds.id, seqs)
    hit = cache.get(key) if cache is not None else None
    if hit is not None:
        return hit[1], hit[0], original
    prefix = cache.get((entity, ds.id, seqs[:-1])) if cache is not None and len(seqs) > 1 else None
    if prefix is not None:
        frame, todo, base_obj = prefix[0].copy(deep=True), edits[-1:], prefix[1]
    else:
        base = ds.frame()
        assert base is not None
        frame, todo, base_obj = base.copy(deep=True), edits, original
    for e in todo:
        if e.kind != "set" or e.record_key is None or e.field is None:
            raise ReplayError(f"event #{e.seq} ({e.kind}) cannot edit {entity}")
        try:
            set_frame_value(frame, entity, e.record_key, e.field, e.new_value)
        except (KeyError, ValueError, TypeError) as exc:
            raise ReplayError(
                f"edit #{e.seq} ({entity} {e.record_key} {e.field}) no longer applies: {exc}"
            ) from exc
    touched = [
        (e.record_key or "").rsplit("|", 1)[0] if entity == "claims" else e.record_key
        for e in todo
    ]
    try:  # only the edited claims/exposures are rebuilt; the rest are reused
        current = rebuild_records(entity, frame, base_obj, touched)
    except Exception as exc:
        raise ReplayError(f"the {entity} edits give invalid data: {exc}") from exc
    if cache is not None:
        cache.put(key, (frame, current))
    return current, frame, original


def _contract(ds: Optional[Dataset], edits: list[Event]) -> tuple[Any, Any]:
    if ds is None:
        if edits:
            raise ReplayError("contract edits but no contract is loaded")
        return None, None
    original = ds.obj()
    if not edits:
        return original, original
    d = copy.deepcopy(ds.payload)
    for e in edits:
        if e.kind != "set" or e.field not in d:
            raise ReplayError(f"edit #{e.seq} is not a contract field edit ({e.field!r})")
        d[e.field] = copy.deepcopy(e.new_value)
    try:
        return RIContractMetadata.from_dict(d), original
    except Exception as exc:
        raise ReplayError(f"the contract edits give an invalid contract: {exc}") from exc


def _layers(ds: Optional[Dataset], edits: list[Event]) -> tuple[list[RILayer], list[RILayer]]:
    original = ds.obj() if ds is not None else []
    layers = ds.obj() if ds is not None else []
    for e in edits:
        try:
            layer_id = int(e.record_key or "")
        except ValueError as exc:
            raise ReplayError(f"edit #{e.seq} has an invalid layer id {e.record_key!r}") from exc
        ids = [layer.layer_id for layer in layers]
        if e.kind == "set":
            try:
                layers, _ = apply_layer_edit(layers, layer_id, e.field or "", e.new_value)
            except (KeyError, ValueError, TypeError) as exc:
                raise ReplayError(
                    f"edit #{e.seq} (layer {layer_id} {e.field}) no longer applies: {exc}"
                ) from exc
        elif e.kind == "add_layer":
            if layer_id in ids:
                raise ReplayError(f"edit #{e.seq} adds layer {layer_id}, which already exists")
            try:
                layers = [*layers, RILayer.from_dict(e.new_value)]
            except Exception as exc:
                raise ReplayError(f"edit #{e.seq} adds an invalid layer: {exc}") from exc
        elif e.kind == "remove_layer":
            if layer_id not in ids:
                raise ReplayError(f"edit #{e.seq} removes layer {layer_id}, which does not exist")
            layers = [layer for layer in layers if layer.layer_id != layer_id]
        else:
            raise ReplayError(f"event #{e.seq} ({e.kind}) cannot edit layers")
    return layers, original


# ---------------------------------------------------------------------------------------
# The result.


@dataclass
class ReplayState:
    """Current data (originals + active edits) plus the undo/redo bookkeeping."""

    claims: Optional[Claims] = None
    exposures: Optional[Exposures] = None
    contract_metadata: Optional[RIContractMetadata] = None
    layers: list[RILayer] = field(default_factory=list)
    settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    claims_frame: Optional[pd.DataFrame] = None
    exposures_frame: Optional[pd.DataFrame] = None
    original_claims: Optional[Claims] = None
    original_exposures: Optional[Exposures] = None
    original_contract: Optional[RIContractMetadata] = None
    original_layers: list[RILayer] = field(default_factory=list)
    datasets: dict[str, Dataset] = field(default_factory=dict)  # active original per entity
    load_seqs: dict[str, int] = field(default_factory=dict)  # entity -> its load_dataset seq
    active: list[Event] = field(default_factory=list)  # active edits, in application order
    undo_stack: list[int] = field(default_factory=list)
    redo_stack: list[int] = field(default_factory=list)
    status: dict[int, str] = field(default_factory=dict)  # every change event's status
    cursor: int = 0  # the last seq replayed

    @property
    def dataset_ids(self) -> dict[str, int]:
        return {entity: ds.id for entity, ds in self.datasets.items()}

    @property
    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self.redo_stack)

    def edit_records(self) -> list[EditRecord]:
        """Active edits as ``EditRecord`` (the workbench ``edit_log``), in order."""
        records = []
        for e in self.active:
            fld = e.field or ""
            if e.kind == "add_layer":
                fld = ADDED_FIELD
            elif e.kind == "remove_layer":
                fld = REMOVED_FIELD
            records.append(
                EditRecord(
                    entity=e.entity or "",
                    record_key=e.record_key or "",
                    field=fld,
                    old_value=e.old_value,
                    new_value=e.new_value,
                    edited_at=e.ts,
                    edited_by=e.user,
                )
            )
        return records

    def input_keys(self) -> dict[str, str]:
        """A cheap identity per calculation input: ``claims``, ``exposures``, ``contract``,
        ``layers`` and ``settings.<model>``. Equal keys mean equal content (the same active
        original with the same active edits); a changed key means that input changed.

        The key hashes the active edits' *content* (kind, cell, new value, in order), not
        their seq numbers: seqs are only unique within one project, and calculation memos
        outlive an open project (two projects from the same data, each with a different
        edit at seq 5, must not share results)."""
        keys: dict[str, str] = {}
        for entity in DATA_ENTITIES:
            ds = self.datasets.get(entity)
            keys[entity] = _content_key(
                ds.sha256 if ds else None, [e for e in self.active if e.entity == entity]
            )
        models = sorted(
            {e.record_key for e in self.active if e.entity == "settings" and e.record_key}
        )
        for model in models:
            keys[f"settings.{model}"] = _content_key(
                None, [e for e in self.active if e.entity == "settings" and e.record_key == model]
            )
        return keys

    def original_input_keys(self) -> dict[str, str]:
        """``input_keys()`` of the active originals with no edits (equal to ``input_keys()``
        for an entity without active edits)."""
        return {entity: _content_key(ds.sha256, []) for entity, ds in self.datasets.items()}

    def inputs_payload(self) -> dict[str, Any]:
        """Current inputs as a schema-1 snapshot payload (as ``app.db`` and exports use)."""
        return _snapshot_payload(self.claims, self.exposures, self.contract_metadata, self.layers)

    def original_inputs_payload(self) -> dict[str, Any]:
        return _snapshot_payload(
            self.original_claims,
            self.original_exposures,
            self.original_contract,
            self.original_layers,
        )


def _content_key(dataset_sha: Optional[str], edits: Sequence[Event]) -> str:
    """sha256 of an original's sha256 plus the ordered content of the edits applied to it
    (what replay derives the current data from)."""
    content = [dataset_sha, [[e.kind, e.record_key, e.field, e.new_value] for e in edits]]
    text = json.dumps(to_jsonable(content), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _snapshot_payload(claims: Any, exposures: Any, contract: Any, layers: list) -> dict[str, Any]:
    payload = {
        "schema": 1,
        "claims": claims.to_dict() if claims is not None else None,
        "exposures": exposures.to_dict() if exposures is not None else None,
        "contract_metadata": contract.to_dict() if contract is not None else None,
        "layers": [layer.to_dict() for layer in layers],
    }
    result: dict[str, Any] = json.loads(json.dumps(payload))  # canonical JSON types
    return result


def _active_dataset(
    entity: str, eff: _Effective, datasets: Mapping[int, Dataset]
) -> Optional[Dataset]:
    dataset_id = eff.datasets.get(entity)
    if dataset_id is None:
        return None
    if dataset_id not in datasets:
        raise ReplayError(f"{entity} dataset #{dataset_id} is missing")
    return datasets[dataset_id]


def _ordered(events: Iterable[Event]) -> list[Event]:
    ordered = sorted(events, key=lambda e: e.seq)
    for a, b in zip(ordered, ordered[1:], strict=False):
        if a.seq == b.seq:
            raise ReplayError(f"duplicate event seq {a.seq}")
    return ordered


def replay(
    datasets: Mapping[int, Dataset],
    events: Iterable[Event],
    *,
    cache: Optional[MaterialCache] = None,
) -> ReplayState:
    """Apply ``events`` (any order; sorted by seq) to ``datasets``; raises ``ReplayError``."""
    ordered = _ordered(events)
    by_seq = {e.seq: e for e in ordered}
    hist = _history(ordered)
    folder = _Folder(by_seq, hist.at_cursor, hist.members)
    eff = folder.fold(hist.undo)

    active = [by_seq[s] for s in eff.edits]
    state = ReplayState(undo_stack=list(hist.undo), redo_stack=list(hist.redo))
    state.cursor = ordered[-1].seq if ordered else 0
    state.active = active
    for entity in DATA_ENTITIES:
        ds = _active_dataset(entity, eff, datasets)
        if ds is not None:
            state.datasets[entity] = ds
    state.load_seqs = dict(eff.loaded_by)

    def of(entity: str) -> list[Event]:
        return [e for e in active if e.entity == entity]

    state.claims, state.claims_frame, state.original_claims = _frame_entity(
        "claims", state.datasets.get("claims"), of("claims"), cache
    )
    state.exposures, state.exposures_frame, state.original_exposures = _frame_entity(
        "exposures", state.datasets.get("exposures"), of("exposures"), cache
    )
    state.contract_metadata, state.original_contract = _contract(
        state.datasets.get("contract"), of("contract")
    )
    state.layers, state.original_layers = _layers(state.datasets.get("layers"), of("layers"))
    for e in of("settings"):
        if e.record_key is None or e.field is None:
            raise ReplayError(f"setting #{e.seq} needs a model key and a field")
        state.settings.setdefault(e.record_key, {})[e.field] = copy.deepcopy(e.new_value)

    stack = set(hist.expand(hist.undo))
    active_edits = set(eff.edits)
    active_loads = set(eff.loaded_by.values())
    for e in ordered:
        if e.kind not in CHANGE_KINDS:
            continue
        if e.kind in EDIT_KINDS:
            if e.seq in active_edits:
                status = ACTIVE
            else:
                status = eff.reasons.get(e.seq, REVERTED) if e.seq in stack else UNDONE
        elif e.kind == "load_dataset":
            if e.seq in active_loads:
                status = ACTIVE
            else:
                status = eff.reasons.get(e.seq, SUPERSEDED) if e.seq in stack else UNDONE
        else:
            status = ACTIVE if e.seq in stack else UNDONE
        state.status[e.seq] = status
    return state


# ---------------------------------------------------------------------------------------
# Views: cell values, cell history, change rows.


def dataset_value(ds: Optional[Dataset], entity: str, record_key: str, field: str) -> Any:
    """A cell's value in an original dataset (JSON-able; ``None`` if absent)."""
    if ds is None:
        return None
    if entity in ("claims", "exposures"):
        cells = ds._memo.setdefault("cells", {})
        if (record_key, field) not in cells:
            frame = ds.frame()
            cells[(record_key, field)] = (
                None if frame is None else frame_cell_value(frame, entity, record_key, field)
            )
        return cells[(record_key, field)]
    if entity == "contract":
        return ds.payload.get(field)
    if entity == "layers":
        layer = next((d for d in ds.payload if str(d.get("layer_id")) == record_key), None)
        if layer is None:
            return None
        return layer if field in (ADDED_FIELD, REMOVED_FIELD) else layer.get(field)
    return None


def current_value(state: ReplayState, entity: str, record_key: str, field: str) -> Any:
    """A cell's current value (JSON-able; ``None`` if absent)."""
    if entity in ("claims", "exposures"):
        frame = state.claims_frame if entity == "claims" else state.exposures_frame
        return None if frame is None else frame_cell_value(frame, entity, record_key, field)
    if entity == "contract":
        meta = state.contract_metadata
        return None if meta is None else to_jsonable(meta.to_dict().get(field))
    if entity == "layers":
        layer = next((lyr for lyr in state.layers if str(lyr.layer_id) == record_key), None)
        if layer is None:
            return None
        d = json.loads(json.dumps(layer.to_dict()))
        return d if field in (ADDED_FIELD, REMOVED_FIELD) else d.get(field)
    if entity == "settings":
        return state.settings.get(record_key, {}).get(field)
    return None


def original_value(state: ReplayState, entity: str, record_key: str, field: str) -> Any:
    return dataset_value(state.datasets.get(entity), entity, record_key, field)


def _touches(e: Event, entity: str, record_key: str, field: str) -> bool:
    if e.entity != entity:
        return False
    if entity == "layers" and e.record_key == record_key:
        return True
    return cell_identity(e.entity, e.record_key, e.field) == cell_identity(
        entity, record_key, field
    )


def _value_from(
    eff: _Effective,
    datasets: Mapping[int, Dataset],
    by_seq: Mapping[int, Event],
    entity: str,
    record_key: str,
    field: str,
) -> Any:
    ds = None
    if entity in DATA_ENTITIES and entity in eff.datasets:
        ds = datasets.get(eff.datasets[entity])
    value = dataset_value(ds, entity, record_key, field)
    ident = cell_identity(entity, record_key, field)
    for seq in eff.edits:
        e = by_seq[seq]
        if e.entity != entity:
            continue
        if entity == "layers" and e.record_key == record_key:
            if e.kind == "add_layer":
                value = e.new_value if field in (ADDED_FIELD, REMOVED_FIELD) else (
                    e.new_value or {}
                ).get(field)
            elif e.kind == "remove_layer":
                value = None
            elif e.field == field:
                value = e.new_value
        elif cell_identity(e.entity, e.record_key, e.field) == ident:
            value = e.new_value
    return value


def cell_history(
    datasets: Mapping[int, Dataset],
    events: Iterable[Event],
    entity: str,
    record_key: str,
    field: str,
) -> list[dict[str, Any]]:
    """Every value one cell has had, oldest first: ``{seq, ts, user, kind, value}`` rows.

    A row is emitted each time the cell's effective value changes (its original appears
    with the ``load_dataset`` that brought it in).
    """
    ordered = _ordered(events)
    by_seq = {e.seq: e for e in ordered}
    leaders = group_leaders(ordered)
    relevant: set[int] = set()
    steps: set[int] = set()  # undo/redo targets that touch the cell (a group by its leader)
    for e in ordered:
        if e.kind in ("undo", "redo"):
            if e.target_seq in relevant or e.target_seq in steps:
                relevant.add(e.seq)
        elif e.kind == "restore_version":
            relevant.add(e.seq)
        elif e.kind == "load_dataset":
            if e.entity == entity:
                relevant.add(e.seq)
        elif e.kind == "revert_all":
            if e.entity is None or e.entity == entity:
                relevant.add(e.seq)
        elif _touches(e, entity, record_key, field):
            relevant.add(e.seq)
            steps.add(leaders.get(e.seq, e.seq))
    hist = _history(ordered, capture_after=relevant)
    folder = _Folder(by_seq, hist.at_cursor, hist.members)
    rows: list[dict[str, Any]] = []
    last: Any = None
    for seq in sorted(relevant):
        value = _value_from(
            folder.fold(hist.after[seq]), datasets, by_seq, entity, record_key, field
        )
        if rows and value == last:
            continue
        if not rows and value is None and by_seq[seq].kind not in EDIT_KINDS:
            continue
        e = by_seq[seq]
        rows.append({"seq": seq, "ts": e.ts, "user": e.user, "kind": e.kind, "value": value})
        last = value
    return rows


def display(value: Any) -> str:
    """Display text for a stored value: blank for none, strings as-is, else JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


CHANGE_COLUMNS = [
    "seq", "ts", "user", "kind", "entity", "record_key", "field",
    "original", "before", "after", "status",
]


def change_rows(
    datasets: Mapping[int, Dataset], events: Iterable[Event], state: ReplayState
) -> list[dict[str, Any]]:
    """One row per change event (``CHANGE_COLUMNS``), oldest first; values as display text."""
    rows = []
    for e in _ordered(events):
        if e.kind not in CHANGE_KINDS:
            continue
        original: Any = None
        before, after = display(e.old_value), display(e.new_value)
        if e.kind in ("set", "revert_cell", "remove_layer") and e.entity in DATA_ENTITIES:
            ds = datasets.get(e.dataset_id) if e.dataset_id is not None else None
            original = dataset_value(ds, e.entity or "", e.record_key or "", e.field or "")
        elif e.kind == "load_dataset":
            new_ds = datasets.get(e.dataset_id) if e.dataset_id is not None else None
            old = e.old_value if isinstance(e.old_value, dict) else {}
            old_id = old.get("dataset_id")
            old_ds = datasets.get(int(old_id)) if old_id else None
            source = e.new_value.get("source", "") if isinstance(e.new_value, dict) else ""
            before = "" if old_ds is None else f"dataset #{old_ds.id}: {old_ds.summary()}"
            after = "" if new_ds is None else f"dataset #{new_ds.id}: {new_ds.summary()}"
            after += f" ({source})" if source else ""
        elif e.kind == "restore_version" and isinstance(e.new_value, dict):
            after = str(e.new_value.get("label", ""))
            if e.version_id is not None:
                after = f"version #{e.version_id}: {after}"
        rows.append(
            {
                "seq": e.seq,
                "ts": e.ts,
                "user": e.user,
                "kind": e.kind,
                "entity": e.entity or "",
                "record_key": e.record_key or "",
                "field": e.field or "",
                "original": display(original),
                "before": before,
                "after": after,
                "status": state.status.get(e.seq, UNDONE),
            }
        )
    return rows


def describe(e: Event) -> str:
    """A short human description of a change event (for Undo/Redo tooltips)."""
    if e.kind == "set":
        return f"{e.entity} {e.record_key} {e.field} -> {display(e.new_value)}"
    if e.kind == "setting":
        return f"{e.record_key} setting {e.field} -> {display(e.new_value)}"
    if e.kind == "add_layer":
        return f"add layer {e.record_key}"
    if e.kind == "remove_layer":
        return f"remove layer {e.record_key}"
    if e.kind == "load_dataset":
        source = (e.new_value or {}).get("source", "") if isinstance(e.new_value, dict) else ""
        return f"load {e.entity} ({source})" if source else f"load {e.entity}"
    if e.kind == "revert_cell":
        return f"revert {e.entity} {e.record_key} {e.field}"
    if e.kind == "revert_all":
        return f"revert all {e.entity} edits" if e.entity else "revert all edits"
    if e.kind == "restore_version":
        return f"restore version {e.version_id}"
    return e.kind
