"""Panel-free JSON service behind the new front end.

One ``WorkbenchApi`` wraps one ``WorkbenchState`` (the desktop app is single-user, so one
state serves the window). Every method takes and returns plain JSON types; errors the user
can act on are ``ApiError`` with a message written for them. Nothing here imports Panel or
Tornado, so it is unit-tested without a server (``tests/test_api_service.py``).

``rev`` counts changes: every accepted command bumps it, and so does a background
simulation step (``tick``). The front end long-polls ``state(after=rev)`` to stay current.
"""

from __future__ import annotations

import json
import logging
import math
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import pandas as pd

from app.api import editors, imports
from app.api import models as model_pages
from app.api import versions as version_pages
from app.audit import (
    ADDED_FIELD,
    CLAIMS_EDITABLE,
    CLAIMS_ROW_LEVEL,
    EXPOSURES_EDITABLE,
    REMOVED_FIELD,
    to_jsonable,
)
from app.models_service import MODEL_KEYS, MODEL_TITLES
from app.notes import NOTE_SECTIONS
from app.project import events as ev
from app.project import recent
from app.project.session import EditRejected, ProjectSession
from app.project.store import DB_NAME, ProjectError, ProjectLockedElsewhere
from app.state import WorkbenchState
from pyre.enums import ExposureBasis

log = logging.getLogger(__name__)

DEMO_DIR = Path(__file__).resolve().parent.parent.parent / "examples" / "panel_demo"
DEMO_NAME = "Demo XoL"

_REJECTED = (EditRejected, KeyError, ValueError, TypeError, IndexError, ProjectError)
ENTITIES = ("claims", "exposures")
MAX_PASTE_CELLS = 20_000
VIEWS = ("by_claim", "by_row")


class ApiError(Exception):
    """A command the user can correct; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400, **detail: Any) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.message, **self.detail}


# -- columns ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    kind: str  # text | amount | int | date | bool | enum
    editable: bool = False
    level: str = "row"  # row | claim (one value per claim, shown on each of its rows)
    width: int = 120
    options: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key, "label": self.label, "kind": self.kind,
            "editable": self.editable, "level": self.level, "width": self.width,
        }
        if self.options:
            out["options"] = list(self.options)
        return out


def _claims_columns() -> list[Column]:
    def col(key: str, label: str, kind: str, width: int = 120) -> Column:
        level = "row" if key in CLAIMS_ROW_LEVEL else "claim"
        if key in ("claim_id", "development_month"):
            level = "key"
        return Column(key, label, kind, key in CLAIMS_EDITABLE, level, width)

    return [
        col("claim_id", "Claim", "text", 112),
        col("development_month", "Dev. month", "int", 96),
        col("loss_date", "Loss date", "date", 112),
        col("status", "Status", "text", 96),
        col("cumulative_paid", "Paid", "amount", 124),
        col("cumulative_incurred", "Incurred", "amount", 124),
        col("contract_limit", "Contract limit", "amount", 128),
        col("contract_deductible", "Deductible", "amount", 112),
        col("currency", "Currency", "text", 88),
        col("line_of_business", "Line of business", "text", 140),
        col("report_date", "Report date", "date", 112),
        col("policy_inception_date", "Policy inception", "date", 128),
        col("claim_in_xs_of_deductible", "Excess of deductible", "bool", 152),
        col("claim_year_basis", "Year basis", "text", 128),
    ]


def _exposure_columns() -> list[Column]:
    def col(key: str, label: str, kind: str, width: int = 120, options: tuple[str, ...] = ()):
        level = "key" if key == "exposure_id" else "row"
        return Column(key, label, kind, key in EXPOSURES_EDITABLE, level, width, options)

    return [
        col("exposure_id", "Exposure", "text", 112),
        col("exposure_name", "Name", "text", 200),
        col("exposure_period_start", "Period start", "date", 112),
        col("exposure_period_end", "Period end", "date", 112),
        col("exposure_value", "Exposure value", "amount", 136),
        col("attachment_point", "Attachment", "amount", 120),
        col("limit", "Limit", "amount", 120),
        col("currency", "Currency", "text", 88),
        col("exposure_type", "Basis", "enum", 112, tuple(ExposureBasis.__members__)),
        col("line_of_business", "Line of business", "text", 140),
        col("aggregate", "Aggregate", "bool", 96),
        col("stacking_id", "Stacking ID", "text", 112),
        col("location", "Location", "text", 112),
        col("peril", "Peril", "text", 96),
        col("occupancy", "Occupancy", "text", 112),
    ]


CLAIMS_COLUMNS = _claims_columns()
EXPOSURE_COLUMNS = _exposure_columns()

LAYER_TYPE_LABELS = {
    "EXCESS_OF_LOSS": "Excess of loss",
    "FRANCHISE_DEDUCTIBLE": "Franchise deductible",
    "AGGREGATE_STOP_LOSS": "Aggregate stop loss",
    "QUOTA_SHARE": "Quota share",
    "SURPLUS_SHARE": "Surplus share",
}
TRIGGER_LABELS = {"LOD": "Losses occurring", "RAD": "Risks attaching", "CMB": "Claims made"}

# Per-layer headline figures: (key, label, unit, model, how to read it).
FIGURES: tuple[tuple[str, str, str, str], ...] = (
    ("ceded_incurred", "Ceded incurred", "amount", "experience"),
    ("loss_ratio", "Loss ratio", "percent", "experience"),
    ("burn_cost", "Burn cost", "percent", "burn_cost"),
    ("rating_cost", "Exposure rating cost", "amount", "exposure"),
    ("loss_cost", "Simulated loss cost", "amount", "aggregate"),
    ("required_premium", "Required premium", "amount", "aggregate"),
    ("rate_on_line", "Rate on line", "percent", "aggregate"),
)


# -- small helpers ------------------------------------------------------------------------------


def _json(value: Any) -> Any:
    """A frame cell as JSON (dates as ISO strings, NaN/NaT as ``None``)."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat()
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:10] if isinstance(value, datetime) else value.isoformat()
    return to_jsonable(value)


def _json_frame(frame: pd.DataFrame) -> list[list[Any]]:
    """Rows of ``frame`` as JSON lists, vectorised: dates as ISO strings, enums by name,
    NaN/NaT as ``None``."""
    out = pd.DataFrame(index=frame.index)
    for name in frame.columns:
        col = frame[name]
        if pd.api.types.is_datetime64_any_dtype(col):
            text = col.dt.strftime("%Y-%m-%d")
            out[name] = text.astype(object).where(col.notna(), None)
        elif pd.api.types.is_bool_dtype(col):
            out[name] = col.astype(object)
        elif pd.api.types.is_integer_dtype(col):
            out[name] = col.astype(object)
        elif pd.api.types.is_float_dtype(col):
            out[name] = col.astype(object).where(col.notna(), None)
        else:
            out[name] = [_json(v) for v in col.tolist()]
    rows: list[list[Any]] = out.values.tolist()
    return rows


def compact_amount(value: float) -> str:
    """``200k``, ``1.5m``: the market shorthand for layer terms."""
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:g}bn"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.3g}m"
    if value >= 1_000:
        return f"{value / 1_000:.3g}k"
    return f"{value:g}"


def layer_shorthand(layer_type: str, attachment: float, limit: float, cession: float,
                    aggregate_attachment: float = 0.0, aggregate_limit: float = 0.0) -> str:
    """``200k xs 100k`` for the excess-of-loss family, ``40% quota share``, and a stop
    loss by its annual terms. An occurrence limit of 0 cedes nothing (it is not
    "unlimited"), so it shows as 0; an annual limit of 0 is no annual limit."""
    if layer_type == "QUOTA_SHARE":
        return f"{cession * 100:g}% quota share"
    if layer_type == "SURPLUS_SHARE":
        return "Surplus share"
    if layer_type == "AGGREGATE_STOP_LOSS":
        top = compact_amount(aggregate_limit) if aggregate_limit > 0 else "Unlimited"
        return f"{top} xs {compact_amount(aggregate_attachment)} a year"
    return f"{compact_amount(limit)} xs {compact_amount(attachment)}"


_LABELS = {c.key: c.label for c in (*CLAIMS_COLUMNS, *EXPOSURE_COLUMNS)}
_LAYER_LABELS = {
    "occurrence_attachment": "Attachment", "occurrence_limit": "Limit",
    "aggregate_attachment": "Aggregate deductible", "aggregate_limit": "Aggregate limit",
    "number_of_reinstatements": "Reinstatements", "reinstatement_cost": "Reinstatement rates",
    "full_subject_premium": "Subject premium", "written_line": "Written line",
    "signed_line": "Signed line", "layer_name": "Name", "layer_type": "Type",
    "cession": "Cession", "sum_insured": "Sum insured",
}


def _label(field: str) -> str:
    return _LABELS.get(field) or _LAYER_LABELS.get(field) or field.replace("_", " ").capitalize()


def _field_label(entity: str, field: str, model: str = "") -> str:
    """A changed field in the user's terms (the Changes screen, undo labels)."""
    if not field:
        return ""
    if entity == "settings":
        return (model_pages.SETTING_LABELS.get((model, field))
                or model_pages.YEAR_LABELS.get(field) or _label(field))
    if field == ADDED_FIELD:
        return "Added"
    if field == REMOVED_FIELD:
        return "Removed"
    if entity in ("contract", "layers"):
        return editors.FIELD_LABELS.get(field) or _label(field)
    return _label(field)


def _change_text(entity: str, key: str, field: str, text: Any) -> str:
    """A before/after value of a contract, layer or setting change, readably."""
    if text in (None, ""):
        return ""
    try:
        value = json.loads(str(text))
    except (TypeError, ValueError):
        value = str(text)  # plain text (an enum name, a date)
    if entity == "layers" and field in (ADDED_FIELD, REMOVED_FIELD) and isinstance(value, dict):
        layer_type = str(value.get("layer_type"))
        return f"{value.get('layer_name') or 'Layer ' + key}: " + layer_shorthand(
            layer_type, float(value.get("occurrence_attachment") or 0),
            float(value.get("occurrence_limit") or 0), float(value.get("cession") or 1.0),
            float(value.get("aggregate_attachment") or 0),
            float(value.get("aggregate_limit") or 0))
    shown = (model_pages.display_setting(key, field, value) if entity == "settings"
             else editors.display_field(field, value))
    if shown is not None:
        return shown
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return display_value(value)


def display_value(value: Any) -> str:
    if value is None:
        return "blank"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.4g}"
    return str(value)


def describe_change(e: Any) -> str:
    """A change in the user's terms, for Undo/Redo and toasts."""
    if e.kind == "set" and e.entity == "claims" and e.record_key and "|" in e.record_key:
        claim, month = e.record_key.rsplit("|", 1)
        where = claim if e.field not in CLAIMS_ROW_LEVEL else f"{claim} at {month} months"
        return f"{where} {_label(e.field or '')} to {display_value(e.new_value)}"
    if e.kind == "set" and e.entity == "exposures":
        return f"{e.record_key} {_label(e.field or '')} to {display_value(e.new_value)}"
    if e.kind == "set" and e.entity in ("layers", "contract"):
        who = f"layer {e.record_key}" if e.entity == "layers" else "contract"
        field = e.field or ""
        shown = editors.display_field(field, e.new_value)
        return (f"{who} {_field_label(e.entity, field).lower()} to "
                f"{shown or display_value(e.new_value)}")
    if e.kind == "setting":
        model, key = e.record_key or "", e.field or ""
        title = MODEL_TITLES.get(model, model)
        label = _field_label("settings", key, model)
        shown = model_pages.display_setting(model, key, e.new_value)
        if key in model_pages.YEAR_LABELS:
            return f"{title} {label.lower()}"
        return f"{title} {label.lower()} to {shown or display_value(e.new_value)}"
    if e.kind == "load_dataset":
        return f"load {e.entity}"
    if e.kind == "restore_version" and e.version_id is not None:
        name = e.new_value.get("label") if isinstance(e.new_value, dict) else None
        return f"restore of version #{e.version_id}" + (f", {name}" if name else "")
    return ev.describe(e)


def _modelling_year(value: Any) -> Optional[int]:
    try:
        return int(pd.Timestamp(value).year)
    except (TypeError, ValueError):
        return None


# -- the service ----------------------------------------------------------------------------------


class WorkbenchApi:
    """The new front end's view of one workbench session."""

    def __init__(self, state: Optional[WorkbenchState] = None) -> None:
        self.state = state if state is not None else WorkbenchState()
        self.rev = 0
        self.message: Optional[dict[str, str]] = None  # shown once on the Start screen
        self._last_fingerprint: tuple = ()
        self._imports: dict[str, ImportJob] = {}  # files read, waiting to be checked

    # -- lifecycle --------------------------------------------------------------------------

    def bump(self) -> int:
        self.rev += 1
        return self.rev

    def open_startup_project(self, force_path: Optional[Path] = None) -> None:
        """Open the most recently used project, if any (best effort; a refusal becomes
        the Start screen's message)."""
        for path in recent.recent_projects()[:1]:
            force = force_path is not None and Path(path).resolve() == Path(force_path).resolve()
            try:
                self._open(ProjectSession.open(path, force=force))
            except ProjectLockedElsewhere as exc:
                self.message = {"kind": "warning", "text": str(exc), "locked": str(exc.folder)}
            except (ProjectError, ValueError, OSError) as exc:
                self.message = {"kind": "danger", "text": f"Could not reopen {path}: {exc}"}
        self.bump()

    def tick(self) -> bool:
        """Fold in background simulation progress, and notice changes made elsewhere (the
        classic workbench shares this state); True when anything shown changed."""
        try:
            changed = bool(self.state.calc.poll())
        except Exception:  # pragma: no cover - a broken poll must not stop the server loop
            log.exception("calculation poll failed")
            changed = False
        fingerprint = self._fingerprint()
        if fingerprint != self._last_fingerprint:
            self._last_fingerprint = fingerprint
            changed = True
        if changed:
            self.bump()
        return changed

    def _fingerprint(self) -> tuple:
        session = self.state.project
        return (
            None if session is None else str(session.path),
            None if session is None else session.state.cursor,
            self.state.project_version_id,
            tuple(sorted((k, id(v)) for k, v in self.state.model_outputs.items())),
        )

    def close(self) -> None:
        """Release the project (its ``project.lock``) and stop following calculations."""
        self.state.calc.close()
        self.state.close_project()

    # -- projects ---------------------------------------------------------------------------

    def _open(self, session: ProjectSession) -> None:
        self.state.open_project(session)
        recent.remember(session.path)
        warning = session.lock_warning
        self.message = {"kind": "warning", "text": warning} if warning else None

    def recent_projects(self) -> list[dict[str, Any]]:
        current = self.state.project.path.resolve() if self.state.project else None
        out = []
        for path in recent.recent_projects():
            db = path / DB_NAME
            try:
                modified = datetime.fromtimestamp(db.stat().st_mtime).isoformat(timespec="minutes")
            except OSError:
                modified = None
            out.append({
                "path": str(path),
                "name": path.name.removesuffix(".freyja"),
                "folder": str(path.parent),
                "modified": modified,
                "open": current is not None and path.resolve() == current,
            })
        return out

    def create_project(self, name: str, folder: Optional[str] = None) -> dict[str, Any]:
        try:
            session = ProjectSession.create(recent.project_path(name or "", folder), name.strip())
        except (ProjectError, ValueError, OSError) as exc:
            raise ApiError(f"Could not create the project: {exc}") from exc
        self._open(session)
        self.bump()
        return self.snapshot()

    def open_project(self, path: str, force: bool = False) -> dict[str, Any]:
        if not (path or "").strip():
            raise ApiError("Choose a project folder to open.")
        current = self.state.project
        if current is not None and current.path.resolve() == Path(path.strip()).resolve():
            return self.snapshot()  # already open here
        try:
            session = ProjectSession.open(Path(path.strip()), force=force)
        except ProjectLockedElsewhere as exc:
            raise ApiError(str(exc), status=409, locked=str(exc.folder)) from exc
        except (ProjectError, ValueError, OSError) as exc:
            raise ApiError(f"Could not open {path}: {exc}") from exc
        self._open(session)
        self.bump()
        return self.snapshot()

    def open_demo(self, folder: Optional[str] = None) -> dict[str, Any]:
        """Create (or reopen) the demo project: the bundled claims and exposures, a demo
        contract and one 200k xs 100k excess-of-loss layer."""
        from app.service import (
            build_contract_metadata,
            build_layer,
            parse_claims_csv,
            parse_exposures_csv,
        )

        base = Path(folder).expanduser() if folder else recent.default_projects_dir()
        path = recent.project_path(DEMO_NAME, base)
        current = self.state.project
        if current is not None and current.path.resolve() == path.resolve():
            return self.snapshot()
        try:
            if (path / DB_NAME).is_file():
                self._open(ProjectSession.open(path))
                self.bump()
                return self.snapshot()
            base.mkdir(parents=True, exist_ok=True)
            session = ProjectSession.create(path, DEMO_NAME)
        except ProjectLockedElsewhere as exc:
            raise ApiError(str(exc), status=409, locked=str(exc.folder)) from exc
        except (ProjectError, ValueError, OSError) as exc:
            raise ApiError(f"Could not create the demo project: {exc}") from exc
        session.load_many([
            ("claims", parse_claims_csv(DEMO_DIR / "claims_demo.csv"), "demo data"),
            ("exposures", parse_exposures_csv(DEMO_DIR / "exposures_demo.csv"), "demo data"),
        ])
        session.set_contract(build_contract_metadata({
            "contract_id": "DEMO-2024", "contract_description": "Demo property excess of loss",
            "cedent_name": "Demo Insurance plc", "trigger_basis": "LOD",
            "indexation_clause": "FIC", "indexation_margin": 0.0,
            "inception_date": date(2024, 1, 1), "expiration_date": date(2024, 12, 31),
        }), source="demo data")
        session.add_layer(build_layer({
            "layer_id": 1, "layer_name": "Layer 1", "layer_type": "EXCESS_OF_LOSS",
            "occurrence_attachment": 100_000, "occurrence_limit": 200_000,
            "full_subject_premium": 2_200_000,
        }))
        self._open(session)
        self.bump()
        return self.snapshot()

    # -- start from a previous project -----------------------------------------------------

    def previous_project(self, path: str) -> dict[str, Any]:
        """What a previous project holds, read without opening it: its contract and layers,
        data, changed settings, notes and saved versions; and a name for the next one."""
        from app.project.store import ReadOnlyStore

        if not (path or "").strip():
            raise ApiError("Choose the previous project.")
        try:
            store = ReadOnlyStore.read(path.strip())
        except (ProjectError, OSError) as exc:
            raise ApiError(f"Could not read {path}: {exc}") from exc
        try:
            rs = store.replay()
            versions = store.list_versions()
            notes = {k: n for k, n in store.notes().items() if n.markdown.strip()}
            name = store.name
        except (ProjectError, ev.ReplayError) as exc:
            raise ApiError(f"Could not read {path}: {exc}") from exc
        finally:
            store.close()
        meta = rs.contract_metadata
        year = meta.inception_date.year if meta is not None else None
        return {
            "path": str(Path(path.strip())), "name": name,
            "suggested_name": next_name(name, year),
            "contract": None if meta is None else {
                "id": meta.contract_id, "cedent": meta.cedent_name,
                "inception": meta.inception_date.isoformat(),
                "expiration": meta.expiration_date.isoformat(),
                "next_inception": roll_year(meta.inception_date).isoformat(),
                "next_expiration": roll_year(meta.expiration_date).isoformat(),
            },
            "layers": [{"id": lyr.layer_id, "name": lyr.layer_name,
                        "shorthand": layer_shorthand(
                            str(to_jsonable(lyr.layer_type)), float(lyr.occurrence_attachment),
                            float(lyr.occurrence_limit), float(lyr.cession or 1.0),
                            float(lyr.aggregate_attachment), float(lyr.aggregate_limit))}
                       for lyr in rs.layers],
            "claims": None if rs.claims is None else len(rs.claims),
            "exposures": None if rs.exposures is None else len(rs.exposures),
            "settings": sorted(model_pages.PAGE_TITLES.get(k, k)
                               for k, v in rs.settings.items() if v),
            "notes": sorted(NOTE_TITLES.get(k, k) for k in notes),
            "versions": [{"id": v.id, "label": v.label, "final": v.is_final,
                          "created_at": v.created_at} for v in reversed(versions)],
        }

    def create_from_previous(self, name: str, path: str, *, version_id: Optional[int] = None,
                             folder: Optional[str] = None, contract: bool = True,
                             settings: bool = True, claims: bool = True,
                             exposures: bool = True, notes: bool = True,
                             roll_forward: bool = True) -> dict[str, Any]:
        """A new project that starts from a previous one (its working copy, or one of its
        saved versions): what is carried becomes the new project's originals -- the data,
        the contract (its period moved on a year with ``roll_forward``) and its layers --
        and the previous settings and notes are set again. The previous project is read,
        never changed."""
        from app.project.store import ReadOnlyStore

        if not (name or "").strip():
            raise ApiError("Name the new project.")
        try:
            store = ReadOnlyStore.read((path or "").strip())
        except (ProjectError, OSError) as exc:
            raise ApiError(f"Could not read {path}: {exc}") from exc
        try:
            if version_id is not None:
                info = store.version(int(version_id))
                rs = store.version_state(info.id)
                kept_notes = store.notes(info.id)
                origin = f"{store.name}, version #{info.id} {info.label}"
            else:
                rs = store.replay()
                kept_notes = store.notes()
                origin = f"{store.name}, working copy"
        except (ProjectError, ev.ReplayError, ValueError, KeyError) as exc:
            raise ApiError(f"Could not read {path}: {exc}") from exc
        finally:
            store.close()
        source = f"from {origin}"
        try:
            session = ProjectSession.create(recent.project_path(name, folder), name.strip())
        except (ProjectError, ValueError, OSError) as exc:
            raise ApiError(f"Could not create the project: {exc}") from exc
        try:
            data = [(entity, value, source) for entity, value, wanted in
                    (("claims", rs.claims, claims), ("exposures", rs.exposures, exposures))
                    if wanted and value is not None]
            if data:
                session.load_many(data)
            if contract and rs.contract_metadata is not None:
                meta = rs.contract_metadata
                if roll_forward:
                    meta = rolled_contract(meta)
                session.set_contract(meta, source=source)
                for layer in rs.layers:
                    session.add_layer(layer)
        except _REJECTED as exc:
            session.close()
            raise ApiError(f"The new project could not take {origin}: {exc}") from exc
        self._open(session)
        if settings:
            for model, values in rs.settings.items():
                if values and model in model_pages.DEFAULT_SETTINGS:
                    try:
                        self.state.update_model_settings(model, dict(values))
                    except _REJECTED:
                        log.warning("setting %s not carried over", model, exc_info=True)
        if notes:
            for key, note in kept_notes.items():
                if note.markdown.strip():
                    self.state.set_note(key, note.markdown)
        self.bump()
        return self.snapshot()

    def close_project(self) -> dict[str, Any]:
        self.state.close_project()
        self.bump()
        return self.snapshot()

    # -- commands ----------------------------------------------------------------------------

    def _session(self) -> ProjectSession:
        if self.state.project is None:
            raise ApiError("Open or create a project first.", status=409)
        return self.state.project

    def _command(self, command: Callable[[ProjectSession], Any]) -> Any:
        self._session()
        try:
            result = self.state.apply_project(command)
        except KeyError as exc:
            name = exc.args[0] if exc.args else ""
            raise ApiError(f"{_label(str(name))} cannot be edited." if name
                           else "That change was not accepted.") from exc
        except _REJECTED as exc:
            raise ApiError(str(exc) or "That change was not accepted.") from exc
        self.bump()
        return result

    def set_cell(self, entity: str, key: str, field: str, value: Any) -> dict[str, Any]:
        """Edit one claims/exposures cell, addressed by record key (``CLM001|24``,
        ``EXP2022``). A claim-level field of a claim may be addressed by any of its rows."""
        if entity not in ENTITIES:
            raise ApiError(f"Cells of {entity!r} cannot be edited here.")
        session = self._session()
        try:
            row = session.row_of(entity, key)
        except _REJECTED as exc:
            raise ApiError(str(exc)) from exc
        result = self._command(lambda p: p.set_cell(entity, row, field, value))
        return {"changed": result is not None, "state": self.snapshot()}

    def set_cells(self, entity: str, cells: list[Mapping[str, Any]]) -> dict[str, Any]:
        """A paste: ``cells`` = ``[{"key", "field", "value"}, ...]`` saved as ONE change
        (one undo step), all or nothing."""
        if entity not in ENTITIES:
            raise ApiError(f"Cells of {entity!r} cannot be edited here.")
        if not cells:
            raise ApiError("There is nothing to paste.")
        if len(cells) > MAX_PASTE_CELLS:
            raise ApiError(f"Paste at most {MAX_PASTE_CELLS:,} cells at a time.")
        session = self._session()
        editable = {c.key for c in (CLAIMS_COLUMNS if entity == "claims" else EXPOSURE_COLUMNS)
                    if c.editable}
        resolved = []
        for cell in cells:
            key, field = str(cell.get("key", "")), str(cell.get("field", ""))
            if field not in editable:
                raise ApiError(f"The pasted range covers {_label(field)}, which cannot be edited.")
            try:
                row = session.row_of(entity, key)
            except _REJECTED as exc:
                raise ApiError(str(exc)) from exc
            resolved.append((row, field, cell.get("value")))
        result = self._command(lambda p: p.set_cells(entity, resolved))
        return {"changed": len(result or []), "state": self.snapshot()}

    def revert_cell(self, entity: str, key: str, field: str) -> dict[str, Any]:
        result = self._command(lambda p: p.revert_cell(entity, key, field))
        return {"changed": result is not None, "state": self.snapshot()}

    def revert_all(self, entity: Optional[str] = None) -> dict[str, Any]:
        result = self._command(lambda p: p.revert_all(entity))
        return {"changed": result is not None, "state": self.snapshot()}

    # -- contract and layers -----------------------------------------------------------------

    def contract_detail(self) -> dict[str, Any]:
        """The contract and layers editor: every field with its value, whether it was
        edited (and from what), help, and the checks on each layer and the tower."""
        session = self._session()
        state = self.state
        edited = {**self._edited_cells("contract"), **self._edited_cells("layers")}
        added = {key for (entity, key, f) in edited if entity == "layers" and f == ADDED_FIELD}
        removed = [
            {"id": int(key), "name": (mark.get("original") or {}).get("layer_name") or
             f"Layer {key}", "by": mark.get("by"), "at": mark.get("at")}
            for (entity, key, f), mark in edited.items()
            if entity == "layers" and f == REMOVED_FIELD
        ]
        meta = state.contract_metadata
        return {
            "contract": None if meta is None else editors.contract_view(meta, edited),
            "new_contract": editors.contract_view_defaults(self._latest_data_year())
            if meta is None else None,
            "layers": [editors.layer_view(layer, edited, added=str(layer.layer_id) in added)
                       for layer in state.layers],
            "removed": sorted(removed, key=lambda r: r["id"]),
            "tower": editors.tower_notes(state.layers),
            "types": [{"value": k, "label": label, "help": h} for k, label, h in
                      editors.LAYER_TYPES],
            "suggested": (suggested := editors.suggested_layer(state.layers)),
            "new_layer": editors.new_layer_forms(suggested),
            "setup": session.layers_setup_phase(),
            "currency": self._currency(),
        }

    def _editor(self, command: Callable[[], Any]) -> Any:
        try:
            return command()
        except editors.EditorError as exc:
            raise ApiError(str(exc)) from exc

    def create_contract(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """The first contract of a project (its original)."""
        if self.state.contract_metadata is not None:
            raise ApiError("This project already has a contract; edit its fields instead.",
                           status=409)
        meta = self._editor(lambda: editors.contract_from(values))
        self._command(lambda p: p.set_contract(meta))
        return {"changed": True, "state": self.snapshot()}

    def set_contract_field(self, field: str, value: Any) -> dict[str, Any]:
        current = self.state.contract_metadata
        if current is None:
            raise ApiError("Create the contract first.", status=409)
        meta = self._editor(lambda: editors.contract_from(
            {field: value}, to_jsonable(current.to_dict())))
        result = self._command(lambda p: p.set_contract(meta))
        return {"changed": bool(result), "state": self.snapshot()}

    def _layer(self, layer_id: Any) -> Any:
        try:
            lid = int(layer_id)
        except (TypeError, ValueError) as exc:
            raise ApiError("Name the layer by its ID.") from exc
        layer = next((lyr for lyr in self.state.layers if lyr.layer_id == lid), None)
        if layer is None:
            raise ApiError(f"There is no layer {lid}.", status=404)
        return layer

    def set_layer_field(self, layer_id: Any, field: str, value: Any) -> dict[str, Any]:
        layer = self._layer(layer_id)
        clean = self._editor(lambda: editors.clean_layer_value(field, value))
        result = self._command(lambda p: p.set_layer_field(layer.layer_id, field, clean))
        return {"changed": result is not None, "state": self.snapshot()}

    def set_layer_fields(self, layer_id: Any, values: Mapping[str, Any]) -> dict[str, Any]:
        """Several fields of one layer as one change (the reinstatement schedule)."""
        layer = self._layer(layer_id)
        if not values:
            raise ApiError("There is nothing to change.")
        clean = self._editor(lambda: {k: editors.clean_layer_value(k, v)
                                      for k, v in values.items()})
        result = self._command(lambda p: p.set_layer_fields(layer.layer_id, clean))
        return {"changed": bool(result), "state": self.snapshot()}

    def add_layer(self, values: Mapping[str, Any]) -> dict[str, Any]:
        self._session()
        if self.state.contract_metadata is None:
            raise ApiError("Create the contract first, then add its layers.", status=409)
        layer = self._editor(lambda: editors.new_layer(values, self.state.layers))
        self._command(lambda p: p.add_layer(layer))
        return {"changed": True, "id": layer.layer_id, "state": self.snapshot()}

    def remove_layer(self, layer_id: Any) -> dict[str, Any]:
        layer = self._layer(layer_id)
        self._command(lambda p: p.remove_layer(layer.layer_id))
        return {"changed": True, "state": self.snapshot()}

    # -- model screens ---------------------------------------------------------------------

    def _model_key(self, model: str) -> str:
        if model not in model_pages.PAGES:
            raise ApiError(f"There is no model {model!r}.", status=404)
        return model

    def model_page(self, model: str) -> dict[str, Any]:
        """One model's screen: settings, headline, notes, charts and tables."""
        model = self._model_key(model)
        self._session()
        return model_pages.page_view(model, self.state, self._status(model))

    def charts(self, page: str) -> dict[str, Any]:
        """The charts of a screen that is not a model's (the claims)."""
        from app.api.charts import PAGE_CHARTS, page_charts

        if page not in PAGE_CHARTS:
            raise ApiError(f"There are no charts for {page!r}.", status=404)
        self._session()
        return {"charts": page_charts(page, self.state.chart_bundle(), layers=self.state.layers)}

    def _settings_change(self, model: str, values: Mapping[str, Any]) -> dict[str, Any]:
        self._session()
        cursor = self.state.project.state.cursor if self.state.project else None
        try:
            self.state.update_model_settings(model, dict(values))
        except _REJECTED as exc:
            raise ApiError(str(exc) or "That setting was not accepted.") from exc
        self.bump()
        changed = self.state.project is not None and self.state.project.state.cursor != cursor
        return {"changed": changed, "state": self.snapshot()}

    def set_setting(self, model: str, key: str, value: Any) -> dict[str, Any]:
        model = self._model_key(model)
        clean = self._editor(lambda: model_pages.clean_setting(model, key, value, self.state))
        return self._settings_change(model, {key: clean})

    def reset_setting(self, model: str, key: Optional[str] = None) -> dict[str, Any]:
        """Put one setting (or every setting of the model) back to its default."""
        model = self._model_key(model)
        defaults = model_pages.DEFAULT_SETTINGS[model]()
        if key is None:
            values = defaults
        elif key in defaults:
            values = {key: defaults[key]}
        else:
            raise ApiError(f"{key!r} is not a setting of this model.")
        return self._settings_change(model, values)

    def set_year(self, year: Any, column: str, value: Any) -> dict[str, Any]:
        """One cell of the burn cost's per-year table."""
        self._session()
        try:
            y = int(year)
        except (TypeError, ValueError) as exc:
            raise ApiError("Name the year.") from exc
        change = self._editor(lambda: model_pages.year_change(self.state, y, column, value))
        return self._settings_change("burn_cost", change)

    # -- import ----------------------------------------------------------------------------

    def import_upload(self, entity: str, filename: str, data: bytes) -> dict[str, Any]:
        """Read a claims or exposures file; nothing is saved. Returns its sheets, the
        header row found, its columns and the suggested match to the workbench's fields."""
        if entity not in imports.TARGETS:
            raise ApiError("Import claims or exposures.")
        self._session()
        try:
            sheets = imports.read_file(filename or "data.csv", data)
        except imports.FileReadError as exc:
            raise ApiError(str(exc)) from exc
        job_id = secrets.token_hex(8)
        while len(self._imports) >= 4:  # keep the last few files only
            self._imports.pop(next(iter(self._imports)))
        self._imports[job_id] = ImportJob(entity, filename or "data.csv", sheets)
        names = list(sheets)
        wanted = "claims" if entity == "claims" else "exposures"
        sheet = next((n for n in names if n.strip().lower() == wanted), names[0])
        return {"id": job_id, **self._import_layout(job_id, sheet, None)}

    def _job(self, job_id: str) -> "ImportJob":
        job = self._imports.get(job_id)
        if job is None:
            raise ApiError("That file is no longer open; choose it again.", status=404)
        return job

    def _import_layout(self, job_id: str, sheet: str, header_row: Optional[int]
                       ) -> dict[str, Any]:
        job = self._job(job_id)
        if sheet not in job.sheets:
            raise ApiError(f"There is no sheet {sheet!r} in the file.")
        raw = job.sheets[sheet]
        header = imports.detect_header(raw) if header_row is None else \
            self._header(raw, header_row)
        columns = imports.columns_of(raw, header)
        return {
            "entity": job.entity, "filename": job.filename, "sheets": list(job.sheets),
            "sheet": sheet, "header_row": imports.file_row(raw, header),
            "rows": len(raw) - header - 1, "first_row": imports.file_row(raw, 0),
            "last_row": imports.file_row(raw, len(raw) - 1),
            "columns": columns, "fields": imports.options_for(job.entity),
            "mapping": imports.suggest_mapping(job.entity, [c["name"] for c in columns]),
            "replaces": self._import_replaces(job.entity),
        }

    def import_layout(self, job_id: str, sheet: str, header_row: Optional[int]
                      ) -> dict[str, Any]:
        """The columns and suggested match for another sheet or header row."""
        return self._import_layout(job_id, sheet, header_row)

    def _import_replaces(self, entity: str) -> Optional[dict[str, Any]]:
        data = self.state.claims if entity == "claims" else self.state.exposures
        if data is None:
            return None
        edits = sum(1 for (e, _k, _f) in self._edited_cells(entity) if e == entity)
        return {"records": len(data), "edits": edits}

    def _import_build(self, job_id: str, sheet: str, header_row: int,
                      mapping: Mapping[str, Any], dayfirst: bool,
                      decimal_comma: bool = False) -> tuple[Any, Any]:
        job = self._job(job_id)
        if sheet not in job.sheets:
            raise ApiError(f"There is no sheet {sheet!r} in the file.")
        raw = job.sheets[sheet]
        header = self._header(raw, header_row)
        clean = {str(k): (str(v) if v else None) for k, v in mapping.items()
                 if k in imports.TARGET_KEYS[job.entity]}
        built = imports.build(job.entity, raw, header, clean, dayfirst=bool(dayfirst),
                              decimal_comma=decimal_comma)
        return job, (built, clean)

    @staticmethod
    def _header(raw: pd.DataFrame, header_row: Any) -> int:
        try:
            return imports.header_position(raw, int(header_row))
        except (TypeError, ValueError) as exc:
            raise ApiError(str(exc) if isinstance(exc, ValueError) and "Row" in str(exc)
                           else "Choose the row with the column names.") from exc

    def import_check(self, job_id: str, sheet: str, header_row: int,
                     mapping: Mapping[str, Any], dayfirst: bool = True,
                     decimal_comma: bool = False) -> dict[str, Any]:
        """Every problem the file has with this match, a preview, and what loading does.
        Nothing is saved."""
        job, (built, clean) = self._import_build(job_id, sheet, header_row, mapping, dayfirst,
                                                 decimal_comma)
        entity = job.entity
        if built.errors == 0 and not built.frame.empty:
            try:
                data = imports.to_pyre(entity, built)
            except (ValueError, KeyError, TypeError) as exc:
                built.problems.append(imports.Problem(None, "", str(exc)))
                data = None
        else:
            data = None
        listed = sorted(built.problems, key=lambda p: (p.severity != "error", p.row or 0))
        frame = imports.to_workbench_frame(entity, built) if not built.frame.empty else None
        preview = None
        if frame is not None:
            head = frame.head(imports.PREVIEW_ROWS)
            preview = {
                "columns": [{"key": c, "label": imports.TARGET_KEYS[entity][c].label,
                             "kind": imports.TARGET_KEYS[entity][c].kind} for c in head.columns],
                "rows": [[_json_cell(v) for v in row] for row in
                         head.itertuples(index=False, name=None)],
                "file_rows": built.file_rows[:imports.PREVIEW_ROWS],
            }
        counts: dict[str, Any] = {"rows": len(built.file_rows)}
        key = "claim_id" if entity == "claims" else "exposure_id"
        if key in built.frame:
            counts[entity] = len({v for v in built.frame[key] if v is not None})
        if data is not None and entity == "exposures":
            counts["total"] = float(sum(e.exposure_values.exposure_value for e in data))
        errors = sum(1 for p in built.problems if p.severity == "error")
        return {
            "ok": data is not None and errors == 0, "errors": errors,
            "warnings": sum(1 for p in built.problems if p.severity == "warning"),
            "problems": [p.to_dict(entity, clean) for p in listed[:imports.MAX_PROBLEMS]],
            "more": max(0, len(listed) - imports.MAX_PROBLEMS),
            "counts": counts, "preview": preview,
            "replaces": self._import_replaces(entity),
        }

    def import_load(self, job_id: str, sheet: str, header_row: int,
                    mapping: Mapping[str, Any], dayfirst: bool = True,
                    decimal_comma: bool = False) -> dict[str, Any]:
        """Load the file as the project's claims or exposures -- one change, undoable --
        only if the check finds no errors."""
        check = self.import_check(job_id, sheet, header_row, mapping, dayfirst, decimal_comma)
        if not check["ok"]:
            raise ApiError("The file still has problems; fix them and check again.",
                           problems=[p for p in check["problems"]
                                     if p["severity"] == "error"][:20])
        job, (built, _clean) = self._import_build(job_id, sheet, header_row, mapping, dayfirst,
                                                  decimal_comma)
        data = imports.to_pyre(job.entity, built)
        source = f"import: {job.filename}" + (f" ({sheet})" if len(job.sheets) > 1 else "")
        try:
            if job.entity == "claims":
                self.state.set_loaded_data(claims=data, source=source)
            else:
                self.state.set_loaded_data(exposures=data, source=source)
        except _REJECTED as exc:
            raise ApiError(f"The file was not loaded: {exc}") from exc
        self.state.mark_inputs_changed()
        self._imports.pop(job_id, None)
        self.bump()
        noun = "claim" if job.entity == "claims" else "exposure"
        return {"text": f"Imported {len(data):,} {noun}{'' if len(data) == 1 else 's'} from "
                        f"{job.filename}.", "state": self.snapshot()}

    # -- notes ------------------------------------------------------------------------------

    def notes(self) -> dict[str, Any]:
        """Every note section: its text, the text rendered, who wrote it last."""
        self._session()
        from app.notes import NOTE_SECTIONS

        out = []
        for key, section in NOTE_SECTIONS.items():
            text = self.state.notes.get(key, "")
            record = self.state.notes_baseline.get(key)
            out.append({"key": key, "title": section.title, "placeholder": section.placeholder,
                        "markdown": text, "html": render_note(text),
                        "edited_at": record.edited_at if record and text else None,
                        "edited_by": record.edited_by if record and text else None})
        return {"sections": out}

    def save_note(self, section: str, markdown: str) -> dict[str, Any]:
        from app.notes import NOTE_SECTIONS

        self._session()
        if section not in NOTE_SECTIONS:
            raise ApiError(f"There is no note section {section!r}.", status=404)
        if not isinstance(markdown, str):
            raise ApiError("A note is text.")
        if len(markdown) > 100_000:
            raise ApiError("A note can hold at most 100,000 characters.")
        self.state.set_note(section, markdown)
        note = next(n for n in self.notes()["sections"] if n["key"] == section)
        return {"note": note}

    # -- versions, compare, report -------------------------------------------------------

    def versions(self) -> dict[str, Any]:
        self._session()
        return version_pages.versions_view(self.state)

    def _version_id(self, version_id: Any) -> int:
        session = self._session()
        try:
            vid = int(version_id)
            session.store.version(vid)
        except (TypeError, ValueError, ProjectError) as exc:
            raise ApiError("There is no such version.", status=404) from exc
        return vid

    def version_detail(self, version_id: Any) -> dict[str, Any]:
        vid = self._version_id(version_id)
        return {"id": vid, "changes": version_pages.version_changes(self.state, vid)}

    def save_version(self, label: str, final: bool = False) -> dict[str, Any]:
        """Save the working copy as a version, at once; a model still simulating is
        filled in when its simulation finishes."""
        from app.persistence import save_project_version

        session = self._session()
        if not self.state.is_ready_to_price():
            raise ApiError("Load claims and exposures and set up a contract with a layer "
                           "before saving a version.", status=409)
        name = (label or "").strip()
        if not name:
            raise ApiError("Give the version a name.")
        try:
            vid = save_project_version(self.state, name, is_final=bool(final))
        except _REJECTED as exc:
            raise ApiError(f"The version was not saved: {exc}") from exc
        save = self.state.version_saves[vid]
        text = f"Saved version #{vid}, {name}."
        if session.last_export_error:
            text += f" Its folder could not be written ({session.last_export_error})."
        elif not save.done:
            text += " Its simulation results follow when the simulation finishes."
        self.bump()
        return {"id": vid, "text": text, "state": self.snapshot()}

    def restore_version(self, version_id: Any) -> dict[str, Any]:
        """Make a version the working copy again (undoable; nothing is deleted)."""
        from app.persistence import load_project_version

        vid = self._version_id(version_id)
        try:
            problems = load_project_version(self.state, vid)
        except _REJECTED as exc:
            raise ApiError(f"Version #{vid} could not be restored: {exc}") from exc
        self.bump()
        return {"problems": problems, "state": self.snapshot()}

    def copy_version(self, version_id: Any, label: str = "") -> dict[str, Any]:
        vid = self._version_id(version_id)
        session = self._session()
        name = (label or "").strip() or f"Copy of #{vid}"
        new_id = session.copy_version(vid, name)
        self.bump()
        return {"id": new_id, "state": self.snapshot()}

    def mark_final(self, version_id: Any, final: bool) -> dict[str, Any]:
        from app.project.bundle import write_version_export

        vid = self._version_id(version_id)
        session = self._session()
        session.store.set_final(vid, bool(final))
        try:
            write_version_export(session.store, vid)  # the folder's manifest carries it
        except OSError:
            log.warning("could not rewrite the folder of version %s", vid, exc_info=True)
        self.bump()
        return {"state": self.snapshot()}

    def compare(self, a: str, b: str) -> dict[str, Any]:
        self._session()
        try:
            view = version_pages.compare_view(self.state, a, b)
        except (KeyError, ProjectError) as exc:
            raise ApiError("Choose two things to compare from the lists.", status=404) from exc
        view["options"] = version_pages.compare_options(self.state)
        return view

    def report(self, provisional: bool = False) -> tuple[Any, str]:
        """``(ReportData, base file name)`` of the working copy; never waits. Without
        ``provisional`` and while a simulation runs: what is simulated so far, marked."""
        from app.report import ReportNotReady, ReportPending, report_filename, report_now

        self._session()
        try:
            try:
                report = report_now(self.state, provisional=provisional)
            except ReportPending:
                report = report_now(self.state, provisional=True)
        except ReportPending as exc:
            raise ApiError("No simulated years to report yet; try again in a moment.",
                           status=409, progress=str(exc)) from exc
        except ReportNotReady as exc:
            raise ApiError(f"Nothing to report yet: {exc}.", status=409) from exc
        name = report_filename(self.state, "html", provisional=report.provisional is not None)
        return report, name.removesuffix(".html")

    def report_info(self) -> dict[str, Any]:
        report, name = self.report()
        return {"provisional": report.provisional is not None,
                "html": f"{name}.html", "xlsx": f"{name}.xlsx",
                "updating": [model_pages.PAGE_TITLES[k] for k in MODEL_KEYS
                             if self.state.calc.status(k).updating]}

    def _stack_label(self, which: str) -> Optional[str]:
        session = self.state.project
        if session is None:
            return None
        stack = session.state.undo_stack if which == "undo" else session.state.redo_stack
        if not stack:
            return None
        event = next((e for e in session.store.events() if e.seq == stack[-1]), None)
        if event is None:
            return None
        size = session.group_size(event.seq) if event.kind == "set" else 1
        if size > 1 and event.entity == "layers":
            members = [e for e in session.store.events()
                       if e.seq == event.seq or (e.kind == "set" and e.target_seq == event.seq)]
            return f"layer {event.record_key} " + ", ".join(
                _label(e.field or "").lower() for e in members)
        return f"paste of {size:,} cells" if size > 1 else describe_change(event)

    def undo(self) -> dict[str, Any]:
        self._session()
        label = self._stack_label("undo")
        self._command(lambda p: p.undo())
        return {"done": f"Undone: {label}" if label else "Undone", "state": self.snapshot()}

    def redo(self) -> dict[str, Any]:
        self._session()
        label = self._stack_label("redo")
        self._command(lambda p: p.redo())
        return {"done": f"Redone: {label}" if label else "Redone", "state": self.snapshot()}

    def recalculate(self) -> dict[str, Any]:
        self.state.recalculate(force=True)
        self.bump()
        return self.snapshot()

    # -- reads -------------------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Everything the shell shows: project, contract, layers, headline figures per
        layer with their freshness, model status and data health."""
        state = self.state
        return {
            "rev": self.rev,
            "message": self.message,
            "project": self._project_info(),
            "contract": self._contract(),
            "layers": self._layers(),
            "summary": self._summary(),
            "models": self._models(),
            "data": self._data_health(),
            "ready": state.is_ready_to_price(),
            "calc": self._calc(),
            "currency": self._currency(),
            "version": _pyre_version(),
        }

    def _project_info(self) -> Optional[dict[str, Any]]:
        session = self.state.project
        if session is None:
            return None
        rs = session.state
        version = None
        if self.state.project_version_id is not None:
            try:
                info = session.store.version(self.state.project_version_id)
                version = {"id": info.id, "label": info.label, "final": info.is_final}
            except Exception:  # a deleted version: no chip
                version = None
        return {
            "name": session.name,
            "path": str(session.path),
            "cursor": rs.cursor,  # moves with every committed change (fetch changes then)
            "edits": len(rs.active),
            "can_undo": rs.can_undo,
            "can_redo": rs.can_redo,
            "undo_label": self._stack_label("undo"),
            "redo_label": self._stack_label("redo"),
            "version": version,
            "versions": len(session.store.list_versions()),
            "lock_warning": session.lock_warning,
        }

    def _contract(self) -> Optional[dict[str, Any]]:
        meta = self.state.contract_metadata
        if meta is None:
            return None
        d = meta.to_dict()
        trigger = to_jsonable(d.get("trigger_basis"))
        return {
            "id": d.get("contract_id"),
            "description": d.get("contract_description") or "",
            "cedent": d.get("cedent_name") or "",
            "inception": _json(d.get("inception_date")),
            "expiration": _json(d.get("expiration_date")),
            "trigger": TRIGGER_LABELS.get(str(trigger), str(trigger)),
        }

    def _layers(self) -> list[dict[str, Any]]:
        out = []
        for layer in self.state.layers:
            d = to_jsonable(layer.to_dict())
            layer_type = str(d.get("layer_type"))
            attachment = float(d.get("occurrence_attachment") or 0.0)
            limit = float(d.get("occurrence_limit") or 0.0)
            out.append({
                "id": d.get("layer_id"),
                "name": d.get("layer_name"),
                "type": layer_type,
                "type_label": LAYER_TYPE_LABELS.get(layer_type, layer_type),
                "attachment": attachment,
                "limit": limit,
                "aggregate_limit": float(d.get("aggregate_limit") or 0.0),
                "reinstatements": int(d.get("number_of_reinstatements") or 0),
                "shorthand": layer_shorthand(
                    layer_type, attachment, limit, float(d.get("cession") or 1.0),
                    float(d.get("aggregate_attachment") or 0.0),
                    float(d.get("aggregate_limit") or 0.0)),
            })
        return out

    def _latest_data_year(self) -> Optional[int]:
        frame = self.state.exposures_frame
        if frame is None or frame.empty or "exposure_period_start" not in frame:
            frame = self.state.claims_frame
            column = "loss_date"
        else:
            column = "exposure_period_start"
        if frame is None or frame.empty or column not in frame:
            return None
        years = pd.to_datetime(frame[column], errors="coerce").dt.year.dropna()
        return int(years.max()) if not years.empty else None

    def _currency(self) -> str:
        frame = self.state.claims_frame
        if frame is not None and not frame.empty and "currency" in frame:
            values = frame["currency"].dropna().astype(str).unique()
            if len(values) == 1:
                return str(values[0])
        return ""

    def _status(self, model: str) -> dict[str, Any]:
        status = self.state.calc.status(model)
        progress = None
        if status.progress is not None and status.progress.n_total:
            progress = {"done": status.progress.n_done, "total": status.progress.n_total}
        return {"state": status.state, "badge": status.badge(), "progress": progress,
                "message": status.message}

    def _summary(self) -> dict[str, Any]:
        outputs = self.state.model_outputs
        results = self.state.results
        burn_settings = self.state.model_settings.get("burn_cost", {})
        layers = self._layers()
        burn_layer = burn_settings.get("layer_id")
        if burn_layer is None and layers:
            burn_layer = layers[0]["id"]
        statuses = {model: self._status(model) for model in MODEL_KEYS}

        def headline(model: str, key: str) -> Optional[float]:
            output = outputs.get(model)
            value = None if output is None else output.headline.get(key)
            return None if value is None or (isinstance(value, float) and math.isnan(value)) \
                else float(value)

        loss_ratio: dict[Any, Optional[float]] = {}
        if results is not None and not results.by_layer_year.empty:
            for layer_id, group in results.by_layer_year.groupby("layer_id"):
                earned = float(group["earned_premium"].sum())
                ceded = float(group["ceded_incurred"].sum())
                loss_ratio[int(layer_id)] = ceded / earned if earned > 0 else None

        rows = []
        for layer in layers:
            name = layer["name"]
            premium = headline("aggregate", f"required_premium[{name}]")
            values = {
                "ceded_incurred": headline("experience", f"ceded_incurred[{name}]"),
                "loss_ratio": loss_ratio.get(layer["id"]),
                "burn_cost": headline("burn_cost", "weighted_burn_cost")
                if layer["id"] == burn_layer else None,
                "rating_cost": headline("exposure", f"rating_cost[{name}]"),
                "loss_cost": headline("aggregate", f"loss_cost[{name}]"),
                "required_premium": premium,
                "rate_on_line": premium / layer["limit"]
                if premium is not None and layer["limit"] > 0 else None,
            }
            figures = []
            for key, label, unit, model in FIGURES:
                if key == "burn_cost" and layer["id"] != burn_layer:
                    continue
                figures.append({
                    "key": key, "label": label, "unit": unit, "model": model,
                    "value": values[key], **{k: statuses[model][k] for k in ("state", "badge")},
                })
            rows.append({"id": layer["id"], "name": name, "shorthand": layer["shorthand"],
                         "figures": figures})
        programme = headline("aggregate", "required_premium_programme")
        return {
            "layers": rows,
            "programme": {"required_premium": programme, **statuses["aggregate"]},
        }

    def _models(self) -> dict[str, Any]:
        out = {}
        for key in MODEL_KEYS:
            output = self.state.model_outputs.get(key)
            out[key] = {
                "title": MODEL_TITLES[key],
                "notes": list(output.notes) if output is not None else [],
                **self._status(key),
            }
        return out

    def _calc(self) -> dict[str, Any]:
        calc = self.state.calc
        progress = calc.progress()
        return {
            "busy": calc.busy(),
            "updating": sorted(calc.stale_models()),
            "progress": None if progress is None or not progress.n_total
            else {"done": progress.n_done, "total": progress.n_total},
            "error": calc.results_error,
        }

    def _data_health(self) -> dict[str, Any]:
        claims = self.state.claims_frame
        exposures = self.state.exposures_frame
        out: dict[str, Any] = {"claims": None, "exposures": None}
        if claims is not None and not claims.empty:
            per_claim = claims.sort_values("development_month").groupby("claim_id").tail(1)
            years = sorted({y for y in (_modelling_year(v) for v in per_claim["loss_date"])
                            if y is not None})
            status = per_claim["status"].fillna("").astype(str).str.lower()
            out["claims"] = {
                "count": int(per_claim.shape[0]),
                "rows": int(claims.shape[0]),
                "open": int((status == "open").sum()),
                "years": years,
                "incurred": float(per_claim["cumulative_incurred"].sum()),
                "largest": float(per_claim["cumulative_incurred"].max()),
            }
        if exposures is not None and not exposures.empty:
            years = sorted({y for y in (_modelling_year(v)
                                        for v in exposures["exposure_period_start"])
                            if y is not None})
            out["exposures"] = {
                "count": int(exposures.shape[0]),
                "years": years,
                "value": float(exposures["exposure_value"].sum()),
            }
        out["keys"] = self._data_keys()
        edits = self.state.project.state.active if self.state.project else []
        out["edits"] = {
            entity: sum(1 for e in edits if e.entity == entity)
            for entity in ("claims", "exposures", "contract", "layers", "settings")
        }
        return out

    # -- grids -------------------------------------------------------------------------------

    def _data_keys(self) -> dict[str, Optional[str]]:
        """A key per grid that changes exactly when its rows or edited cells do: the
        front end re-fetches a grid only then (not on every simulation step)."""
        session = self.state.project
        if session is None:
            return {e: None for e in ENTITIES}
        keys = session.state.input_keys()
        return {e: keys.get(e) for e in ENTITIES}

    def _edited_cells(self, entity: str) -> dict[tuple, dict[str, Any]]:
        """Cells whose current value differs from the original, keyed by
        ``ev.cell_identity``: the original value and who changed it last, when."""
        session = self.state.project
        if session is None:
            return {}
        rs = session.state
        out: dict[tuple, dict[str, Any]] = {}
        for e in rs.active:
            if e.entity != entity or not e.field or e.record_key is None:
                continue
            ident = ev.cell_identity(entity, e.record_key, e.field)
            try:
                current = ev.current_value(rs, entity, e.record_key, e.field)
                original = ev.original_value(rs, entity, e.record_key, e.field)
            except Exception:  # a cell of a superseded dataset
                continue
            if current == original:
                out.pop(ident, None)
                continue
            out[ident] = {"original": original, "by": e.user, "at": e.ts, "seq": e.seq}
        return out

    def grid(self, entity: str, view: str = "by_claim") -> dict[str, Any]:
        """Rows of the claims or exposures grid with their edited cells.

        Columnar and compact (a 20,000-row claims grid is a few MB): each row is
        ``{"key", "v": [values in column order], "edited": {field: mark}}``. Claims
        ``by_claim``: one row per claim (its latest development point) with the claim's
        development rows as ``children``; ``by_row``: one row per development point.
        ``data_key`` changes exactly when the grid's content does.
        """
        if entity not in ENTITIES:
            raise ApiError(f"There is no {entity!r} grid.", status=404)
        if view not in VIEWS:
            raise ApiError(f"Unknown view {view!r}.")
        columns = CLAIMS_COLUMNS if entity == "claims" else EXPOSURE_COLUMNS
        frame = self.state.claims_frame if entity == "claims" else self.state.exposures_frame
        payload: dict[str, Any] = {
            "entity": entity,
            "view": view if entity == "claims" else "by_row",
            "columns": [c.to_dict() for c in columns],
            "rows": [],
            "data_key": self._data_keys().get(entity),
            "editable": self.state.project is not None,
        }
        if frame is None or frame.empty:
            return payload
        keys = [c.key for c in columns]
        values = _json_frame(frame.reindex(columns=keys))
        if entity == "claims":
            months = pd.to_numeric(frame["development_month"]).astype(int).astype(str)
            row_keys = (frame["claim_id"].astype(str) + "|" + months).tolist()
        else:
            row_keys = frame["exposure_id"].astype(str).tolist()
        edited = self._edited_cells(entity)
        editable = [c.key for c in columns if c.editable]
        by_row: dict[str, dict[str, Any]] = {}
        if edited:
            for key in row_keys:
                marks = {f: edited[ident] for f in editable
                         if (ident := ev.cell_identity(entity, key, f)) in edited}
                if marks:
                    by_row[key] = marks
        rows = [{"key": key, "v": v, "edited": by_row.get(key, {})}
                for key, v in zip(row_keys, values, strict=True)]
        if entity == "claims" and view == "by_claim":
            month_at = keys.index("development_month")
            groups: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                groups.setdefault(row["key"].rsplit("|", 1)[0], []).append(row)
            grouped = []
            for claim_rows in groups.values():
                claim_rows.sort(key=lambda r: int(r["v"][month_at]))
                latest = claim_rows[-1]
                history = sorted({f for r in claim_rows for f in r["edited"]})
                grouped.append({**latest, "children": claim_rows, "history_edited": history})
            rows = grouped
        payload["rows"] = rows
        return payload

    def changes(self, limit: int = 200) -> list[dict[str, Any]]:
        session = self.state.project
        if session is None:
            return []
        frame = session.changes_frame()
        if frame is None or frame.empty:
            return []
        records = frame.sort_values("seq", ascending=False).head(limit).to_dict("records")
        out = []
        for record in records:
            row = {k: _json(v) for k, v in record.items()}
            field = str(row.get("field") or "")
            entity = str(row.get("entity") or "")
            key = str(row.get("record_key") or "")
            row["field_label"] = _field_label(entity, field, key)
            if entity in ("layers", "contract", "settings") and field:
                for side in ("original", "before", "after"):
                    row[side] = _change_text(entity, key, field, row.get(side))
            if entity == "claims" and "|" in key:
                claim, month = key.rsplit("|", 1)
                row["record_label"] = claim if field and field not in CLAIMS_ROW_LEVEL \
                    else f"{claim} at {month} months"
            elif entity == "layers" and key:
                row["record_label"] = f"Layer {key}"
            elif entity == "settings" and key:
                row["record_label"] = MODEL_TITLES.get(key, key)
            elif entity == "contract":
                row["record_label"] = "Contract"
            else:
                row["record_label"] = key
            if row.get("kind") == "load_dataset":
                row["after"] = re.sub(r"^dataset #\d+:\s*", "", str(row.get("after") or ""))
            out.append(row)
        return out

    def cell_history(self, entity: str, key: str, field: str) -> dict[str, Any]:
        session = self._session()
        frame = session.cell_history(entity, key, field)
        rows = [] if frame is None else [{k: _json(v) for k, v in r.items()}
                                         for r in frame.to_dict("records")]
        rs = session.state
        try:
            original = ev.original_value(rs, entity, key, field)
            current = ev.current_value(rs, entity, key, field)
        except Exception:
            original = current = None
        return {"entity": entity, "key": key, "field": field, "history": rows,
                "original": _json(original), "current": _json(current)}


def roll_year(day: date) -> date:
    """The same day a year on (28 February for 29 February)."""
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, day=28)


def next_name(name: str, year: Optional[int]) -> str:
    """``Acme XoL 2026`` -> ``Acme XoL 2027``; without a year, ``<name> renewal``."""
    years = [int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", name)]
    if years:
        last = years[-1] if year is None or year not in years else year
        return re.sub(rf"(?<!\d){last}(?!\d)", str(last + 1), name)
    return f"{name} renewal"


def rolled_contract(meta: Any) -> Any:
    """The contract a year on: its period moved one year, and a year in its ID moved
    with it (``DEMO-2024`` -> ``DEMO-2025``)."""
    from app.service import build_contract_metadata

    d = to_jsonable(meta.to_dict())
    year = meta.inception_date.year
    d["inception_date"] = roll_year(meta.inception_date)
    d["expiration_date"] = roll_year(meta.expiration_date)
    d["contract_id"] = re.sub(rf"(?<!\d){year}(?!\d)", str(year + 1), str(d["contract_id"]))
    return build_contract_metadata(d)


@dataclass
class ImportJob:
    """A file read for import: its sheets as raw cells, until it is loaded or dropped."""

    entity: str
    filename: str
    sheets: dict[str, pd.DataFrame]


def _json_cell(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


NOTE_TITLES = {key: section.title for key, section in NOTE_SECTIONS.items()}

_SAFE_HREF = re.compile(r"^(https?:|mailto:|#)", re.IGNORECASE)


def render_note(text: str) -> str:
    """A note's Markdown as HTML that is safe to show: raw HTML in the note is escaped
    (``app.notes.safe_markdown``), links keep only web and mail addresses, and images
    become their description (the app works offline and loads nothing)."""
    import markdown as md

    from app.notes import safe_markdown

    if not text.strip():
        return ""
    rendered = md.markdown(safe_markdown(text), extensions=["tables", "sane_lists"],
                           output_format="html")
    rendered = re.sub(r'<a href="([^"]*)"', _link, rendered)
    return re.sub(r'<img[^>]*alt="([^"]*)"[^>]*/?>', r"\1", rendered)


def _link(match: "re.Match[str]") -> str:
    href = match.group(1)
    if _SAFE_HREF.match(href):
        return f'<a href="{href}" target="_blank" rel="noopener noreferrer"'
    return "<a"


def _pyre_version() -> str:
    try:
        from pyre import __about__

        return str(__about__.__version__)
    except Exception:  # pragma: no cover - a broken build still serves the UI
        return ""


def apply_json(fn: Callable[..., Any], body: Mapping[str, Any], names: Iterable[str]) -> Any:
    """Call ``fn`` with the named fields of a request body (missing ones left out)."""
    return fn(**{name: body[name] for name in names if name in body})
