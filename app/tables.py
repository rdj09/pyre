"""Shared Tabulator construction for the workbench pages."""

from __future__ import annotations

from collections.abc import Callable, Iterable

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
    missing = editable_cols - set(df.columns)
    if missing and len(df.columns):
        raise ValueError(f"editable columns not in table: {sorted(missing)}")
    kwargs: dict = {}
    if titles is not None:
        kwargs["titles"] = titles
    if formatters is not None:
        kwargs["formatters"] = formatters
    table = pn.widgets.Tabulator(
        df,
        label=name,
        show_index=False,
        pagination="local",
        page_size=page_size,
        header_filters=True,
        layout="fit_data_table",
        editors=_locked_editors(df, editable_cols),
        disabled=not editable_cols,
        **kwargs,
    )
    # A table built empty and filled later must still lock its columns.
    table.param.watch(
        lambda event: setattr(table, "editors", _locked_editors(event.new, editable_cols)),
        "value",
    )
    return table


def _locked_editors(df: pd.DataFrame, editable_cols: set[str]) -> dict:
    return {col: None for col in df.columns if col not in editable_cols}


EDIT_CSS = "background-color: rgba(201, 160, 118, 0.35)"  # Freyja gold at 35% alpha
_CLAIMS_ROW_LEVEL = frozenset({"cumulative_paid", "cumulative_incurred"})


def edited_cell_styles(entity: str, log: Iterable, df: pd.DataFrame) -> pd.DataFrame:
    """CSS frame (same shape as ``df``) highlighting cells touched by ``log`` records.

    Records are matched to rows by ``record_key``; claim-level fields of a claim are
    highlighted on every development row of that claim.
    """
    out = pd.DataFrame("", index=df.index, columns=df.columns)
    if df.empty:
        return out
    if entity == "claims":
        claim_ids = df["claim_id"].astype(str)
        row_keys = claim_ids + "|" + df["development_month"].astype(int).astype(str)
    elif entity == "exposures":
        row_keys = df["exposure_id"].astype(str)
    else:
        row_keys = df["layer_id"].astype(str)
    for rec in log:
        if rec.entity != entity or rec.field not in df.columns:
            continue
        if entity == "claims" and rec.field not in _CLAIMS_ROW_LEVEL:
            mask = claim_ids == rec.record_key.rsplit("|", 1)[0]
        else:
            mask = row_keys == rec.record_key
        out.loc[mask, rec.field] = EDIT_CSS
    return out


def highlight_edits(table: pn.widgets.Tabulator, entity: str, log_fn: Callable[[], list]) -> None:
    """Style ``table`` so edited cells (per ``log_fn()``) are highlighted whenever it renders."""
    table.style.apply(lambda df: edited_cell_styles(entity, log_fn(), df), axis=None)
