from __future__ import annotations

from pathlib import Path

from ..claims.triangles import Triangle
from ._workbook import write_table


def write_triangle(triangle: Triangle, path: str | Path, sheet_name: str = "Triangle") -> None:
    """Write a Triangle's origin-year x dev-period grid to one sheet of an .xlsx workbook.

    Missing (origin_year, dev_period) combinations -- no claim data at that
    point -- are left as blank cells.
    """
    # Each Triangle property access rebuilds a fresh dict/list, so read them once.
    cells = triangle.triangle
    dev_periods = triangle.dev_periods
    headers = ["origin_year"] + [str(period) for period in dev_periods]

    rows = []
    for year in triangle.origin_years:
        row: list = [year]
        year_cells = cells.get(year, {})
        for period in dev_periods:
            row.append(year_cells.get(period))
        rows.append(row)

    write_table(headers=headers, rows=rows, path=path, sheet_name=sheet_name)
