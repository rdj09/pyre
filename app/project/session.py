"""Validated commands over an open project (Panel-free).

Every command validates first (``app.audit.apply_*_edit`` for cell edits, then a trial
``replay`` of the log with the new event(s) appended), then commits the event(s) to
``project.db`` in one transaction, and only then updates ``self.state``. A rejected command
raises ``EditRejected`` (a ``ValueError``) and stores nothing. Commands that change nothing
return ``None`` / ``[]`` and store nothing.
"""

from __future__ import annotations

import contextlib
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from app.audit import (
    ADDED_FIELD,
    REMOVED_FIELD,
    apply_claims_edit,
    apply_exposures_edit,
    apply_layer_edit,
    to_jsonable,
)
from app.models_service import validate_settings
from app.notes import NoteRecord
from app.project import events as ev
from app.project.events import CONTRACT_KEY, Dataset, Event, ReplayError, ReplayState
from app.project.store import (
    ProjectError,
    ProjectStore,
    canonical_json,
    current_user,
    now,
    sha256_json,
    sha256_text,
)
from pyre import RILayer

log = logging.getLogger(__name__)
Listener = Callable[[ReplayState, Sequence[Event]], None]


class EditRejected(ValueError):  # noqa: N818 - reads as a verdict
    """A command was refused; nothing was stored."""


def _payload(entity: str, data: Any) -> Any:
    if entity == "layers":
        return [x.to_dict() if hasattr(x, "to_dict") else x for x in data]
    return data.to_dict() if hasattr(data, "to_dict") else data


def _json(value: Any) -> Any:
    """``value`` as canonical JSON types (what the event log stores and replay sees)."""
    return None if value is None else json.loads(canonical_json(value))


class ProjectSession:
    """An open project plus its current ``ReplayState``. ``state`` is always the replay of
    everything committed so far."""

    def __init__(self, store: ProjectStore):
        self.store = store
        self._stamp: Optional[tuple[str, str]] = None
        self._listeners: list[Listener] = []
        self.last_export_error: Optional[str] = None
        try:
            self.state: ReplayState = store.replay()
        except ReplayError as exc:
            store.close()
            raise ProjectError(f"{store.path} cannot be replayed: {exc}") from exc

    # -- lifecycle ---------------------------------------------------------------------

    @classmethod
    def create(cls, path: Path | str, name: Optional[str] = None) -> ProjectSession:
        return cls(ProjectStore.create(path, name))

    @classmethod
    def open(cls, path: Path | str, *, force: bool = False) -> ProjectSession:
        """``ProjectLockedElsewhere`` if another computer has it open (``force``: open it
        anyway, see ``ProjectStore.open``)."""
        return cls(ProjectStore.open(path, force=force))

    @property
    def path(self) -> Path:
        return self.store.path

    @property
    def name(self) -> str:
        return self.store.name

    @property
    def lock_warning(self) -> Optional[str]:
        return self.store.lock_warning

    def close(self) -> None:
        self.store.close()

    def refresh(self) -> None:
        """Re-read the log (e.g. after another process wrote to it)."""
        self.state = self.store.replay()
        self._notify([])

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener(state, committed_events)`` after every committed change (and on
        ``refresh``, with no events). Returns a function that unsubscribes it.

        Listeners run after the commit and after ``self.state`` is updated; an exception in
        one is logged, never raised (the change is already stored).
        """
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _notify(self, committed: Sequence[Event]) -> None:
        for listener in list(self._listeners):
            try:
                listener(self.state, committed)
            except Exception:  # pragma: no cover - defensive; logged for the developer
                log.exception("project listener %r failed", listener)

    @contextlib.contextmanager
    def stamped(self, ts: Optional[str], user: Optional[str]) -> Iterator[None]:
        """Commands inside stamp their events with this time/user (legacy import)."""
        previous = self._stamp
        self._stamp = (ts or now(), user or current_user())
        try:
            yield
        finally:
            self._stamp = previous

    # -- the commit path ---------------------------------------------------------------

    def _commit(
        self,
        drafts: Sequence[Event],
        new_datasets: Sequence[tuple[str, Any, str]] = (),
        hint: Optional[tuple[str, Any, Any]] = None,
    ) -> list[Event]:
        """Trial-replay ``drafts`` (a negative ``dataset_id`` names ``new_datasets[-id-1]``),
        commit them, then adopt the trial state."""
        datasets = self.store.datasets()
        events = self.store.events()
        last = events[-1].seq if events else 0
        provisional: dict[int, Dataset] = {}
        resolved: list[int] = []
        next_id = max(datasets, default=0) + 1
        for entity, payload, source in new_datasets:
            text = canonical_json(payload)
            sha = sha256_text(text)
            existing = self.store.find_dataset(entity, sha)
            if existing is not None:
                resolved.append(existing.id)
                continue
            provisional[next_id] = Dataset(next_id, entity, json.loads(text), sha, source)
            resolved.append(next_id)
            next_id += 1
        ts, user = self._stamp or (now(), current_user())
        trial_events = []
        for i, d in enumerate(drafts):
            dataset_id = d.dataset_id
            if dataset_id is not None and dataset_id < 0:
                dataset_id = resolved[-dataset_id - 1]
            target = d.target_seq
            if d.kind == "set" and target == ev.GROUP_LEADER:  # grouped with the first draft
                target = last + 1
            trial_events.append(
                replace(
                    d, seq=last + i + 1, dataset_id=dataset_id, ts=d.ts or ts,
                    user=d.user or user, target_seq=target,
                )
            )
        # The edited frame, cached for the trial replay under the seq this edit will get. It
        # names that seq's content, so it must go if the edit is not stored under it.
        hint_key: Optional[tuple] = None
        if hint is not None:
            entity, frame, rebuilt = hint
            ds = self.state.datasets.get(entity)
            if ds is not None:
                prior = tuple(e.seq for e in self.state.active if e.entity == entity)
                hint_key = (entity, ds.id, (*prior, last + 1))
                self.store.cache.put(hint_key, (frame, rebuilt))
        try:
            trial = ev.replay(
                {**datasets, **provisional}, [*events, *trial_events], cache=self.store.cache
            )
        except ReplayError as exc:
            if hint_key is not None:
                self.store.cache.discard(hint_key)
            raise EditRejected(str(exc)) from exc
        to_store = [
            replace(t, dataset_id=d.dataset_id) if (d.dataset_id or 0) < 0 else t
            for t, d in zip(trial_events, drafts, strict=True)
        ]
        try:
            stored, committed = self.store.commit(new_datasets, to_store)
        except ProjectError as exc:  # another writer got in first
            if hint_key is not None:
                self.store.cache.discard(hint_key)
            self.state = self.store.replay()
            raise EditRejected(f"the project changed elsewhere; try again ({exc})") from exc
        if [e.seq for e in committed] != [e.seq for e in trial_events] or [
            e.dataset_id for e in committed
        ] != [e.dataset_id for e in trial_events]:
            if hint_key is not None:
                self.store.cache.discard(hint_key)
            self.state = self.store.replay()
        else:
            self.state = trial
        self._notify(committed)
        return committed

    # -- data --------------------------------------------------------------------------

    def load(self, entity: str, data: Any, source: str) -> Event:
        """Store ``data`` (a pyre object, or a list of layers) as a new active original."""
        return self.load_many([(entity, data, source)])[0]

    def load_many(self, items: Sequence[tuple[str, Any, str]]) -> list[Event]:
        """Load several originals atomically (e.g. demo claims + exposures)."""
        new = []
        drafts = []
        for i, (entity, data, source) in enumerate(items):
            if entity not in ev.DATA_ENTITIES:
                raise EditRejected(f"cannot load {entity!r}")
            payload = _payload(entity, data)
            previous = self.state.datasets.get(entity)
            new.append((entity, payload, source))
            drafts.append(
                Event(
                    seq=0, kind="load_dataset", entity=entity, dataset_id=-(i + 1),
                    old_value=None if previous is None else {
                        "dataset_id": previous.id, "sha256": previous.sha256,
                    },
                    new_value={"source": source, "sha256": sha256_json(payload)},
                )
            )
        return self._commit(drafts, new_datasets=new)

    def _dataset_id(self, entity: str) -> Optional[int]:
        ds = self.state.datasets.get(entity)
        return None if ds is None else ds.id

    def set_cell(self, entity: str, row: int, column: str, value: Any) -> Optional[Event]:
        """Edit one claims/exposures cell (positional ``row`` of the current frame).

        ``KeyError``/``ValueError``/``TypeError``/``IndexError`` from ``apply_*_edit`` (or
        ``EditRejected``) when invalid; ``None`` for a no-op.
        """
        frame = self.state.claims_frame if entity == "claims" else self.state.exposures_frame
        if entity not in ("claims", "exposures"):
            raise EditRejected(f"cells of {entity!r} are not edited by row")
        if frame is None:
            raise EditRejected(f"no {entity} loaded")
        rebuilt: Any
        if entity == "claims":
            new_frame, rebuilt, rec = apply_claims_edit(frame, row, column, value,
                                                        self.state.claims)
        else:
            new_frame, rebuilt, rec = apply_exposures_edit(frame, row, column, value,
                                                           self.state.exposures)
        if rec is None:
            return None
        draft = Event(
            seq=0, kind="set", entity=entity, record_key=rec.record_key, field=column,
            old_value=to_jsonable(rec.old_value), new_value=to_jsonable(rec.new_value),
            dataset_id=self._dataset_id(entity),
        )
        return self._commit([draft], hint=(entity, new_frame, rebuilt))[0]

    def set_cells(
        self, entity: str, cells: Sequence[tuple[int, str, Any]]
    ) -> list[Event]:
        """Edit several claims/exposures cells as ONE change -- one undo step (a paste).

        ``cells``: ``(positional row, column, value)`` in order; each is validated against the
        frame as the earlier ones left it, so the whole paste is accepted or none of it.
        No-op cells are skipped; a cell named twice is refused. Returns the stored events
        (``[]`` when nothing changed); the first leads the group, the rest name it.
        """
        if entity not in ("claims", "exposures"):
            raise EditRejected(f"cells of {entity!r} are not edited by row")
        frame = self.state.claims_frame if entity == "claims" else self.state.exposures_frame
        if frame is None:
            raise EditRejected(f"no {entity} loaded")
        current: Any = self.state.claims if entity == "claims" else self.state.exposures
        apply = apply_claims_edit if entity == "claims" else apply_exposures_edit
        drafts: list[Event] = []
        seen: set[tuple] = set()
        for row, column, value in cells:
            frame, current, rec = apply(frame, row, column, value, current)
            if rec is None:
                continue
            ident = ev.cell_identity(entity, rec.record_key, column)
            if ident in seen:
                raise EditRejected(f"{rec.record_key} {column} is pasted more than once")
            seen.add(ident)
            drafts.append(Event(
                seq=0, kind="set", entity=entity, record_key=rec.record_key, field=column,
                old_value=to_jsonable(rec.old_value), new_value=to_jsonable(rec.new_value),
                dataset_id=self._dataset_id(entity),
                target_seq=ev.GROUP_LEADER if drafts else None,
            ))
        if not drafts:
            return []
        hint = (entity, frame, current) if len(drafts) == 1 else None
        return self._commit(drafts, hint=hint)

    def group_size(self, seq: int) -> int:
        """How many cell edits the change ``seq`` made (a paste's leader: all of them)."""
        return 1 + sum(1 for e in self.store.events() if e.kind == "set" and e.target_seq == seq)

    def row_of(self, entity: str, record_key: str) -> int:
        """Positional row of a record key in the current claims/exposures frame."""
        frame = self.state.claims_frame if entity == "claims" else self.state.exposures_frame
        if frame is None:
            raise EditRejected(f"no {entity} loaded")
        if entity == "claims":
            claim_id, month = record_key.rsplit("|", 1)
            hits = (frame["claim_id"].astype(str) == claim_id) & (
                frame["development_month"].astype(int) == int(month)
            )
        else:
            hits = frame["exposure_id"].astype(str) == record_key
        positions = [i for i, hit in enumerate(hits) if hit]
        if not positions:
            raise EditRejected(f"{entity} record {record_key!r} not found")
        return positions[0]

    def layers_setup_phase(self) -> bool:
        """True while the layers are still being set up (Ruling L, as without a project).

        Setup ends once, after the active layers original was loaded, a layer is edited, a
        version is saved or a version is restored. During setup an added/removed layer
        replaces the layers original (so "revert all" keeps the configured layers);
        afterwards it is an ``add_layer`` / ``remove_layer`` edit.
        """
        loaded = self.state.load_seqs.get("layers", 0)
        for e in self.store.events():
            if e.seq <= loaded:
                continue
            if e.kind == "restore_version":
                return False
            if e.entity == "layers" and e.kind in ("set", "add_layer", "remove_layer"):
                return False
        return not (loaded and any(v.event_cursor >= loaded for v in self.store.list_versions()))

    def set_layer_field(self, layer_id: int, column: str, value: Any) -> Optional[Event]:
        new_layers, rec = apply_layer_edit(self.state.layers, layer_id, column, value)
        if rec is None:
            return None
        draft = Event(
            seq=0, kind="set", entity="layers", record_key=str(layer_id), field=column,
            old_value=_json(rec.old_value), new_value=_json(rec.new_value),
            dataset_id=self._dataset_id("layers"),
        )
        return self._commit([draft])[0]

    def set_layer_fields(self, layer_id: int, values: Mapping[str, Any]) -> list[Event]:
        """Edit several fields of one layer as ONE change (one undo step) -- e.g. the
        number of reinstatements with their rates. Validated in order, all or nothing;
        no-op fields are skipped. Returns the stored events (``[]``: nothing changed)."""
        layers = list(self.state.layers)
        drafts: list[Event] = []
        for column, value in values.items():
            layers, rec = apply_layer_edit(layers, layer_id, column, value)
            if rec is None:
                continue
            drafts.append(Event(
                seq=0, kind="set", entity="layers", record_key=str(layer_id), field=column,
                old_value=_json(rec.old_value), new_value=_json(rec.new_value),
                dataset_id=self._dataset_id("layers"),
                target_seq=ev.GROUP_LEADER if drafts else None,
            ))
        return self._commit(drafts) if drafts else []

    def add_layer(self, layer: RILayer, *, as_edit: Optional[bool] = None) -> Event:
        """Add a layer (``as_edit``: force an ``add_layer`` edit, else by setup phase)."""
        if any(existing.layer_id == layer.layer_id for existing in self.state.layers):
            raise EditRejected(
                f"Layer ID {layer.layer_id} is already used -- choose a different Layer ID."
            )
        if not as_edit and (as_edit is False or self.layers_setup_phase()):
            return self.load("layers", [*self.state.layers, layer], f"form: add layer "
                             f"{layer.layer_id}")
        draft = Event(
            seq=0, kind="add_layer", entity="layers", record_key=str(layer.layer_id),
            field=ADDED_FIELD, new_value=_json(layer.to_dict()),
            dataset_id=self._dataset_id("layers"),
        )
        return self._commit([draft])[0]

    def remove_layer(self, layer_id: int, *, as_edit: Optional[bool] = None) -> Event:
        layer = next((lyr for lyr in self.state.layers if lyr.layer_id == layer_id), None)
        if layer is None:
            raise EditRejected(f"there is no layer {layer_id}")
        if not as_edit and (as_edit is False or self.layers_setup_phase()):
            keep = [lyr for lyr in self.state.layers if lyr.layer_id != layer_id]
            return self.load("layers", keep, f"form: remove layer {layer_id}")
        draft = Event(
            seq=0, kind="remove_layer", entity="layers", record_key=str(layer_id),
            field=REMOVED_FIELD, old_value=_json(layer.to_dict()),
            dataset_id=self._dataset_id("layers"),
        )
        return self._commit([draft])[0]

    def set_contract(self, metadata: Any, source: str = "form") -> list[Event]:
        """The first contract becomes the original; later saves are per-field edits."""
        if self.state.contract_metadata is None:
            return [self.load("contract", metadata, source)]
        current = _json(self.state.contract_metadata.to_dict())
        new = _json(metadata.to_dict())
        drafts = [
            Event(
                seq=0, kind="set", entity="contract", record_key=CONTRACT_KEY, field=key,
                old_value=current.get(key), new_value=new[key],
                dataset_id=self._dataset_id("contract"),
            )
            for key in sorted(new)
            if current.get(key) != new[key]
        ]
        return self._commit(drafts) if drafts else []

    def update_settings(
        self, model_key: str, values: Mapping[str, Any], baseline: Mapping[str, Any]
    ) -> list[Event]:
        """One ``setting`` event per value that differs from ``baseline`` (the effective
        settings, defaults included). A cleared random seed is refused: simulated results
        must stay reproducible. Year lists (``app.models_service.YEAR_LIST_SETTINGS``, e.g.
        the burn cost's ``cape_cod_excluded_years``) must hold integers; they are stored
        sorted and distinct, a year not in the data included."""
        try:
            values = validate_settings(model_key, values)
        except ValueError as exc:
            raise EditRejected(str(exc)) from exc
        if "random_seed" in values:
            seed = values["random_seed"]
            if seed is None or (isinstance(seed, str) and not seed.strip()):
                raise EditRejected(
                    "A random seed is required so simulated results can be reproduced."
                )
        drafts = [
            Event(
                seq=0, kind="setting", entity="settings", record_key=model_key, field=key,
                old_value=_json(baseline.get(key)), new_value=_json(value),
            )
            for key, value in values.items()
            if _json(baseline.get(key)) != _json(value)
        ]
        return self._commit(drafts) if drafts else []

    # -- undo / revert / restore -------------------------------------------------------

    def _event(self, seq: int) -> Event:
        return next(e for e in self.store.events() if e.seq == seq)

    def undo_description(self) -> Optional[str]:
        return ev.describe(self._event(self.state.undo_stack[-1])) if self.state.can_undo else None

    def redo_description(self) -> Optional[str]:
        return ev.describe(self._event(self.state.redo_stack[-1])) if self.state.can_redo else None

    def undo(self) -> Event:
        if not self.state.can_undo:
            raise EditRejected("Nothing to undo.")
        target = self.state.undo_stack[-1]
        try:
            return self._commit([Event(seq=0, kind="undo", target_seq=target)])[0]
        except EditRejected as exc:
            raise EditRejected(f"Cannot undo {ev.describe(self._event(target))}: {exc}") from exc

    def redo(self) -> Event:
        if not self.state.can_redo:
            raise EditRejected("Nothing to redo.")
        target = self.state.redo_stack[-1]
        try:
            return self._commit([Event(seq=0, kind="redo", target_seq=target)])[0]
        except EditRejected as exc:
            raise EditRejected(f"Cannot redo {ev.describe(self._event(target))}: {exc}") from exc

    def revert_cell(self, entity: str, record_key: str, field: str) -> Optional[Event]:
        """Set one cell back to its original value; ``None`` if it has no active edit."""
        probe = Event(seq=0, kind="revert_cell", entity=entity, record_key=record_key,
                      field=field)
        matcher = ev._revert_cell_matcher(probe)
        if not any(matcher(e) for e in self.state.active):
            return None
        draft = replace(
            probe,
            old_value=_json(ev.current_value(self.state, entity, record_key, field)),
            new_value=_json(ev.original_value(self.state, entity, record_key, field)),
            dataset_id=self._dataset_id(entity) if entity in ev.DATA_ENTITIES else None,
        )
        return self._commit([draft])[0]

    def revert_all(self, entity: Optional[str] = None) -> Optional[Event]:
        """Deactivate every active edit (of ``entity``, or all); ``None`` if there are none."""
        if not any(entity is None or e.entity == entity for e in self.state.active):
            return None
        return self._commit([Event(seq=0, kind="revert_all", entity=entity)])[0]

    def restore_version(self, version_id: int) -> Event:
        info = self.store.version(version_id)
        draft = Event(
            seq=0, kind="restore_version", target_seq=info.event_cursor, version_id=version_id,
            new_value={"version_id": version_id, "label": info.label},
        )
        return self._commit([draft])[0]

    def reset_to_empty(self, reason: str = "empty project") -> Event:
        """Restore the state before any event (used when importing legacy versions)."""
        draft = Event(seq=0, kind="restore_version", target_seq=0, new_value={"label": reason})
        return self._commit([draft])[0]

    # -- versions & notes --------------------------------------------------------------

    def results_payload(
        self, runs: Mapping[str, Mapping[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Stamp model runs with ``inputs_hash`` = sha256 of (current inputs, settings)."""
        inputs = self.state.inputs_payload()
        return {
            key: {
                **run,
                "inputs_hash": sha256_json({"inputs": inputs, "settings": run.get("settings", {})}),
            }
            for key, run in runs.items()
        }

    def save_version(
        self,
        label: str,
        *,
        parent_id: Optional[int] = None,
        is_final: bool = False,
        results: Optional[Mapping[str, Mapping[str, Any]]] = None,
        pending: Optional[Mapping[str, Mapping[str, Any]]] = None,
        notes: Optional[Sequence[NoteRecord]] = None,
        created_at: Optional[str] = None,
        write_export: bool = True,
    ) -> int:
        """Checkpoint the current state (cursor = last event) with its results and notes
        (default: the latest working notes), then write ``versions/NNNN-label/``.

        ``pending`` (``{model_key: settings}``): models still being simulated; each gets a
        pending row stamped with the same ``inputs_hash`` its result will have, to be
        filled in by ``ProjectStore.attach_results``."""
        version_id = self.store.save_version(
            label,
            event_cursor=self.store.last_seq(),
            parent_id=parent_id,
            is_final=is_final,
            results=self.results_payload(results or {}),
            pending=self.results_payload(
                {key: {"settings": settings} for key, settings in (pending or {}).items()}
            ),
            notes=list(self.store.notes(None).values()) if notes is None else list(notes),
            created_at=created_at,
        )
        if write_export:
            self.export_version(version_id)
        return version_id

    def export_version(
        self, version_id: int, reports: Optional[Mapping[str, bytes]] = None
    ) -> bool:
        """(Re)write the version's folder (with ``reports``, see
        ``app.project.bundle.write_version_export``); False (and ``last_export_error``) if
        it could not be written -- the database still holds the version."""
        from app.project.bundle import write_version_export

        return self._export(
            version_id, lambda store, vid: write_version_export(store, vid, reports=reports)
        )

    def _export(self, version_id: int, writer: Any) -> bool:
        try:
            writer(self.store, version_id)
            self.last_export_error = None
            return True
        except (OSError, ValueError) as exc:  # the DB already holds the version
            self.last_export_error = f"version {version_id} export folder not written: {exc}"
            return False

    def copy_version(self, version_id: int, label: str) -> int:
        new_id = self.store.copy_version(version_id, label)
        self.export_version(new_id)
        return new_id

    def working_notes(self) -> dict[str, NoteRecord]:
        return self.store.notes(None)

    def save_note(self, section_key: str, markdown: str) -> Optional[NoteRecord]:
        """Append a working-note revision; ``None`` when the text is unchanged."""
        latest = self.store.notes(None).get(section_key)
        if (latest.markdown if latest is not None else "") == markdown:
            return None
        record = NoteRecord.now(section_key, markdown)
        if self._stamp is not None:
            record = NoteRecord(section_key, markdown, *self._stamp)
        self.store.append_notes(None, [record])
        return record

    # -- views -------------------------------------------------------------------------

    def changes_frame(self) -> Any:
        return self.store.changes_frame(self.state)

    def cell_history(self, entity: str, record_key: str, field: str) -> Any:
        return self.store.cell_history(entity, record_key, field)
