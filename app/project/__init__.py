"""Freyja project storage: a project is a folder the user owns (``<name>.freyja/``).

Panel-free. ``store`` is the SQLite data access (``project.db``, append-only tables),
``events`` the pure replay of the edit event log (current data = originals + active edits,
linear undo/redo), ``session`` the validated command layer the workbench uses,
``bundle`` the human-readable version/project export and import, ``migrate`` the import of
a legacy ``data/workbench.db``. File format: ``docs/project_format.md``.
"""

from app.project.events import (
    CHANGE_KINDS,
    KINDS,
    Dataset,
    Event,
    ReplayError,
    ReplayState,
    replay,
)
from app.project.session import EditRejected, ProjectSession
from app.project.store import (
    PROJECT_SUFFIX,
    SCHEMA_VERSION,
    ProjectError,
    ProjectLockedElsewhere,
    ProjectStore,
    VersionInfo,
)

__all__ = [
    "CHANGE_KINDS",
    "KINDS",
    "PROJECT_SUFFIX",
    "SCHEMA_VERSION",
    "Dataset",
    "EditRejected",
    "Event",
    "ProjectError",
    "ProjectLockedElsewhere",
    "ProjectSession",
    "ProjectStore",
    "ReplayError",
    "ReplayState",
    "VersionInfo",
    "replay",
]
