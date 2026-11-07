__version__: str

def xol_calculation(gross_amount: float, attachment: float, limit: float) -> float: ...
def qs_calculation(gross_amount: float, cession: float) -> float: ...
def franchise_calculation(gross_amount: float, attachment: float, limit: float) -> float: ...
def surplus_share_calculation(
    gross_amount: float, sum_insured: float, retained_line: float, surplus_limit: float
) -> float: ...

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
    def loss_to_layer_fn(self, gross_amount: float) -> float: ...
    def loss_to_layer_many(self, amounts: Sequence[float]) -> list[float]: ...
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
        claim_id: str,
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
        exposure_id: str,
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
