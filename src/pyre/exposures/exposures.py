from datetime import date, timedelta
from typing import List

from .._container import ItemContainer
from .._core import ExposureMetaData, ExposureValues  # noqa: F401
from ..enums import ExposureBasis  # noqa: F401  (re-exported for backwards compatibility)


class Exposure:
    """Represents an insurance exposure with associated metadata and values.

    This class encapsulates the metadata and values for a single exposure, providing
    methods to calculate earned exposure based on an analysis date.

    Attributes:
        _exposure_meta (ExposureMetaData): Metadata describing the exposure period and characteristics.
        _exposure_values (ExposureValues): Values associated with the exposure.

    Properties:
        exposure_meta (ExposureMetaData): The metadata associated with this exposure.
        exposure_values (ExposureValues): The values associated with this exposure.
        modelling_year (int): The calendar year in which the exposure period starts.

    Methods:
        earned_exposure_value(analysis_date: date) -> float:
            Calculates the earned portion of the exposure value as of the given analysis date.
        written_exposure_value(analysis_date: date) -> float:
            Calculates the written exposure value as of the given analysis date.
    """

    def __init__(self, exposure_meta: ExposureMetaData, exposure_values: ExposureValues) -> None:
        """Initialize an Exposure instance.

        Args:
            exposure_meta (ExposureMetaData): Metadata describing the exposure period and characteristics.
            exposure_values (ExposureValues): Values associated with the exposure.
        """
        self._exposure_meta = exposure_meta
        self._exposure_values = exposure_values

    @property
    def exposure_meta(self) -> ExposureMetaData:
        """Get the metadata associated with this exposure.

        Returns:
            ExposureMetaData: The metadata object.
        """
        return self._exposure_meta

    @property
    def exposure_values(self) -> ExposureValues:
        """Get the values associated with this exposure.

        Returns:
            ExposureValues: The values object.
        """
        return self._exposure_values

    @property
    def modelling_year(self) -> int:
        """Get the modelling year for this exposure.

        Returns:
            int: The calendar year in which the exposure period starts.
        """
        return self._exposure_meta.exposure_period_start.year

    def _earned_pct(self, analysis_date: date) -> float:
        """Calculate the earned percentage of the exposure as of the given analysis date.

        Args:
            analysis_date (date): The date for which to calculate the earned percentage.

        Returns:
            float: The earned percentage (0.0 to 1.0). Returns 0.0 if the exposure term length is 0.
                  For aggregate exposures, delegates to the parallelogram method
                  (see ``_parallelogram_earned_pct``).
        """
        if self._exposure_meta.exposure_term_length_days == 0:
            return 0.0
        if self._exposure_meta.aggregate:  # No need for == True
            return self._parallelogram_earned_pct(analysis_date)
        return max(
            min(
                (analysis_date - self._exposure_meta.exposure_period_start).days
                / self._exposure_meta.exposure_term_length_days,
                1.0,
            ),
            0.0,
        )

    def _parallelogram_earned_pct(self, analysis_date: date) -> float:
        """Parallelogram method for aggregate exposures' earned percentage.

        Reference: Werner, G. & Modlin, C., *Basic Ratemaking*, 5th ed.
        (CAS, 2016), Chapter 5 ("Premium"), the Parallelogram ("geometric")
        Method section -- the same uniform-writing, triangle/trapezoid-overlap
        construction used there for on-levelling premium is applied here to
        answer a different question: what fraction of an aggregate exposure
        cohort has earned as of a given analysis_date.

        Assumption: individual policies are written uniformly over
        ``[exposure_period_start, exposure_period_end]`` (width T days, where
        T = ``exposure_term_length_days``), and each policy has its own term
        of T days, earning pro-rata (linearly) from its own writing date.

        Geometric derivation (x = writing date offset from
        exposure_period_start, in days; y = that one policy's own earned
        fraction as of analysis_date):

        For a policy written at offset x into the period, elapsed time as of
        analysis_date is ``t - x`` (where ``t`` = days from
        exposure_period_start to analysis_date), so its own earned fraction
        is ``clip((t - x) / T, 0, 1)``. Averaging that uniformly over
        ``x in [0, T]`` (the period has width T by construction, since T is
        defined as ``exposure_period_end - exposure_period_start``) gives the
        area, under that piecewise-linear function, of the earned
        triangle/trapezoid divided by the full T x 1 rectangle:

        - ``t <= 0`` (analysis_date <= exposure_period_start): no policy has
          been written yet -- 0.0.
        - ``0 < t <= T``: the earned region is a right triangle of base t
          and height t/T, area ``t^2 / (2T)``; dividing by the period width T
          gives ``t^2 / (2T^2)``.
        - ``T < t < 2T``: the earned region is the T x 1 rectangle (full
          triangle from the case above, now complete at area T/2) plus a
          trapezoid, which by the complementary/mirror-image shape works out
          to ``1 - (2T - t)^2 / (2T^2)``.
        - ``t >= 2T`` (analysis_date >= exposure_period_end + T, i.e. the
          policy written on exposure_period_end has itself fully earned):
          1.0.

        This is exactly the CDF of the sum of two independent
        Uniform(0, T) random variables (the writing-date offset and the
        elapsed-term offset), which is symmetric about its mean, t = T --
        i.e. about analysis_date == exposure_period_end. At that date the
        two pieces above agree and the earned fraction is exactly 0.5: the
        classic result that exactly half of a uniformly-written annual
        cohort's exposure has earned by the end of its underwriting period.

        Args:
            analysis_date (date): The date for which to calculate the earned
                proportion.

        Returns:
            float: The earned proportion (0.0 to 1.0).
        """
        start = self._exposure_meta.exposure_period_start
        end = self._exposure_meta.exposure_period_end
        term = self._exposure_meta.exposure_term_length_days

        if analysis_date <= start:
            return 0.0
        if analysis_date >= end + timedelta(days=term):
            return 1.0

        t = (analysis_date - start).days
        if t <= term:
            return (t * t) / (2.0 * term * term)
        return 1.0 - ((2 * term - t) ** 2) / (2.0 * term * term)

    def earned_exposure_value(self, analysis_date: date) -> float:
        """Calculate the earned exposure value as of the given analysis date.

        Args:
            analysis_date (date): The date for which to calculate the earned exposure value.

        Returns:
            float: The exposure value prorated by the elapsed fraction of the exposure
                  period as of analysis_date (0.0 before the period starts, the full
                  value once it ends). This applies regardless of exposure_type --
                  what fraction has earned by a given date doesn't depend on how the
                  stored exposure_value was itself measured.
        """
        return self._exposure_values.exposure_value * self._earned_pct(analysis_date)

    def __repr__(self) -> str:
        return (
            f"Exposure(id={self._exposure_meta.exposure_id!r}, "
            f"name={self._exposure_meta.exposure_name!r})"
        )

    def written_exposure_value(self, analysis_date: date) -> float:
        """Calculate the written exposure value as of the given analysis date.

        Args:
            analysis_date (date): The date for which to calculate the written exposure value.

        Returns:
            float: The written exposure value. If the exposure type is EARNED, this is calculated
                  by dividing the exposure value by the earned percentage. If the earned percentage
                  is zero, returns the exposure value directly to avoid division by zero.
        """
        if self._exposure_meta.exposure_type == ExposureBasis.EARNED:
            earned_pct = self._earned_pct(analysis_date)
            if earned_pct > 0:
                return self._exposure_values.exposure_value / earned_pct
            return self._exposure_values.exposure_value  # Avoid division by zero
        else:
            return self._exposure_values.exposure_value


class Exposures(ItemContainer["Exposure"]):
    """A container class for managing a collection of Exposure objects.

    This class provides list-like behavior for storing and manipulating multiple
    Exposure instances. It supports indexing, slicing, iteration, and appending
    new exposures.

    Attributes:
        exposures (List[Exposure]): The list of Exposure objects managed by this container.

    Args:
        exposures (List[Exposure]): A list of Exposure objects to initialize the container.

    Methods:
        append(exposure: Exposure): Appends an Exposure object to the collection.
        __getitem__(key): Returns an Exposure or a new Exposures instance for slices.
        __iter__(): Returns an iterator over the exposures.
        __len__(): Returns the number of exposures in the collection.
    """

    def __init__(self, exposures: List["Exposure"]) -> None:
        super().__init__()
        self._items = exposures

    @property
    def exposures(self) -> List["Exposure"]:
        """Returns the list of Exposure objects managed by this container."""
        return self._items

    @exposures.setter
    def exposures(self, list_of_exposure_classes: List["Exposure"]) -> None:
        """Sets the list of Exposure objects managed by this container."""
        self._items = list_of_exposure_classes

    @property
    def modelling_years(self) -> List[int]:
        """
        Returns a sorted list of unique modelling years for all exposures.

        Returns:
            List[int]: A sorted list of unique modelling years.
        """
        years = {exposure.modelling_year for exposure in self.exposures}
        return sorted(years)

    @property
    def currencies(self) -> set:
        """Returns the set of unique currencies across all exposures."""
        return {exposure._exposure_meta.currency for exposure in self._items}

    @property
    def exposure_ids(self) -> List[str]:
        """Returns the list of exposure IDs."""
        return [exposure._exposure_meta.exposure_id for exposure in self._items]
