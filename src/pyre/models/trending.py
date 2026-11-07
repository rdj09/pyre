from typing import Any, Dict

from .._core import Trending
from ..claims.claims import Claims
from ..exposures.exposures import Exposures

__all__ = [
    "Trending",
    "calculate_trend_factor",
    "get_trend_factors",
    "trend_claims",
    "trend_exposures",
]


# For backward compatibility
def calculate_trend_factor(
    origin_year: int, base_year: int, trend_factors: Dict[int, float], for_claims: bool = False
) -> float:
    """
    Calculate the trend factor between the origin year and the base year.

    Args:
        origin_year (int): The year from which to trend.
        base_year (int): The year to which to trend.
        trend_factors (Dict[int, float]): Mapping of year to annual trend factor.
        for_claims (bool, optional): If True, use as claim trend factors. If False, use as exposure trend factors.
            Defaults to False.

    Returns:
        float: The calculated trend factor.
    """
    if for_claims:
        trending = Trending(
            exposure_trend_factors=trend_factors,
            claim_trend_factors=trend_factors,
            base_year=base_year,
        )
        return trending.calculate_trend_factor(origin_year, for_claims=True)
    else:
        trending = Trending(
            exposure_trend_factors=trend_factors,
            claim_trend_factors=trend_factors,
            base_year=base_year,
        )
        return trending.calculate_trend_factor(origin_year, for_claims=False)


def trend_exposures(
    exposures: Exposures, trend_factors: Dict[int, float], base_year: int
) -> Exposures:
    """
    Apply trend factors to a collection of exposures.

    Args:
        exposures (Exposures): The original Exposures object.
        trend_factors (Dict[int, float]): Mapping of year to annual trend factor.
        base_year (int): The year to which all exposures will be trended.

    Returns:
        Exposures: A new Exposures object with trended values.
    """
    trending = Trending(
        exposure_trend_factors=trend_factors, claim_trend_factors=trend_factors, base_year=base_year
    )
    return trending.trend_exposures(exposures)


def trend_claims(claims: Claims, trend_factors: Dict[int, float], base_year: int) -> Claims:
    """
    Apply trend factors to a collection of claims.

    Args:
        claims (Claims): The original Claims object.
        trend_factors (Dict[int, float]): Mapping of year to annual trend factor.
        base_year (int): The year to which all claims will be trended.

    Returns:
        Claims: A new Claims object with trended ClaimDevelopmentHistory for each claim.
    """
    trending = Trending(
        exposure_trend_factors=trend_factors, claim_trend_factors=trend_factors, base_year=base_year
    )
    return trending.trend_claims(claims)


def get_trend_factors(trending_instance: Trending) -> Dict[str, Any]:
    """
    Get the trend factors from a Trending instance.

    Args:
        trending_instance (Trending): The Trending instance to get trend factors from.

    Returns:
        Dict[str, Dict[int, float]]: A dictionary with keys 'exposure' and 'claim', each mapping to
            their respective trend factors dictionary.
    """
    return {
        "exposure_trend_factors": trending_instance.exposure_trend_factors,
        "claim_trend_factors": trending_instance.claim_trend_factors,
        "base_year": trending_instance.base_year,
    }


# Source citation:
# Deters, I. (2017). The Mathematics of On-Leveling.
# https://www.casact.org/sites/default/files/database/forum_17spforum_03-deters.pdf
