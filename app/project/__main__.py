"""Command line for Freyja projects (no Panel needed).

    python -m app.project info <project> [--force]
    python -m app.project export <project> <folder> [--force]
    python -m app.project import <folder> <new project>
    python -m app.project import-legacy <workbench.db> <new project> [--name NAME]

``export`` writes the whole project as plain JSON files and ``import`` rebuilds an identical
project from them (same datasets and sha256s, events, versions, results and notes).
A project whose project.lock names another computer is refused unless ``--force``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

from app.project.bundle import export_project, import_project, replay_summary
from app.project.migrate import import_legacy_db
from app.project.store import ProjectError, ProjectLockedElsewhere, ProjectStore

FORCE_HELP = "open the project even if its project.lock says another computer has it open"


def _info(project: Path, force: bool = False) -> int:
    with ProjectStore.open(project, force=force) as store:
        meta = store.meta()
        state = store.replay()
        versions = store.list_versions()
        print(f"Project      {meta.get('name')}  ({store.path})")
        print(f"Id           {meta.get('project_id')}")
        print(f"Created      {meta.get('created_at')} by {meta.get('created_by')}")
        created_with = meta.get("pyre_version_created")
        print(f"Schema       {meta.get('schema_version')}  (pyre {created_with})")
        print(f"Datasets     {len(store.datasets())}")
        print(f"Events       {len(store.events())}  ({len(state.active)} edit(s) in effect)")
        for entity, ds in sorted(state.datasets.items()):
            print(f"  {entity:<10} dataset {ds.id}: {ds.summary()}  sha256 {ds.sha256[:12]}")
        print(f"Versions     {len(versions)}")
        for v in versions:
            final = "  [final]" if v.is_final else ""
            print(f"  {v.id:>4}  {v.label}  (up to event {v.event_cursor}){final}")
        summary = replay_summary(state)
        can_undo, can_redo = bool(summary["undo_stack"]), bool(summary["redo_stack"])
        print(f"Can undo     {can_undo}   Can redo {can_redo}")
        if store.lock_warning:
            print(f"Note         {store.lock_warning}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.project", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_info = sub.add_parser("info", help="summarise a project")
    p_info.add_argument("project", type=Path)
    p_info.add_argument("--force", action="store_true", help=FORCE_HELP)
    p_export = sub.add_parser("export", help="write a project as plain JSON files")
    p_export.add_argument("project", type=Path)
    p_export.add_argument("folder", type=Path)
    p_export.add_argument("--force", action="store_true", help=FORCE_HELP)
    p_import = sub.add_parser("import", help="create a project from an export folder")
    p_import.add_argument("folder", type=Path)
    p_import.add_argument("new_project", type=Path)
    p_legacy = sub.add_parser("import-legacy", help="create a project from data/workbench.db")
    p_legacy.add_argument("database", type=Path)
    p_legacy.add_argument("new_project", type=Path)
    p_legacy.add_argument("--name", default=None)
    args = parser.parse_args(argv)

    try:
        if args.command == "info":
            return _info(args.project, args.force)
        if args.command == "export":
            out = export_project(args.project, args.folder, force=args.force)
            print(f"Exported {args.project} to {out}")
        elif args.command == "import":
            with import_project(args.folder, args.new_project) as store:
                print(f"Imported {args.folder} into {store.path}")
        elif args.command == "import-legacy":
            report = import_legacy_db(args.database, args.new_project, name=args.name)
            print(f"Imported {len(report.versions)} legacy version(s) into {report.project_path}")
            for warning in report.warnings:
                print(f"warning: {warning}")
    except ProjectLockedElsewhere as exc:
        print(f"error: {exc} To open it anyway, add --force.", file=sys.stderr)
        return 1
    except ProjectError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
