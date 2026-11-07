from typing import List, Set

from .._container import ItemContainer
from .._core import ClaimDevelopmentHistory, ClaimsMetaData
from ..enums import ClaimYearType  # noqa: F401  (re-exported for backwards compatibility)


class Claim:
    """Represents an insurance claim with associated metadata and development history.

    This class provides access to the claim's metadata, uncapped and capped development histories,
    and a string representation for easy inspection. The uncapped and capped development histories
    are calculated based on the contract deductible and limit specified in the claim's metadata.

    Attributes:
        _claims_meta_data (ClaimsMetaData): Metadata associated with the claim, such as claim ID, deductible, and limit.
        _claim_development_history (ClaimDevelopmentHistory): The development history of the claim, including paid and incurred amounts over time.
        _uncapped_claim_development_history (ClaimDevelopmentHistory): Cached uncapped development history.
        _capped_claim_development_history (ClaimDevelopmentHistory): Cached capped development history.

    Properties:
        claims_meta_data: Returns the claim's metadata.
        uncapped_claim_development_history: Returns the claim's development history after applying the deductible, but before applying the contract limit.
        capped_claim_development_history: Returns the claim's development history after applying both the deductible and the contract limit.

    Args:
        claims_meta_data (ClaimsMetaData): Metadata for the claim.
        claims_development_history (ClaimDevelopmentHistory): Development history for the claim.

    Example:
        >>> claim = Claim(meta_data, dev_history)
        >>> print(claim.capped_claim_development_history)
    """

    def __init__(
        self, claims_meta_data: ClaimsMetaData, claims_development_history: ClaimDevelopmentHistory
    ) -> None:
        self._claims_meta_data = claims_meta_data
        self._claim_development_history = claims_development_history
        self._uncapped_claim_development_history = None
        self._capped_claim_development_history = None

    @property
    def claims_meta_data(self):
        return self._claims_meta_data

    @property
    def uncapped_claim_development_history(self) -> ClaimDevelopmentHistory:
        if self._uncapped_claim_development_history is None:
            if self._claims_meta_data.claim_in_xs_of_deductible:
                uncapped_paid = self._claim_development_history.cumulative_dev_paid
                uncapped_incurred = self._claim_development_history.cumulative_dev_incurred
            else:
                uncapped_paid = [
                    max(paid - self._claims_meta_data.contract_deductible, 0.0)
                    for paid in self._claim_development_history.cumulative_dev_paid
                ]
                uncapped_incurred = [
                    max(incurred - self._claims_meta_data.contract_deductible, 0.0)
                    for incurred in self._claim_development_history.cumulative_dev_incurred
                ]
            self._uncapped_claim_development_history = ClaimDevelopmentHistory(
                self._claim_development_history.development_months, uncapped_paid, uncapped_incurred
            )
        return self._uncapped_claim_development_history

    @property
    def capped_claim_development_history(self) -> ClaimDevelopmentHistory:
        if self._capped_claim_development_history is None:
            capped_paid = [
                min(paid, self._claims_meta_data.contract_limit)
                for paid in self.uncapped_claim_development_history.cumulative_dev_paid
            ]
            capped_incurred = [
                min(incurred, self._claims_meta_data.contract_limit)
                for incurred in self.uncapped_claim_development_history.cumulative_dev_incurred
            ]
            self._capped_claim_development_history = ClaimDevelopmentHistory(
                self._claim_development_history.development_months, capped_paid, capped_incurred
            )
        return self._capped_claim_development_history

    def __repr__(self) -> str:
        return f"claim_id={self._claims_meta_data.claim_id},modelling_year={self._claims_meta_data.modelling_year},latest_incurred={self._claim_development_history.latest_incurred},latest_capped_incurred={self.capped_claim_development_history.latest_incurred}"


class Claims(ItemContainer["Claim"]):
    """A container class for managing a collection of Claim objects.

    This class provides convenient accessors and methods for working with a list of claims,
    including retrieving modelling years, development periods, and currencies represented in the claims.
    It also supports list-like behaviors such as indexing, slicing, appending, and iteration.

    Attributes:
        claims (list[Claim]): The list of Claim objects managed by this container.

    Properties:
        modelling_years (List): Sorted list of unique modelling years across all claims.
        development_periods (List): Sorted list of unique development periods (in months) across all claims.
        currencies (Set): Set of unique currencies represented in the claims.

    Methods:
        append(claim: Claim): Appends a Claim object to the collection.
        __getitem__(key): Supports indexing and slicing to access claims.
        __iter__(): Returns an iterator over the claims.
        __len__(): Returns the number of claims in the collection.
    """

    def __init__(self, claims: list["Claim"]) -> None:
        super().__init__()
        self._items = claims

    @property
    def claims(self) -> list["Claim"]:
        return self._items

    @claims.setter
    def claims(self, list_of_claim_classes: list["Claim"]) -> None:
        self._items = list_of_claim_classes

    @property
    def modelling_years(self) -> List:
        """
        Returns a list of modelling years for all claims.
        """
        years = {claim.claims_meta_data.modelling_year for claim in self.claims}
        return sorted(years)

    @property
    def development_periods(self) -> List:
        """
        Returns a sorted list of unique development period sequences across all claims.

        Each element in the returned list is a list of development months from a claim.
        """
        dev_periods = {
            tuple(claim.capped_claim_development_history.development_months)
            for claim in self.claims
        }
        return sorted([list(period) for period in dev_periods])

    @property
    def currencies(self) -> Set:
        """
        Returns a list of currencies for all claims.
        """
        return {claim.claims_meta_data.currency for claim in self.claims}
