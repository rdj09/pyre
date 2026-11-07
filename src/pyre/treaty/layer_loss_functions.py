from .._core import (
    franchise_calculation,
    qs_calculation,
    surplus_share_calculation,
    xol_calculation,
)
from ..treaty.contract_types import ContractType

__all__ = [
    "xol_calculation",
    "qs_calculation",
    "franchise_calculation",
    "surplus_share_calculation",
    "layer_loss_calculation",
]

layer_loss_calculation = {
    ContractType.QUOTA_SHARE: qs_calculation,
    ContractType.FRANCHISE_DEDUCTIBLE: franchise_calculation,
    ContractType.EXCESS_OF_LOSS: xol_calculation,
    ContractType.AGGREGATE_STOP_LOSS: xol_calculation,
    ContractType.SURPLUS_SHARE: surplus_share_calculation,
}
