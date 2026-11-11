"""Shared, panel-free application state for the treaty pricing workbench.

Deliberately has no `import panel` -- pages mutate an instance of
WorkbenchState and call its methods; only app.py/pages/*.py talk to panel.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from app.audit import EditRecord
from app.chart_cache import ChartBundle, build_bundle
from app.frames import claims_to_frame, exposures_to_frame
from app.models_service import DEFAULT_SETTINGS, ModelOutput
from app.notes import NoteRecord
from app.service import PricingResults
from pyre import (
    Claims,
    ExperienceModelData,
    Exposures,
    RIContract,
    RIContractMetadata,
    RILayer,
)

STALE_TEXT = "Inputs changed since the last run — re-run pricing before saving."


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
    results_stale: bool = False
    last_run_model_data: Optional[ExperienceModelData] = None
    # Rating models: JSON-able settings per model, the outputs of the last run of each,
    # and which outputs predate the latest input change.
    model_settings: dict[str, dict] = field(default_factory=dict)
    model_outputs: dict[str, ModelOutput] = field(default_factory=dict)
    stale_models: set[str] = field(default_factory=set)
    # Charts: a bundle loaded from a saved version (None = draw live from state), plus
    # render-time widget choices ({view_key: {widget: value}}) saved alongside it.
    frozen_bundle: Optional[ChartBundle] = None
    view_state: dict[str, dict] = field(default_factory=dict)
    # Commentary: working notes per section and what is stored in the DB for the
    # loaded version (the baseline unsaved edits are measured against).
    notes: dict[str, str] = field(default_factory=dict)
    notes_baseline: dict[str, NoteRecord] = field(default_factory=dict)

    def set_loaded_data(
        self, claims: Optional[Claims] = None, exposures: Optional[Exposures] = None
    ) -> None:
        """Set working copy, original and frame for the entities passed; clear their log.

        The original is the same loaded object: edits rebuild new objects, never mutate it.
        """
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

        An entity with no original cannot be reverted, so its log entries are kept.
        """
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
        """Inputs changed: drop the last run; results (if any) are now stale.

        With no results or run there is nothing to be stale, so a draft save still works.
        """
        had_run = self.results is not None or self.last_run_model_data is not None
        self.clear_last_run()
        if had_run:
            self.results_stale = True
        # Model outputs stay visible but are marked stale; frozen charts give way to live
        # ones. Notes and view settings are commentary/presentation and are kept.
        self.stale_models |= set(self.model_outputs)
        self.frozen_bundle = None

    def has_layer_baseline(self) -> bool:
        """True once layer changes are audited (a layer was edited, or a version loaded)."""
        return self.original_layers is not None or self.loaded_version_id is not None

    def clear_last_run(self) -> None:
        """Forget the live run so a newly loaded/deleted version is never mixed with it."""
        self.last_run_model_data = None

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
        """Store a fresh run of one model; live charts now reflect it."""
        self.model_outputs[model_key] = output
        self.stale_models.discard(model_key)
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
        return build_bundle(self.claims, list(self.layers), outputs)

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
