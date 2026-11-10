"""Panel-free pricing commentary: note records and the registry of note sections.

Each rating model and diagnostics group has one Markdown note section, keyed by
``section_key``. Notes are commentary, not pricing inputs: editing one never
marks results stale.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from app.audit import _now, _user


@dataclass(frozen=True)
class NoteSection:
    key: str
    title: str
    placeholder: str


NOTE_SECTIONS: dict[str, NoteSection] = {
    s.key: s
    for s in (
        NoteSection(
            "experience", "Experience rating",
            "Data used, years excluded, large-loss treatment, as-if adjustments.",
        ),
        NoteSection(
            "burn_cost", "Burn cost",
            "Projection method per year, development pattern source, a-priori loss ratios, "
            "year weights and trend.",
        ),
        NoteSection(
            "freq_sev", "Frequency / severity",
            "Distributions considered, the selected fit and why, IBNER treatment.",
        ),
        NoteSection(
            "exposure", "Exposure rating",
            "Curve choice and parameters, expected loss ratio, exposure data caveats.",
        ),
        NoteSection(
            "aggregate", "Aggregate / simulation",
            "Capital and cost assumptions, simulation size and seed, programme vs layer view.",
        ),
        NoteSection(
            "diag.claims", "Claims diagnostics",
            "Large losses, reporting lags, data quality observations.",
        ),
        NoteSection(
            "diag.development", "Development & projection",
            "Selected development factors and tail, curve fits rejected and why.",
        ),
        NoteSection(
            "diag.layer", "Layer & pricing views",
            "Layer erosion, loss ratio trends, comparison to expiring.",
        ),
        NoteSection(
            "diag.fits", "Fits & simulation",
            "Goodness of fit, tail behaviour, simulation stability.",
        ),
    )
}


@dataclass(frozen=True)
class NoteRecord:
    section_key: str
    markdown: str
    edited_at: str
    edited_by: str

    @classmethod
    def now(cls, section_key: str, markdown: str) -> "NoteRecord":
        return cls(section_key, markdown, _now(), _user())


def safe_markdown(text: str) -> str:
    """Escape raw HTML (``&``, ``<``) so a note renders as Markdown only.

    ``>`` is left alone so Markdown blockquotes still work.
    """
    return html.escape(text, quote=False).replace("&gt;", ">")
