"""Importing claims and exposures in the new front end (app/api/imports.py + service)."""

from __future__ import annotations

import io
import json
from datetime import date

import openpyxl

from app.api import imports
from app.api.service import ApiError
from tests.test_api_service import ApiTestCase

CLAIMS_CSV = (
    "claim_id,currency,contract_limit,loss_date,development_month,cumulative_paid,"
    "cumulative_incurred\n"
    "N1,USD,1000000,2022-01-05,12,100,200\n"
    "N1,USD,1000000,2022-01-05,24,150,400\n"
    "N2,USD,1000000,2023-02-01,12,0,5000\n"
)


def broker_workbook() -> bytes:
    """A loss run as brokers send them: a notes sheet, a title row, a blank row, other
    column names, Excel dates and text amounts, and some mistakes."""
    wb = openpyxl.Workbook()
    wb.active.title = "Notes"
    wb.active["A1"] = "Loss run as at 30/06/2024"
    ws = wb.create_sheet("Claims")
    ws.append(["Acme Re loss run"])
    ws.append([])
    ws.append(["Claim Ref", "Date of Loss", "Dev Month", "Paid", "Incurred", "Ccy",
               "Policy Limit", "Status"])
    for row in [
        ("C-001", date(2021, 3, 1), 12, 50000, 120000, "GBP", 2_000_000, "Open"),
        ("C-001", date(2021, 3, 1), 24, 90000, 250000, "GBP", 2_000_000, "Open"),
        ("C-002", date(2022, 7, 10), 12, "20,000", "60,000", "GBP", 2_000_000, "Closed"),
        ("C-003", "31/02/2022", 12, 1000, 5000, "GBP", 0, "Open"),
        ("C-004", date(2023, 1, 5), 12, 7000, 6000, "GBP", 1_000_000, ""),
        ("C-004", date(2023, 1, 5), 12, 8000, 9000, "GBP", 1_000_000, ""),
    ]:
        ws.append(list(row))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class TestParsing(ApiTestCase):
    def test_numbers(self):
        self.assertEqual(imports.parse_number("1,234.5"), 1234.5)
        self.assertEqual(imports.parse_number("£1 234"), 1234.0)
        self.assertEqual(imports.parse_number("(1,000)"), -1000.0)
        self.assertEqual(imports.parse_number("1.234,5", decimal_comma=True), 1234.5)
        self.assertIsNone(imports.parse_number("  "))
        for bad in ("12a", "1.000.000", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                imports.parse_number(bad)

    def test_dates(self):
        self.assertEqual(imports.parse_date("01/03/2022", dayfirst=True), date(2022, 3, 1))
        self.assertEqual(imports.parse_date("01/03/2022", dayfirst=False), date(2022, 1, 3))
        self.assertEqual(imports.parse_date("2022-03-01", dayfirst=False), date(2022, 3, 1))
        self.assertEqual(imports.parse_date(44621, dayfirst=True), date(2022, 3, 1))  # serial
        with self.assertRaises(ValueError):
            imports.parse_date("31/02/2022", dayfirst=True)

    def test_suggested_mapping(self):
        mapping = imports.suggest_mapping("claims", ["Claim Ref", "Date of Loss", "Dev Month",
                                                     "Paid", "Incurred", "Ccy", "Limit"])
        self.assertEqual(mapping["claim_id"], "Claim Ref")
        self.assertEqual(mapping["development_month"], "Dev Month")
        self.assertEqual(mapping["contract_limit"], "Limit")
        self.assertIsNone(mapping["report_date"])
        own = imports.suggest_mapping("exposures", list(imports.TARGET_KEYS["exposures"]))
        self.assertTrue(all(own[k] == k for k in own))  # the workbench's own names

    def test_choices_match_the_engine(self):
        from pyre.enums import ClaimYearType, ExposureBasis

        self.assertEqual({k for k, _ in imports.YEAR_BASES}, {m.name for m in ClaimYearType})
        self.assertEqual({k for k, _ in imports.EXPOSURE_BASES},
                         {m.name for m in ExposureBasis})


class TestImport(ApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.demo()

    def test_a_broker_workbook_is_read_and_its_problems_named(self):
        layout = self.api.import_upload("claims", "broker.xlsx", broker_workbook())
        self.assertEqual(layout["sheets"], ["Notes", "Claims"])
        self.assertEqual(layout["sheet"], "Claims")  # the sheet named for what is imported
        self.assertEqual(layout["header_row"], 3)  # as Excel numbers it
        self.assertEqual(layout["replaces"], {"records": 3, "edits": 0})
        check = self.api.import_check(layout["id"], "Claims", 3, layout["mapping"])
        json.dumps(check, allow_nan=False)
        self.assertFalse(check["ok"])
        errors = [(p["row"], p["field"]) for p in check["problems"] if p["severity"] == "error"]
        self.assertEqual(errors, [(7, "loss_date"), (7, "contract_limit"),
                                  (9, "development_month")])
        warnings = [p["message"] for p in check["problems"] if p["severity"] == "warning"]
        self.assertIn("Paid is above incurred.", warnings)
        self.assertEqual(check["counts"]["claims"], 4)
        self.assertEqual(check["preview"]["file_rows"][:2], [4, 5])
        with self.assertRaises(ApiError) as caught:
            self.api.import_load(layout["id"], "Claims", 3, layout["mapping"])
        self.assertEqual(len(caught.exception.detail["problems"]), 3)
        self.assertEqual(self.api.snapshot()["data"]["claims"]["count"], 3)  # untouched

    def test_a_clean_file_loads_as_one_undoable_change(self):
        layout = self.api.import_upload("claims", "new.csv", CLAIMS_CSV.encode())
        check = self.api.import_check(layout["id"], layout["sheet"], layout["header_row"],
                                      layout["mapping"])
        self.assertTrue(check["ok"])
        result = self.api.import_load(layout["id"], layout["sheet"], layout["header_row"],
                                      layout["mapping"])
        self.assertEqual(result["text"], "Imported 2 claims from new.csv.")
        snap = self.api.snapshot()
        self.assertEqual(snap["data"]["claims"]["count"], 2)
        self.assertEqual(snap["project"]["undo_label"], "load claims")
        self.api.undo()
        self.assertEqual(self.api.snapshot()["data"]["claims"]["count"], 3)
        with self.assertRaises(ApiError) as caught:  # a loaded file is closed
            self.api.import_check(layout["id"], layout["sheet"], 1, layout["mapping"])
        self.assertEqual(caught.exception.status, 404)

    def test_exposures_with_semicolons_and_decimal_commas(self):
        text = ("Policy No;Insured;Inception;Expiry;Currency;GWP\n"
                "P1;Alpha;01/01/2022;31/12/2022;GBP;1.000.000,50\n"
                "P2;Beta;01/01/2023;31/12/2023;GBP;1.200.000\n")
        layout = self.api.import_upload("exposures", "exp.csv", text.encode("cp1252"))
        self.assertEqual(layout["mapping"]["exposure_value"], "GWP")
        args = (layout["id"], layout["sheet"], layout["header_row"], layout["mapping"])
        self.assertFalse(self.api.import_check(*args)["ok"])
        check = self.api.import_check(*args, True, True)  # day first, decimal comma
        self.assertTrue(check["ok"], check["problems"])
        self.assertEqual(check["counts"]["total"], 2_200_000.5)

    def test_matching_mistakes(self):
        layout = self.api.import_upload("claims", "new.csv", CLAIMS_CSV.encode())
        mapping = {**layout["mapping"], "cumulative_paid": None,
                   "status": "currency"}  # one column for two fields
        check = self.api.import_check(layout["id"], layout["sheet"], 1, mapping)
        messages = " ".join(p["message"] for p in check["problems"])
        self.assertIn("Choose the file's column for paid to date", messages)
        self.assertIn("more than one field", messages)

    def test_files_that_cannot_be_read(self):
        for name, data, message in [("a.xls", b"x", "save it as .xlsx"),
                                    ("a.pdf", b"x", ".csv or .xlsx"),
                                    ("a.csv", b"", "empty"),
                                    ("a.xlsx", b"not a zip", "could not be read")]:
            with self.subTest(name=name), self.assertRaisesRegex(ApiError, message):
                self.api.import_upload("claims", name, data)
        with self.assertRaisesRegex(ApiError, "header|row|Row"):
            layout = self.api.import_upload("claims", "new.csv", CLAIMS_CSV.encode())
            self.api.import_layout(layout["id"], layout["sheet"], 99)
