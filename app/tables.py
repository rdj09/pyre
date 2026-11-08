"""Shared Tabulator construction for the workbench pages."""

from __future__ import annotations

from collections.abc import Iterable

import pandas as pd
import panel as pn


def make_table(
    df: pd.DataFrame,
    *,
    name: str,
    editable: Iterable[str] = (),
    titles: dict | None = None,
    formatters: dict | None = None,
    page_size: int = 20,
) -> pn.widgets.Tabulator:
    """Build a Tabulator; columns not in ``editable`` get no editor.

    With no ``editable`` columns the whole table is ``disabled`` (read-only).
    """
    editable_cols = set(editable)
    kwargs: dict = {}
    if titles is not None:
        kwargs["titles"] = titles
    if formatters is not None:
        kwargs["formatters"] = formatters
    return pn.widgets.Tabulator(
        df,
        name=name,
        show_index=False,
        pagination="local",
        page_size=page_size,
        header_filters=True,
        layout="fit_data_table",
        editors={col: None for col in df.columns if col not in editable_cols},
        disabled=not editable_cols,
        **kwargs,
    )
