"""Design tokens (app/brand_tokens.py): brand fidelity, contrast and generated files."""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

from app import brand_tokens as bt

REPO = Path(__file__).resolve().parent.parent
HEX = re.compile(r"^#[0-9A-F]{6}$")


class TestPrimitives(unittest.TestCase):
    def test_primitives_match_the_panel_stylesheet(self):
        """The tokens and app/assets/freyja.css name the same brand colours."""
        css = (REPO / "app" / "assets" / "freyja.css").read_text(encoding="utf-8")
        light_block = css.split(":host-context(.freyja-dark)")[0]
        for name, value in bt.PRIMITIVES.items():
            with self.subTest(name=name):
                self.assertIn(f"--freyja-{name}: {value};", light_block)

    def test_core_brand_values(self):
        self.assertEqual(bt.PRIMITIVES["navy"], "#0A2E50")
        self.assertEqual(bt.PRIMITIVES["gold"], "#C9A076")
        self.assertEqual(bt.PRIMITIVES["offwhite"], "#FAF9F9")

    def test_chart_series_follow_the_diagnostics_palette(self):
        from app.diagnostics import PALETTE

        self.assertEqual(list(bt.CHART_SERIES), PALETTE)

    def test_every_colour_role_is_hex_or_rgba(self):
        for theme, roles in bt.THEMES.items():
            for name, value in roles.items():
                with self.subTest(theme=theme, role=name):
                    self.assertTrue(HEX.match(value) or value.startswith(("rgba(", "0 ")), value)

    def test_both_themes_define_the_same_roles(self):
        self.assertEqual(set(bt.THEMES["light"]), set(bt.THEMES["dark"]))


class TestContrast(unittest.TestCase):
    def test_known_brand_ratios(self):
        """The ratios quoted in the redesign plan."""
        p = bt.PRIMITIVES
        self.assertAlmostEqual(bt.contrast(p["navy"], p["offwhite"]), 13.15, places=1)
        self.assertAlmostEqual(bt.contrast(p["navy"], p["gold"]), 5.77, places=1)
        self.assertLess(bt.contrast(p["gold"], p["offwhite"]), 3.0)  # never Gold text on light

    def test_every_text_and_control_pair_meets_wcag_aa(self):
        for theme, roles in bt.THEMES.items():
            for fg, bg, minimum in bt.CONTRAST_PAIRS:
                with self.subTest(theme=theme, pair=f"{fg} on {bg}"):
                    self.assertGreaterEqual(bt.contrast(roles[fg], roles[bg]), minimum)

    def test_gold_is_never_a_light_theme_text_role(self):
        light = bt.THEMES["light"]
        for role in ("text", "text-muted", "success", "danger"):
            self.assertNotEqual(light[role], bt.PRIMITIVES["gold"], role)

    def test_mix(self):
        self.assertEqual(bt.mix("#000000", "#FFFFFF", 0.5), "#808080")
        self.assertEqual(bt.mix("#0A2E50", "#FFFFFF", 1.0), "#0A2E50")


class TestGeneratedFiles(unittest.TestCase):
    def test_generated_token_files_are_current(self):
        result = subprocess.run(
            [sys.executable, str(REPO / "scripts" / "build_tokens.py"), "--check"],
            capture_output=True, text=True, cwd=REPO,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_css_has_both_themes(self):
        css = bt.tokens_css()
        self.assertIn(":root {", css)
        self.assertIn(':root[data-theme="dark"]', css)
        self.assertIn("prefers-color-scheme: dark", css)
        self.assertIn("--fx-text: #0A2E50;", css)
        self.assertIn("--fx-edited-marker: #C9A076;", css)


if __name__ == "__main__":
    unittest.main()
