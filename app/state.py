"""Shared, panel-free application state for the treaty pricing workbench.

Deliberately has no `import panel` -- pages mutate an instance of
WorkbenchState and call its methods; only app.py/pages/*.py talk to panel.

Results are always current (R5): ``calc`` (an ``app.calc.live.LiveCalc``) recalculates
every dependent result after each input or settings change and pushes it into
``results`` / ``model_outputs``; ``calc.status(model)`` says whether a shown output is
fresh or still updating (the simulation runs in the background worker when one is set).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional

import pandas as pd

from app.audit import EditRecord
from app.calc.live import LiveCalc
from app.chart_cache import ChartBundle, build_bundle
from app.frames import claims_to_frame, exposures_to_frame
from app.models_service import DEFAULT_SETTINGS, ModelOutput, validate_settings
from app.notes import NoteRecord
from app.service import PricingResults

if TYPE_CHECKING:  # pragma: no cover
    from app.project.session import ProjectSession
from pyre import (
    Claims,
    Exposures,
    RIContract,
    RIContractMetadata,
    RILayer,
)


@dataclass
class WorkbenchState:
    contract_metadata: Optional[RIContractMetadata] = None
    layers: list[RILayer] = field(default_factory=list)
    claims: Optional[Claims] = None
    exposures: Optional[Exposures] = None
    results: Optional[PricingResults] = None
    loaded_version_id: Optional[int] = None
    original_claims: Optional[Claims] = None
    original_exposures: Optional[Exposures] = None
    original_layers: Optional[list[RILayer]] = None
    claims_frame: Optional[pd.DataFrame] = None
    exposures_frame: Optional[pd.DataFrame] = None
    edit_log: list[EditRecord] = field(default_factory=list)
    # Rating models: JSON-able settings per model and the current output of each (kept
    # current by ``calc``; a loaded version shows its saved outputs until inputs change).
    model_settings: dict[str, dict] = field(default_factory=dict)
    model_outputs: dict[str, ModelOutput] = field(default_factory=dict)
    # Charts: a bundle loaded from a saved version (None = draw live from state), plus
    # render-time widget choices ({view_key: {widget: value}}) saved alongside it.
    frozen_bundle: Optional[ChartBundle] = None
    view_state: dict[str, dict] = field(default_factory=dict)
    # Commentary: working notes per section and what is stored in the DB for the
    # loaded version (the baseline unsaved edits are measured against).
    notes: dict[str, str] = field(default_factory=dict)
    notes_baseline: dict[str, NoteRecord] = field(default_factory=dict)
    # The open project (``app.project``): when set it is the source of truth -- every
    # input change, setting change and note is committed to its ``project.db`` first and
    # the fields above are then derived from its replayed event log (``sync_from_project``).
    # ``None`` keeps the in-memory session of the legacy workbench (``app.db`` versions).
    project: Optional["ProjectSession"] = None
    # The project version last saved or restored (``loaded_version_id`` stays the legacy
    # ``data/workbench.db`` id, so legacy-only buttons never see a project id).
    project_version_id: Optional[int] = None
    # The reactive calculation graph (inline unless the app gives it the worker).
    calc: LiveCalc = field(default_factory=LiveCalc, repr=False, compare=False)
    # Versions saved this session whose results may still be on their way (version id ->
    # ``app.persistence.VersionSave``): saving never waits for the simulation.
    version_saves: dict[int, Any] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.calc.bind(self)

    @property
    def stale_models(self) -> set[str]:
        """Models whose shown output is not current yet (the simulation is updating)."""
        return self.calc.stale_models() & set(self.model_outputs)

    def recalculate(self, *, force: bool = False) -> set[str]:
        """Bring every result up to date with the current inputs (``force``: recompute
        everything now -- "Recalculate now"). Cheap: unchanged results are memoised."""
        return self.calc.refresh(force=force)

    # -- project mode --------------------------------------------------------------------

    def open_project(self, session: "ProjectSession") -> None:
        """Make ``session`` the source of truth; everything from the previous session goes.

        Inputs, settings and working notes come from the project; results and model runs
        start empty (restore a version to see its saved results). Versions whose results
        were still pending when the project was last closed are picked up again.
        """
        from app.persistence import resume_version_results

        if self.project is not None and self.project is not session:
            self.project.close()
        self.project = session
        self.version_saves = {}
        self.project_version_id = None
        self.loaded_version_id = None
        self.results = None
        self.model_outputs = {}
        self.frozen_bundle = None
        self.view_state = {}
        self.model_settings = {}
        self.calc.attach(session)
        self.sync_from_project()
        self.notes_baseline = dict(session.working_notes())
        self.notes = {key: note.markdown for key, note in self.notes_baseline.items()}
        self.calc.forget_pushed()
        self.recalculate()
        resume_version_results(self)

    def close_project(self) -> None:
        """Close the project; the data stays on screen as an unsaved in-memory session
        (results still pending for its versions follow when it is opened again)."""
        self.calc.attach(None)
        if self.project is not None:
            self.project.close()
        self.project = None
        self.project_version_id = None
        self.version_saves = {k: v for k, v in self.version_saves.items()
                              if getattr(v, "legacy", False)}

    def sync_from_project(self) -> None:
        """Copy the project's replayed state (current + original data, settings and the
        active edits as ``edit_log``) into this state."""
        assert self.project is not None
        rs = self.project.state
        self.claims, self.claims_frame = rs.claims, rs.claims_frame
        self.exposures, self.exposures_frame = rs.exposures, rs.exposures_frame
        self.original_claims, self.original_exposures = rs.original_claims, rs.original_exposures
        self.contract_metadata = rs.contract_metadata
        self.layers = list(rs.layers)
        self.original_layers = list(rs.original_layers)
        self.model_settings = {
            key: {**DEFAULT_SETTINGS[key](), **values} if key in DEFAULT_SETTINGS else dict(values)
            for key, values in rs.settings.items()
        }
        self.edit_log = rs.edit_records()

    def apply_project(
        self, command: Callable[["ProjectSession"], Any], *, inputs_changed: bool = True
    ) -> Any:
        """Run a project command (it validates and commits first), then follow it here.

        A command that changed nothing (``None`` / ``[]``) leaves the state untouched.
        Raises what the command raises (``EditRejected`` and the ``apply_*_edit`` errors).
        """
        assert self.project is not None
        result = command(self.project)
        if result:
            self.sync_from_project()
            if inputs_changed:
                self.mark_inputs_changed()
        return result

    def update_model_settings(self, model_key: str, values: Mapping[str, Any]) -> None:
        """Change a model's settings (committed as ``setting`` events in project mode)."""
        if self.project is None:
            values = validate_settings(model_key, values)  # as ProjectSession does
            settings = self.settings_for(model_key)
            changed = any(settings.get(k) != v for k, v in values.items())
            settings.update(values)
        else:
            baseline = dict(self.settings_for(model_key))
            changed = bool(self.apply_project(
                lambda p: p.update_settings(model_key, values, baseline), inputs_changed=False
            ))
        if changed:
            self.frozen_bundle = None  # the live outputs move on from the saved charts
        self.recalculate()

    def set_note(self, section_key: str, text: str) -> Optional[NoteRecord]:
        """Change a working note; in project mode it is committed (and so saved) first."""
        if self.project is not None:
            record = self.project.save_note(section_key, text)
            if record is not None:
                self.notes_baseline[section_key] = record
        else:
            record = None
        self.notes[section_key] = text
        return record

    # -- loading and reverting -----------------------------------------------------------

    def set_loaded_data(
        self,
        claims: Optional[Claims] = None,
        exposures: Optional[Exposures] = None,
        source: str = "loaded",
    ) -> None:
        """Set working copy, original and frame for the entities passed; clear their log.

        The original is the same loaded object: edits rebuild new objects, never mutate it.
        In project mode the data is stored as new originals (``load_dataset`` events) first.
        """
        if self.project is not None:
            items = [
                (entity, data, source)
                for entity, data in (("claims", claims), ("exposures", exposures))
                if data is not None
            ]
            if items:
                self.apply_project(lambda p: p.load_many(items), inputs_changed=False)
            return
        if claims is not None:
            self.claims = claims
            self.original_claims = claims
            self.claims_frame = claims_to_frame(claims)
            self.edit_log = [r for r in self.edit_log if r.entity != "claims"]
        if exposures is not None:
            self.exposures = exposures
            self.original_exposures = exposures
            self.exposures_frame = exposures_to_frame(exposures)
            self.edit_log = [r for r in self.edit_log if r.entity != "exposures"]

    def revert_all_edits(self) -> None:
        """Restore working copies from the originals; clear the log of the restored entities.

        An entity with no original cannot be reverted, so its log entries are kept. In project
        mode this is a ``revert_all`` event (undoable; model settings revert too).
        """
        if self.project is not None:
            self.apply_project(lambda p: p.revert_all(), inputs_changed=False)
            self.mark_inputs_changed()
            return
        restored: set[str] = set()
        if self.original_claims is not None:
            self.claims = self.original_claims
            self.claims_frame = claims_to_frame(self.original_claims)
            restored.add("claims")
        if self.original_exposures is not None:
            self.exposures = self.original_exposures
            self.exposures_frame = exposures_to_frame(self.original_exposures)
            restored.add("exposures")
        if self.original_layers is not None:
            self.layers = [copy.deepcopy(layer) for layer in self.original_layers]
            restored.add("layers")
        self.edit_log = [r for r in self.edit_log if r.entity not in restored]
        self.mark_inputs_changed()

    def mark_inputs_changed(self) -> None:
        """Inputs changed: recalculate every dependent result (R5).

        Frozen charts give way to live ones; notes and view settings are commentary /
        presentation and are kept.
        """
        self.frozen_bundle = None
        self.recalculate()

    def has_layer_baseline(self) -> bool:
        """True once layer changes are audited (a layer was edited, or a version loaded)."""
        return self.original_layers is not None or self.loaded_version_id is not None

    def has_edits(self) -> bool:
        return bool(self.edit_log)

    def build_contract(self) -> RIContract:
        if self.contract_metadata is None:
            raise ValueError("Contract metadata has not been configured yet.")
        if not self.layers:
            raise ValueError("At least one layer must be configured.")
        return RIContract(contract_meta_data=self.contract_metadata, layers=self.layers)

    def is_ready_to_price(self) -> bool:
        return (
            self.contract_metadata is not None
            and bool(self.layers)
            and self.claims is not None
            and self.exposures is not None
        )

    def settings_for(self, model_key: str) -> dict:
        """The model's working settings (defaults on first use); mutate in place to change."""
        return self.model_settings.setdefault(model_key, DEFAULT_SETTINGS[model_key]())

    def record_model_run(self, model_key: str, output: ModelOutput) -> None:
        """Show ``output`` for one model (until the next recalculation); live charts now
        reflect it."""
        self.model_outputs[model_key] = output
        self.frozen_bundle = None

    def model_runs_payload(self) -> dict[str, dict]:
        """``{model_key: {"settings", "outputs"}}`` for ``app.db.save_version``."""
        return {
            key: {"settings": self.settings_for(key), "outputs": output.to_dict()}
            for key, output in self.model_outputs.items()
        }

    def chart_bundle(self) -> ChartBundle:
        """The bundle charts draw from: the frozen one when a saved version is showing."""
        if self.frozen_bundle is not None:
            return self.frozen_bundle
        outputs = dict(self.model_outputs)
        if "experience" not in outputs and self.results is not None:
            # Tab 3's results (a live run, or cached rows of a version saved before
            # model runs were stored) feed the layer charts.
            outputs["experience"] = ModelOutput(frames={
                "by_layer_year": self.results.by_layer_year,
                "exposures_by_year": self.results.exposures_by_year,
            })
        live = self.calc.bundle(outputs, self.claims, list(self.layers))  # memoised frames
        return live if live is not None else build_bundle(self.claims, list(self.layers),
                                                          outputs)

    def get_view(self, view_key: str, widget: str, default):
        return self.view_state.get(view_key, {}).get(widget, default)

    def set_view(self, view_key: str, **values) -> None:
        self.view_state.setdefault(view_key, {}).update(values)

    def changed_note_sections(self) -> list[str]:
        """Sections whose working note differs from the stored one."""
        return sorted(
            key
            for key in self.notes.keys() | self.notes_baseline.keys()
            if self.notes.get(key, "")
            != (self.notes_baseline[key].markdown if key in self.notes_baseline else "")
        )

    def pending_notes(self) -> list[NoteRecord]:
        """New note revisions for every changed section, stamped now."""
        return [
            NoteRecord.now(key, self.notes.get(key, "")) for key in self.changed_note_sections()
        ]

    def mark_notes_saved(self, records: list[NoteRecord]) -> None:
        for record in records:
            self.notes_baseline[record.section_key] = record
