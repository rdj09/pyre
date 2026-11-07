import sys
import unittest
from datetime import date
from pathlib import Path


class TestImportPaths(unittest.TestCase):
    def test_core_version_matches_about(self):
        import pyre.__about__
        import pyre._core

        self.assertEqual(pyre._core.__version__, pyre.__about__.__version__)
        self.assertEqual(pyre._core.__version__, "0.0.1")

    def test_pyre_exports_version(self):
        import pyre

        self.assertEqual(pyre.__version__, "0.0.1")
        self.assertIn("__version__", pyre.__all__)

    def test_no_tests_import_via_src_prefix(self):
        offenders = []
        for path in Path(__file__).parent.rglob("*.py"):
            if path == Path(__file__):
                continue
            text = path.read_text(encoding="utf-8")
            if "from src." in text or "import src." in text:
                offenders.append(str(path))
        self.assertEqual(offenders, [])


class TestReimportAfterPurge(unittest.TestCase):
    """Panel --autoreload purges ``pyre.*`` from sys.modules and re-imports it, while the
    ``pyre._core`` extension stays loaded. Rust must then use the NEW enum/exception classes."""

    def test_rust_uses_reimported_enums_and_exceptions(self):
        import pyre
        from pyre.enums import ClaimYearType

        # Prime any lazily-cached module lookups with the ORIGINAL classes first.
        pyre.ClaimsMetaData("C0", "GBP", claim_year_basis=ClaimYearType.ACCIDENT_YEAR)

        saved = {n: m for n, m in sys.modules.items() if n == "pyre" or n.startswith("pyre.")}
        for name in saved:
            if name != "pyre._core":
                del sys.modules[name]
        try:
            import pyre.enums
            import pyre.exceptions.exceptions as exc_mod
            from pyre import ClaimsMetaData

            new_cyt = pyre.enums.ClaimYearType
            self.assertIsNot(new_cyt, saved["pyre.enums"].ClaimYearType)
            meta = ClaimsMetaData(
                "C1",
                "GBP",
                claim_year_basis=new_cyt.REPORTED_YEAR,
                report_date=date(2020, 1, 1),
            )
            self.assertIs(meta.claim_year_basis, new_cyt.REPORTED_YEAR)

            from pyre._core import _raise_pyre_exception

            with self.assertRaises(exc_mod.ContractException):
                _raise_pyre_exception("ContractException", "boom", "K1")
            with self.assertRaises(exc_mod.ClaimsException):
                _raise_pyre_exception("ClaimsException", "boom", "C1")
        finally:
            for name in [n for n in sys.modules if n == "pyre" or n.startswith("pyre.")]:
                del sys.modules[name]
            sys.modules.update(saved)


if __name__ == "__main__":
    unittest.main()
