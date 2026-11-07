"""Regression and development-curve fitting helpers (implemented in Rust).

Source citation:
Lyons, G., Forster, W., Kedney, P., Warren, R., & Wilkinson, H. (n.d.). Claims Reserving
Working Party Paper. https://www.actuaries.org.uk/system/files/documents/pdf/lyons.pdf
"""

from ..._core import (
    assess_error_assumptions,
    exponential_fit,
    inverse_power_fit,
    linear_regression,
    power_fit,
    r_squared,
    residuals_standardised,
    weibull_fit,
)

__all__ = [
    "linear_regression",
    "exponential_fit",
    "power_fit",
    "weibull_fit",
    "inverse_power_fit",
    "residuals_standardised",
    "r_squared",
    "assess_error_assumptions",
]
