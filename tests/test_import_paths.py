import unittest
from pathlib import Path


class TestImportPaths(unittest.TestCase):
    def test_core_version_matches_about(self):
        import pyre.__about__
        import pyre._core

        self.assertEqual(pyre._core.__version__, pyre.__about__.__version__)
        self.assertEqual(pyre._core.__version__, "0.0.1")

    def test_no_tests_import_via_src_prefix(self):
        offenders = []
        for path in Path(__file__).parent.rglob("*.py"):
            if path == Path(__file__):
                continue
            text = path.read_text(encoding="utf-8")
            if "from src." in text or "import src." in text:
                offenders.append(str(path))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
