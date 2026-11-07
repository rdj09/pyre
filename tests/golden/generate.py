"""Regenerate tests/golden/expected.json: ``python -m tests.golden.generate``."""

import json
from pathlib import Path

from tests.golden.cases import CASES

EXPECTED_PATH = Path(__file__).resolve().parent / "expected.json"


def main() -> None:
    expected = {name: json.loads(json.dumps(case())) for name, case in CASES.items()}
    EXPECTED_PATH.write_text(json.dumps(expected, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {EXPECTED_PATH} ({len(expected)} cases)")


if __name__ == "__main__":
    main()
