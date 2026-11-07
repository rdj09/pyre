from .._core import RIContract, RIContractMetadata, RILayer
from ..enums import ClaimTriggerBasis, ClaimYearType, IndexationClauseType

__all__ = [
    "RILayer",
    "RIContractMetadata",
    "RIContract",
    "ClaimTriggerBasis",
    "IndexationClauseType",
    "claim_year_basis",
]

claim_year_basis = {
    ClaimTriggerBasis.RAD: ClaimYearType.UNDERWRITING_YEAR,
    ClaimTriggerBasis.CMB: ClaimYearType.REPORTED_YEAR,
    ClaimTriggerBasis.LOD: ClaimYearType.ACCIDENT_YEAR,
}
