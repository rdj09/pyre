from typing import Any

from ... import _core


def _is_scalar(value) -> bool:
    # numpy scalars subclass float; arrays (used by the ILF plotting/fitting code) do not.
    return value is None or isinstance(value, (int, float))


def pareto_limited_severity(x, alpha: float, x_m: float) -> float:
    if x <= 0:
        return 0.0
    return _core.pareto_limited_severity(x, alpha, x_m)


def pareto_ilf(limit_1: float, limit_2: float, alpha: float, x_m: float) -> float:
    return _core.pareto_ilf(limit_1, limit_2, alpha, x_m)


def power_ilf(limit: Any, basic_limit: float, power_parameter: float) -> Any:
    """Power-curve ILF ``(limit / basic_limit) ** power_parameter``; ``limit`` is a float,
    ``None`` (unlimited) or a numpy array (elementwise)."""
    if _is_scalar(limit):
        return _core.power_ilf(limit, basic_limit, power_parameter)
    # Array-valued limits (numpy) keep the elementwise Python formula.
    return (limit / basic_limit) ** power_parameter
