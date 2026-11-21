"""Write the Freyja design tokens (``app/brand_tokens.py``) as CSS custom properties.

    python scripts/build_tokens.py          # write both files
    python scripts/build_tokens.py --check  # exit 1 if either file is out of date

Outputs (identical): ``ui/src/styles/tokens.css`` (the new front end's source) and
``app/assets/freyja-tokens.css`` (served with the other brand assets). No network, no
dependencies; ``scripts/build_brand_assets.py`` runs it too.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app.brand_tokens import tokens_css  # noqa: E402

TARGETS = (
    REPO / "ui" / "src" / "styles" / "tokens.css",
    REPO / "app" / "assets" / "freyja-tokens.css",
)


def build(check: bool = False) -> list[Path]:
    """Write (or with ``check``, compare) every target; returns the out-of-date ones."""
    css = tokens_css()
    stale = []
    for target in TARGETS:
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        if current == css:
            continue
        stale.append(target)
        if not check:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(css, encoding="utf-8", newline="\n")
    return stale


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="only report out-of-date files")
    args = ap.parse_args()
    stale = build(check=args.check)
    for path in stale:
        verb = "out of date" if args.check else "written"
        print(f"{path.relative_to(REPO)}: {verb}")
    return 1 if args.check and stale else 0


if __name__ == "__main__":
    sys.exit(main())
