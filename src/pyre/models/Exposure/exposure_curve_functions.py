from enum import Enum, auto
from ... import _core
from typing import Any, Dict, Optional, Union


class ExposureCurveType(Enum):
    RIEBESELL = auto()
    MIXED_EXPONENTIAL = auto()
    MBBEFD = auto()


class mixed_expo_curves(Enum):
    CURVE_ONE = {
        "parameter_mus": [
            10.0,
            20.0,
            30.0,
            40.0,
            50.0,
            60.0,
            70.0,
            80.0,
            90.0,
            100.0,
            110.0,
            120.0,
            130.0,
            140.0,
            150.0,
        ],
        "parameter_weights": [
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
        ],
    }
    CURVE_TWO = {
        "parameter_mus": [
            10.0,
            20.0,
            30.0,
            40.0,
            50.0,
            60.0,
            70.0,
            80.0,
            90.0,
            100.0,
            110.0,
            120.0,
            130.0,
            140.0,
            150.0,
        ],
        "parameter_weights": [
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
        ],
    }


class swissRe_c_values(Enum):
    """_summary_
    https://www.swissre.com/dam/jcr:7137dac0-83a6-4cfa-80a4-93d33c35562f/exposure-rating-brochure.pdf
    """

    PERSONAL_LINES = 1.5
    COMMERCIAL_LINES_SMALL = 2.0
    COMMERCIAL_LINES_MEDIUM = 3.0
    CAPTIVE_BI = 2.1
    CAPTIVE_PD = 3.8
    CAPTIVE_BI_PD = 3.4
    INDUSTRIAL_LARGE_COMMERCIAL = 4.0
    LLOYDS_INDUSTRY = 5.0


def mixed_exponential_curve(
    parameters_mus: list[float], parameter_weights: list[float], curve_position_value: float
) -> float:
    """Mixed exponential limited-severity curve (zero-mu components are skipped).

    citation: https://www.casact.org/sites/default/files/database/proceed_proceed99_99578.pdf
    """
    return _core.mixed_exponential_curve(parameters_mus, parameter_weights, curve_position_value)


def mbbefd_curve(curve: Union[swissRe_c_values, float], curve_position: float) -> float:
    """Calculate the MBBEFD curve value.

    citation: https://www.casact.org/sites/default/files/2021-03/8_Bernegger.pdf

    Args:
        curve (Union[swissRe_c_values, float]): Either a swissRe_c_values enum or a manual c-value as float
        curve_position (float): Position on the curve

    Returns:
        float: The calculated curve value
    """
    c_value = curve.value if isinstance(curve, swissRe_c_values) else curve
    return _core.mbbefd_curve_c(c_value, curve_position)


def riebesell_curve(
    attachment: float, limit: Optional[float], z_value: float, base_limit: float
) -> float:
    """Riebesell curve; ``limit=None`` evaluates at ``attachment`` alone."""
    return _core.riebesell_curve(attachment, limit, z_value, base_limit)


exposure_curve_calculation = {
    ExposureCurveType.RIEBESELL: riebesell_curve,
    ExposureCurveType.MIXED_EXPONENTIAL: mixed_exponential_curve,
    ExposureCurveType.MBBEFD: mbbefd_curve,
}


def resolve_curve(curve_type: ExposureCurveType, parameters: Dict[str, Any]) -> tuple:
    """Resolve ``(curve_type, parameters)`` to the tuple `_core.exposure_layer_shares` takes.

    Riebesell is evaluated at attachment ``position * base_limit`` with no limit, as in
    `calculate_curve`.
    """
    if curve_type not in exposure_curve_calculation:
        raise ValueError(f"Unsupported curve type: {curve_type}")
    if curve_type == ExposureCurveType.MBBEFD:
        curve = parameters["curve"]
        return ("MBBEFD", curve.value if isinstance(curve, swissRe_c_values) else curve)
    if curve_type == ExposureCurveType.MIXED_EXPONENTIAL:
        return (
            "MIXED_EXPONENTIAL",
            parameters["parameters_mus"],
            parameters["parameter_weights"],
        )
    return ("RIEBESELL", parameters["z_value"], parameters["base_limit"])


def calculate_curve(
    curve_type: ExposureCurveType, parameters: Dict[str, Any], position: float
) -> float:
    """Calculate curve value based on curve type and parameters.

    Uniform `(curve_type, parameters, position) -> float` adapter over the three
    underlying curve functions, which do NOT share a common signature:

    - `mbbefd_curve(curve, curve_position)` already matches directly -- `position`
      is passed straight through as `curve_position`.
    - `mixed_exponential_curve(parameters_mus, parameter_weights,
      curve_position_value)` takes the same ratio but under a differently-named
      parameter (`curve_position_value`, not `curve_position`).
    - `riebesell_curve(attachment, limit, z_value, base_limit)` has no
      `curve_position`-shaped parameter at all -- its natural domain is
      attachment/limit *amounts*, not a [0, 1] position ratio. See the docstring
      below for the semantic mapping chosen for RIEBESELL.

    Args:
        curve_type: Type of curve to use
        parameters: Dictionary containing curve-specific parameters
        position: Position on the curve, as a ratio (typically in [0, 1])

    Returns:
        float: Calculated curve value

    Raises:
        ValueError: if curve_type is not a recognised ExposureCurveType member
    """
    if curve_type not in exposure_curve_calculation:
        raise ValueError(f"Unsupported curve type: {curve_type}")

    if curve_type == ExposureCurveType.MBBEFD:
        return mbbefd_curve(curve=parameters["curve"], curve_position=position)

    if curve_type == ExposureCurveType.MIXED_EXPONENTIAL:
        return mixed_exponential_curve(
            parameters_mus=parameters["parameters_mus"],
            parameter_weights=parameters["parameter_weights"],
            curve_position_value=position,
        )

    if curve_type == ExposureCurveType.RIEBESELL:
        # Riebesell's own formula is expressed in attachment/limit *amounts*
        # relative to a `base_limit`, not in a [0, 1] "curve_position" ratio the
        # way mbbefd_curve and mixed_exponential_curve are. To give RIEBESELL a
        # position-based evaluation that is comparable to the other two curve
        # types (so callers like ExposureModel._calculate_single_exposure_share
        # can treat all three uniformly), we adopt this reading: `position` is
        # the fraction of `base_limit` at which the curve is evaluated, i.e. an
        # attachment point `position * base_limit` with no limit above it
        # (`limit=None`) -- this is exactly Riebesell's "loss at attachment"
        # formula, `((attachment) / base_limit) ** log2(1 + z_value)`, which is
        # the same shape of calculation mbbefd_curve/mixed_exponential_curve
        # perform for a given position. Any `attachment`/`limit` values present
        # in `parameters` are therefore NOT used by this adapter -- only
        # `z_value` and `base_limit` are -- since a direct attachment/limit pair
        # would conflict with a position-driven evaluation. This is a
        # deliberate, documented choice of the most natural reading, not a
        # citation-grade derivation.
        return riebesell_curve(
            attachment=position * parameters["base_limit"],
            limit=None,
            z_value=parameters["z_value"],
            base_limit=parameters["base_limit"],
        )

    raise ValueError(f"Unsupported curve type: {curve_type}")
