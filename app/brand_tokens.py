"""Freyja design tokens: the one Python source of the brand's colours, type and spacing.

Panel-free and dependency-free. Two layers:

* ``PRIMITIVES`` -- the brand colours, exactly as in ``app/assets/freyja.css`` (a test keeps
  the two in step), plus the few tints the brand guide implies;
* ``THEMES`` -- semantic roles (surface, text, border, accent, focus, status, edited, ...)
  for the light and dark themes, built only from those primitives.

Components use the semantic roles only. ``tokens_css()`` renders both themes as CSS custom
properties (``--fx-*``) for the new front end (``ui/``); ``scripts/build_tokens.py`` writes
it to ``ui/src/styles/tokens.css`` and ``app/assets/freyja-tokens.css``.

Rules the roles encode (see the UI redesign plan):

* Gold is never text on a light surface (2.3:1 on Off-white); Gold fills carry Navy text.
* Edits are never shown by colour alone: the gold tint always comes with a marker.
* Green and red are for status only.
"""

from __future__ import annotations

from typing import Mapping

# -- brand primitives (app/assets/freyja.css) ---------------------------------------------

PRIMITIVES: dict[str, str] = {
    "navy": "#0A2E50",
    "gold": "#C9A076",
    "offwhite": "#FAF9F9",
    "slate": "#8C98A6",
    "lightblue": "#8EBED5",
    "cream": "#F9F5E3",
    "white": "#FFFFFF",
    "slate-deep": "#5C6A79",
    "navy-10": "#E6EAEE",
    "gold-20": "#F4ECE4",
    "lightblue-20": "#E8F2F7",
    "green": "#4F7F5A",
    "red": "#A94438",
}

# The derived dark palette already used by the Panel workbench (freyja.css, .freyja-dark).
DARK_PRIMITIVES: dict[str, str] = {
    "ink": "#0A1826",  # page background
    "panel": "#122A42",  # raised surface
    "panel-2": "#173350",  # chrome (rail, inspector)
    "line": "#27425C",  # hairlines
    "muted": "#A9B4C0",  # secondary text
    "gold-tint": "#332A18",
    "lightblue-tint": "#16222B",
    "green": "#6FAF7B",
    "red": "#D9695A",
}

# Chart series order (app/diagnostics.py PALETTE).
CHART_SERIES: tuple[str, ...] = (
    "#0A2E50", "#C9A076", "#8EBED5", "#8C98A6", "#4F7F5A", "#A94438",
)
CHART_SERIES_DARK: tuple[str, ...] = (
    "#8EBED5", "#C9A076", "#FAF9F9", "#8C98A6", "#6FAF7B", "#D9695A",
)


# The new front end's chart palette (``--fx-chart-1..6``): the brand's blue and gold
# first, stepped so a categorical set passes the data-viz checks -- OKLCH lightness band,
# chroma floor, adjacent colour-vision-deficiency separation (Delta E >= 8) and the
# normal-vision floor (>= 15), in both themes, and all pairs of the first three (most
# charts have one to three series). Validated with the dataviz skill's
# validate_palette.js; the light gold is under 3:1 on white, so every chart also has a
# legend, direct labels where they fit, and a table view. The classic app keeps
# CHART_SERIES.
CHART_PALETTE: tuple[str, ...] = (
    "#2F6DB5", "#C98A2E", "#C2557E", "#5E8F2A", "#7660C8", "#2A9D8F",
)
CHART_PALETTE_DARK: tuple[str, ...] = (
    "#4F8FDB", "#B8862E", "#D4668F", "#6E9A36", "#9283E6", "#16A08F",
)


def mix(a: str, b: str, weight_a: float) -> str:
    """``weight_a`` of colour ``a`` over ``b`` (sRGB, like CSS ``color-mix``), as hex."""
    ra, ga, ba = _rgb(a)
    rb, gb, bb = _rgb(b)
    w = max(0.0, min(1.0, weight_a))
    return "#{:02X}{:02X}{:02X}".format(
        round(ra * w + rb * (1 - w)), round(ga * w + gb * (1 - w)), round(ba * w + bb * (1 - w))
    )


def _rgb(colour: str) -> tuple[int, int, int]:
    h = colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def luminance(colour: str) -> float:
    def channel(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = _rgb(colour)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(fg: str, bg: str) -> float:
    """WCAG contrast ratio of two hex colours."""
    hi, lo = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


P = PRIMITIVES
D = DARK_PRIMITIVES

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": P["offwhite"],
        "surface": P["white"],
        "surface-sunken": mix(P["navy"], P["offwhite"], 0.035),
        "chrome": P["navy"],  # top bar: the brand's flat Navy bar
        "chrome-text": P["offwhite"],
        "chrome-muted": mix(P["offwhite"], P["navy"], 0.72),
        "rail": mix(P["navy"], P["offwhite"], 0.03),
        "hover": mix(P["navy"], P["white"], 0.06),
        "selected": P["navy-10"],
        "border": mix(P["navy"], P["white"], 0.14),
        "border-strong": P["slate-deep"],  # control boundaries: 3:1 or more
        "text": P["navy"],
        "text-muted": P["slate-deep"],
        "text-on-primary": P["offwhite"],
        "text-on-accent": P["navy"],
        "primary": P["navy"],
        "primary-hover": mix(P["navy"], P["white"], 0.86),
        "accent": P["gold"],
        "accent-tint": P["gold-20"],
        "edited": mix(P["gold"], P["white"], 0.30),
        "edited-marker": P["gold"],
        "info": P["lightblue-20"],
        "info-border": P["lightblue"],
        "success": mix(P["green"], P["navy"], 0.8),  # status text: darker for 4.5:1
        "success-tint": mix(P["green"], P["white"], 0.10),
        "danger": P["red"],
        "danger-tint": mix(P["red"], P["white"], 0.10),
        "focus": P["navy"],
        "summary": mix(P["lightblue"], P["white"], 0.14),
        "tower": P["navy"],  # a layer drawn in the layer tower
        "tower-text": P["offwhite"],
        "scrim": "rgba(10, 46, 80, 0.32)",
        "shadow": "0 8px 24px rgba(10, 46, 80, 0.14), 0 1px 3px rgba(10, 46, 80, 0.10)",
    },
    "dark": {
        "bg": D["ink"],
        "surface": D["panel"],
        "surface-sunken": mix(D["ink"], D["panel"], 0.5),
        "chrome": P["navy"],
        "chrome-text": P["offwhite"],
        "chrome-muted": mix(P["offwhite"], P["navy"], 0.72),
        "rail": D["panel-2"],
        "hover": mix(P["offwhite"], D["panel"], 0.06),
        "selected": D["line"],
        "border": D["line"],
        "border-strong": mix(D["muted"], D["panel"], 0.72),
        "text": P["offwhite"],
        "text-muted": D["muted"],
        "text-on-primary": P["navy"],
        "text-on-accent": P["navy"],
        "primary": P["gold"],
        "primary-hover": mix(P["gold"], P["white"], 0.86),
        "accent": P["gold"],
        "accent-tint": D["gold-tint"],
        "edited": D["gold-tint"],
        "edited-marker": P["gold"],
        "info": D["lightblue-tint"],
        "info-border": mix(P["lightblue"], D["panel"], 0.55),
        "success": mix(D["green"], P["offwhite"], 0.9),
        "success-tint": mix(D["green"], D["panel"], 0.10),
        "danger": mix(D["red"], P["offwhite"], 0.8),
        "danger-tint": mix(D["red"], D["panel"], 0.10),
        "focus": P["gold"],
        "summary": mix(P["lightblue"], D["panel"], 0.10),
        "tower": mix(P["lightblue"], D["panel"], 0.35),
        "tower-text": P["offwhite"],
        "scrim": "rgba(5, 12, 20, 0.55)",
        "shadow": "0 8px 24px rgba(0, 0, 0, 0.45), 0 1px 3px rgba(0, 0, 0, 0.35)",
    },
}

# Pairs that carry text or a control boundary, with the WCAG minimum each must meet.
CONTRAST_PAIRS: tuple[tuple[str, str, float], ...] = (
    ("text", "bg", 4.5),
    ("text", "surface", 4.5),
    ("text", "surface-sunken", 4.5),
    ("text", "rail", 4.5),
    ("text", "hover", 4.5),
    ("text", "selected", 4.5),
    ("text", "edited", 4.5),
    ("text", "info", 4.5),
    ("text", "summary", 4.5),
    ("text", "accent-tint", 4.5),
    ("text", "success-tint", 4.5),
    ("text", "danger-tint", 4.5),
    ("text-muted", "bg", 4.5),
    ("text-muted", "surface", 4.5),
    ("text-muted", "rail", 4.5),
    ("text-muted", "summary", 4.5),
    ("chrome-text", "chrome", 4.5),
    ("tower-text", "tower", 4.5),
    ("chrome-muted", "chrome", 4.5),
    ("text-on-primary", "primary", 4.5),
    ("text-on-primary", "primary-hover", 4.5),
    ("text-on-accent", "accent", 4.5),
    ("success", "surface", 4.5),
    ("danger", "surface", 4.5),
    ("success", "success-tint", 4.5),
    ("danger", "danger-tint", 4.5),
    ("border-strong", "surface", 3.0),
    ("focus", "surface", 3.0),
    ("focus", "bg", 3.0),
    ("edited-marker", "edited", 1.0),  # the marker is shape, not contrast
)

TYPE_SCALE: dict[str, str] = {
    "display": "22px",
    "title": "18px",
    "heading": "15px",
    "body": "14px",
    "small": "12px",
    "label": "11px",
}

SPACE: dict[str, str] = {str(n): f"{n * 4}px" for n in (1, 2, 3, 4, 5, 6, 8, 10, 12, 16)}
RADIUS: dict[str, str] = {"sm": "4px", "md": "8px", "lg": "12px", "pill": "999px"}
MOTION: dict[str, str] = {"fast": "120ms", "base": "200ms", "ease": "cubic-bezier(0.2, 0, 0, 1)"}
FONT = '"Montserrat", "Segoe UI", Arial, sans-serif'


def _block(selector: str, values: Mapping[str, str]) -> str:
    lines = [f"  --fx-{name}: {value};" for name, value in values.items()]
    return selector + " {\n" + "\n".join(lines) + "\n}\n"


def tokens_css() -> str:
    """Every token as CSS custom properties: light on ``:root``, dark on
    ``[data-theme="dark"]`` (and on ``:root`` when the system asks for dark and the user
    has not chosen)."""
    shared: dict[str, str] = {"font": FONT}
    shared.update({f"size-{k}": v for k, v in TYPE_SCALE.items()})
    shared.update({f"space-{k}": v for k, v in SPACE.items()})
    shared.update({f"radius-{k}": v for k, v in RADIUS.items()})
    shared.update({f"motion-{k}": v for k, v in MOTION.items()})
    shared.update({f"brand-{k}": v for k, v in PRIMITIVES.items()})
    light = dict(THEMES["light"])
    light.update({f"series-{i + 1}": c for i, c in enumerate(CHART_SERIES)})
    light.update({f"chart-{i + 1}": c for i, c in enumerate(CHART_PALETTE)})
    dark = dict(THEMES["dark"])
    dark.update({f"series-{i + 1}": c for i, c in enumerate(CHART_SERIES_DARK)})
    dark.update({f"chart-{i + 1}": c for i, c in enumerate(CHART_PALETTE_DARK)})
    header = (
        "/* Freyja design tokens -- generated by scripts/build_tokens.py from "
        "app/brand_tokens.py.\n   Do not edit by hand: change app/brand_tokens.py and "
        "rebuild. */\n"
    )
    return (
        header
        + _block(":root", {**shared, **light})
        + _block(':root[data-theme="dark"]', dark)
        + "@media (prefers-color-scheme: dark) {\n"
        + _block('  :root:not([data-theme="light"])', dark).replace("\n  --", "\n    --")
        + "}\n"
    )
