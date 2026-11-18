from enum import Enum, auto
from math import exp, isinf
from typing import Any, Dict, List, Optional, Union, Callable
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

# Citation source: Lyons, G., Forster, W., Kedney, P., Warren, R., & Wilkinson, H. (n.d.). Claims Reserving Working Party Paper.
# https://www.actuaries.org.uk/documents/claims-reserving-working-party-paper
def cape_cod_method(data: float, exposure: float, development_factor: float,
                    trend_factors: Optional[List[float]] = None, losses: Optional[List[float]] = None,
                    development_factors: Optional[List[float]] = None,
                    exposures: Optional[List[float]] = None) -> float:
    """
    Apply the Cape Cod method to project ultimate claims.

    Args:
        data (float): The current claim amount.
        exposure (float): The exposure amount.
        development_factor (float): The development factor to apply.
        trend_factors (List[float], optional): List of trend factors for each year.
        losses (List[float], optional): List of losses for each year.
        development_factors (List[float], optional): List of development factors for each year.
        exposures (List[float], optional): List of exposures for each year.

    Returns:
        float: The projected ultimate claim amount.

    Raises:
        ValueError: If any of the required parameters for cape_cod_prior_algo are missing.
    """
    # If any of the required parameters for cape_cod_prior_algo are missing, raise an error
    if not (trend_factors and losses and development_factors and exposures):
        raise ValueError("Cape Cod method requires trend_factors, losses, development_factors, and exposures")

    cape_cod_prior = cape_cod_prior_algo(
        trend_factors=trend_factors,
        losses=losses,
        development_factors=development_factors,
        exposures=exposures,
        generalised=False
    )

    return bf_method(data, exposure, development_factor, a_priori=cape_cod_prior)

def generalised_cape_cod_method(data: float, exposure: float, development_factor: float,
                               trend_factors: Optional[List[float]] = None,
                               losses: Optional[List[float]] = None,
                               development_factors: Optional[List[float]] = None,
                               exposures: Optional[List[float]] = None,
                               decay_factor: float = 0.0) -> float:
    """
    Apply the Generalised Cape Cod method to project ultimate claims.

    Args:
        data (float): The current claim amount.
        exposure (float): The exposure amount.
        development_factor (float): The development factor to apply.
        trend_factors (List[float], optional): List of trend factors for each year.
        losses (List[float], optional): List of losses for each year.
        development_factors (List[float], optional): List of development factors for each year.
        exposures (List[float], optional): List of exposures for each year.
        decay_factor (float, optional): Decay factor for the generalised method. Defaults to 0.0.

    Returns:
        float: The projected ultimate claim amount.

    Raises:
        ValueError: If any of the required parameters for cape_cod_prior_algo are missing.
    """
    # If any of the required parameters for cape_cod_prior_algo are missing, raise an error
    if not (trend_factors and losses and development_factors and exposures):
        raise ValueError("Generalised Cape Cod method requires trend_factors, losses, development_factors, and exposures")

    generalised_cape_cod_prior = cape_cod_prior_algo(
        trend_factors=trend_factors,
        losses=losses,
        development_factors=development_factors,
        exposures=exposures,
        decay_factor=decay_factor,
        generalised=True
    )

    return bf_method(data, exposure, development_factor, a_priori=generalised_cape_cod_prior)


def cape_cod_prior_algo(trend_factors: List[float], losses: List[float], development_factors: List[float],
                        exposures: List[float], decay_factor: float = 0.0, generalised: bool = False) -> Union[
    Any, float]:
    """
    Calculate the a priori expected loss ratio using the Cape Cod algorithm.

    Args:
        trend_factors (List[float]): List of trend factors for each year.
        losses (List[float]): List of losses for each year.
        development_factors (List[float]): List of development factors for each year.
        exposures (List[float]): List of exposures for each year.
        decay_factor (float, optional): Decay factor for the generalised method. Defaults to 0.0.
        generalised (bool, optional): Whether to use the generalised method. Defaults to False.

    Returns:
        Union[Any, float]: The a priori expected loss ratio.
    """
    if generalised:
        # For the generalized method, we apply a decay factor to give different weights to different years
        weights = [exp(-decay_factor * i) for i in range(len(trend_factors))]

        # Calculate weighted pseudo claims and exposures
        psuedo_claims = sum(weights[i] * trend_factors[i] * losses[i] * (development_factors[i] / exposures[i])
                            for i in range(len(trend_factors)))
        psuedo_exposures = sum(weights[i] * exposures[i] / development_factors[i]
                               for i in range(len(exposures)))

        return psuedo_claims / psuedo_exposures
    else:
        # Standard Cape Cod method (already implemented)
        psuedo_claims = sum(trend_factors[i] * losses[i] * (development_factors[i] / exposures[i])
                            for i in range(len(trend_factors)))
        psuedo_exposures = sum(exposures[i] / development_factors[i]
                               for i in range(len(exposures)))
        return psuedo_claims / psuedo_exposures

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
    """
    def __init__(self,
                model_data: ExperienceModelData, 
                layer_id: Any, 
                years_weighting: Optional[Dict[int, float]] = None, 
                projection_methods: Optional[Dict[int, ProjectionMethods]] = None,
                development_pattern: Optional[Dict[int, float]] = None,
                a_priori_assumption: Optional[Dict[int, float]] = None) -> None:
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
        """
        self._modelling_years = model_data.exposures.modelling_years
        self._years_weighting = years_weighting if years_weighting else {year: 1.0 for year in model_data.exposures.modelling_years}
        self._projection_methods = projection_methods if projection_methods else {year: ProjectionMethods.SIMPLE_CAPE_COD for year in model_data.exposures.modelling_years}  # Default to simple cape cod method
        self._development_pattern = development_pattern if development_pattern else {year: 1.0 for year in model_data.exposures.modelling_years}  # Default to no development pattern
        self._a_priori = a_priori_assumption if a_priori_assumption else {year: 0.0 for year in model_data.exposures.modelling_years}  # Default to no a priori assumption
        self._data = model_data
        self._layer_id = layer_id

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

    def calculate_burn_cost(self) -> Dict[int, float]:
        """
        Calculate the burn cost for each modelling year.

        For each modelling year with claims and a non-zero earned exposure:

        1. the year's reported layer loss, with the layer's annual terms applied
           (:meth:`reported_layer_losses`: aggregate deductible, capacity -- the aggregate
           limit, bounded by ``occurrence_limit * (1 + number_of_reinstatements)`` for an
           XoL layer with reinstatements -- and, for a stop loss, the year's ground-up
           total);
        2. development / projection of that post-terms amount with the year's projection
           method (chain ladder, BF, Cape Cod; the Cape Cod prior is built from the
           post-terms amounts too);
        3. burn cost = projected ultimate / earned exposure.

        The terms are applied **before** development, so a developed year can exceed the
        aggregate limit (or capacity): that is the chosen convention. Default terms (no
        aggregate deductible, aggregate limit 0, no reinstatements) leave the per-occurrence
        sums -- and so every burn cost -- exactly as before, a negative year total included
        (``summarize_by_layer_year`` floors that at 0; active terms floor it here too).

        Returns:
            Dict[int, float]: Mapping of modelling year to calculated burn cost.
        """
        burn_costs: Dict[int, float] = {}
        # Read each aggregate once: they are cached on the model data, but even a cache
        # lookup per year (and per year again inside the Cape Cod prior) is wasted work.
        reported = self.reported_layer_losses()
        if not reported:
            return burn_costs
        aggregate_exposures = self._data.aggregate_exposures

        # The Cape Cod prior's inputs are the same for every year: collect them once.
        trend_factors: List[float] = []
        losses: List[float] = []
        dev_factors: List[float] = []
        exposures_list: List[float] = []
        for yr in self._modelling_years:
            if yr in reported and yr in aggregate_exposures:
                # Default trend factor, could be replaced with actual trend factors
                trend_factors.append(1.0)
                losses.append(reported[yr])
                dev_factors.append(self._development_pattern.get(yr, 1.0))
                exposures_list.append(aggregate_exposures[yr].get("earned", 0.0))
        decay_factor = 0.0  # Default decay factor, could be a parameter of the model

        for year in self._modelling_years:
            # Skip years that don't have data in the aggregate claims or exposures
            if year not in reported or year not in aggregate_exposures:
                continue

            # The year's reported layer loss after the annual terms (step 1)
            latest_incurred = reported[year]

            # Get the earned exposure value
            earned_exposure = aggregate_exposures[year].get("earned", 0.0)

            # Skip years with zero exposure to avoid division by zero
            if earned_exposure == 0.0:
                continue

            # Get the projection method, development factor, and a priori for the year
            method = self._projection_methods.get(year, ProjectionMethods.SIMPLE_CAPE_COD)
            dev_factor = self._development_pattern.get(year, 1.0)
            a_priori_value = self._a_priori.get(year, 0.0)

            # Apply the projection method (an unknown method falls back to chain ladder below)
            try:
                projection_fn = projection_methods_fn[method]
                if method == ProjectionMethods.CHAINLADDER:
                    ultimate_claims = projection_fn(latest_incurred, dev_factor)
                elif method == ProjectionMethods.SIMPLE_CAPE_COD:
                    ultimate_claims = projection_fn(
                        latest_incurred, earned_exposure, dev_factor,
                        trend_factors, losses, dev_factors, exposures_list
                    )
                elif method == ProjectionMethods.GENERALISED_CAPE_COD:
                    ultimate_claims = projection_fn(
                        latest_incurred, earned_exposure, dev_factor,
                        trend_factors, losses, dev_factors, exposures_list, decay_factor
                    )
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
