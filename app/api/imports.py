"""Importing claims and exposures: read a CSV or Excel file, match its columns to the
fields the workbench needs, check every row, and only then load it.

Panel-free. Nothing is saved until ``build`` has found no errors: the caller loads the
result as one ``load_dataset`` change (undoable; edits of the replaced data stop
applying, as with any new original). Each problem names the file's own row number (as
Excel shows it) and column, what was found and what to do.

The layout is the workbench's long format (``docs/workbench.md``): claims one row per
claim and development month, exposures one row per exposure. A claim's own fields
(currency, limit, dates, ...) are read from its first row; rows that disagree are flagged.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Mapping, Optional

import pandas as pd

from app.service import claims_from_frame, exposures_from_frame

MAX_BYTES = 50 * 1024 * 1024
MAX_PROBLEMS = 200  # listed; every problem is still counted
PREVIEW_ROWS = 20
EXCEL_SUFFIXES = (".xlsx", ".xlsm")
TEXT_SUFFIXES = (".csv", ".txt", ".tsv")


class FileReadError(ValueError):
    """A file that cannot be read at all; the message says why and what to do."""


@dataclass(frozen=True)
class Target:
    key: str
    label: str
    kind: str  # text | number | integer | date | bool | choice
    required: bool = False
    help: str = ""
    default: str = ""  # what an unmapped optional field becomes, in words
    synonyms: tuple[str, ...] = ()
    claim_level: bool = False  # claims: one value per claim (read from its first row)
    choices: tuple[tuple[str, str], ...] = ()  # (value, label)


YEAR_BASES = (("ACCIDENT_YEAR", "Accident year"), ("UNDERWRITING_YEAR", "Underwriting year"),
              ("REPORTED_YEAR", "Reported year"))
EXPOSURE_BASES = (("EARNED", "Earned"), ("WRITTEN", "Written"))

TARGETS: dict[str, tuple[Target, ...]] = {
    "claims": (
        Target("claim_id", "Claim ID", "text", required=True, claim_level=True,
               synonyms=("claim", "claim number", "claim no", "claim ref", "claim reference",
                         "claimref", "claim id")),
        Target("development_month", "Development month", "integer", required=True,
               help="Months since the start of the claim's year, e.g. 12, 24, 36.",
               synonyms=("dev month", "development", "dev", "age", "months", "dev period",
                         "development period", "maturity", "development age")),
        Target("cumulative_paid", "Paid to date", "number", required=True,
               synonyms=("paid", "cum paid", "cumulative paid", "paid to date",
                         "total paid", "paid amount")),
        Target("cumulative_incurred", "Incurred to date", "number", required=True,
               synonyms=("incurred", "cum incurred", "cumulative incurred",
                         "incurred to date", "total incurred", "reported", "incurred amount")),
        Target("currency", "Currency", "text", required=True, claim_level=True,
               synonyms=("ccy", "curr", "currency code")),
        Target("contract_limit", "Policy limit", "number", required=True, claim_level=True,
               help="The underlying policy's limit; must be above 0.",
               synonyms=("limit", "policy limit", "contract limit", "sum insured limit")),
        Target("contract_deductible", "Policy deductible", "number", claim_level=True,
               default="0", synonyms=("deductible", "excess", "policy deductible",
                                      "contract deductible", "policy excess")),
        Target("claim_in_xs_of_deductible", "Amounts are above the deductible", "bool",
               claim_level=True, default="No",
               synonyms=("in xs of deductible", "xs deductible", "net of deductible",
                         "excess of deductible")),
        Target("loss_date", "Loss date", "date", claim_level=True,
               help="Needed when claims count by accident year.",
               synonyms=("date of loss", "loss date", "accident date", "dol", "event date",
                         "occurrence date")),
        Target("policy_inception_date", "Policy inception", "date", claim_level=True,
               help="Needed when claims count by underwriting year.",
               synonyms=("inception", "policy inception", "policy start", "inception date",
                         "policy start date", "underwriting date")),
        Target("report_date", "Report date", "date", claim_level=True,
               help="Needed when claims count by reported year.",
               synonyms=("reported date", "report date", "notification date",
                         "date reported", "notified", "date notified")),
        Target("claim_year_basis", "Year basis", "choice", claim_level=True,
               default="Accident year", choices=YEAR_BASES,
               synonyms=("year basis", "claim year basis", "basis")),
        Target("line_of_business", "Line of business", "text", claim_level=True,
               default="blank", synonyms=("lob", "line of business", "class",
                                          "class of business", "line")),
        Target("status", "Status", "text", claim_level=True, default="Open",
               synonyms=("claim status", "open closed", "state")),
    ),
    "exposures": (
        Target("exposure_id", "Exposure ID", "text", required=True,
               synonyms=("id", "exposure", "risk id", "policy id", "policy number",
                         "policy no", "risk number", "exposure id")),
        Target("exposure_name", "Name", "text", required=True,
               synonyms=("name", "risk name", "insured", "policy name", "description",
                         "insured name", "exposure name")),
        Target("exposure_period_start", "Period start", "date", required=True,
               synonyms=("start", "period start", "inception", "from", "start date",
                         "effective date", "inception date")),
        Target("exposure_period_end", "Period end", "date", required=True,
               synonyms=("end", "period end", "expiry", "to", "end date", "expiration",
                         "expiry date", "expiration date")),
        Target("currency", "Currency", "text", required=True,
               synonyms=("ccy", "curr", "currency code")),
        Target("exposure_value", "Exposure value", "number", required=True,
               help="Premium or sum insured, as the exposure basis says.",
               synonyms=("value", "exposure", "sum insured", "tiv", "premium",
                         "exposure value", "gwp", "gross written premium", "epi")),
        Target("exposure_type", "Exposure basis", "choice", default="Earned",
               choices=EXPOSURE_BASES, synonyms=("type", "basis", "exposure basis",
                                                 "exposure type")),
        Target("attachment_point", "Attachment", "number", default="0",
               synonyms=("attachment", "attachment point", "policy excess")),
        Target("limit", "Limit", "number", default="the exposure value",
               synonyms=("policy limit", "limit")),
        Target("aggregate", "Aggregate", "bool", default="No", synonyms=("aggregate",)),
        Target("line_of_business", "Line of business", "text", default="blank",
               synonyms=("lob", "line of business", "class", "class of business")),
        Target("stacking_id", "Stacking ID", "text", default="blank",
               synonyms=("stacking", "stacking id", "group")),
        Target("location", "Location", "text", default="blank",
               synonyms=("location", "country", "region", "territory")),
        Target("peril", "Peril", "text", default="blank", synonyms=("peril",)),
        Target("occupancy", "Occupancy", "text", default="blank",
               synonyms=("occupancy", "occupation")),
    ),
}
TARGET_KEYS = {entity: {t.key: t for t in targets} for entity, targets in TARGETS.items()}
BASIS_DATE = {"ACCIDENT_YEAR": "loss_date", "UNDERWRITING_YEAR": "policy_inception_date",
              "REPORTED_YEAR": "report_date"}


# -- reading ------------------------------------------------------------------------------------


def read_file(filename: str, data: bytes) -> dict[str, pd.DataFrame]:
    """Every sheet of the file as raw cells (no header yet, objects as read)."""
    name = filename.lower()
    if len(data) > MAX_BYTES:
        raise FileReadError(f"The file is {len(data) / 1e6:,.0f} MB; files up to "
                           f"{MAX_BYTES // (1024 * 1024)} MB can be imported.")
    if not data:
        raise FileReadError("The file is empty.")
    if name.endswith(".xls"):
        raise FileReadError("Old .xls workbooks cannot be read; save it as .xlsx or .csv in "
                           "Excel and import that.")
    if name.endswith(EXCEL_SUFFIXES):
        try:
            sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None,
                                   dtype=object, engine="openpyxl")
        except Exception as exc:  # openpyxl raises many kinds
            raise FileReadError(f"The workbook could not be read ({type(exc).__name__}). "
                               "Check it opens in Excel, or save the sheet as .csv.") from exc
        out = {str(k): _trim(v) for k, v in sheets.items()}
        out = {k: v for k, v in out.items() if not v.empty}
        if not out:
            raise FileReadError("Every sheet of the workbook is empty.")
        return out
    if name.endswith(TEXT_SUFFIXES) or "." not in name:
        text = _decode(data)
        try:
            dialect = csv.Sniffer().sniff(text[:20_000], delimiters=",;\t|")
            sep = dialect.delimiter
        except csv.Error:
            sep = "\t" if name.endswith(".tsv") else ","
        try:
            frame = pd.read_csv(io.StringIO(text), sep=sep, header=None, dtype=object,
                                keep_default_na=False, skip_blank_lines=False)
        except Exception as exc:
            raise FileReadError(f"The file could not be read as a table ({exc}).") from exc
        return {"Sheet1": _trim(frame)}
    raise FileReadError("Import a .csv or .xlsx file.")


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and not value.strip()


def _trim(frame: pd.DataFrame) -> pd.DataFrame:
    """Drop rows and columns with nothing in them. The row index keeps each row's place in
    the file (0-based), so problems name the row the user sees in Excel."""
    if frame.empty:
        return frame
    filled = frame.map(lambda v: not _blank(v))
    frame = frame.loc[filled.any(axis=1), filled.any(axis=0)]
    frame.columns = range(frame.shape[1])
    return frame


def header_position(raw: pd.DataFrame, file_row: int) -> int:
    """The position in ``raw`` of the file's row ``file_row`` (1-based, as Excel shows);
    ``ValueError`` if that row is empty or outside the file."""
    rows = [int(i) for i in raw.index]
    if file_row - 1 not in rows:
        raise ValueError(f"Row {file_row} is empty or outside the file; choose the row with "
                         "the column names.")
    return rows.index(file_row - 1)


def file_row(raw: pd.DataFrame, position: int) -> int:
    return int(raw.index[position]) + 1


def detect_header(raw: pd.DataFrame) -> int:
    """The position of the row holding the column names: the first of the first ten rows
    that is mostly text and as wide as the table."""
    width = raw.shape[1]
    for i in range(min(10, len(raw))):
        row = raw.iloc[i]
        filled = [v for v in row if not _blank(v)]
        texts = [v for v in filled if isinstance(v, str) and not _looks_numeric(v)]
        if len(filled) >= max(2, width * 0.6) and len(texts) >= len(filled) * 0.8:
            return i
    return 0


def _looks_numeric(text: str) -> bool:
    return bool(re.fullmatch(r"[-+(]?[£$€]?\s*[\d,. ]+\)?%?", text.strip()))


def columns_of(raw: pd.DataFrame, header_row: int) -> list[dict[str, Any]]:
    """The file's columns from the header row: name, letter and a few sample values."""
    names = _column_names(raw, header_row)
    body = raw.iloc[header_row + 1:]
    out = []
    for j, name in enumerate(names):
        samples = [_sample(v) for v in body.iloc[:, j] if not _blank(v)][:4]
        out.append({"index": j, "name": name, "letter": _letter(j), "samples": samples})
    return out


def _column_names(raw: pd.DataFrame, header_row: int) -> list[str]:
    names: list[str] = []
    for j, value in enumerate(raw.iloc[header_row]):
        name = "" if _blank(value) else str(value).strip()
        name = name or f"Column {_letter(j)}"
        base, k = name, 2
        while name in names:
            name, k = f"{base} ({k})", k + 1
        names.append(name)
    return names


def _letter(j: int) -> str:
    out = ""
    j += 1
    while j:
        j, r = divmod(j - 1, 26)
        out = chr(65 + r) + out
    return out


def _sample(value: Any) -> str:
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return f"{value:.0f}"
    return str(value)[:40]


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def suggest_mapping(entity: str, names: list[str]) -> dict[str, Optional[str]]:
    """``{field: file column or None}``: exact names first, then known synonyms; a file
    column is used at most once."""
    normed = {name: _norm(name) for name in names}
    used: set[str] = set()
    mapping: dict[str, Optional[str]] = {t.key: None for t in TARGETS[entity]}

    def take(target: Target, wanted: set[str]) -> None:
        if mapping[target.key] is not None:
            return
        for name in names:
            if name not in used and normed[name] in wanted:
                mapping[target.key] = name
                used.add(name)
                return

    for target in TARGETS[entity]:  # the workbench's own names
        take(target, {_norm(target.key), _norm(target.label)})
    for target in TARGETS[entity]:
        take(target, {_norm(s) for s in target.synonyms})
    return mapping


# -- checking ------------------------------------------------------------------------------------


@dataclass
class Problem:
    row: Optional[int]  # the file's row number, 1-based as Excel shows it
    field: str  # a Target key, or "" for the whole file
    message: str
    severity: str = "error"  # error | warning

    def to_dict(self, entity: str, mapping: Mapping[str, Optional[str]]) -> dict[str, Any]:
        target = TARGET_KEYS[entity].get(self.field)
        return {"row": self.row, "field": self.field,
                "label": target.label if target else "",
                "column": mapping.get(self.field) if self.field else None,
                "message": self.message, "severity": self.severity}


@dataclass
class Built:
    frame: pd.DataFrame  # the workbench's columns, cleaned
    problems: list[Problem] = field(default_factory=list)
    file_rows: list[int] = field(default_factory=list)  # file row of each frame row

    @property
    def errors(self) -> int:
        return sum(1 for p in self.problems if p.severity == "error")


_NUMBER = re.compile(r"^\(?-?[£$€]?\s*-?[\d,  ]*\.?\d+\)?$")


def parse_number(value: Any, decimal_comma: bool = False) -> Optional[float]:
    """A number from a cell: ``1,234.5``, ``£1 234``, ``(1,234)`` (negative); with
    ``decimal_comma``, ``1.234,5``. ``None`` when blank; ``ValueError`` when it is not a
    number."""
    if _blank(value):
        return None
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        out = float(value)
    else:
        text = str(value).strip()
        if decimal_comma:
            text = text.replace(".", "").replace(",", ".")
        if not _NUMBER.match(text):
            raise ValueError
        negative = text.startswith("(") and text.endswith(")")
        out = float(re.sub(r"[()£$€,  ]", "", text))
        out = -abs(out) if negative else out
    if not math.isfinite(out):
        raise ValueError
    return out


def parse_date(value: Any, dayfirst: bool) -> Optional[date]:
    if _blank(value):
        return None
    out: date
    if isinstance(value, (pd.Timestamp, datetime)):
        out = value.date()
    elif isinstance(value, date):
        out = value
    elif isinstance(value, (int, float)) and 20_000 < float(value) < 80_000:
        # an Excel date serial (days since 1899-12-30)
        out = (pd.Timestamp("1899-12-30") + pd.Timedelta(days=float(value))).date()
    else:
        text = str(value).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T].*)?", text):
            out = date.fromisoformat(text[:10])
        else:
            out = pd.to_datetime(text, dayfirst=dayfirst, errors="raise").date()
    return out


_TRUE = {"true", "yes", "y", "1", "x"}
_FALSE = {"false", "no", "n", "0", ""}


def parse_bool(value: Any) -> Optional[bool]:
    if _blank(value):
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if isinstance(value, (int, float)):
        text = f"{float(value):g}"
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ValueError


def parse_choice(target: Target, value: Any) -> Optional[str]:
    if _blank(value):
        return None
    text = _norm(str(value))
    for key, label in target.choices:
        if text in (_norm(key), _norm(label), _norm(label.split()[0])):
            return key
    raise ValueError


def build(entity: str, raw: pd.DataFrame, header_row: int,
          mapping: Mapping[str, Optional[str]], *, dayfirst: bool = True,
          decimal_comma: bool = False) -> Built:
    """The workbench's frame from the file and the mapping, with every problem found.
    ``header_row`` is the position in ``raw`` of the row of column names."""
    targets = TARGETS[entity]
    names = _column_names(raw, header_row)
    problems: list[Problem] = []
    for t in targets:
        if t.required and not mapping.get(t.key):
            problems.append(Problem(None, t.key, f"Choose the file's column for "
                                                 f"{t.label.lower()}: it is needed."))
    chosen = [c for c in mapping.values() if c]
    for name in {c for c in chosen if chosen.count(c) > 1}:
        problems.append(Problem(None, "", f"The column {name!r} is matched to more than one "
                                          "field; match each field to its own column."))
    unknown = [c for c in chosen if c not in names]
    for name in unknown:
        problems.append(Problem(None, "", f"There is no column {name!r} in the file."))
    body = raw.iloc[header_row + 1:]
    file_rows = [int(i) + 1 for i in body.index]  # as Excel numbers them
    if any(p.severity == "error" for p in problems):
        return Built(pd.DataFrame(), problems, file_rows)
    if body.empty:
        return Built(pd.DataFrame(), [Problem(None, "", "There are no rows under the column "
                                                        "names.")], [])

    columns: dict[str, list[Any]] = {}
    index = {name: j for j, name in enumerate(names)}
    for t in targets:
        source = mapping.get(t.key)
        if not source:
            continue
        cells = body.iloc[:, index[source]].tolist()
        values: list[Any] = []
        for row, cell in zip(file_rows, cells, strict=True):
            try:
                value = _parse(t, cell, dayfirst, decimal_comma)
            except (ValueError, TypeError, OverflowError):
                values.append(None)
                problems.append(Problem(row, t.key, _bad(t, cell, dayfirst, decimal_comma)))
                continue
            if value is None and t.required:
                problems.append(Problem(row, t.key, f"{t.label} is blank."))
            values.append(value)
        columns[t.key] = values
    frame = pd.DataFrame(columns)
    built = Built(frame, problems, file_rows)
    (_check_claims if entity == "claims" else _check_exposures)(built, mapping)
    return built


def _parse(t: Target, cell: Any, dayfirst: bool, decimal_comma: bool = False) -> Any:
    if t.kind == "text":
        if _blank(cell):
            return None
        if isinstance(cell, float) and cell.is_integer():
            return f"{cell:.0f}"  # an ID read as a number by Excel
        return str(cell).strip()
    if t.kind == "number":
        return parse_number(cell, decimal_comma)
    if t.kind == "integer":
        n = parse_number(cell, decimal_comma)
        if n is not None and not float(n).is_integer():
            raise ValueError
        return None if n is None else int(n)
    if t.kind == "date":
        return parse_date(cell, dayfirst)
    if t.kind == "bool":
        return parse_bool(cell)
    return parse_choice(t, cell)


def _bad(t: Target, cell: Any, dayfirst: bool, decimal_comma: bool = False) -> str:
    shown = _sample(cell)
    if t.kind == "number":
        how = "1.234,56" if decimal_comma else "1,234.56"
        return (f"{t.label} {shown!r} is not a number (numbers are read as {how}; change it "
                "below if the file writes them the other way).")
    if t.kind == "integer":
        return f"{t.label} {shown!r} is not a whole number."
    if t.kind == "date":
        order = "day first, as 31/12/2024" if dayfirst else "month first, as 12/31/2024"
        return f"{t.label} {shown!r} is not a date (dates are read {order}; change it below " \
               "if the file writes them the other way)."
    if t.kind == "bool":
        return f"{t.label} {shown!r} is not yes or no."
    options = ", ".join(label for _, label in t.choices)
    return f"{t.label} {shown!r} is not one of: {options}."


def _check_claims(built: Built, mapping: Mapping[str, Optional[str]]) -> None:
    frame, problems, rows = built.frame, built.problems, built.file_rows
    if frame.empty or "claim_id" not in frame:
        return
    seen: dict[tuple[str, int], int] = {}
    first_row: dict[str, int] = {}
    for i, (cid, month) in enumerate(zip(frame["claim_id"], frame.get(
            "development_month", [None] * len(frame)), strict=True)):
        if cid is None:
            continue
        first_row.setdefault(cid, i)
        if month is not None:
            if month < 0:
                problems.append(Problem(rows[i], "development_month",
                                        f"Development month {month} is below 0."))
            key = (cid, month)
            if key in seen:
                problems.append(Problem(rows[i], "development_month",
                                        f"Claim {cid} has month {month} twice (also row "
                                        f"{rows[seen[key]]})."))
            else:
                seen[key] = i
    claim_level = [t for t in TARGETS["claims"] if t.claim_level and t.key != "claim_id"
                   and t.key in frame]
    for t in claim_level:
        values = frame[t.key].tolist()
        for i, cid in enumerate(frame["claim_id"]):
            if cid is None:
                continue
            first = first_row[cid]
            if i != first and values[i] is not None and values[i] != values[first]:
                problems.append(Problem(rows[i], t.key,
                                        f"Claim {cid} has a different {t.label.lower()} "
                                        f"here than on row {rows[first]}; the first is used.",
                                        "warning"))
    for cid, i in first_row.items():
        limit = frame["contract_limit"].iloc[i] if "contract_limit" in frame else None
        if limit is not None and limit <= 0:
            problems.append(Problem(rows[i], "contract_limit",
                                    f"Claim {cid} needs a policy limit above 0 (it caps every "
                                    "ceded amount)."))
        basis = frame["claim_year_basis"].iloc[i] if "claim_year_basis" in frame else None
        basis = basis or "ACCIDENT_YEAR"
        needed = BASIS_DATE[basis]
        unreadable = any(q.row == rows[i] and q.field == needed for q in problems)
        if not unreadable and (needed not in frame or frame[needed].iloc[i] is None):
            label = TARGET_KEYS["claims"][needed].label.lower()
            year = dict(YEAR_BASES)[basis].lower()
            problems.append(Problem(rows[i], needed,
                                    f"Claim {cid} has no {label}; it is needed to place a "
                                    f"claim by {year}."))
        if "loss_date" in frame and "report_date" in frame:
            loss, report = frame["loss_date"].iloc[i], frame["report_date"].iloc[i]
            if loss is not None and report is not None and report < loss:
                problems.append(Problem(rows[i], "report_date",
                                        f"Claim {cid} was reported before its loss date.",
                                        "warning"))
    if "currency" in frame:
        currencies = sorted({c for c in frame["currency"] if c})
        for code in currencies:
            if not re.fullmatch(r"[A-Za-z]{3}", code):
                problems.append(Problem(None, "currency", f"{code!r} is not a three-letter "
                                                          "currency code.", "warning"))
        if len(currencies) > 1:
            problems.append(Problem(None, "currency", "The claims are in more than one "
                                    f"currency ({', '.join(currencies)}); the models do not "
                                    "convert them.", "warning"))
    if "cumulative_paid" in frame and "cumulative_incurred" in frame:
        over = [i for i, (p, inc) in enumerate(zip(frame["cumulative_paid"],
                                                   frame["cumulative_incurred"], strict=True))
                if p is not None and inc is not None and p > inc + 0.005]
        for i in over[:20]:
            problems.append(Problem(rows[i], "cumulative_paid",
                                    "Paid is above incurred.", "warning"))
        if len(over) > 20:
            problems.append(Problem(None, "cumulative_paid", f"{len(over) - 20} more rows have "
                                    "paid above incurred.", "warning"))


def _check_exposures(built: Built, mapping: Mapping[str, Optional[str]]) -> None:
    frame, problems, rows = built.frame, built.problems, built.file_rows
    if frame.empty or "exposure_id" not in frame:
        return
    seen: dict[str, int] = {}
    for i, eid in enumerate(frame["exposure_id"]):
        if eid is None:
            continue
        if eid in seen:
            problems.append(Problem(rows[i], "exposure_id", f"Exposure ID {eid} is used twice "
                                    f"(also row {rows[seen[eid]]}); each needs its own."))
        else:
            seen[eid] = i
    if "exposure_period_start" in frame and "exposure_period_end" in frame:
        for i, (start, end) in enumerate(zip(frame["exposure_period_start"],
                                             frame["exposure_period_end"], strict=True)):
            if start is not None and end is not None and end <= start:
                problems.append(Problem(rows[i], "exposure_period_end",
                                        "The period ends on or before it starts."))
    if "exposure_value" in frame:
        for i, value in enumerate(frame["exposure_value"]):
            if value is not None and value < 0:
                problems.append(Problem(rows[i], "exposure_value",
                                        "The exposure value is below 0."))


def to_workbench_frame(entity: str, built: Built) -> pd.DataFrame:
    """The cleaned frame in the shape ``claims_from_frame`` / ``exposures_from_frame``
    read: absent optional columns left out (their defaults apply), dates as dates."""
    frame = built.frame.copy()
    for t in TARGETS[entity]:
        if t.key in frame and t.kind == "text":
            frame[t.key] = frame[t.key].astype(object)
    if entity == "claims" and "claim_in_xs_of_deductible" in frame:
        frame["claim_in_xs_of_deductible"] = frame["claim_in_xs_of_deductible"].map(
            lambda v: bool(v) if v is not None else False)
    if entity == "exposures" and "aggregate" in frame:
        frame["aggregate"] = frame["aggregate"].map(lambda v: bool(v) if v is not None
                                                    else False)
    return frame


def to_pyre(entity: str, built: Built) -> Any:
    """The checked data as a pyre ``Claims`` or ``Exposures``; ``ValueError`` if the
    engine refuses it (the message says why)."""
    frame = to_workbench_frame(entity, built)
    if entity == "claims":
        for key, default in (("loss_date", date(1900, 1, 1)),
                             ("policy_inception_date", date(1900, 1, 1)),
                             ("report_date", date(1900, 1, 1))):
            if key in frame:
                frame[key] = frame[key].map(lambda v, d=default: v if v is not None else d)
        return claims_from_frame(frame)
    return exposures_from_frame(frame)


def options_for(entity: str) -> list[dict[str, Any]]:
    return [{"key": t.key, "label": t.label, "kind": t.kind, "required": t.required,
             "help": t.help, "default": t.default}
            for t in TARGETS[entity]]
