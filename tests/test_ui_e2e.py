"""End to end in a real browser: the new workbench over the desktop server.

Skipped unless Playwright for Python is installed and a Chromium can be launched (its own,
or the one named by ``FREYJA_E2E_CHROME``). Covers the editing contract of the grid --
Enter saves and moves down, typing starts an edit, Esc never saves, a bad value is
refused with a message, clicking away saves -- and that the headline figures, the edit
markers, undo and the Changes screen follow.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, ClassVar

from desktop import launcher
from tests.desktop_support import demo_project, workbench_sandbox

try:
    from playwright.sync_api import Page, sync_playwright
except ImportError:  # pragma: no cover - optional
    sync_playwright = None  # type: ignore[assignment]

INCURRED = 5  # column index of Incurred in the claims grid
STATUS = 3


def _launch(p: Any) -> Any:
    path = os.environ.get("FREYJA_E2E_CHROME")
    options: list[dict[str, Any]] = [{"executable_path": path}] if path else []
    options += [{}, {"executable_path": "/usr/bin/google-chrome"}]
    for kwargs in options:
        try:
            return p.chromium.launch(args=["--no-proxy-server"], **kwargs)
        except Exception:
            continue
    raise unittest.SkipTest("no Chromium for Playwright")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TestEditingInTheBrowser(unittest.TestCase):
    server: ClassVar[launcher.AppServer]
    page: ClassVar["Page"]

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        tmp = stack.enter_context(workbench_sandbox())
        launcher.prepare_project(demo_project(tmp / "projects"))
        # The startup project has data but no contract; the Start screen's demo has both.
        cls.server = launcher.start_server()
        stack.callback(cls.server.stop)
        p = stack.enter_context(sync_playwright())
        browser = _launch(p)
        stack.callback(browser.close)
        cls.page = browser.new_page(viewport={"width": 1600, "height": 960})
        cls.errors: list[str] = []
        cls.page.on("pageerror", lambda e: cls.errors.append(str(e)))
        cls.page.goto(cls.server.url + "start")
        cls.page.get_by_role("button", name="Open the demo project").click()
        cls.page.wait_for_url("**/overview")
        cls.page.goto(cls.server.url + "claims")
        cls.page.wait_for_selector(f"#cell-0-{INCURRED}")

    def cell(self, r: int, c: int) -> str:
        return self.page.locator(f"#cell-{r}-{c}").inner_text().strip()

    def figure(self, label: str) -> str:
        return self.page.locator(".figure", has_text=label).locator(".figure__value").inner_text()

    def edit(self, r: int, c: int, text: str, key: str = "Enter") -> None:
        self.page.locator(f"#cell-{r}-{c}").dblclick()
        self.page.keyboard.press("Control+a")
        self.page.keyboard.type(text)
        self.page.keyboard.press(key)

    def wait_cell(self, r: int, c: int, text: str) -> None:
        self.page.wait_for_function(
            f"document.querySelector('#cell-{r}-{c}').innerText.trim() === {text!r} "
            "&& !document.querySelector('.grid__editor')", timeout=10000)

    def test_1_enter_saves_and_the_headline_follows(self):
        self.assertEqual(self.figure("Ceded incurred"), "350,000")
        self.edit(0, INCURRED, "300k")
        self.wait_cell(0, INCURRED, "300,000")
        self.page.wait_for_function(
            "[...document.querySelectorAll('.figure')].some(f => "
            "f.innerText.includes('Ceded incurred') && f.innerText.includes('400,000'))",
            timeout=10000)
        marked = self.page.locator(f"#cell-0-{INCURRED}").get_attribute("class") or ""
        self.assertIn("grid__cell--edited", marked)
        self.assertIn("1 edit", self.page.locator(".topbar").inner_text())

    def test_2_escape_never_saves(self):
        self.edit(1, INCURRED, "999", key="Escape")
        self.page.wait_for_timeout(600)
        self.assertEqual(self.cell(1, INCURRED), "60,000")
        self.assertIn("1 edit", self.page.locator(".topbar").inner_text())

    def test_3_bad_value_is_refused_with_a_message(self):
        self.edit(1, INCURRED, "lots")
        alert = self.page.get_by_role("alert").filter(has_text="Enter a number")
        alert.wait_for(timeout=5000)
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(400)
        self.assertEqual(self.cell(1, INCURRED), "60,000")

    def test_4_typing_starts_an_edit_and_click_away_saves(self):
        self.page.locator(f"#cell-2-{STATUS}").click()
        self.page.keyboard.type("Closed")
        self.page.locator(f"#cell-0-{STATUS}").click()  # click away: saves
        self.wait_cell(2, STATUS, "Closed")
        self.assertIn("2 edits", self.page.locator(".topbar").inner_text())

    def test_5_undo_and_changes(self):
        self.page.locator("#cell-0-0").click()
        self.page.keyboard.press("Control+z")
        self.wait_cell(2, STATUS, "Open")
        self.page.keyboard.press("Control+0")
        self.page.wait_for_url("**/changes")
        table = self.page.locator("table.table")
        table.wait_for(timeout=5000)
        text = table.inner_text()
        self.assertIn("Undone", text)
        self.assertIn("CLM001 at 24 months", text)
        self.assertEqual(self.errors, [])

    def paste(self, r: int, c: int, text: str) -> None:
        self.page.locator(f"#cell-{r}-{c}").click()
        self.page.evaluate(
            """([id, text]) => {
                const dt = new DataTransfer();
                dt.setData('text/plain', text);
                const init = {clipboardData: dt, bubbles: true, cancelable: true};
                document.getElementById(id).dispatchEvent(new ClipboardEvent('paste', init));
            }""", [f"cell-{r}-{c}", text])

    def test_6_paste_from_excel_is_one_undo_step(self):
        self.page.goto(self.server.url + "claims")
        self.page.wait_for_selector(f"#cell-0-{INCURRED}")
        before = self.cell(1, INCURRED)
        self.paste(0, INCURRED, "275,000\r\n65000\r\n")
        self.wait_cell(0, INCURRED, "275,000")
        self.wait_cell(1, INCURRED, "65,000")
        self.page.get_by_role("button", name="Undo paste of 2 cells").wait_for(timeout=5000)
        self.page.locator("#cell-0-0").click()
        self.page.keyboard.press("Control+z")
        self.wait_cell(1, INCURRED, before)
        self.assertNotEqual(self.cell(0, INCURRED), "275,000")
        # A block that runs into a read-only column is refused whole, with a message.
        self.paste(0, INCURRED - 1, "1\t2\t3\t4\t5\t6\t7\t8\t9\t10")
        self.page.get_by_role("alert").first.wait_for(timeout=5000)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TestContractEditor(unittest.TestCase):
    """The contract and layers editor: a field saves on Enter and is marked, Esc never
    saves, a bad value is refused under the field, reinstatements save as one change."""

    page: ClassVar["Page"]

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        stack.enter_context(workbench_sandbox())
        server = launcher.start_server()
        stack.callback(server.stop)
        p = stack.enter_context(sync_playwright())
        browser = _launch(p)
        stack.callback(browser.close)
        cls.page = browser.new_page(viewport={"width": 1600, "height": 960})
        cls.errors: list[str] = []
        cls.page.on("pageerror", lambda e: cls.errors.append(str(e)))
        cls.page.goto(server.url + "start")
        cls.page.get_by_role("button", name="Open the demo project").click()
        cls.page.wait_for_url("**/overview")
        cls.page.locator(".overview").wait_for()
        cls.page.keyboard.press("Control+4")
        cls.page.wait_for_url("**/contract")
        cls.page.get_by_role("button", name="Layer 1").first.click()
        cls.page.get_by_role("textbox", name="Limit (USD)", exact=True).wait_for()

    def test_1_enter_saves_and_marks_the_field(self):
        limit = self.page.get_by_role("textbox", name="Limit (USD)", exact=True)
        limit.click()
        limit.press("Control+a")
        limit.type("250k")
        limit.press("Enter")
        self.page.get_by_text("Was 200,000.").wait_for(timeout=10000)
        self.assertEqual(limit.input_value(), "250,000")
        self.page.locator(".summary").get_by_text("250k xs 100k").wait_for(timeout=10000)

    def test_2_escape_never_saves(self):
        attachment = self.page.get_by_role("textbox", name="Attachment (USD)", exact=True)
        attachment.click()
        attachment.press("Control+a")
        attachment.type("999")
        attachment.press("Escape")
        self.page.wait_for_timeout(500)
        self.assertEqual(attachment.input_value(), "100,000")
        self.assertIn("1 edit", self.page.locator(".topbar").inner_text())

    def test_3_bad_value_is_refused_under_the_field(self):
        line = self.page.get_by_label("Written line")
        line.click()
        line.press("Control+a")
        line.type("150")
        line.press("Enter")
        self.page.get_by_role("alert").filter(has_text="100%").wait_for(timeout=5000)
        line.press("Escape")
        self.assertIn("1 edit", self.page.locator(".topbar").inner_text())

    def test_4_reinstatements_are_one_change(self):
        count = self.page.get_by_label("Reinstatements")
        count.click()
        count.press("Control+a")
        count.type("2")
        count.press("Enter")
        self.page.get_by_label("2nd at").wait_for(timeout=10000)
        self.page.get_by_role("button", name="Undo layer 1 reinstatements, reinstatement rates"
                              ).wait_for(timeout=5000)
        self.assertEqual(self.errors, [])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TestModelsAndReview(unittest.TestCase):
    """A model setting saves and recalculates; a version is saved, compared and restored;
    the report previews; a note is written and kept."""

    page: ClassVar["Page"]

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        stack.enter_context(workbench_sandbox())
        server = launcher.start_server()
        stack.callback(server.stop)
        cls.url = server.url
        p = stack.enter_context(sync_playwright())
        browser = _launch(p)
        stack.callback(browser.close)
        cls.page = browser.new_page(viewport={"width": 1600, "height": 960})
        cls.errors: list[str] = []
        cls.page.on("pageerror", lambda e: cls.errors.append(str(e)))
        cls.page.goto(server.url + "start")
        cls.page.get_by_role("button", name="Open the demo project").click()
        cls.page.wait_for_url("**/overview")
        cls.page.locator(".overview").wait_for()

    def test_1_every_model_screen_draws_its_charts(self):
        for route, title in (("experience", "Experience"), ("burn-cost", "Burn cost"),
                             ("freq-sev", "Frequency and severity"),
                             ("exposure-rating", "Exposure rating"), ("simulation", "Simulation")):
            self.page.goto(self.url + route)
            self.page.get_by_role("heading", name=title, exact=True).wait_for(timeout=15000)
            self.page.locator(".chart").first.wait_for(timeout=15000)
            self.assertGreater(self.page.locator(".chart svg, .chart table").count(), 0, route)
        self.assertEqual(self.errors, [])

    def test_2_a_setting_saves_and_the_model_follows(self):
        self.page.goto(self.url + "burn-cost")
        trend = self.page.get_by_role("textbox", name="Claim trend a year", exact=True)
        trend.wait_for(timeout=15000)
        before = self.page.locator(".stat__value").first.inner_text()
        trend.click()
        trend.press("Control+a")
        trend.type("10")
        trend.press("Enter")
        self.page.get_by_text("Default 0%.").wait_for(timeout=10000)
        self.page.wait_for_function(
            f"document.querySelector('.stat__value').innerText !== {before!r}", timeout=20000)

    def test_3_save_compare_restore(self):
        self.page.goto(self.url + "versions")
        self.page.get_by_label("Name").fill("Trended")
        self.page.get_by_role("button", name="Save version").click()
        self.page.get_by_role("heading", name="Trended").wait_for(timeout=10000)
        self.page.get_by_role("button", name="Compare with the working copy").click()
        self.page.wait_for_url("**/compare?a=1&b=current")
        self.page.get_by_role("columnheader", name="#1 Trended").first.wait_for(timeout=10000)
        self.page.goto(self.url + "versions")
        self.page.get_by_role("button", name="Restore").click()
        self.page.get_by_text("Restored version #1, Trended.").wait_for(timeout=10000)

    def test_4_report_previews(self):
        self.page.goto(self.url + "report")
        frame = self.page.frame_locator("iframe.report-frame")
        frame.get_by_text("Contract and layers").first.wait_for(timeout=20000)
        link = self.page.get_by_role("link", name="Download HTML")
        self.assertIn("/api/report/download?format=html", link.get_attribute("href") or "")

    def test_5_a_note_is_kept(self):
        self.page.goto(self.url + "simulation")
        self.page.get_by_role("button", name="Notes").click()
        box = self.page.get_by_role("textbox", name="Aggregate / simulation note")
        box.fill("Seed fixed at the default.")
        self.page.get_by_text("Saved,").wait_for(timeout=10000)
        self.page.reload()
        self.page.get_by_role("button", name="Notes").click()
        self.assertEqual(self.page.get_by_role("textbox", name="Aggregate / simulation note")
                         .input_value(), "Seed fixed at the default.")
        self.assertEqual(self.errors, [])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TestImportInTheBrowser(unittest.TestCase):
    """A file with mistakes is refused with each problem named; a clean one loads, and
    one Undo takes it back."""

    page: ClassVar["Page"]

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        stack.enter_context(workbench_sandbox())
        server = launcher.start_server()
        stack.callback(server.stop)
        cls.url = server.url
        cls.files = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        p = stack.enter_context(sync_playwright())
        browser = _launch(p)
        stack.callback(browser.close)
        cls.page = browser.new_page(viewport={"width": 1366, "height": 768})
        cls.errors: list[str] = []
        cls.page.on("pageerror", lambda e: cls.errors.append(str(e)))
        cls.page.goto(server.url + "start")
        cls.page.get_by_role("button", name="Open the demo project").click()
        cls.page.wait_for_url("**/overview")
        cls.page.locator(".overview").wait_for()

    def choose(self, name: str, text: str) -> None:
        path = self.files / name
        path.write_text(text, encoding="utf-8")
        self.page.goto(self.url + "claims")
        self.page.get_by_role("button", name="Import claims").click()
        self.page.wait_for_url("**/import?entity=claims")
        self.page.set_input_files("input[type=file]", str(path))
        self.page.get_by_role("heading", name="Match the columns").wait_for(timeout=10000)

    def test_1_problems_are_named_and_nothing_loads(self):
        self.choose("bad.csv", "Claim Ref,Ccy,Limit,Date of Loss,Dev Month,Paid,Incurred\n"
                               "B1,USD,0,2022-01-05,12,100,200\n"
                               "B1,USD,0,2022-01-05,twelve,100,200\n")
        self.page.get_by_text("Row 3.").wait_for(timeout=10000)
        self.assertIn("not a whole number", self.page.locator(".problems").inner_text())
        self.assertTrue(self.page.get_by_role("button", name="Fix the problems to load")
                        .is_disabled())

    def test_2_a_clean_file_loads_and_undo_takes_it_back(self):
        self.choose("good.csv", "Claim Ref,Ccy,Limit,Date of Loss,Dev Month,Paid,Incurred\n"
                                "G1,USD,1000000,05/01/2022,12,100,200\n"
                                "G1,USD,1000000,05/01/2022,24,150,400\n")
        load = self.page.get_by_role("button", name="Load 1 claim", exact=True)
        load.wait_for(timeout=10000)
        self.page.wait_for_function("!document.querySelector('.import__load').disabled")
        load.click()
        self.page.wait_for_url("**/claims")
        self.page.get_by_text("Imported 1 claim from good.csv.").wait_for(timeout=10000)
        self.page.locator("#main").click(position={"x": 5, "y": 5})
        self.page.keyboard.press("Control+z")
        self.page.get_by_text("CLM001").first.wait_for(timeout=10000)
        self.assertEqual(self.errors, [])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TestStartFromPrevious(unittest.TestCase):
    """A new project from a previous one: chosen from its recent entry, moved on a year."""

    def test_new_project_from_the_demo(self):
        with contextlib.ExitStack() as stack:
            stack.enter_context(workbench_sandbox())
            server = launcher.start_server()
            stack.callback(server.stop)
            p = stack.enter_context(sync_playwright())
            browser = _launch(p)
            stack.callback(browser.close)
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(server.url + "start")
            page.get_by_role("button", name="Open the demo project").click()
            page.wait_for_url("**/overview")
            page.goto(server.url + "start")
            page.get_by_role("button", name="Start a new project from Demo XoL").click()
            page.get_by_text("Move the contract on a year").wait_for(timeout=10000)
            name = page.get_by_role("textbox", name="New project name")
            self.assertEqual(name.input_value(), "Demo XoL renewal")
            name.fill("Demo XoL 2025")
            page.get_by_role("button", name="Create project").click()
            page.wait_for_url("**/overview")
            page.get_by_text("DEMO-2025").wait_for(timeout=10000)
            self.assertIn("Demo XoL 2025", page.locator(".topbar").inner_text())
            self.assertEqual(errors, [])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TestLaptopScreen(unittest.TestCase):
    """At 1366 x 768 every screen fits its width, with the side panel shut and open: no
    sideways scrolling, nothing cut off in the rail or the pricing summary, and the burn
    cost's per-year table whole."""

    ROUTES = ("overview", "claims", "exposures", "contract", "experience", "burn-cost",
              "freq-sev", "exposure-rating", "simulation", "changes", "versions", "compare",
              "report", "import?entity=claims")
    PROBE = """() => {
      const out = [];
      const root = document.documentElement;
      if (root.scrollWidth > root.clientWidth + 1) out.push('page scrolls sideways');
      const named = '.rail__item-text, .figure__value, .summary__shorthand, h1';
      for (const el of document.querySelectorAll(named))
        if (el.offsetParent && el.scrollWidth > el.clientWidth + 1)
          out.push('cut: ' + el.textContent);
      const summary = document.querySelector('.summary__layer');
      if (summary && summary.scrollWidth > summary.clientWidth + 1) out.push('summary scrolls');
      const years = document.querySelector('.years');
      const wrap = years && years.closest('.table-wrap');
      if (wrap && wrap.scrollWidth > wrap.clientWidth + 1) out.push('per-year table scrolls');
      return out;
    }"""

    @classmethod
    def setUpClass(cls) -> None:
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        stack.enter_context(workbench_sandbox())
        server = launcher.start_server()
        stack.callback(server.stop)
        cls.url = server.url
        p = stack.enter_context(sync_playwright())
        browser = _launch(p)
        stack.callback(browser.close)
        cls.page = browser.new_page(viewport={"width": 1366, "height": 768})
        cls.page.goto(server.url + "start")
        cls.page.get_by_role("button", name="Open the demo project").click()
        cls.page.wait_for_url("**/overview")
        cls.page.locator(".overview").wait_for()

    def check_every_screen(self) -> None:
        for route in self.ROUTES:
            self.page.goto(self.url + route)
            self.page.locator("h1").first.wait_for(timeout=15000)
            if route == "burn-cost":
                self.page.locator(".years").wait_for(timeout=15000)
            self.page.wait_for_timeout(300)
            with self.subTest(route=route):
                self.assertEqual(self.page.evaluate(self.PROBE), [])

    def test_1_side_panel_shut(self):
        self.check_every_screen()

    def test_2_side_panel_open(self):
        self.page.goto(self.url + "overview")
        self.page.get_by_role("button", name="Show the side panel").click()
        self.page.locator(".inspector").wait_for()
        box = self.page.locator(".inspector").bounding_box()
        main = self.page.locator(".main").bounding_box()
        assert box is not None and main is not None
        self.assertLessEqual(main["x"] + main["width"], box["x"] + 1)  # beside, not over
        self.check_every_screen()
