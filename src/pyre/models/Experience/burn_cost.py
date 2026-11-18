from enum import Enum, auto
from math import exp, isinf
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple
from ...models.Experience.experience_preparer import (
    ExperienceModelData,
    annual_ceded_amounts,
    is_stop_loss,
)
from ...treaty.contracts import RIContract, RILayer

def _has_annual_terms(layer: Optional[RILayer]) -> bool:
    """Whether ``layer``'s annual terms can change a year's reported total: a stop loss
    (it attaches to the ground-up total), an aggregate deductible, or a finite annual
    capacity (an aggregate limit, or reinstatements on an XoL-family layer)."""
    if layer is None:
        return False
    return (is_stop_loss(layer) or layer.aggregate_attachment != 0.0
            or not isinf(layer.aggregate_capacity))


def chainladder_method(data: float, development_factor: float) -> float:
    """
    Apply the Chain Ladder method to project ultimate claims.

    Args:
        data (float): The current claim amount.
        development_factor (float): The development factor to apply.

    Returns:
        float: The projected ultimate claim amount.
    """
    return data * development_factor

def bf_method(data: float, exposure: float, development_factor: float, a_priori: float) -> float:
    """
    Apply the Bornhuetter-Ferguson method to project ultimate claims.

    Args:
        data (float): The current claim amount.
        exposure (float): The exposure amount.
        development_factor (float): The development factor to apply.
        a_priori (float): The a priori expected loss ratio.

    Returns:
        float: The projected ultimate claim amount.
    """
    return data + (1 - (1/development_factor)) * a_priori * exposure

# Cape Cod: the Stanard-Buhlmann method and Gluck's generalisation.
#
#   Stanard, J. N. (1985). A Simulation Test of Prediction Errors of Loss Reserve Estimation
#     Techniques. Proceedings of the Casualty Actuarial Society LXXII, 124.
#     https://www.casact.org/pubs/proceed/proceed85/85124.pdf
#   Buhlmann, H. (1983). Estimation of IBNR reserves by the methods chain ladder, Cape Cod
#     and complementary loss ratio. International Summer School 1983 (unpublished).
#   Gluck, S. M. (1997). Balancing Development and Trend in Loss Reserve Analyses.
#     Proceedings of the Casualty Actuarial Society LXXXIV, 482.
#     https://www.casact.org/sites/default/files/database/proceed_proceed97_97482.pdf
#
# Notation, per year j: C_j the reported loss (after the layer's annual terms, at year j's
# own cost level), T_j the trend factor from year j's cost level to the projection level,
# P_j the on-level exposure (at the projection level), LDF_j the cumulative development
# factor to ultimate at year j's current age (the factor chain ladder uses) and
# q_j = 1 / LDF_j the reported fraction, so P_j q_j is year j's "used-up" exposure.


def _reported_fraction(development_factor: float) -> float:
    """q = 1 / LDF. An LDF below 1 (a year expected to develop downward) is allowed and
    gives q > 1 -- a negative IBNR; an LDF that is not positive has no reported fraction."""
    if not development_factor > 0.0:  # also rejects NaN
        raise ValueError(
            f"Cape Cod needs positive development factors (q = 1 / LDF); got {development_factor!r}"
        )
    return 1.0 / development_factor


def cape_cod_prior_algo(trend_factors: List[float], losses: List[float],
                        development_factors: List[float], exposures: List[float],
                        decay_factor: float = 0.0, generalised: bool = False, *,
                        year_index: Optional[int] = None,
                        years: Optional[List[int]] = None,
                        selected: Optional[Sequence[bool]] = None) -> float:
    """
    The Cape Cod a priori expected loss ratio (ELR) at the projection cost level.

    Standard Stanard-Buhlmann (Stanard 1985, Buhlmann 1983), ``generalised=False``::

        ELR = sum_{j in S} T_j C_j / sum_{j in S} P_j q_j,    q_j = 1 / LDF_j

    -- trended reported losses over used-up on-level exposure, summed over the selected years
    ``S`` (``selected``: one flag per position; ``None`` selects every position). Generalised
    Cape Cod (Gluck 1997), ``generalised=True``, is specific to the target year
    ``i = year_index``::

        ELR_i = sum_{j in S} w_ij T_j C_j / sum_{j in S} w_ij P_j q_j,
        w_ij = exp(-decay_factor |t_i - t_j|)

    with ``t_j = years[j]`` (so a gap year is a real distance), or ``t_j = j`` when ``years``
    is None. The target year need not be in ``S`` itself: it gets ELR_i from the selected
    years, weighted by their distance from it. ``decay_factor = 0`` gives equal weights:
    every ``ELR_i`` is the standard ELR. As ``decay_factor`` grows, ``w_ij -> 0`` for
    ``j != i``, ``ELR_i -> T_i C_i / (P_i q_i)`` (year i's own chain-ladder loss ratio, when
    i is selected) and the Cape Cod ultimate tends to chain ladder.

    The losses and exposures are used exactly as given: a negative reported year (net
    recoveries) counts as it is, and an LDF below 1 is allowed (q > 1). Every position's LDF
    is checked, selected or not (a year left out of the sums can still be projected with
    the ELR). For data already trended to the projection level, pass trend factors of 1 (as
    ``BurnCostModel`` does).

    Args:
        trend_factors (List[float]): T_j, from each year's own cost level to the projection level.
        losses (List[float]): C_j, each year's reported loss at its own cost level.
        development_factors (List[float]): LDF_j, cumulative factors to ultimate (must be > 0).
        exposures (List[float]): P_j, each year's on-level exposure.
        decay_factor (float, optional): Generalised only; >= 0. Defaults to 0.0.
        generalised (bool, optional): Gluck's year-specific ELR. Defaults to False.
        year_index (int, optional): Generalised only (required): the target year's position.
        years (List[int], optional): Generalised only: each position's year, for the distances.
        selected (Sequence[bool], optional): Which positions the sums run over (None: all).

    Returns:
        float: The ELR -- expected loss per unit of on-level exposure, at the projection level.

    Raises:
        ValueError: The lists (``selected`` included) are empty or of different lengths; an
            LDF is not positive; the generalised ELR is asked for without ``year_index`` or
            with a negative decay factor; or the used-up exposure ``sum_{j in S} w P q`` is 0
            (no year selected, no exposure, or nothing reported), where the ELR is undefined.
    """
    n = len(losses)
    if n == 0 or not (len(trend_factors) == n == len(development_factors) == len(exposures)):
        raise ValueError(
            "Cape Cod needs one trend factor, loss, development factor and exposure per year"
        )
    in_elr = [True] * n if selected is None else [bool(s) for s in selected]
    if len(in_elr) != n:
        raise ValueError("Cape Cod needs one selection flag per year")
    reported = [_reported_fraction(ldf) for ldf in development_factors]
    weights = [1.0] * n
    if generalised:
        if year_index is None:
            raise ValueError("The generalised Cape Cod ELR is year-specific: pass year_index")
        if not decay_factor >= 0.0:
            raise ValueError(f"The decay factor must be >= 0; got {decay_factor!r}")
        position = list(years) if years is not None else list(range(n))
        if len(position) != n:
            raise ValueError("Generalised Cape Cod needs one year per loss")
        target = position[year_index]
        # exp(-decay * 0) is 1 for any decay (inf * 0 would be NaN).
        weights = [1.0 if t == target else exp(-decay_factor * abs(target - t))
                   for t in position]
    # Only the selected years enter the sums (skipped, not weighted by 0: 0 x inf is NaN).
    used_up = sum(w * p * q for w, p, q, s in zip(weights, exposures, reported, in_elr, strict=True)
                  if s)
    if used_up == 0.0:
        raise ValueError(
            "Cape Cod ELR is undefined: the used-up exposure sum(P x 1/LDF) over the selected "
            "years is 0 (no year selected, no exposure, or nothing reported)"
        )
    return sum(w * t * c for w, t, c, s in zip(weights, trend_factors, losses, in_elr, strict=True)
               if s) / used_up


def cape_cod_method(data: float, exposure: float, development_factor: float,
                    trend_factors: Optional[List[float]] = None,
                    losses: Optional[List[float]] = None,
                    development_factors: Optional[List[float]] = None,
                    exposures: Optional[List[float]] = None, *,
                    year_index: Optional[int] = None,
                    selected: Optional[Sequence[bool]] = None) -> float:
    """
    Apply the Cape Cod (Stanard-Buhlmann) method to project one year's ultimate claims:
    Bornhuetter-Ferguson with the Cape Cod ELR (:func:`cape_cod_prior_algo`) as a priori::

        IBNR_i = (ELR / T_i) x P_i x (1 - q_i),    ultimate_i = C_i + IBNR_i

    ``data``, ``exposure`` and ``development_factor`` are year i's ``C_i``, ``P_i`` and
    ``LDF_i``; the lists hold the years, and ``selected`` (None: all) those the ELR sums
    run over. Year i need not be selected: it is projected with the ELR all the same. With
    ``year_index`` (year i's position in the lists) the ELR is brought to year i's own cost
    level by ``T_i = trend_factors[year_index]`` and the ultimate is at that level; without
    it the ELR is used as it is (T_i = 1): ``data`` is taken to be at the projection level,
    as in ``BurnCostModel``, whose inputs are already trended. At the projection level the
    ultimates of the selected years add up to ``sum_{i in S} T_i ultimate_i = ELR x
    sum_{i in S} P_i``, so the burn-cost rate of the years in the ELR is the ELR.

    Args:
        data (float): The year's reported claim amount C_i (after the annual terms).
        exposure (float): The year's on-level exposure P_i.
        development_factor (float): The year's cumulative development factor LDF_i.
        trend_factors (List[float], optional): T_j for each year.
        losses (List[float], optional): C_j for each year.
        development_factors (List[float], optional): LDF_j for each year.
        exposures (List[float], optional): P_j for each year.
        year_index (int, optional): Year i's position in the lists (its own cost level).
        selected (Sequence[bool], optional): Which years the ELR sums run over (None: all).

    Returns:
        float: The projected ultimate claim amount.

    Raises:
        ValueError: If a list is missing or empty, or :func:`cape_cod_prior_algo` raises.
    """
    if not (trend_factors and losses and development_factors and exposures):
        raise ValueError(
            "Cape Cod method requires trend_factors, losses, development_factors, and exposures"
        )

    elr = cape_cod_prior_algo(trend_factors, losses, development_factors, exposures,
                              selected=selected)
    level = trend_factors[year_index] if year_index is not None else 1.0
    return bf_method(data, exposure, development_factor, a_priori=elr / level)


def generalised_cape_cod_method(data: float, exposure: float, development_factor: float,
                               trend_factors: Optional[List[float]] = None,
                               losses: Optional[List[float]] = None,
                               development_factors: Optional[List[float]] = None,
                               exposures: Optional[List[float]] = None,
                               decay_factor: float = 0.0, *,
                               year_index: Optional[int] = None,
                               years: Optional[List[int]] = None,
                               selected: Optional[Sequence[bool]] = None) -> float:
    """
    Apply the generalised Cape Cod method (Gluck 1997) to project one year's ultimate
    claims: :func:`cape_cod_method` with year i's own ELR_i, which weights each selected
    year j by ``exp(-decay_factor |t_i - t_j|)`` (:func:`cape_cod_prior_algo`,
    ``generalised=True``)::

        ultimate_i = C_i + (ELR_i / T_i) x P_i x (1 - q_i)

    ``decay_factor = 0`` is the standard Stanard-Buhlmann method; a large decay factor tends
    to chain ladder (``C_i x LDF_i``). Year i need not be selected (``selected``).

    Args:
        data (float): The year's reported claim amount C_i (after the annual terms).
        exposure (float): The year's on-level exposure P_i.
        development_factor (float): The year's cumulative development factor LDF_i.
        trend_factors (List[float], optional): T_j for each year.
        losses (List[float], optional): C_j for each year.
        development_factors (List[float], optional): LDF_j for each year.
        exposures (List[float], optional): P_j for each year.
        decay_factor (float, optional): Decay of the weights with distance (>= 0). Defaults to 0.0.
        year_index (int): Year i's position in the lists -- required (ELR_i is year-specific).
        years (List[int], optional): Each position's year, for the distances (else positions).
        selected (Sequence[bool], optional): Which years the ELR_i sums run over (None: all).

    Returns:
        float: The projected ultimate claim amount.

    Raises:
        ValueError: If a list is missing or empty, or :func:`cape_cod_prior_algo` raises
            (``year_index`` missing included).
    """
    if not (trend_factors and losses and development_factors and exposures):
        raise ValueError("Generalised Cape Cod method requires trend_factors, losses, "
                         "development_factors, and exposures")
    if year_index is None:
        raise ValueError("The generalised Cape Cod ELR is year-specific: pass year_index")

    elr = cape_cod_prior_algo(
        trend_factors, losses, development_factors, exposures,
        decay_factor=decay_factor, generalised=True, year_index=year_index, years=years,
        selected=selected,
    )
    return bf_method(data, exposure, development_factor,
                     a_priori=elr / trend_factors[year_index])


class ProjectionMethods(Enum):
    """
    Enumeration of available projection methods for burn cost calculations.
    """
    CHAINLADDER = auto()
    BF = auto()
    SIMPLE_CAPE_COD = auto()
    GENERALISED_CAPE_COD = auto()

projection_methods_fn: Dict[ProjectionMethods, Callable[..., float]] = {
    ProjectionMethods.CHAINLADDER: chainladder_method,
    ProjectionMethods.BF: bf_method,
    ProjectionMethods.SIMPLE_CAPE_COD: cape_cod_method,
    ProjectionMethods.GENERALISED_CAPE_COD: generalised_cape_cod_method
}

#: The projection methods whose ultimates use a Cape Cod ELR.
CAPE_COD_METHODS: FrozenSet[ProjectionMethods] = frozenset(
    {ProjectionMethods.SIMPLE_CAPE_COD, ProjectionMethods.GENERALISED_CAPE_COD}
)

# BurnCostModel's generalised Cape Cod decay: 0, so ELR_i is the standard ELR.
_DECAY_FACTOR = 0.0

NO_CAPE_COD_ELR_YEARS = (
    "Cape Cod ELR is undefined: select at least one year with exposure and reported losses "
    "for the Cape Cod ELR"
)


def _year_set(years: Optional[Iterable[int]]) -> Optional[FrozenSet[int]]:
    """A Cape Cod year selection as a set of ints (None: every year)."""
    return None if years is None else frozenset(int(year) for year in years)

class BurnCostModel:
    """
    BurnCostModel is a class that calculates burn costs for a reinsurance contract layer.

    It uses various projection methods to estimate ultimate claims and calculate burn costs
    based on historical claims and exposures data.

    Attributes:
        _modelling_years (List[int]): The years to be used in the modelling.
        _years_weighting (Dict[int, float]): Weighting factors for each modelling year.
        _projection_methods (Dict[int, ProjectionMethods]): Projection method to use for each modelling year.
        _development_pattern (Dict[int, float]): Development factors for each modelling year.
        _a_priori (Dict[int, float]): A priori expected loss ratios for each modelling year.
        _data (ExperienceModelData): The claims and exposures data for the reinsurance contract.
        _layer_id (Any): The identifier for the reinsurance contract layer.
        _cape_cod_years (Optional[FrozenSet[int]]): The years selected for the Cape Cod ELR
            (None: every year).
    """
    def __init__(self,
                model_data: ExperienceModelData,
                layer_id: Any,
                years_weighting: Optional[Dict[int, float]] = None,
                projection_methods: Optional[Dict[int, ProjectionMethods]] = None,
                development_pattern: Optional[Dict[int, float]] = None,
                a_priori_assumption: Optional[Dict[int, float]] = None,
                cape_cod_years: Optional[Iterable[int]] = None) -> None:
        """
        Initialize a BurnCostModel instance.

        Args:
            model_data (ExperienceModelData): The claims and exposures data for the reinsurance contract.
            layer_id (Any): The identifier for the reinsurance contract layer.
            years_weighting (Optional[Dict[int, float]], optional): Weighting factors for each modelling year.
                If None, equal weights of 1.0 will be used for all years. Defaults to None.
            projection_methods (Optional[Dict[int, ProjectionMethods]], optional): Projection method to use for each modelling year.
                If None, SIMPLE_CAPE_COD will be used for all years. Defaults to None.
            development_pattern (Optional[Dict[int, float]], optional): Development factors for each modelling year.
                If None, factors of 1.0 will be used for all years (no development). Defaults to None.
            a_priori_assumption (Optional[Dict[int, float]], optional): A priori expected loss ratios for each modelling year.
                If None, values of 0.0 will be used for all years (no a priori assumption). Defaults to None.
            cape_cod_years (Optional[Iterable[int]], optional): The years the Cape Cod ELR sums run
                over (of those with claims for the layer and a positive earned exposure; a year
                not in the data is ignored). Every Cape Cod year is still projected with the
                ELR, selected or not. If None, every such year is in the ELR. Defaults to None.
        """
        self._modelling_years = model_data.exposures.modelling_years
        self._years_weighting = years_weighting if years_weighting else {year: 1.0 for year in model_data.exposures.modelling_years}
        self._projection_methods = projection_methods if projection_methods else {year: ProjectionMethods.SIMPLE_CAPE_COD for year in model_data.exposures.modelling_years}  # Default to simple cape cod method
        self._development_pattern = development_pattern if development_pattern else {year: 1.0 for year in model_data.exposures.modelling_years}  # Default to no development pattern
        self._a_priori = a_priori_assumption if a_priori_assumption else {year: 0.0 for year in model_data.exposures.modelling_years}  # Default to no a priori assumption
        self._data = model_data
        self._layer_id = layer_id
        self._cape_cod_years = _year_set(cape_cod_years)

    @property
    def modelling_years(self) -> List[int]:
        """
        Get the years to be used in the modelling.

        Returns:
            List[int]: The modelling years.
        """
        return self._modelling_years

    @modelling_years.setter
    def modelling_years(self, years: List[int]) -> None:
        """
        Set the years to be used in the modelling.

        Args:
            years (List[int]): The new modelling years.
        """
        self._modelling_years = years

    @property
    def years_weighting(self) -> Dict[int, float]:
        """
        Get the weighting factors for each modelling year.

        Returns:
            Dict[int, float]: Mapping of modelling year to weighting factor.
        """
        return self._years_weighting

    @years_weighting.setter
    def years_weighting(self, weighting: Dict[int, float]) -> None:
        """
        Set the weighting factors for each modelling year.

        Args:
            weighting (Dict[int, float]): Mapping of modelling year to weighting factor.
        """
        self._years_weighting = weighting

    @property
    def projection_methods(self) -> Dict[int, ProjectionMethods]:
        """
        Get the projection method to use for each modelling year.

        Returns:
            Dict[int, ProjectionMethods]: Mapping of modelling year to projection method.
        """
        return self._projection_methods

    @projection_methods.setter
    def projection_methods(self, methods: Dict[int, ProjectionMethods]) -> None:
        """
        Set the projection method to use for each modelling year.

        Args:
            methods (Dict[int, ProjectionMethods]): Mapping of modelling year to projection method.
        """
        self._projection_methods = methods

    @property
    def development_pattern(self) -> Dict[int, float]:
        """
        Get the development factors for each modelling year.

        Returns:
            Dict[int, float]: Mapping of modelling year to development factor.
        """
        return self._development_pattern

    @development_pattern.setter
    def development_pattern(self, pattern: Dict[int, float]) -> None:
        """
        Set the development factors for each modelling year.

        Args:
            pattern (Dict[int, float]): Mapping of modelling year to development factor.
        """
        self._development_pattern = pattern

    @property
    def data(self) -> ExperienceModelData:
        """
        Get the claims and exposures data for the reinsurance contract.

        Returns:
            ExperienceModelData: The claims and exposures data.
        """
        return self._data

    @data.setter
    def data(self, model_data: ExperienceModelData) -> None:
        """
        Set the claims and exposures data for the reinsurance contract.

        Args:
            model_data (ExperienceModelData): The new claims and exposures data.
        """
        self._data = model_data

    @property
    def layer_id(self) -> Any:
        """
        Get the identifier for the reinsurance contract layer.

        Returns:
            Any: The layer identifier.
        """
        return self._layer_id

    @layer_id.setter
    def layer_id(self, lid: Any) -> None:
        """
        Set the identifier for the reinsurance contract layer.

        Args:
            lid (Any): The new layer identifier.
        """
        self._layer_id = lid

    @property
    def a_priori(self) -> Dict[int, float]:
        """
        Get the a priori expected loss ratios for each modelling year.

        Returns:
            Dict[int, float]: Mapping of modelling year to a priori expected loss ratio.
        """
        return self._a_priori

    @a_priori.setter
    def a_priori(self, prior: Dict[int, float]) -> None:
        """
        Set the a priori expected loss ratios for each modelling year.

        Args:
            prior (Dict[int, float]): Mapping of modelling year to a priori expected loss ratio.
        """
        self._a_priori = prior

    @property
    def cape_cod_years(self) -> Optional[List[int]]:
        """
        Get the years selected for the Cape Cod ELR.

        Returns:
            Optional[List[int]]: The selected years, sorted; None when every year is selected.
        """
        return None if self._cape_cod_years is None else sorted(self._cape_cod_years)

    @cape_cod_years.setter
    def cape_cod_years(self, years: Optional[List[int]]) -> None:
        """
        Set the years selected for the Cape Cod ELR.

        Args:
            years (Optional[List[int]]): The years the ELR sums run over; None for every year.
        """
        self._cape_cod_years = _year_set(years)

    def _layer(self) -> Optional[RILayer]:
        """The contract layer ``layer_id`` names, or ``None`` when the data has no contract
        (a duck-typed view) or no such layer: then no annual terms are applied."""
        contract: Optional[RIContract] = getattr(self._data, "ri_contract", None)
        if contract is None:
            return None
        for layer in contract.layers:
            if layer.layer_id == self._layer_id:
                return layer
        return None

    def reported_layer_losses(self) -> Dict[int, float]:
        """Each modelling year's reported (undeveloped) loss to the layer **after** the
        layer's annual terms: the input to development and projection.

        The year's reported total is the sum of the per-claim ceded ``latest_incurred``
        (:attr:`ExperienceModelData.aggregate_subject_contract_claims`) -- or, for an
        AGGREGATE_STOP_LOSS layer, the year's ground-up ``latest_incurred``
        (:attr:`ExperienceModelData.aggregate_ground_up_claims`) -- and the annual terms
        (aggregate deductible, capacity, stop loss: spec section 4.2 steps 2-4) are applied
        to it with :func:`~pyre.models.Experience.experience_preparer.annual_ceded_amounts`,
        exactly as :func:`~pyre.models.Experience.experience_preparer.summarize_by_layer_year`
        applies them to ``ceded_incurred``. Years without claims for the layer are absent.

        A layer whose annual terms do nothing (not a stop loss, no aggregate deductible,
        unlimited capacity: aggregate limit 0 and no reinstatements that count) -- or no
        layer at all -- returns the per-occurrence sums untouched, a negative year total
        (net recoveries) included, exactly as the burn cost read them before the terms.

        Returns:
            Dict[int, float]: Mapping of modelling year to the post-terms reported loss.
        """
        all_claims = self._data.aggregate_subject_contract_claims
        if self._layer_id not in all_claims:
            return {}
        layer = self._layer()
        if not _has_annual_terms(layer):
            # No-op terms: the per-occurrence sums exactly as before the terms existed --
            # ``annual_ceded`` would floor a negative year total (recoveries) at 0.
            return {
                year: values.get("latest_incurred", 0.0)
                for year, values in all_claims[self._layer_id].items()
            }
        ground_up: Dict[int, Dict[str, Any]] = (
            self._data.aggregate_ground_up_claims if is_stop_loss(layer) else {}
        )
        return {
            year: annual_ceded_amounts(layer, values, ground_up.get(year, {}))[1]
            for year, values in all_claims[self._layer_id].items()
        }

    def _method(self, year: int) -> ProjectionMethods:
        return self._projection_methods.get(year, ProjectionMethods.SIMPLE_CAPE_COD)

    def _burn_cost_years(self, reported: Dict[int, float],
                         aggregate_exposures: Dict[int, Dict[str, float]]) -> List[int]:
        return [
            year for year in self._modelling_years
            if year in reported and year in aggregate_exposures
            and aggregate_exposures[year].get("earned", 0.0) != 0.0
        ]

    def burn_cost_years(self) -> List[int]:
        """
        The modelling years :meth:`calculate_burn_cost` gives a burn cost: those with claims
        for the layer and a non-zero earned exposure, in modelling-year order.

        Returns:
            List[int]: The years.
        """
        return self._burn_cost_years(self.reported_layer_losses(), self._data.aggregate_exposures)

    def _cape_cod_inputs(
        self, reported: Dict[int, float], aggregate_exposures: Dict[int, Dict[str, float]]
    ) -> Tuple[List[int], List[float], List[float], List[float], List[bool]]:
        """The years the Cape Cod ELR can use -- claims for the layer and a positive earned
        exposure, in modelling-year order -- with their post-terms losses C_j, development
        factors LDF_j, earned exposures P_j, and whether each is selected (``cape_cod_years``)."""
        eligible = [
            year for year in self._modelling_years
            if year in reported and aggregate_exposures.get(year, {}).get("earned", 0.0) > 0.0
        ]
        selected = [self._cape_cod_years is None or year in self._cape_cod_years
                    for year in eligible]
        return (
            eligible,
            [reported[year] for year in eligible],
            [self._development_pattern.get(year, 1.0) for year in eligible],
            [aggregate_exposures[year]["earned"] for year in eligible],
            selected,
        )

    def cape_cod_elr_years(self) -> List[int]:
        """
        The years the Cape Cod ELR sums run over, in modelling-year order: the selected years
        (:attr:`cape_cod_years`; every year when None) that have claims for the layer and a
        positive earned exposure.

        Returns:
            List[int]: The years.
        """
        eligible, *_, selected = self._cape_cod_inputs(
            self.reported_layer_losses(), self._data.aggregate_exposures
        )
        return [year for year, chosen in zip(eligible, selected, strict=True) if chosen]

    def cape_cod_elr(self) -> float:
        """
        The Stanard-Buhlmann ELR over :meth:`cape_cod_elr_years`,
        ``ELR = sum_S C_j / sum_S (P_j / LDF_j)`` (C_j post-terms, P_j earned, both at the
        projection level): the a priori every SIMPLE_CAPE_COD year is projected with.

        Returns:
            float: The ELR.

        Raises:
            ValueError: No selected year has exposure and reported losses (the used-up
                exposure ``sum_S P_j / LDF_j`` is 0), or a development factor is not positive.
        """
        eligible, losses, dev_factors, exposures, selected = self._cape_cod_inputs(
            self.reported_layer_losses(), self._data.aggregate_exposures
        )
        if not any(selected):
            raise ValueError(NO_CAPE_COD_ELR_YEARS)
        for factor in dev_factors:
            _reported_fraction(factor)  # a development factor that is not positive raises
        try:
            return cape_cod_prior_algo([1.0] * len(eligible), losses, dev_factors, exposures,
                                       selected=selected)
        except ValueError as exc:  # the selected years' used-up exposure is 0
            raise ValueError(NO_CAPE_COD_ELR_YEARS) from exc

    def cape_cod_elrs(self) -> Dict[int, float]:
        """
        The ELR each Cape Cod year's ultimate uses, by year: the ELR (:meth:`cape_cod_elr`)
        for a SIMPLE_CAPE_COD year, its own ELR_i for a GENERALISED_CAPE_COD year (decay 0
        here: the same ELR) -- years left out of :attr:`cape_cod_years` included, as they are
        projected with it too. Only years that get a burn cost; empty when none of them uses
        a Cape Cod method. A Cape Cod year that falls back to chain ladder (a development
        factor that is not positive, or a negative earned exposure) is absent.

        Returns:
            Dict[int, float]: Mapping of modelling year to its Cape Cod ELR.

        Raises:
            ValueError: The ELR is undefined: no selected year has exposure and reported
                losses (the used-up exposure ``sum_S P_j / LDF_j`` is 0).
        """
        reported = self.reported_layer_losses()
        aggregate_exposures = self._data.aggregate_exposures
        return self._cape_cod_elrs(self._burn_cost_years(reported, aggregate_exposures),
                                   reported, aggregate_exposures)

    def _cape_cod_elrs(self, years: List[int], reported: Dict[int, float],
                       aggregate_exposures: Dict[int, Dict[str, float]]) -> Dict[int, float]:
        eligible, losses, dev_factors, exposures, selected = self._cape_cod_inputs(
            reported, aggregate_exposures
        )
        index = {year: i for i, year in enumerate(eligible)}
        # A Cape Cod year with a negative earned exposure is not among the ELR's years at
        # all: it falls back to chain ladder, as it always did.
        targets = [year for year in years
                   if year in index and self._method(year) in CAPE_COD_METHODS]
        if not targets:
            return {}
        if not all(factor > 0.0 for factor in dev_factors):  # also rejects NaN
            # q = 1 / LDF is undefined: every Cape Cod year falls back to chain ladder, as
            # it always did (whether or not that year is selected).
            return {}
        if not any(selected):
            raise ValueError(NO_CAPE_COD_ELR_YEARS)
        # The losses and exposures are ExperienceModelData's trended aggregates -- already at
        # the projection cost level (Trending applied the claim and exposure trends once) --
        # so the trend factor is 1 for every year and each ultimate is at that level.
        trend_factors = [1.0] * len(eligible)
        elrs: Dict[int, float] = {}
        for year in targets:
            try:
                elrs[year] = cape_cod_prior_algo(
                    trend_factors, losses, dev_factors, exposures, _DECAY_FACTOR,
                    generalised=self._method(year) == ProjectionMethods.GENERALISED_CAPE_COD,
                    year_index=index[year], years=eligible, selected=selected,
                )
            except ValueError as exc:  # the selected years' used-up exposure is 0
                raise ValueError(NO_CAPE_COD_ELR_YEARS) from exc
        return elrs

    def calculate_burn_cost(self) -> Dict[int, float]:
        """
        Calculate the burn cost for each modelling year.

        For each modelling year with claims and a non-zero earned exposure
        (:meth:`burn_cost_years`):

        1. the year's reported layer loss, with the layer's annual terms applied
           (:meth:`reported_layer_losses`: aggregate deductible, capacity -- the aggregate
           limit, bounded by ``occurrence_limit * (1 + number_of_reinstatements)`` for an
           XoL layer with reinstatements -- and, for a stop loss, the year's ground-up
           total);
        2. development / projection of that post-terms amount with the year's projection
           method (chain ladder, BF, Cape Cod; the Cape Cod prior is built from the
           post-terms amounts too);
        3. burn cost = projected ultimate / earned exposure.

        Cape Cod (Stanard-Buhlmann, :func:`cape_cod_method`): one ELR,
        ``ELR = sum_S C_j / sum_S (P_j / LDF_j)`` over the years ``S`` of
        :meth:`cape_cod_elr_years` -- the selected years (:attr:`cape_cod_years`, every year
        when None) with claims and a positive earned exposure (C_j post-terms, P_j earned;
        both already trended to the projection level by :class:`ExperienceModelData`, so
        T_j = 1) -- and ``ultimate_i = C_i + ELR x P_i x (1 - 1/LDF_i)`` for **every** Cape
        Cod year, selected or not. The selected years' ultimates add up to
        ``ELR x sum_S P_i``. The generalised method uses year i's own ELR_i over ``S`` (decay
        0 here: the same ELR). The ELRs are :meth:`cape_cod_elrs`.

        The terms are applied **before** development, so a developed year can exceed the
        aggregate limit (or capacity): that is the chosen convention. Default terms (no
        aggregate deductible, aggregate limit 0, no reinstatements) leave the per-occurrence
        sums -- and so every burn cost -- exactly as before, a negative year total included
        (``summarize_by_layer_year`` floors that at 0; active terms floor it here too).

        Returns:
            Dict[int, float]: Mapping of modelling year to calculated burn cost.

        Raises:
            ValueError: A year uses a Cape Cod method and the selection leaves its ELR
                undefined (no selected year with exposure and reported losses).
        """
        burn_costs: Dict[int, float] = {}
        # Read each aggregate once: they are cached on the model data, but even a cache
        # lookup per year (and per year again inside the Cape Cod prior) is wasted work.
        reported = self.reported_layer_losses()
        if not reported:
            return burn_costs
        aggregate_exposures = self._data.aggregate_exposures
        years = self._burn_cost_years(reported, aggregate_exposures)
        # The Cape Cod ELR (or each generalised year's ELR_i) once, up front, from the
        # selected years; a selection that leaves it undefined raises here.
        elrs = self._cape_cod_elrs(years, reported, aggregate_exposures)

        for year in years:
            # The year's reported layer loss after the annual terms (step 1)
            latest_incurred = reported[year]
            earned_exposure = aggregate_exposures[year].get("earned", 0.0)

            # Get the projection method, development factor, and a priori for the year
            method = self._method(year)
            dev_factor = self._development_pattern.get(year, 1.0)
            a_priori_value = self._a_priori.get(year, 0.0)

            # Apply the projection method (an unknown method falls back to chain ladder below)
            try:
                if method in CAPE_COD_METHODS:
                    if year not in elrs:  # no ELR for the year: chain ladder (below)
                        raise ValueError(f"no Cape Cod ELR for {year}")
                    # cape_cod_method / generalised_cape_cod_method with T_i = 1: BF with
                    # the year's ELR as the a priori.
                    ultimate_claims = bf_method(latest_incurred, earned_exposure, dev_factor,
                                                elrs[year])
                else:
                    projection_fn = projection_methods_fn[method]
                    if method == ProjectionMethods.CHAINLADDER:
                        ultimate_claims = projection_fn(latest_incurred, dev_factor)
                    else:  # BF
                        ultimate_claims = projection_fn(
                            latest_incurred, earned_exposure, dev_factor, a_priori_value
                        )

                # Calculate burn cost as ultimate claims divided by earned exposure
                burn_costs[year] = ultimate_claims / earned_exposure if earned_exposure > 0 else 0.0

            except Exception:
                # If there's an error, use the chainladder method as fallback
                ultimate_claims = chainladder_method(latest_incurred, dev_factor)
                burn_costs[year] = ultimate_claims / earned_exposure if earned_exposure > 0 else 0.0

        return burn_costs
