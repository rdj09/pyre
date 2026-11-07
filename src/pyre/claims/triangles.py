from typing import Dict

from .._core import Triangle
from ..enums import CurveType

__all__ = ["CurveType", "IBNERPatternExtractor", "Triangle"]


class IBNERPatternExtractor:
    """
    Extracts an IBNER-sensitive development pattern from a claims `Triangle`.

    The N-triangle / D-triangle terminology and the underlying idea of
    separating genuine IBNR emergence from IBNER (incurred-but-not-enough-
    reported) development on already-known claims follow:

        Schnieper, R. (1991), "Separating True IBNR and IBNER Claims,"
        ASTIN Bulletin, 21(1), pp. 111-127.
        https://www.casact.org/sites/default/files/database/astin_vol21no1_111.pdf

    **This class approximates, rather than reimplements, Schnieper's
    estimator.** In his paper, N_ij is the amount of genuinely new (IBNR)
    claims first recorded in development year j, and D_ij is the net
    decrease in already-known claims amount between development year j-1
    and j (the IBNER component) -- both derived from claim-level detail
    (which individual claims were already known versus newly reported
    each period). That decomposition is not recoverable from an
    already-aggregated cumulative triangle alone, which is the only input
    this class ever receives.

    This was checked directly against Schnieper's own worked example
    (Section 2.1, p.113-114: 3 accident years, E_1=20, E_2=25, E_3=32
    claims; X-triangle rows [3, 5, 6.5], [2.5, 5], [5.5]; his N-triangle
    rows [3, 3, 1], [2.5, 3.5], [5.5]; his D-triangle rows [-, 1, -0.5],
    [-, 1], [-]). Feeding his X-triangle into this class reproduces his
    X-triangle as `_N_triangle` (because this class's `_N_triangle` is
    just the raw cumulative input), not his N-triangle, and produces
    age-to-age *ratios* as `_D_triangle`, not his absolute IBNER
    decreases -- so no golden-value test against that example is included
    here; it would not (and should not be made to) pass against this
    simplified implementation.

    In other words: `_N_triangle` here is the cumulative triangle itself,
    and `_D_triangle` is the ordinary age-to-age development factor
    between consecutive cumulative values. `get_IBNER_pattern` applies the
    average of those ratios across every development period beyond each
    origin year's latest observation -- a simplified, chain-ladder-style
    proxy for Schnieper's claim-level IBNER adjustment, useful as a quick
    IBNER-aware development pattern but not a statistically equivalent
    estimator to the one in the cited paper.
    """

    def __init__(self, triangle: Triangle):
        self.triangle = triangle.triangle
        self.origin_years = triangle.origin_years
        self.dev_periods = triangle.dev_periods

        self._N_triangle: Dict[int, Dict[int, float]] = {oy: {} for oy in self.origin_years}
        self._D_triangle: Dict[int, Dict[int, float]] = {oy: {} for oy in self.origin_years}
        self._compute_N_and_D()

    def _compute_N_and_D(self):
        """
        Compute the N (cumulative) and D (age-to-age development factor) triangles.
        """
        for oy in self.origin_years:
            cumulative = [self.triangle.get(oy, {}).get(d) for d in self.dev_periods]
            for idx, d in enumerate(self.dev_periods):
                current = cumulative[idx]
                if current is None:
                    self._N_triangle[oy][d] = None
                    self._D_triangle[oy][d] = None
                    continue

                self._N_triangle[oy][d] = current
                if idx == 0:
                    # Raw value here; get_D_triangle() normalizes the first period to 1.0.
                    self._D_triangle[oy][d] = current
                else:
                    prev = cumulative[idx - 1]
                    self._D_triangle[oy][d] = (current / prev) if prev is not None else None

    def get_N_triangle(self) -> Triangle:
        """
        Returns the N triangle (cumulative values) as a Triangle instance.
        """
        return Triangle(triangle=self._N_triangle)

    def get_D_triangle(self) -> Triangle:
        """
        Returns the D triangle (age-to-age development factors, first period normalized to 1.0).
        """
        normalized: Dict[int, Dict[int, float]] = {}
        for oy in self.origin_years:
            normalized[oy] = {}
            for idx, d in enumerate(self.dev_periods):
                value = self._D_triangle[oy].get(d)
                if value is None:
                    continue
                normalized[oy][d] = 1.0 if idx == 0 else value
        return Triangle(triangle=normalized)

    def get_IBNER_pattern(self) -> Dict[int, float]:
        """
        Returns, per origin year, the product of the average age-to-age development
        factors for every development period after that year's latest available data.
        """
        d_triangle = self.get_D_triangle().triangle
        avg_ratio: Dict[int, float] = {}
        for d in self.dev_periods:
            vals = [d_triangle[oy][d] for oy in self.origin_years if d in d_triangle.get(oy, {})]
            if vals:
                avg_ratio[d] = sum(vals) / len(vals)

        pattern: Dict[int, float] = {}
        for oy in self.origin_years:
            available = [d for d in self.dev_periods if d in self.triangle.get(oy, {})]
            latest = max(available) if available else None
            factor = 1.0
            if latest is not None:
                for d in self.dev_periods:
                    if d > latest:
                        factor *= avg_ratio.get(d, 1.0)
            pattern[oy] = factor
        return pattern
