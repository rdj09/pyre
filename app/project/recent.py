"""Where projects live by default and which were opened recently (Panel-free).

* Default projects folder: ``~/Documents/Freyja Projects/`` (``FREYJA_PROJECTS_DIR``
  overrides it). Projects are never created inside the code repository.
* Recent projects: ``~/.freyja/recent.json`` (``FREYJA_HOME`` overrides the folder), a JSON
  list of absolute paths, newest first.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from app.project.store import DB_NAME, ProjectError, normalise_path, pretty_json

CONFIG_ENV = "FREYJA_HOME"
PROJECTS_ENV = "FREYJA_PROJECTS_DIR"
RECENT_FILE = "recent.json"
MAX_RECENT = 10
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_NOT_IN_NAMES = frozenset('<>:"|?*')  # reserved in Windows file names


def config_dir() -> Path:
    return Path(os.environ.get(CONFIG_ENV) or Path.home() / ".freyja").expanduser()


def default_projects_dir() -> Path:
    return Path(
        os.environ.get(PROJECTS_ENV) or Path.home() / "Documents" / "Freyja Projects"
    ).expanduser()


def check_location(path: Path | str) -> Path:
    """The normalised project path; ``ProjectError`` if it is inside the code repository."""
    folder = normalise_path(path).resolve()
    if folder == REPO_ROOT or REPO_ROOT in folder.parents:
        raise ProjectError(
            f"{folder} is inside the Freyja code repository; keep projects in your own "
            f"folder (default {default_projects_dir()})."
        )
    return folder


def project_path(name: str, folder: Optional[Path | str] = None) -> Path:
    """``<folder>/<name>.freyja`` (folder defaults to ``default_projects_dir()``)."""
    name = name.strip()
    if not name:
        raise ProjectError("Give the project a name.")
    if any(sep in name for sep in ("/", "\\")):
        raise ProjectError("A project name cannot contain / or \\.")
    # One plain folder name, valid on Windows too: "." would land beside ``folder``
    # (``<folder>.freyja``) and "C:x" on another drive.
    if name in (".", "..") or any(c in _NOT_IN_NAMES or ord(c) < 32 for c in name):
        raise ProjectError(
            'A project name cannot be "." or "..", or contain any of < > : " | ? *.'
        )
    base = Path(folder).expanduser() if folder else default_projects_dir()
    return check_location(base / name)


def recent_projects() -> list[Path]:
    """Recently opened projects that still exist, newest first."""
    try:
        entries = json.loads((config_dir() / RECENT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    paths = [Path(p) for p in entries if isinstance(p, str)]
    return [p for p in paths if (p / DB_NAME).exists()]


def remember(path: Path | str) -> None:
    """Put ``path`` at the top of the recent list (best effort: never raises)."""
    entry = str(Path(path).resolve())
    try:
        current = [str(p) for p in recent_projects() if str(p) != entry]
        folder = config_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / RECENT_FILE).write_text(
            pretty_json([entry, *current][:MAX_RECENT]), encoding="utf-8"
        )
    except OSError:
        pass
