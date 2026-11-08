"""Drive a Tabulator cell edit through Panel's real frontend-edit path (Panel 1.10).

In the browser an edit arrives as two independent messages: a ``table-edit`` event
(``Tabulator._process_event`` queues it as pending) and the ColumnDataSource patch
(``Tabulator._update_column`` writes the value into ``table.value`` *in place*, then fires
the pending ``on_edit`` callbacks). Calling ``_on_edit_callbacks`` directly skips the
in-place write, which is exactly what hid the shared-DataFrame bug.
"""

from __future__ import annotations

from typing import Any

from bokeh.document import Document
from panel.models.tabulator import TableEditEvent


def _model(table):
    if table._models:
        return next(iter(table._models.values()))[0]
    return table.get_root(Document())


def browser_edit(table, row: int, column: str, value: Any) -> None:
    """Edit ``table`` cell (``row`` positional, ``column``) as the Tabulator frontend does."""
    model = _model(table)
    old = table.value[column].iloc[row]
    table._process_event(TableEditEvent(model=model, column=column, row=row, value=value, old=old))
    patched = table._processed[column].values.copy()
    patched[row] = value
    table._update_column(column, patched)
