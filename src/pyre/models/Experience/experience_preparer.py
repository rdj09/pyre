from typing import Any, Callable, Dict, Hashable, List, Mapping, Optional, Tuple, TypeVar

from ...claims.claims import Claim, ClaimDevelopmentHistory, Claims
from ...exposures.exposures import Exposures
from ...models.trending import Trending
from ...treaty.contracts import RIContract, RILayer

_T = TypeVar("_T")

_CLAIM_DERIVED = (
    "trended_claims",
    "subject_contract_claims",
    "aggregate_subject_contract_claims",
    "aggregate_ground_up_claims",
)
_EXPOSURE_DERIVED = ("trended_exposures", "aggregate_exposures")
_CONTRACT_DERIVED = ("subject_contract_claims", "aggregate_subject_contract_claims")


def _aggregate_by_year(claims: Claims) -> Dict[int, Dict[str, Any]]:
    """Latest paid/incurred (capped) summed by modelling year, with claim counts by status."""
    year_agg: Dict[int, Dict[str, Any]] = {}
    for claim in claims.claims:
        year = claim.claims_meta_data.modelling_year
        status = getattr(claim.claims_meta_data, "status", "Unknown")
        capped = claim.capped_claim_development_history
        latest_paid = capped.latest_paid
        latest_incurred = capped.latest_incurred

        if year not in year_agg:
            year_agg[year] = {
                "latest_paid": 0.0,
                "latest_incurred": 0.0,
                "claim_counts": {},
                "total_count": 0
            }
        entry = year_agg[year]
        entry["latest_paid"] += latest_paid
        entry["latest_incurred"] += latest_incurred

        counts: Dict[Any, int] = entry["claim_counts"]
        counts[status] = counts.get(status, 0) + 1
        entry["total_count"] += 1
    return year_agg


class ExperienceModelData:
    """
    ExperienceModelData is a data class that holds the claims and exposures data for a reinsurance contract.
    It provides methods to trend claims and exposures, apply reinsurance contract layers, and aggregate results by modelling year and layer.

    Derived values (``trended_claims``, ``trended_exposures``, ``subject_contract_claims``,
    ``aggregate_subject_contract_claims``, ``aggregate_ground_up_claims`` and
    ``aggregate_exposures``) are computed once and cached, so treat them as read-only.
    Assigning ``claims``, ``exposures`` or ``ri_contract``, or calling
    ``update_trend_factors``, drops the values that depend on it; an in-place edit of a
    layer's occurrence terms (type, attachment, limit, cession, sum insured) is detected
    too. After editing claims, exposures or the ``Trending`` object in place, call
    :meth:`invalidate_cache`.

    Attributes:
        _claims (Claims): The claims data for the reinsurance contract.
        _exposures (Exposures): The exposures data for the reinsurance contract.
        _ri_contract (RIContract): The reinsurance contract with layers and metadata.
    """
    def __init__(self, claims: Claims, exposures: Exposures, ri_contract: RIContract,
                 exposure_trend_factors: Optional[Dict[int, float]] = None,
                 claim_trend_factors: Optional[Dict[int, float]] = None) -> None:
        """
        Initialize an ExperienceModelData instance.

        Args:
            claims (Claims): The claims data for the reinsurance contract.
            exposures (Exposures): The exposures data for the reinsurance contract.
            ri_contract (RIContract): The reinsurance contract with layers and metadata.
            exposure_trend_factors (Dict[int, float], optional): Mapping of year to annual trend factor for exposures.
                If None, default trend factors will be used.
            claim_trend_factors (Dict[int, float], optional): Mapping of year to annual trend factor for claims.
                If None, default trend factors will be used.
        """
        self._claims = claims
        self._exposures = exposures
        self._ri_contract = ri_contract
        self._cache: Dict[str, Tuple[Hashable, Any]] = {}

        # Initialize trending with provided or default trend factors
        base_year = self.ri_contract.contract_meta_data.inception_date.year
        default_trend_factors = {year: 1.0 for year in range(base_year - 10, base_year + 1)}

        # Use provided trend factors or default ones
        exposure_factors = exposure_trend_factors if exposure_trend_factors is not None else default_trend_factors
        claim_factors = claim_trend_factors if claim_trend_factors is not None else default_trend_factors

        self._trending = Trending(exposure_trend_factors=exposure_factors, claim_trend_factors=claim_factors, base_year=base_year)

    @property
    def claims(self) -> Claims:
        """
        Get the claims data for the reinsurance contract.

        Returns:
            Claims: The claims data.
        """
        return self._claims

    @claims.setter
    def claims(self, value: Claims) -> None:
        """
        Set the claims data for the reinsurance contract.

        Args:
            value (Claims): The new claims data.
        """
        self._claims = value
        self._invalidate(*_CLAIM_DERIVED)

    @property
    def exposures(self) -> Exposures:
        """
        Get the exposures data for the reinsurance contract.

        Returns:
            Exposures: The exposures data.
        """
        return self._exposures

    @exposures.setter
    def exposures(self, value: Exposures) -> None:
        """
        Set the exposures data for the reinsurance contract.

        Args:
            value (Exposures): The new exposures data.
        """
        self._exposures = value
        self._invalidate(*_EXPOSURE_DERIVED)

    @property
    def ri_contract(self) -> RIContract:
        """
        Get the reinsurance contract.

        Returns:
            RIContract: The reinsurance contract with layers and metadata.
        """
        return self._ri_contract

    @ri_contract.setter
    def ri_contract(self, value: RIContract) -> None:
        """
        Set the reinsurance contract.

        Args:
            value (RIContract): The new reinsurance contract.
        """
        self._ri_contract = value
        self._invalidate(*_CONTRACT_DERIVED)

    @property
    def trending(self) -> Trending:
        """
        Get the Trending instance used for trending claims and exposures.

        Returns:
            Trending: The Trending instance.
        """
        return self._trending

    def update_trend_factors(self, exposure_trend_factors: Optional[Dict[int, float]] = None,
                             claim_trend_factors: Optional[Dict[int, float]] = None,
                             base_year: Optional[int] = None) -> None:
        """
        Update the trend factors used for trending claims and exposures.

        Args:
            exposure_trend_factors (Dict[int, float], optional): New mapping of year to annual trend factor for exposures.
                If None, the existing exposure trend factors will be kept.
            claim_trend_factors (Dict[int, float], optional): New mapping of year to annual trend factor for claims.
                If None, the existing claim trend factors will be kept.
            base_year (int, optional): New base year to which all data will be trended.
                If None, the existing base year will be kept.
        """
        # Get current values if new ones are not provided
        if exposure_trend_factors is None:
            exposure_trend_factors = self._trending.exposure_trend_factors
        if claim_trend_factors is None:
            claim_trend_factors = self._trending.claim_trend_factors
        if base_year is None:
            base_year = self._trending.base_year

        # Create a new Trending instance with the updated values
        self._trending = Trending(
            exposure_trend_factors=exposure_trend_factors,
            claim_trend_factors=claim_trend_factors,
            base_year=base_year
        )
        self.invalidate_cache()

    # ---- cache -----------------------------------------------------------------------------

    def invalidate_cache(self) -> None:
        """Drop every cached derived value. Call it after editing claims, exposures or the
        ``Trending`` object in place (assigning a new value does it automatically)."""
        self._cache.clear()

    def _invalidate(self, *names: str) -> None:
        for name in names:
            self._cache.pop(name, None)

    def _cached(self, name: str, key: Hashable, compute: Callable[[], _T]) -> _T:
        """``compute()`` once per ``key``; a new key replaces the older value."""
        hit = self._cache.get(name)
        if hit is not None and hit[0] == key:
            cached: _T = hit[1]
            return cached
        value = compute()
        self._cache[name] = (key, value)
        return value

    def _layers_key(self) -> Tuple[Any, ...]:
        """The layer fields per-claim ceded amounts depend on, so an in-place layer edit
        recomputes the layer-dependent values."""
        return tuple(
            (layer.layer_id, layer.layer_type, layer.occurrence_attachment,
             layer.occurrence_limit, layer.cession, layer.sum_insured)
            for layer in self._ri_contract.layers
        )

    # ---- derived values --------------------------------------------------------------------

    @property
    def trended_claims(self) -> Claims:
        """
        Get the claims data trended to the contract inception year.

        Returns:
            Claims: The trended claims data.

        Note:
            This method uses the Trending instance initialized in __init__ with trend factors.
            The trend factors are a dictionary mapping years to annual trend factors (e.g., {2020: 1.02, 2021: 1.03, ...}).
            Computed once and cached (see the class docstring).
        """
        return self._cached(
            "trended_claims", None, lambda: self._trending.trend_claims(self.claims)
        )

    @property
    def subject_contract_claims(self) -> Dict[int, Claims]:
        """
        Returns a dictionary mapping layer IDs to Claims objects where each claim's cumulative_dev_paid
        and cumulative_dev_incurred have had the RI contract's loss_to_layer_fn applied for that layer.

        This property uses the trended_claims and ri_contract properties to calculate the ceded claims
        for each layer in the reinsurance contract. Per-occurrence terms only: the annual terms
        (aggregate deductible and limit, reinstatements, stop loss) are applied by
        :func:`summarize_by_layer_year`.

        Returns:
            Dict[int, Claims]: Dictionary mapping layer IDs to Claims objects with ceded values.
        """
        return self._cached(
            "subject_contract_claims", self._layers_key(), self._compute_subject_contract_claims
        )

    def _compute_subject_contract_claims(self) -> Dict[int, Claims]:
        trended = self.trended_claims.claims
        ceded_claims_dict = {}
        for layer in self.ri_contract.layers:
            layer_ceded_claims = []
            for claim in trended:
                capped = claim.capped_claim_development_history
                new_dev_hist = ClaimDevelopmentHistory(
                    development_months=capped.development_months,
                    cumulative_dev_paid=layer.loss_to_layer_many(capped.cumulative_dev_paid),
                    cumulative_dev_incurred=layer.loss_to_layer_many(
                        capped.cumulative_dev_incurred
                    ),
                )
                new_claim = Claim(
                    claims_meta_data=claim.claims_meta_data,
                    claims_development_history=new_dev_hist,
                )
                layer_ceded_claims.append(new_claim)

            ceded_claims_dict[layer.layer_id] = Claims(layer_ceded_claims)

        return ceded_claims_dict # returns dictionary of Claims objects by layer id that can be used to create aggregate numbers

    @property
    def trended_exposures(self) -> Exposures:
        """
        Get the exposures data trended to the contract inception year.

        Returns:
            Exposures: The trended exposures data.

        Note:
            This method uses the Trending instance initialized in __init__ with trend factors.
            The trend factors are a dictionary mapping years to annual trend factors (e.g., {2020: 1.02, 2021: 1.03, ...}).
            Computed once and cached (see the class docstring).
        """
        return self._cached(
            "trended_exposures", None, lambda: self._trending.trend_exposures(self.exposures)
        )

    @property
    def aggregate_subject_contract_claims(self) -> Dict[int, Dict[int, Dict[str, Any]]]:
        """
        Aggregates the output of subject_contract_claims by modelling year and layer, and also returns claim counts by layer, modelling year, claim status, and total count.

        Returns:
            Dict[int, Dict[int, Dict[str, Any]]]: A nested dictionary with the following structure:
                {
                    layer_id: {
                        modelling_year: {
                            "latest_paid": float,
                            "latest_incurred": float,
                            "claim_counts": {
                                status: count,
                                ...
                            },
                            "total_count": int
                        }, ...
                    }, ...
                }
        """
        return self._cached(
            "aggregate_subject_contract_claims",
            self._layers_key(),
            lambda: {
                layer_id: _aggregate_by_year(claims_obj)
                for layer_id, claims_obj in self.subject_contract_claims.items()
            },
        )

    @property
    def aggregate_ground_up_claims(self) -> Dict[int, Dict[str, Any]]:
        """
        The trended (capped) claims before any layer, aggregated by modelling year in the
        shape of one layer of :attr:`aggregate_subject_contract_claims`: the annual
        ground-up totals an AGGREGATE_STOP_LOSS layer attaches to.

        Returns:
            Dict[int, Dict[str, Any]]: ``{modelling_year: {"latest_paid", "latest_incurred",
            "claim_counts", "total_count"}}``.
        """
        return self._cached(
            "aggregate_ground_up_claims", None, lambda: _aggregate_by_year(self.trended_claims)
        )

    @property
    def aggregate_exposures(self) -> Dict[int, Dict[str, float]]:
        """
        Aggregates the trended exposures by modelling year, summing the written and earned exposure values.

        This property uses the trended_exposures property to calculate the aggregate exposure values
        for each modelling year.

        Returns:
            Dict[int, Dict[str, float]]: A dictionary mapping modelling year to exposure values:
                {
                    modelling_year: {
                        "written": total_written,
                        "earned": total_earned
                    }, ...
                }
        """
        return self._cached("aggregate_exposures", None, self._compute_aggregate_exposures)

    def _compute_aggregate_exposures(self) -> Dict[int, Dict[str, float]]:
        exposures_by_year: Dict[int, Dict[str, float]] = {}

        for exposure in self.trended_exposures:
            year = exposure.modelling_year

            # This aggregates historical (already-completed) exposure periods for a
            # burn-cost analysis, so each exposure is treated as fully earned by the
            # end of its own period -- not relative to this contract's inception
            # date, which has no relationship to a given exposure's own period and
            # could predate or postdate it entirely.
            analysis_date = exposure.exposure_meta.exposure_period_end

            # Calculate written and earned values using Exposure methods
            written_val = exposure.written_exposure_value(analysis_date)
            earned_val = exposure.earned_exposure_value(analysis_date)

            if year not in exposures_by_year:
                exposures_by_year[year] = {"written": 0.0, "earned": 0.0}

            exposures_by_year[year]["written"] += written_val
            exposures_by_year[year]["earned"] += earned_val

        return exposures_by_year


def is_stop_loss(layer: Optional[RILayer]) -> bool:
    """Whether ``layer`` is an AGGREGATE_STOP_LOSS, whose annual terms attach to the year's
    ground-up total (:attr:`ExperienceModelData.aggregate_ground_up_claims`)."""
    return layer is not None and layer.layer_type.name == "AGGREGATE_STOP_LOSS"


def annual_ceded_amounts(layer: Optional[RILayer], values: Mapping[str, Any],
                         ground_up: Mapping[str, Any]) -> Tuple[float, float]:
    """``(ceded_paid, ceded_incurred)`` of one (layer, modelling year) after the layer's
    annual terms (spec section 4.2 steps 2-4), each applied separately with
    :meth:`RILayer.annual_ceded`: ``min(max(base - aggregate_attachment, 0),
    aggregate_capacity)``.

    ``values`` is the year's entry of :attr:`ExperienceModelData.aggregate_subject_contract_claims`
    (``base`` = the sum of the per-claim ceded amounts) and ``ground_up`` the year's entry of
    :attr:`ExperienceModelData.aggregate_ground_up_claims` (``base`` for an AGGREGATE_STOP_LOSS;
    unused, and may be empty, for every other type). ``layer=None`` applies no terms. Default
    terms (no aggregate deductible, limit 0, no reinstatements) return non-negative sums
    unchanged.
    """
    paid = values.get("latest_paid", 0.0)
    incurred = values.get("latest_incurred", 0.0)
    if layer is None:
        return paid, incurred
    return (
        layer.annual_ceded(paid, ground_up.get("latest_paid", 0.0)),
        layer.annual_ceded(incurred, ground_up.get("latest_incurred", 0.0)),
    )


def summarize_by_layer_year(model_data: ExperienceModelData) -> List[Dict[str, Any]]:
    """One row per (layer_id, modelling_year) from model_data's aggregated claims/exposures.

    Keys: layer_id, layer_name, modelling_year, ceded_paid, ceded_incurred,
    claim_count, earned_premium, loss_ratio (None when earned_premium is 0,
    to avoid ZeroDivisionError and avoid a silently-wrong 0.0/inf value).
    Rows are sorted by (layer_id, modelling_year), matching the order the
    Panel app's results table and write_experience_rating_results both
    present -- not the dict-insertion order aggregate_subject_contract_claims
    happens to iterate in.

    ``ceded_paid`` and ``ceded_incurred`` carry each layer's annual terms, applied
    separately to each per (layer, modelling year) with :meth:`RILayer.annual_ceded`:
    ``min(max(R - aggregate_attachment, 0), aggregate_capacity)`` where ``R`` is the sum
    of the year's per-claim ceded amounts -- or, for AGGREGATE_STOP_LOSS, the year's
    ground-up total (:attr:`ExperienceModelData.aggregate_ground_up_claims`). Default
    terms (no aggregate deductible, limit 0 and no reinstatements = unlimited) leave the
    sums unchanged.
    """
    layers = {layer.layer_id: layer for layer in model_data.ri_contract.layers}
    aggregate_claims = model_data.aggregate_subject_contract_claims
    aggregate_exposures = model_data.aggregate_exposures
    ground_up: Dict[int, Dict[str, Any]] = {}
    if any(is_stop_loss(layer) for layer in layers.values()):
        ground_up = model_data.aggregate_ground_up_claims

    rows: List[Dict[str, Any]] = []
    for layer_id, year_agg in aggregate_claims.items():
        layer = layers.get(layer_id)
        for modelling_year, values in year_agg.items():
            ceded_paid, ceded_incurred = annual_ceded_amounts(
                layer, values, ground_up.get(modelling_year, {})
            )
            earned_premium = aggregate_exposures.get(modelling_year, {}).get("earned", 0.0)
            loss_ratio = (ceded_incurred / earned_premium) if earned_premium else None
            rows.append(
                {
                    "layer_id": layer_id,
                    "layer_name": layer.layer_name if layer is not None else str(layer_id),
                    "modelling_year": modelling_year,
                    "ceded_paid": ceded_paid,
                    "ceded_incurred": ceded_incurred,
                    "claim_count": values["total_count"],
                    "earned_premium": earned_premium,
                    "loss_ratio": loss_ratio,
                }
            )
    rows.sort(key=lambda row: (row["layer_id"], row["modelling_year"]))
    return rows


def summarize_exposures_by_year(model_data: ExperienceModelData) -> List[Dict[str, Any]]:
    """One row per modelling_year. Keys: modelling_year, written, earned."""
    aggregate_exposures = model_data.aggregate_exposures
    return [
        {"modelling_year": year, "written": values["written"], "earned": values["earned"]}
        for year, values in sorted(aggregate_exposures.items())
    ]
