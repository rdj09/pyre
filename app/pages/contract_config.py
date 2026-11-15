"""Contract + layer configuration page for the treaty pricing workbench."""

from __future__ import annotations

import copy
import getpass
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Optional

import panel as pn
from bokeh.models.widgets.tables import NumberFormatter

from app.audit import (
    ADDED_FIELD,
    LAYERS_EDITABLE,
    REMOVED_FIELD,
    EditRecord,
    apply_layer_edit,
)
from app.frames import layers_to_frame
from app.project.store import ProjectError
from app.service import build_contract_metadata, build_layer
from app.state import WorkbenchState
from app.tables import highlight_edits, make_table
from pyre import RILayer
from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType

SELECTABLE_LAYER_TYPES = [
    ContractType.EXCESS_OF_LOSS,
    ContractType.FRANCHISE_DEDUCTIBLE,
    ContractType.AGGREGATE_STOP_LOSS,
    ContractType.QUOTA_SHARE,
    ContractType.SURPLUS_SHARE,
]

LAYER_TITLES = {
    "layer_id": "Layer ID",
    "layer_name": "Layer",
    "layer_type": "Type",
    "occurrence_attachment": "Attachment",
    "occurrence_limit": "Limit",
    "full_subject_premium": "Subject premium",
    "written_line": "Written line",
    "signed_line": "Signed line",
}
_AMOUNT = NumberFormatter(format="0,0", text_align="right")
_LINE = NumberFormatter(format="0.0%", text_align="right")
LAYER_FORMATTERS = {
    "occurrence_attachment": _AMOUNT,
    "occurrence_limit": _AMOUNT,
    "full_subject_premium": _AMOUNT,
    "written_line": _LINE,
    "signed_line": _LINE,
}

LAYER_COLUMNS = list(RILayer.field_names())
_REJECTED = (KeyError, ValueError, TypeError, IndexError, ProjectError)


def _handle_layer_edit(state: WorkbenchState, row: int, column: str, value) -> Optional[str]:
    """Apply a layer cell edit (``row`` is positional) to ``state``; return an error or None."""
    if state.project is not None:
        try:
            layer_id = state.layers[row].layer_id
            state.apply_project(lambda p: p.set_layer_field(layer_id, column, value))
        except _REJECTED as exc:
            return f"Edit rejected: {exc}"
        return None
    try:
        layer_id = state.layers[row].layer_id
        new_layers, record = apply_layer_edit(state.layers, layer_id, column, value)
    except _REJECTED as exc:
        return f"Edit rejected: {exc}"
    if record is not None:
        if state.original_layers is None:
            state.original_layers = [copy.deepcopy(layer) for layer in state.layers]
        state.layers = new_layers
        state.edit_log.append(record)
        state.mark_inputs_changed()
    return None


def _handle_add_layer(state: WorkbenchState, layer: RILayer) -> Optional[str]:
    """Append ``layer`` to ``state``; return an error (duplicate id) or None.

    Ruling L: while no layer baseline exists an added layer is setup (not logged). Once one
    exists it is an edit: logged as ``__added__`` and removed again by "Revert all edits".
    """
    if any(existing.layer_id == layer.layer_id for existing in state.layers):
        return f"Layer ID {layer.layer_id} is already used -- choose a different Layer ID."
    if state.project is not None:
        try:
            state.apply_project(lambda p: p.add_layer(layer))
        except _REJECTED as exc:
            return f"Layer not added: {exc}"
        return None
    if state.has_layer_baseline():
        if state.original_layers is None:
            state.original_layers = [copy.deepcopy(lyr) for lyr in state.layers]
        state.edit_log.append(
            EditRecord(
                entity="layers",
                record_key=str(layer.layer_id),
                field=ADDED_FIELD,
                old_value=None,
                new_value=layer.to_dict(),
                edited_at=datetime.now(timezone.utc).isoformat(),
                edited_by=getpass.getuser(),
            )
        )
    state.layers.append(layer)
    state.mark_inputs_changed()
    return None


def _handle_remove_layer(state: WorkbenchState, layer_id: int) -> Optional[str]:
    """Remove the layer with ``layer_id``; return an error or None.

    Same rule as adding (Ruling L): logged as ``__removed__`` once a layer baseline exists,
    so "Revert all edits" brings it back; in project mode a ``remove_layer`` event.
    """
    layer = next((lyr for lyr in state.layers if lyr.layer_id == layer_id), None)
    if layer is None:
        return f"There is no layer {layer_id}."
    if state.project is not None:
        try:
            state.apply_project(lambda p: p.remove_layer(layer_id))
        except _REJECTED as exc:
            return f"Layer not removed: {exc}"
        return None
    if state.has_layer_baseline():
        if state.original_layers is None:
            state.original_layers = [copy.deepcopy(lyr) for lyr in state.layers]
        state.edit_log.append(
            EditRecord(
                entity="layers",
                record_key=str(layer_id),
                field=REMOVED_FIELD,
                old_value=layer.to_dict(),
                new_value=None,
                edited_at=datetime.now(timezone.utc).isoformat(),
                edited_by=getpass.getuser(),
            )
        )
    state.layers = [lyr for lyr in state.layers if lyr.layer_id != layer_id]
    state.mark_inputs_changed()
    return None


def _handle_save_contract(state: WorkbenchState, metadata) -> Optional[str]:
    """Store the contract metadata; in project mode committed first (the first save is the
    contract's original, later saves are per-field edits)."""
    if state.project is not None:
        try:
            state.apply_project(lambda p: p.set_contract(metadata), inputs_changed=False)
        except _REJECTED as exc:
            return f"Contract not saved: {exc}"
    else:
        state.contract_metadata = metadata
    state.mark_inputs_changed()
    return None


def build_contract_config_page(
    state: WorkbenchState, on_edit: Optional[Callable[..., None]] = None
) -> pn.Column:
    status = pn.pane.Alert("Contract not yet configured.", alert_type="warning")

    contract_id = pn.widgets.TextInput(
        name="Contract ID",
        value=state.contract_metadata.contract_id if state.contract_metadata else "C-0001",
    )
    contract_description = pn.widgets.TextInput(
        name="Description",
        value=state.contract_metadata.contract_description if state.contract_metadata else "",
    )
    cedent_name = pn.widgets.TextInput(
        name="Cedent",
        value=state.contract_metadata.cedent_name if state.contract_metadata else "",
    )
    trigger_basis = pn.widgets.Select(
        name="Trigger basis",
        options=[t.name for t in ClaimTriggerBasis],
        value=(
            state.contract_metadata.trigger_basis.name
            if state.contract_metadata
            else ClaimTriggerBasis.LOD.name
        ),
    )
    indexation_clause = pn.widgets.Select(
        name="Indexation clause",
        options=[t.name for t in IndexationClauseType],
        value=(
            state.contract_metadata.indexation_clause.name
            if state.contract_metadata
            else IndexationClauseType.FULL_INDEXATION.name
        ),
    )
    indexation_margin = pn.widgets.FloatInput(
        name="Indexation margin",
        value=state.contract_metadata.indexation_margin if state.contract_metadata else 0.0,
    )
    inception_date = pn.widgets.DatePicker(
        name="Inception date",
        value=state.contract_metadata.inception_date if state.contract_metadata else date.today(),
    )
    expiration_date = pn.widgets.DatePicker(
        name="Expiration date",
        value=state.contract_metadata.expiration_date if state.contract_metadata else date.today(),
    )

    layer_table = make_table(
        layers_to_frame(state.layers),
        name="Layers",
        editable=LAYERS_EDITABLE,
        titles=LAYER_TITLES,
        formatters=LAYER_FORMATTERS,
    )
    highlight_edits(layer_table, "layers", lambda: state.edit_log)

    def _on_layer_edit(event):
        error = _handle_layer_edit(state, event.row, event.column, event.value)
        if error:
            status.object = error
            status.alert_type = "danger"
        else:
            status.object = "Layer edit applied. Re-run pricing to refresh results."
            status.alert_type = "success"
            if on_edit is not None:
                on_edit(False)
        layer_table.value = layers_to_frame(state.layers)
        _refresh_remove_options()

    layer_table.on_edit(_on_layer_edit)

    next_layer_id = max((layer.layer_id for layer in state.layers), default=0) + 1
    layer_id = pn.widgets.IntInput(name="Layer ID", value=next_layer_id)
    layer_name = pn.widgets.TextInput(name="Layer name", value=f"Layer {next_layer_id}")
    layer_type = pn.widgets.Select(
        name="Layer type",
        options=[t.name for t in SELECTABLE_LAYER_TYPES],
        value=ContractType.EXCESS_OF_LOSS.name,
    )
    occurrence_attachment = pn.widgets.FloatInput(name="Occurrence attachment", value=0.0)
    occurrence_limit = pn.widgets.FloatInput(name="Occurrence limit", value=0.0)
    full_subject_premium = pn.widgets.FloatInput(name="Full subject premium", value=0.0)
    written_line = pn.widgets.FloatInput(name="Written line", value=1.0)
    signed_line = pn.widgets.FloatInput(name="Signed line", value=1.0)
    sum_insured = pn.widgets.FloatInput(name="Sum insured (SURPLUS_SHARE only)", value=0.0)

    add_layer_button = pn.widgets.Button(name="Add layer", button_type="default")
    remove_layer_select = pn.widgets.Select(
        name="Layer to remove",
        options={f"{lyr.layer_id}: {lyr.layer_name}": lyr.layer_id for lyr in state.layers},
    )
    remove_layer_button = pn.widgets.Button(name="Remove layer", button_type="default")
    save_contract_button = pn.widgets.Button(name="Save contract metadata", button_type="primary")

    def _on_add_layer(_event):
        form = {
            "layer_id": layer_id.value,
            "layer_name": layer_name.value,
            "layer_type": layer_type.value,
            "occurrence_attachment": occurrence_attachment.value,
            "occurrence_limit": occurrence_limit.value,
            "full_subject_premium": full_subject_premium.value,
            "written_line": written_line.value,
            "signed_line": signed_line.value,
            "sum_insured": sum_insured.value or None,
        }
        error = _handle_add_layer(state, build_layer(form))
        if error:
            status.object = error
            status.alert_type = "danger"
            return
        layer_table.value = layers_to_frame(state.layers)
        _refresh_remove_options()
        layer_id.value = layer_id.value + 1
        layer_name.value = f"Layer {layer_id.value}"
        status.object = f"Layer {state.layers[-1].layer_id} added."
        status.alert_type = "success"
        if on_edit is not None:
            on_edit(False)

    def _refresh_remove_options():
        remove_layer_select.options = {
            f"{lyr.layer_id}: {lyr.layer_name}": lyr.layer_id for lyr in state.layers
        }

    def _on_remove_layer(_event):
        if remove_layer_select.value is None:
            status.object = "Select a layer to remove first."
            status.alert_type = "warning"
            return
        removed = remove_layer_select.value
        error = _handle_remove_layer(state, removed)
        if error:
            status.object = error
            status.alert_type = "danger"
            return
        layer_table.value = layers_to_frame(state.layers)
        _refresh_remove_options()
        status.object = f"Layer {removed} removed."
        status.alert_type = "success"
        if on_edit is not None:
            on_edit(False)

    def _on_save_contract(_event):
        form = {
            "contract_id": contract_id.value,
            "contract_description": contract_description.value,
            "cedent_name": cedent_name.value,
            "trigger_basis": trigger_basis.value,
            "indexation_clause": indexation_clause.value,
            "indexation_margin": indexation_margin.value,
            "inception_date": inception_date.value,
            "expiration_date": expiration_date.value,
        }
        error = _handle_save_contract(state, build_contract_metadata(form))
        if error:
            status.object = error
            status.alert_type = "danger"
            return
        if state.layers:
            status.object = (
                f"Contract '{contract_id.value}' saved with {len(state.layers)} layer(s). "
                'Continue to "3. Run pricing".'
            )
            status.alert_type = "success"
        else:
            status.object = (
                f"Contract '{contract_id.value}' saved, but it has no layers yet -- "
                "add at least one layer above before running pricing."
            )
            status.alert_type = "warning"
        if on_edit is not None:
            on_edit(False)

    add_layer_button.on_click(_on_add_layer)
    remove_layer_button.on_click(_on_remove_layer)
    save_contract_button.on_click(_on_save_contract)

    return pn.Column(
        "## Contract metadata",
        pn.Row(contract_id, contract_description, cedent_name),
        pn.Row(trigger_basis, indexation_clause, indexation_margin),
        pn.Row(inception_date, expiration_date),
        "## Layers",
        pn.pane.Markdown(
            "Excess of loss, franchise deductible, aggregate stop loss, quota share, "
            "and surplus share layers are supported.",
            margin=(0, 0, 10, 0),
        ),
        pn.Row(layer_id, layer_name, layer_type),
        pn.Row(occurrence_attachment, occurrence_limit, full_subject_premium),
        pn.Row(written_line, signed_line, sum_insured),
        add_layer_button,
        pn.pane.Markdown("*Add one or more layers above, then click Save contract metadata.*"),
        pn.Row(remove_layer_select, remove_layer_button),
        layer_table,
        save_contract_button,
        status,
    )
