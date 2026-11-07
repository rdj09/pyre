__version__: str

def xol_calculation(gross_amount: float, attachment: float, limit: float) -> float: ...
def qs_calculation(gross_amount: float, cession: float) -> float: ...
def franchise_calculation(gross_amount: float, attachment: float, limit: float) -> float: ...
def surplus_share_calculation(
    gross_amount: float, sum_insured: float, retained_line: float, surplus_limit: float
) -> float: ...

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any, Optional, Self

from .enums import ClaimTriggerBasis, ClaimYearType, ContractType, IndexationClauseType

class RILayer:
    layer_id: int
    layer_name: str
    layer_type: ContractType
    occurrence_attachment: float
    occurrence_limit: float
    aggregate_attachment: float
    aggregate_limit: float
    subject_lines_of_business: list[str]
    subject_lob_exposure_amounts: list[float]
    full_subject_premium: float
    written_line: float
    signed_line: float
    number_of_reinstatements: int
    reinstatement_cost: dict[int, float]
    cession: float
    inures_to_benefit_of: list[int]
    interlocking_classes: list[str]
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
    def __init__(
        self, contract_meta_data: RIContractMetadata, layers: Iterable[RILayer]
    ) -> None: ...
    @property
    def layer_ids(self) -> list[int]: ...
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Self: ...
    def __reduce__(self) -> tuple[Any, ...]: ...
