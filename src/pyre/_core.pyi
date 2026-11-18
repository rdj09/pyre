"""Type stubs for ``pyre._core``, the Rust (PyO3) extension behind pyRE's public classes.

Subclassing: every class supports the standard Python idiom::

    class TaggedClaim(Claim):
        def __init__(self, meta, hist, *, tag):
            super().__init__(meta, hist)
            self.tag = tag

Construction happens in ``__new__``; ``__init__`` is a no-op accepting any arguments, so
``super().__init__(...)`` is optional. ``__new__`` ignores extra arguments only for Python
subclasses (the base classes still raise ``TypeError``). Extras must come after ALL of
the base's positional parameters, or be passed by keyword -- otherwise they fill the
base's optional positional slots (e.g. ``Triangle(data, extra)`` sets ``origin_years``).
"""

__version__: str

def xol_calculation(gross_amount: float, attachment: float, limit: float) -> float: ...
def qs_calculation(gross_amount: float, cession: float) -> float: ...
def franchise_calculation(gross_amount: float, attachment: float, limit: float) -> float: ...
def surplus_share_calculation(
    gross_amount: float, sum_insured: float, retained_line: float, surplus_limit: float
) -> float: ...
def _raise_pyre_exception(cls: str, message: str, id: Optional[str] = None) -> None:
    """Test hook: raise ``pyre.exceptions.<cls>(message, id)`` as the bindings do."""

from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from typing import Any, Optional, overload

from typing_extensions import Self

from .enums import ExposureBasis, ClaimTriggerBasis, ClaimYearType, ContractType, IndexationClauseType

class RILayer:
    layer_id: int
    layer_name: str
    layer_type: ContractType
    occurrence_attachment: float
    occurrence_limit: float
    aggregate_attachment: float
    aggregate_limit: float
    subject_lines_of_business: list[str]
    """Getter returns a copy; mutating it does not change the object. Assign a new value to change it."""
    subject_lob_exposure_amounts: list[float]
    """Getter returns a copy; mutating it does not change the object. Assign a new value to change it."""
    full_subject_premium: float
    written_line: float
    signed_line: float
    number_of_reinstatements: int
    reinstatement_cost: dict[int, float]
    """Getter returns a copy; mutating it does not change the object. Assign a new dict to change it."""
    cession: float
    inures_to_benefit_of: list[int]
    """Getter returns a copy; mutating it does not change the object. Assign a new value to change it."""
    interlocking_classes: list[str]
    """Getter returns a copy; mutating it does not change the object. Assign a new value to change it."""
    sum_insured: Optional[float]
    def __init__(
        self,
        layer_id: int,
        layer_name: str,
        layer_type: ContractType,
        occurrence_attachment: float,
        occurrence_limit: float,
        aggregate_attachment: float,
        aggregate_limit: float,
        subject_lines_of_business: list[str],
        subject_lob_exposure_amounts: list[float],
        full_subject_premium: float,
        written_line: float,
        signed_line: float,
        number_of_reinstatements: int,
        reinstatement_cost: dict[int, float],
        cession: float = 1.0,
        inures_to_benefit_of: Optional[list[int]] = None,
        interlocking_classes: Optional[list[str]] = None,
        sum_insured: Optional[float] = None,
    ) -> None: ...
    @property
    def written_line_premium(self) -> float: ...
    @property
    def signed_line_premium(self) -> float: ...
    def loss_to_layer_fn(self, gross_amount: float) -> float:
        """Per-occurrence loss to the layer. ``QUOTA_SHARE`` returns ``cession * gross``;
        ``AGGREGATE_STOP_LOSS`` applies the occurrence XoL formula here, but its annual
        terms (:meth:`annual_ceded`) use the ground-up sum instead."""
    def loss_to_layer_many(self, amounts: Sequence[float]) -> list[float]: ...
    @property
    def aggregate_capacity(self) -> float:
        """Annual capacity. For an ``EXCESS_OF_LOSS``/``FRANCHISE_DEDUCTIBLE`` layer with
        ``k > 0`` reinstatements: ``min(aggregate_limit, occurrence_limit * (1 + k))``, or
        ``occurrence_limit * (1 + k)`` when ``aggregate_limit`` is 0 -- the reinstatements
        bound the capacity even when the aggregate limit is larger. Otherwise (``k = 0``,
        or any other contract type, whose reinstatements are ignored): ``aggregate_limit``
        if > 0, else ``inf`` (legacy 0/0 = unlimited)."""
    def annual_ceded(self, recoveries_total: float, ground_up_total: float) -> float:
        """One year's ceded loss: ``min(max(base - aggregate_attachment, 0),
        aggregate_capacity)`` with ``base = ground_up_total`` for ``AGGREGATE_STOP_LOSS``
        (occurrence terms ignored) and ``recoveries_total`` (sum of
        :meth:`loss_to_layer_fn`) for every other type."""
    def reinstatement_premium_factor(self, annual_ceded: float) -> float:
        """Pro rata as to amount: ``sum_{j=1..k} rate_j * min(max(C - (j-1) L, 0), L) / L``
        with ``rate_j = reinstatement_cost[j]`` (missing -> 0), ``L = occurrence_limit``,
        ``C = annual_ceded``. ``0`` outside the XoL family or when ``L <= 0``."""
    @classmethod
    def field_names(cls) -> list[str]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class RIContractMetadata:
    contract_id: str
    contract_description: str
    cedent_name: str
    trigger_basis: ClaimTriggerBasis
    indexation_clause: IndexationClauseType
    indexation_margin: float
    inception_date: date
    expiration_date: date
    fx_rates: dict[str, float]
    """Getter returns a copy; mutating it does not change the object. Assign a new dict to change it."""
    def __init__(
        self,
        contract_id: str | int,
        contract_description: str,
        cedent_name: str,
        trigger_basis: ClaimTriggerBasis,
        indexation_clause: IndexationClauseType,
        indexation_margin: float,
        inception_date: date,
        expiration_date: date,
        fx_rates: dict[str, float],
    ) -> None: ...
    @property
    def claim_year_basis(self) -> ClaimYearType: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class RIContract:
    contract_meta_data: RIContractMetadata
    layers: list[RILayer]
    """Getter returns a new list (the layers themselves are live); assign a new list to change membership."""
    def __init__(
        self, contract_meta_data: RIContractMetadata, layers: Iterable[RILayer]
    ) -> None: ...
    @property
    def layer_ids(self) -> list[int]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class ClaimDevelopmentHistory:
    development_months: list[int]
    """Getter returns a copy; mutating it does not change the object. Assign a new list to change it."""
    cumulative_dev_paid: list[float]
    """Getter returns a copy; mutating it does not change the object. Assign a new list to change it."""
    cumulative_dev_incurred: list[float]
    """Getter returns a copy; mutating it does not change the object. Assign a new list to change it."""
    def __init__(
        self,
        development_months: Optional[list[int]] = None,
        cumulative_dev_paid: Optional[list[float]] = None,
        cumulative_dev_incurred: Optional[list[float]] = None,
    ) -> None: ...
    @property
    def cumulative_reserved_amount(self) -> list[float]: ...
    @property
    def latest_paid(self) -> float: ...
    @property
    def latest_incurred(self) -> float: ...
    @property
    def latest_reserved_amount(self) -> float: ...
    @property
    def latest_development_month(self) -> int: ...
    @staticmethod
    def incremental_dev(cumulative_dev: Sequence[float]) -> list[float]: ...
    @property
    def incremental_dev_incurred(self) -> list[float]: ...
    @property
    def incremental_dev_paid(self) -> list[float]: ...
    @property
    def mean_payment_duration(self) -> Optional[float]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class ClaimsMetaData:
    claim_id: str
    currency: str
    contract_limit: float
    contract_deductible: float
    claim_in_xs_of_deductible: bool
    claim_year_basis: ClaimYearType
    loss_date: date
    policy_inception_date: date
    report_date: date
    line_of_business: Optional[str]
    status: Optional[str]
    def __init__(
        self,
        claim_id: str | int,
        currency: str,
        contract_limit: float = 0.0,
        contract_deductible: float = 0.0,
        claim_in_xs_of_deductible: bool = False,
        claim_year_basis: ClaimYearType = ...,
        loss_date: Optional[date] = None,
        policy_inception_date: Optional[date] = None,
        report_date: Optional[date] = None,
        line_of_business: Optional[str] = None,
        status: Optional[str] = "Open",
    ) -> None: ...
    @property
    def modelling_year(self) -> int: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class Claim:
    """Metadata and history are held by reference (identity and live edits are preserved).
    Capped/uncapped histories are computed on first access from the current meta values and
    cached; later meta edits do not invalidate them."""

    def __init__(
        self, claims_meta_data: ClaimsMetaData, claims_development_history: ClaimDevelopmentHistory
    ) -> None: ...
    @property
    def claims_meta_data(self) -> ClaimsMetaData: ...
    @property
    def uncapped_claim_development_history(self) -> ClaimDevelopmentHistory: ...
    @property
    def capped_claim_development_history(self) -> ClaimDevelopmentHistory: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class Claims:
    @property
    def claims(self) -> list[Claim]:
        """Getter returns a new list of the same Claim objects; assign a new list to replace."""
    @claims.setter
    def claims(self, value: list[Claim]) -> None: ...
    def __init__(self, claims: list[Claim]) -> None: ...
    def append(self, claim: Claim) -> None: ...
    def __len__(self) -> int: ...
    def __iter__(self) -> Iterator[Claim]: ...
    @overload
    def __getitem__(self, index: int) -> Claim: ...
    @overload
    def __getitem__(self, index: slice) -> Self: ...
    @property
    def modelling_years(self) -> list[int]: ...
    @property
    def development_periods(self) -> list[list[int]]: ...
    @property
    def currencies(self) -> set[str]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class ExposureMetaData:
    exposure_id: str
    exposure_name: str
    exposure_period_start: date
    exposure_period_end: date
    currency: str
    aggregate: bool
    line_of_business: Optional[str]
    stacking_id: Optional[str]
    exposure_type: Optional[ExposureBasis]
    location: Optional[str]
    peril: Optional[str]
    occupancy: Optional[str]
    def __init__(
        self,
        exposure_id: str | int,
        exposure_name: str,
        exposure_period_start: date,
        exposure_period_end: date,
        currency: str,
        aggregate: bool = False,
        line_of_business: Optional[str] = None,
        stacking_id: Optional[str] = None,
        exposure_type: Optional[ExposureBasis] = ...,
        location: Optional[str] = None,
        peril: Optional[str] = None,
        occupancy: Optional[str] = None,
    ) -> None: ...
    @property
    def exposure_term_length_days(self) -> int: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class ExposureValues:
    exposure_value: float
    attachment_point: float
    limit: float
    def __init__(self, exposure_value: float, attachment_point: float, limit: float) -> None: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class Exposure:
    def __init__(self, exposure_meta: ExposureMetaData, exposure_values: ExposureValues) -> None: ...
    @property
    def exposure_meta(self) -> ExposureMetaData: ...
    @property
    def exposure_values(self) -> ExposureValues: ...
    @property
    def modelling_year(self) -> int: ...
    def _earned_pct(self, analysis_date: date) -> float: ...
    def earned_exposure_value(self, analysis_date: date) -> float: ...
    def written_exposure_value(self, analysis_date: date) -> float: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class Exposures:
    @property
    def exposures(self) -> list[Exposure]:
        """Getter returns a new list of the same Exposure objects; assign a new list to replace."""
    @exposures.setter
    def exposures(self, value: list[Exposure]) -> None: ...
    def __init__(self, exposures: list[Exposure]) -> None: ...
    def append(self, exposure: Exposure) -> None: ...
    def __len__(self) -> int: ...
    def __iter__(self) -> Iterator[Exposure]: ...
    @overload
    def __getitem__(self, index: int) -> Exposure: ...
    @overload
    def __getitem__(self, index: slice) -> Self: ...
    @property
    def modelling_years(self) -> list[int]: ...
    @property
    def currencies(self) -> set[str]: ...
    @property
    def exposure_ids(self) -> list[str]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

def linear_regression(x: Sequence[float], y: Sequence[float]) -> tuple[float, float]: ...
def exponential_fit(
    age_to_age_factors: Sequence[float], time_periods: Sequence[float]
) -> tuple[float, float]: ...
def power_fit(
    age_to_age_factors: Sequence[float], time_periods: Sequence[float]
) -> tuple[float, float]: ...
def weibull_fit(
    age_to_age_factors: Sequence[float], time_periods: Sequence[float]
) -> tuple[float, float]: ...
def inverse_power_fit(
    age_to_age_factors: Sequence[float],
    time_periods: Sequence[float],
    c_values: Sequence[float],
) -> tuple[float, float, float]: ...
def residuals_standardised(
    actual: Sequence[float], expected: Sequence[float], num_parameters: int
) -> list[float]: ...
def r_squared(actual: Sequence[float], expected: Sequence[float]) -> float: ...
def assess_error_assumptions(
    actual: Sequence[float], expected: Sequence[float], num_parameters: int
) -> dict[str, float]: ...

class Triangle:
    """Development triangle.

    Cells are stored as floats (int inputs come back as floats) and the dict passed to the
    constructor is copied, not aliased. ``triangle``, ``origin_years`` and ``dev_periods``
    return copies; assign a new value to persist a change.
    """

    triangle: dict[int, dict[int, float | None]]
    origin_years: list[int]
    dev_periods: list[int]
    def __init__(
        self,
        triangle: dict[int, dict[int, float | None]] | None = None,
        origin_years: list[int] | None = None,
        dev_periods: list[int] | None = None,
    ) -> None: ...
    def __getitem__(self, key: tuple[int, int]) -> float | None: ...
    def __setitem__(self, key: tuple[int, int], value: float | None) -> None: ...
    def get_value(self, origin_year: int, dev_period: int) -> float | None: ...
    def set_value(self, origin_year: int, dev_period: int, value: float | None) -> None: ...
    def get_latest_diagonal(self) -> dict[int, float]: ...
    def to_incremental(self) -> Triangle: ...
    def to_cumulative(self) -> Triangle: ...
    @classmethod
    def from_claims(cls, claims: Claims, value_type: str = "incurred") -> Self: ...
    def calculate_age_to_age_factors(self) -> dict[int, dict[int, float]]: ...
    def get_average_age_to_age_factors(self, method: str = "simple") -> dict[int, float]: ...
    def fit_curve(
        self, curve_type: Any, c_values: Sequence[float] | None = None
    ) -> tuple[dict[str, float], dict[str, float]]: ...
    def get_selected_development_pattern(
        self, curve_type: Any, tail_factor: float = 1.0, c_values: Sequence[float] | None = None
    ) -> dict[int, float]: ...
    def get_selected_development_pattern_by_origin_year(
        self, curve_type: Any, tail_factor: float = 1.0, c_values: Sequence[float] | None = None
    ) -> dict[int, float]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class IBNERPatternExtractor:
    """Extracts an IBNER-sensitive development pattern from a claims ``Triangle``.

    Approximates (does not reimplement) Schnieper (1991). ``triangle``, ``origin_years``,
    ``dev_periods`` and the ``_N_triangle`` / ``_D_triangle`` cell dicts are read-only snapshots
    taken at construction.
    """

    triangle: dict[int, dict[int, float | None]]
    origin_years: list[int]
    dev_periods: list[int]
    _N_triangle: dict[int, dict[int, float | None]]
    _D_triangle: dict[int, dict[int, float | None]]
    def __init__(self, triangle: Triangle) -> None: ...
    def _compute_N_and_D(self) -> None: ...
    def get_N_triangle(self) -> Triangle: ...
    def get_D_triangle(self) -> Triangle: ...
    def get_IBNER_pattern(self) -> dict[int, float]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class Trending:
    """Trends claims and exposures to a base year. Each factor is a cumulative index relative to
    ``base_year``. ``trend_factors`` is accepted and ignored. Dict getters return copies; assign
    a new dict to change them."""

    exposure_trend_factors: dict[int, float]
    claim_trend_factors: Optional[dict[int, float]]
    base_year: Optional[int]
    def __init__(
        self,
        exposure_trend_factors: dict[int, float],
        claim_trend_factors: Optional[dict[int, float]] = None,
        trend_factors: Optional[dict[int, float]] = None,
        base_year: Optional[int] = None,
    ) -> None: ...
    def _validate_inputs(self) -> None: ...
    def calculate_trend_factor(self, origin_year: int, for_claims: bool = False) -> float: ...
    def trend_exposures(self, exposures: Exposures) -> Exposures: ...
    def trend_claims(self, claims: Claims) -> Claims: ...
    def get_trend_factors(self) -> dict[str, Any]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

class GroundUpLosses:
    """Simulated ground-up losses in CSR layout: year ``i`` owns
    ``losses[year_offsets[i]:year_offsets[i + 1]]``. Immutable, picklable, comparable
    with ``==``. ``GroundUpLosses()`` has no years."""

    def __init__(
        self, year_offsets: Optional[Sequence[int]] = None, losses: Optional[Sequence[float]] = None
    ) -> None:
        """Raises ``ValueError`` unless offsets start at 0, never decrease and end at
        ``len(losses)``."""
    @property
    def n_years(self) -> int: ...
    @property
    def n_losses(self) -> int: ...
    @property
    def year_offsets(self) -> list[int]:
        """Copy of the ``n_years + 1`` offsets."""
    @property
    def losses(self) -> list[float]:
        """Copy of every ground-up loss, year after year."""
    def year(self, index: int) -> list[float]:
        """Losses of year ``index`` (negative counts from the end); ``IndexError`` if out of range."""
    def annual_totals(self) -> list[float]:
        """Annual ground-up sum per year."""
    @staticmethod
    def concat(parts: Sequence[GroundUpLosses]) -> GroundUpLosses:
        """The years of ``parts``, in order."""
    def to_dict(self) -> dict[str, Any]:
        """``{"n_years", "year_offsets", "losses"}`` (JSON-able)."""
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __len__(self) -> int: ...
    def __reduce__(self) -> tuple[Any, ...]: ...

def simulate_ground_up(
    freq: str,
    freq_params: dict[str, float],
    sev: str,
    sev_params: dict[str, float],
    n_years: int,
    seed: Optional[int] = None,
    chunk_size: Optional[int] = None,
) -> GroundUpLosses:
    """Simulate ``n_years`` years of ground-up losses (claim count, then severities).

    ``chunk_size=None``: one PCG64 stream seeded from ``seed`` -- the stream
    :func:`simulate_ceded_losses` uses. ``chunk_size=c``: chunk ``k`` of ``c`` years uses
    its own stream seeded with ``splitmix64(splitmix64(seed) ^ k)`` (nearby seeds share no
    chunk), so ``GroundUpLosses.concat`` of
    :func:`simulate_ground_up_chunk` for ``k = 0..m-1`` equals
    ``simulate_ground_up(.., m * c, seed, c)`` exactly and shorter runs are prefixes of
    longer ones. Negative seeds wrap to u64; ``None`` uses OS entropy. ``ValueError`` for
    ``chunk_size=0`` or invalid parameters. Releases the GIL."""

def simulate_ground_up_chunk(
    freq: str,
    freq_params: dict[str, float],
    sev: str,
    sev_params: dict[str, float],
    seed: int,
    chunk_index: int,
    chunk_size: int,
) -> GroundUpLosses:
    """Chunk ``chunk_index`` (``chunk_size`` years) of the chunked run seeded with ``seed``."""

def apply_layers(
    ground_up: GroundUpLosses, layers: Sequence[RILayer]
) -> dict[int, dict[str, list[float]]]:
    """Per layer (keyed by layer_id): ``{"ceded": [...], "reinstatement_premium_factor":
    [...]}``, one entry per year. Each year: per-occurrence recoveries
    (:meth:`RILayer.loss_to_layer_fn`) summed, then :meth:`RILayer.annual_ceded` and
    :meth:`RILayer.reinstatement_premium_factor`. Releases the GIL."""

def simulate_ceded_losses(
    freq: str,
    freq_params: dict[str, float],
    sev: str,
    sev_params: dict[str, float],
    layers: Sequence[RILayer],
    n_simulations: int,
    seed: Optional[int] = None,
) -> dict[int, list[float]]:
    """Simulated annual ceded loss per layer (keyed by layer_id): the ``"ceded"`` lists of
    ``apply_layers(simulate_ground_up(.., n_simulations, seed), layers)``, streamed a year at
    a time. For default annual terms these are the per-occurrence sums of before.

    ``freq`` is ``"POISSON"`` or ``"NEGATIVE_BINOMIAL"``; ``sev`` is ``"LOGNORMAL"`` or
    ``"PARETO"``. PCG64 seeded from ``seed`` (negative seeds wrap to u64); ``None`` uses OS
    entropy. Releases the GIL while sampling."""

def tail_measure(losses: Sequence[float], confidence: float, use_tvar: bool) -> float: ...

def mbbefd_curve_c(c: float, curve_position: float) -> float: ...
def mixed_exponential_curve(
    parameters_mus: Sequence[float],
    parameter_weights: Sequence[float],
    curve_position_value: float,
) -> float: ...
def riebesell_curve(
    attachment: float, limit: float | None, z_value: float, base_limit: float
) -> float: ...
def pareto_limited_severity(x: float, alpha: float, x_m: float) -> float: ...
def pareto_ilf(limit_1: float, limit_2: float, alpha: float, x_m: float) -> float: ...
def power_ilf(limit: float | None, basic_limit: float, power_parameter: float) -> float: ...
def exposure_layer_shares(
    curve: tuple[Any, ...],
    policy_attachment: float,
    policy_limit: float,
    layers: Sequence[tuple[float, float]],
) -> list[float]:
    """Share of each ``(occurrence_attachment, occurrence_limit)`` layer on one policy.

    ``curve`` is ``("MBBEFD", c)``, ``("MIXED_EXPONENTIAL", mus, weights)`` or
    ``("RIEBESELL", z_value, base_limit)``. Returns shares in layer order.
    """

def fit_lognormal(data: Sequence[float]) -> tuple[dict[str, float], float, float]:
    """Method-of-moments lognormal fit: ``({"mu", "sigma"}, log_likelihood, aic)``."""

def fit_pareto(data: Sequence[float]) -> tuple[dict[str, float], float, float]:
    """Single-parameter Pareto MLE: ``({"alpha", "x_m"}, log_likelihood, aic)``."""

def fit_poisson(data: Sequence[float]) -> tuple[dict[str, float], float, float]:
    """Poisson MLE: ``({"lambda"}, log_likelihood, aic)``."""

def fit_negative_binomial(data: Sequence[float]) -> tuple[dict[str, float], float, float]:
    """Method-of-moments negative binomial fit: ``({"r", "p"}, log_likelihood, aic)``.

    Raises ``ValueError`` unless the sample is overdispersed.
    """

def sample_variance(data: Sequence[float]) -> float:
    """Sample variance (n - 1 divisor); fewer than two points is ``0.0``."""

def process_variance(groups: Any) -> float:
    """Weighted within-group population variance of a ``{group: [values]}`` mapping."""

def vhm(groups: Any) -> float:
    """Variance of hypothetical means of a ``{group: [values]}`` mapping, floored at 0."""
