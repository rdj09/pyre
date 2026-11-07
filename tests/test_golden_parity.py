"""Parity of current outputs against the frozen pre-Rust baseline (tests/golden/expected.json).

Regenerate the baseline only deliberately: ``python -m tests.golden.generate``.
"""

import json
import math
import unittest
from pathlib import Path

from tests.golden.cases import CASES

EXPECTED = json.loads(
    (Path(__file__).parent / "golden" / "expected.json").read_text(encoding="utf-8")
)

REL_TOL = 1e-9
ABS_TOL = 1e-12


def assert_close(actual, expected, path="$"):
    """Recursive comparison: floats at rel 1e-9 / abs 1e-12, everything else exact."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        assert actual is expected, f"{path}: {actual!r} != {expected!r}"
    elif isinstance(expected, float) or isinstance(actual, float):
        assert isinstance(actual, (int, float)) and isinstance(expected, (int, float)), (
            f"{path}: type mismatch {actual!r} vs {expected!r}"
        )
        if math.isnan(expected):
            assert math.isnan(actual), f"{path}: {actual!r} != nan"
        else:
            assert math.isclose(actual, expected, rel_tol=REL_TOL, abs_tol=ABS_TOL), (
                f"{path}: {actual!r} != {expected!r}"
            )
    elif isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: expected dict, got {type(actual).__name__}"
        assert sorted(actual) == sorted(expected), (
            f"{path}: keys {sorted(actual)} != {sorted(expected)}"
        )
        for key in expected:
            assert_close(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: expected list, got {type(actual).__name__}"
        assert len(actual) == len(expected), f"{path}: len {len(actual)} != {len(expected)}"
        for i, (a, e) in enumerate(zip(actual, expected)):
            assert_close(a, e, f"{path}[{i}]")
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


class TestGoldenParity(unittest.TestCase):
    def test_cases_match_baseline(self):
        self.assertEqual(sorted(CASES), sorted(EXPECTED))
        for name in CASES:
            with self.subTest(case=name):
                assert_close(json.loads(json.dumps(CASES[name]())), EXPECTED[name], name)


if __name__ == "__main__":
    unittest.main()
