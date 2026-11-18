"""Pricing report (``app/report.py``): every section, numbers equal to the reactive graph's
results, a self-contained HTML page (nothing loaded from anywhere), the Excel workbook, the
results-tab export buttons, the copy in a saved project version, and export with the
network blocked."""

from __future__ import annotations

import io
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd
from openpyxl import load_workbook

from app import report as rp
from app.pages.data_loading import _handle_claims_edit
from app.pages.results import build_results_page
from app.persistence import save_project_version
from app.project.bundle import read_version_export
from app.project.session import ProjectSession
from app.project.store import sha256_json
from app.state import WorkbenchState
from pyre import __about__
from tests.calc_data import demo_inputs, layer
from tests.desktop_support import NetworkBlock, workbench_sandbox
from tests.test_offline import _Refs, script_loads

NOTE = "Large losses **capped** at 1m. <script>alert(1)</script>"


def _layers() -> list:
    return [
        layer(1, 100_000.0, 200_000.0, number_of_reinstatements=2,
              reinstatement_cost={1: 1.0, 2: 0.5}),
        layer(2, 300_000.0, 500_000.0),
    ]


def _state(*, edit: bool = True) -> WorkbenchState:
    """Demo data, a contract, two layers (the first with two paid reinstatements), a note
    and (``edit``) one claims edit; every result current."""
    claims, exposures, meta, _ = demo_inputs()
    state = WorkbenchState()
    state.contract_metadata = meta
    state.layers = _layers()
    state.set_loaded_data(claims=claims, exposures=exposures)
    state.update_model_settings("aggregate", {"n_simulations": 2000, "random_seed": 99})
    state.set_note("experience", NOTE)
    if edit:
        assert _handle_claims_edit(state, 3, "cumulative_incurred", 260_000.0) is None
    state.recalculate()
    return state


def _download(page: Any, label: str) -> Any:
    stack = [page]
    while stack:
        obj = stack.pop()
        if type(obj).__name__ == "FileDownload" and obj.label == label:
            return obj
        stack.extend(getattr(obj, "objects", []))
    raise AssertionError(f"no {label!r} download")


def _loads(page_html: str) -> list[str]:
    """Everything the page would fetch (``data:`` URIs and #fragments excluded)."""
    return [url for group in _Refs(page_html).groups() for url in group
            if not url.startswith(("data:", "#"))]


class TestReportContent(unittest.TestCase):
    state: ClassVar[WorkbenchState]
    report: ClassVar[rp.ReportData]
    html: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.state = _state()
        cls.report = rp.build_report(cls.state)
        cls.html = rp.render_html(cls.report)

    def test_every_section_in_order(self):
        positions = [self.html.index(f'<section id="{key}"') for key, _ in rp.SECTIONS]
        self.assertEqual(positions, sorted(positions))
        for i, (_key, title) in enumerate(rp.SECTIONS, start=1):
            self.assertIn(f"<h2>{i}. {title}</h2>", self.html)
        self.assertEqual([k for k, _ in rp.SECTIONS], [
            "contract", "assumptions", "results", "simulation", "premium", "comparison",
            "notes", "changes", "provenance"])

    def test_contract_and_reinstatement_terms(self):
        self.assertIn("Acme", self.report.title)
        first, second = self.report.layers
        self.assertEqual(first["reinstatement_terms"], "2: 1st at 100%, 2nd at 50%")
        self.assertEqual(first["aggregate_capacity"], 600_000.0)  # 200k x (1 + 2)
        self.assertIsNone(second["aggregate_capacity"])  # unlimited
        self.assertIn("2: 1st at 100%, 2nd at 50%", self.html)
        self.assertIn("unlimited", self.html)

    def test_results_match_the_graph(self):
        pd.testing.assert_frame_equal(
            self.report.by_layer_year.reset_index(drop=True),
            self.state.results.by_layer_year.reset_index(drop=True), check_dtype=False)
        row = self.report.by_layer_year.iloc[0]
        self.assertIn(rp.fmt_amount(row["ceded_incurred"]), self.html)
        self.assertEqual(self.report.headline["experience.total_ceded_incurred"],
                         self.state.model_outputs["experience"].headline["total_ceded_incurred"])

    def test_premium_and_reinstatement_factor_match_the_simulation(self):
        aggregate = self.state.model_outputs["aggregate"]
        expected = aggregate.frames["results"].set_index("layer_id")
        got = self.report.simulation_frame().set_index("layer_id")
        for column in ("loss_cost", "required_capital", "required_premium",
                       "reinstatement_premium_factor"):
            for layer_id in expected.index:
                self.assertAlmostEqual(got.loc[layer_id, column], expected.loc[layer_id, column])
        rpf = got.loc[1, "reinstatement_premium_factor"]
        self.assertGreater(rpf, 0)  # layer 1 pays for its reinstatements
        self.assertIn(rp.fmt_factor(rpf), self.html)
        self.assertIn(rp.fmt_amount(got.loc[1, "required_premium"]), self.html)
        programme = aggregate.headline["required_premium_programme"]
        self.assertEqual(self.report.programme_premium, programme)
        self.assertIn(f"Required premium, whole programme: {rp.fmt_amount(programme)}", self.html)

    def test_percentiles_match_the_simulation(self):
        expected = self.state.model_outputs["aggregate"].frames["percentiles"]
        got = self.report.percentiles_frame()
        self.assertEqual(len(got), len(expected))
        merged = got.merge(expected, on=["layer_id", "percentile"], suffixes=("", "_graph"))
        self.assertEqual(len(merged), len(expected))
        for row in merged.itertuples():
            self.assertAlmostEqual(row.value, row.value_graph)
        self.assertIn(rp.fmt_amount(got["value"].iloc[-1]), self.html)
        self.assertEqual(self.report.simulation["n_simulations"], 2000)

    def test_as_original_vs_current(self):
        self.assertTrue(self.report.has_edits)
        expected = self.state.calc.comparison().set_index("metric")
        got = self.report.comparison.set_index("metric")
        total = got.loc["total_ceded_incurred"]
        self.assertAlmostEqual(total["current"], expected.loc["total_ceded_incurred", "current"])
        self.assertNotEqual(total["change"], 0)  # the edit moved it
        self.assertIn("the current (edited) data", self.html)

    def test_notes_render_markdown_but_never_raw_html(self):
        self.assertEqual(self.report.notes, {"experience": NOTE})
        section = self.html[self.html.index('id="notes"'):self.html.index('id="changes"')]
        self.assertIn("<strong>capped</strong>", section)
        self.assertIn("&lt;script&gt;", section)
        self.assertNotIn("<script", self.html)

    def test_note_images_become_links(self):
        out = rp.markdown_html(
            "![chart](https://example.com/c.png) and ![x](data:image/png;base64,AA)")
        self.assertNotIn('<img alt="chart"', out)
        self.assertIn('<a href="https://example.com/c.png">[image: chart]</a>', out)
        self.assertIn('src="data:image/png;base64,AA"', out)  # an inline image stays

    def test_changes_summary(self):
        changes = self.report.changes
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes.iloc[0]["field"], "cumulative_incurred")
        self.assertEqual(changes.iloc[0]["after"], 260_000.0)
        self.assertIn("1 change(s), 1 in effect.", self.html)

    def test_provenance(self):
        prov = self.report.provenance
        self.assertEqual(prov["pyre_version"], __about__.__version__)
        self.assertEqual(prov["seeds"], {"aggregate.random_seed": 99})
        self.assertEqual(prov["n_simulations"], 2000)
        self.assertEqual(prov["inputs_sha256"]["claims"],
                         sha256_json(self.state.claims.to_dict()))
        self.assertEqual(prov["original_inputs_sha256"]["claims"],
                         sha256_json(self.state.original_claims.to_dict()))
        self.assertNotEqual(prov["inputs_sha256"]["claims"],
                            prov["original_inputs_sha256"]["claims"])
        self.assertIn("claims", prov["calculation_keys"])
        section = self.html[self.html.index('id="provenance"'):]
        for text in (self.report.generated_at, __about__.__version__,
                     prov["inputs_sha256"]["claims"], "seed aggregate.random_seed"):
            self.assertIn(text, section)

    def test_charts_are_inline_svg(self):
        self.assertGreaterEqual(self.html.count('<svg class="chart"'), 4)
        for title in ("Ceded incurred by modelling year", "Simulated annual ceded loss by "
                      "percentile", "Simulated annual ceded loss: L1"):
            self.assertIn(f"<title>{title}</title>", self.html)

    def test_not_ready(self):
        with self.assertRaises(rp.ReportNotReady):
            rp.build_report(WorkbenchState())

    def test_filename(self):
        self.assertEqual(rp.report_filename(self.state, "html"), "Acme-C-1-pricing-report.html")
        self.assertEqual(rp.report_filename(WorkbenchState(), "xlsx"), "pricing-report.xlsx")


class TestSelfContained(unittest.TestCase):
    def test_loads_nothing_and_names_no_url(self):
        state = _state(edit=False)
        page = rp.render_html(rp.build_report(state))
        self.assertEqual(_loads(page), [])
        self.assertEqual(script_loads(page), [])
        self.assertEqual(re.findall(r"(?:https?:)?//[\w.-]+\.\w", page), [])  # no URL at all
        self.assertNotIn("<script", page)
        self.assertNotIn("<link", page)
        self.assertEqual(page.count("src:url(\"data:font/woff2;base64,"), 4)  # Montserrat
        self.assertIn('<img src="data:image/svg+xml;base64,', page)  # the wordmark
        self.assertIn("--freyja-navy: #0A2E50;", page)  # colours from app/assets/freyja.css
        self.assertIn("No edits to the claims, exposures, contract or layers", page)
        self.assertIn("No changes: every input is as loaded.", page)


class TestExcel(unittest.TestCase):
    def test_sheets_and_values(self):
        state = _state()
        report = rp.build_report(state)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.xlsx"
            rp.write_excel(report, path)
            book = load_workbook(path, read_only=True)
            self.assertEqual(book.sheetnames, [
                "Summary", "Contract", "Layers", "Assumptions", "ByLayerYear",
                "ExposuresByYear", "ModelHeadlines", "BurnCostByYear", "Simulation", "Percentiles",
                "Comparison", "Notes", "Changes", "TriangleIncurred", "TrianglePaid",
                "Provenance"])
            rows = list(book["ByLayerYear"].values)
            self.assertEqual(list(rows[0]), rp.BY_LAYER_YEAR_COLUMNS)
            self.assertEqual(len(rows) - 1, len(state.results.by_layer_year))
            sim = list(book["Simulation"].values)
            premium = dict(zip([r[0] for r in sim[1:]],
                               [r[sim[0].index("required_premium")] for r in sim[1:]],
                               strict=True))
            expected = state.model_outputs["aggregate"].frames["results"]
            for row in expected.itertuples():
                self.assertAlmostEqual(premium[row.layer_id], row.required_premium)
            layers = list(book["Layers"].values)
            self.assertIn("2: 1st at 100%, 2nd at 50%", layers[1])
            provenance = dict(list(book["Provenance"].values)[1:])
            self.assertEqual(provenance["pyre version"], __about__.__version__)
            self.assertEqual(len(list(book["Changes"].values)), 2)
            book.close()
        buffer = rp.excel_bytes(report)
        self.assertEqual(load_workbook(buffer).sheetnames[0], "Summary")


class TestResultsTabAndProject(unittest.TestCase):
    def setUp(self) -> None:
        sandbox = workbench_sandbox()
        self.tmp = sandbox.__enter__()
        self.addCleanup(sandbox.__exit__, None, None, None)

    def _project_state(self) -> WorkbenchState:
        claims, exposures, meta, _ = demo_inputs()
        session = ProjectSession.create(self.tmp / "projects" / "Acme.freyja", "Acme")
        session.load_many([("claims", claims, "demo data"), ("exposures", exposures, "demo")])
        session.set_contract(meta)
        for item in _layers():
            session.add_layer(item)
        state = WorkbenchState()
        state.open_project(session)
        self.addCleanup(state.close_project)
        state.update_model_settings("aggregate", {"n_simulations": 1000, "random_seed": 7})
        state.recalculate()
        return state

    def test_project_datasets_in_provenance(self):
        state = self._project_state()
        prov = rp.build_report(state).provenance
        datasets = state.project.state.datasets
        self.assertEqual(prov["datasets"]["claims"]["sha256"], datasets["claims"].sha256)
        # no edits: the current claims are the loaded dataset itself
        self.assertEqual(prov["inputs_sha256"]["claims"], datasets["claims"].sha256)
        self.assertEqual(prov["project"]["name"], "Acme")

    def test_export_buttons(self):
        state = self._project_state()
        page = build_results_page(state)
        html_button = _download(page, "Export report (HTML)")
        excel_button = _download(page, "Export report (Excel)")
        self.assertTrue(html_button.visible and excel_button.visible)
        self.assertEqual(html_button.filename, "Acme-C-1-pricing-report.html")
        self.assertFalse(getattr(html_button, "icon", None))  # a named icon loads a CDN font
        page_html = html_button.callback().getvalue().decode("utf-8")
        self.assertIn('<section id="provenance"', page_html)
        self.assertEqual(_loads(page_html), [])
        book = load_workbook(excel_button.callback())
        self.assertIn("Simulation", book.sheetnames)

    def test_buttons_hidden_without_results(self):
        page = build_results_page(WorkbenchState())
        self.assertFalse(_download(page, "Export report (HTML)").visible)
        self.assertFalse(_download(page, "Export report (Excel)").visible)

    def test_saved_version_folder_gets_the_report(self):
        state = self._project_state()
        version_id = save_project_version(state, "Quote 1")
        self.assertIsInstance(version_id, int)
        folder = state.project.path / state.project.store.version(version_id).export_dir
        self.assertEqual(folder.parent.name, "versions")
        self.assertIn("Pricing report", (folder / rp.REPORT_HTML).read_text(encoding="utf-8"))
        self.assertIn("ByLayerYear", load_workbook(folder / rp.REPORT_XLSX).sheetnames)
        data = read_version_export(folder)  # both manifests verify, the reports included
        self.assertEqual(sorted(data["reports"]), [rp.REPORT_HTML, rp.REPORT_XLSX])
        self.assertEqual(data["results_manifest"]["status"], "final")

    def test_save_version_button_writes_the_report(self):
        state = self._project_state()
        page = build_results_page(state)
        stack: list = [page]
        while stack:
            obj = stack.pop()
            if type(obj).__name__ == "Button" and obj.name == "Save Version":
                obj.clicks += 1
                break
            stack.extend(getattr(obj, "objects", []))
        folders = list((state.project.path / "versions").glob("0001-*"))
        self.assertEqual(len(folders), 1)
        self.assertTrue((folders[0] / rp.REPORT_HTML).is_file())
        self.assertTrue((folders[0] / rp.REPORT_XLSX).is_file())


class TestOfflineExport(unittest.TestCase):
    def test_export_with_the_network_blocked(self):
        with NetworkBlock() as block:
            state = _state()
            page = build_results_page(state)
            page_html = _download(page, "Export report (HTML)").callback().getvalue()
            workbook = _download(page, "Export report (Excel)").callback()
        self.assertEqual(block.attempts, [])
        self.assertGreater(len(page_html), 10_000)
        self.assertEqual(_loads(page_html.decode("utf-8")), [])
        self.assertIn("Provenance", load_workbook(io.BytesIO(workbook.getvalue())).sheetnames)


if __name__ == "__main__":
    unittest.main()
