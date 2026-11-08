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
from app.frames import claims_to_frame, exposures_to_frame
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
