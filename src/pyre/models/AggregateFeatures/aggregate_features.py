from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, Optional, Tuple

from ...enums import FrequencyDistribution, SeverityDistribution
from ...treaty.contracts import RIContract
from ..Experience.experience_preparer import ExperienceModelData
from ..Experience.frequency_severity import FitResult, FrequencyFit, SeverityFit
from ..Exposure.exposure_rating_cost import ExposureModel
from .selections import Selections

if TYPE_CHECKING:
    from .simulation_engine import Simulation, SimulationResults


@dataclass
class ModellingAssumptions:
    """Pricing assumptions driving a :class:`Simulation` and its downstream
    required-premium calculation.

    ``capital_confidence_level`` defaults to 0.995 -- a commonly used
    convention in practice (e.g. Solvency II's 1-in-200 standard) -- rather
    than a figure mandated by any particular capital-allocation methodology.
    ``use_tvar`` selects between TVaR (expected shortfall, the default) and
    VaR for the tail statistic underlying :meth:`Simulation.required_capital`.

    ``mean_payment_duration_years`` is typically derived from the underlying
    claims' ``ClaimDevelopmentHistory.mean_payment_duration`` by the caller
    (e.g. an ``AggregateFeatures`` orchestrator with access to the real
    claims data) and supplied here as a single assumption, since
    ``Simulation`` itself works from a fitted distribution, not individual
    claims. ``profit_commission_rate`` defaults to 0.0 -- no profit
    commission unless explicitly configured (a safe/conservative default).

    ``retrocession_premium_loading`` defaults to 1.0, i.e. break-even: the
    retrocession program's expected cost (``retrocession_cost``, loading *
    ``retrocession_benefits``) exactly equals its expected benefit, for
    zero net effect on required premium by default. A default of 0.0
    would instead make protection look free -- ``retrocession_cost`` would
    be 0.0 while ``retrocession_benefits`` stayed positive, so
    ``required_premium_layer``'s netting of cost against benefits would
    reduce required premium by the FULL expected benefit while charging
    nothing for it. 1.0 is the safer default; set an explicit loading
    (typically > 1.0, reflecting a real market rate with a risk margin)
    when a retrocession program should be priced as a real cost rather
    than assumed break-even.

    ``required_rate_of_return`` and ``tax_rate`` are currently reserved,
    unused fields: :meth:`Simulation.required_premium_layer` does not read
    either of them in this plan's scope (it is driven by ``cost_of_capital``
    instead). They are accepted here as placeholders for a future
    return-on-capital / after-tax pricing refinement, not silently-broken
    parameters -- the same "accepted but not yet wired in" status as
    ``AggregateFeatures.exposure_data``/``selections``.
    """

    cost_of_capital: float
    required_rate_of_return: float
    capital_confidence_level: float = 0.995
    use_tvar: bool = True
    investment_yield: float = 0.0
    tax_rate: float = 0.0
    acquisition_cost_ratio: float = 0.0
    brokerage_cost_ratio: float = 0.0
    mean_payment_duration_years: float = 0.0
    profit_commission_rate: float = 0.0
    retrocession_premium_loading: float = 1.0


class AggregateFeatures:
    """Orchestrates a frequency/severity fit from experience data into a
    Monte Carlo :class:`Simulation` and returns its
    :class:`SimulationResults`.

    ``exposure_data`` and ``selections`` are accepted for interface
    completeness -- this orchestrator is meant to eventually blend
    experience and exposure indications via :class:`Selections`' credibility
    weighting -- but are NOT yet used inside :meth:`run`. That
    credibility-blended run is a larger, separate piece of work this class
    does not scope; they are stored as ``self._exposure_data`` /
    ``self._selections`` as currently-unused placeholders for it, not
    silently-broken dead parameters.
    """

    def __init__(
        self,
        experience_data: ExperienceModelData,
        exposure_data: ExposureModel,
        selections: Selections,
        assumptions: ModellingAssumptions,
        ibner_dev_pattern: Optional[Dict[int, float]] = None,
    ) -> None:
        self._experience_data = experience_data
        self._exposure_data = exposure_data
        self._selections = selections
        self._assumptions = assumptions
        self._ibner_dev_pattern = ibner_dev_pattern

    @property
    def experience_data(self) -> ExperienceModelData:
        return self._experience_data

    @property
    def ri_contract(self) -> RIContract:
        return self._experience_data.ri_contract

    def _claim_counts_by_modelling_year(self) -> Dict[int, int]:
        """Claim counts for EVERY modelling year with exposure -- the full
        universe of "periods" the frequency distribution should be fit
        over -- defaulting any claim-free year to a count of 0.

        Counting only years that have at least one claim (the previous
        behaviour) silently drops claim-free modelling years from the
        frequency fit, biasing the fitted mean upward -- especially for
        excess layers where claim-free years are common and real.
        """
        claims_by_year: Dict[int, int] = {
            year: 0 for year in self._experience_data.exposures.modelling_years
        }
        for claim in self._experience_data.trended_claims.claims:
            year = claim.claims_meta_data.modelling_year
            claims_by_year[year] = claims_by_year.get(year, 0) + 1
        return claims_by_year

    def _ibner_pattern(self) -> Dict[int, float]:
        """Return the IBNER development pattern to use for the severity
        fit.

        Defaults to a no-op pattern (every year's IBNER factor is 1.0)
        since ``AggregateFeatures`` has no triangle-based IBNER extraction
        wired in; pass an explicit ``ibner_dev_pattern`` (e.g. from
        ``IBNERPatternExtractor.get_IBNER_pattern()``) for a real IBNER
        adjustment.
        """
        if self._ibner_dev_pattern is not None:
            return self._ibner_dev_pattern
        return {year: 1.0 for year in self._experience_data.trended_claims.modelling_years}

    def _fit_best_severity(self, ibner_dev_pattern: Dict[int, float]) -> FitResult:
        results = []
        for distribution in (SeverityDistribution.LOGNORMAL, SeverityDistribution.PARETO):
            try:
                results.extend(
                    SeverityFit(
                        distributions=[distribution],
                        data=self._experience_data,
                        ibner_dev_pattern=ibner_dev_pattern,
                    ).fit()
                )
            except (ValueError, NotImplementedError):
                continue
        if not results:
            raise ValueError("No severity distribution could be fit to the experience data")
        return min(results, key=lambda r: r.aic)

    def _fit_best_frequency(self, claim_counts) -> FitResult:
        results = []
        for distribution in (
            FrequencyDistribution.POISSON,
            FrequencyDistribution.NEGATIVE_BINOMIAL,
        ):
            try:
                results.extend(FrequencyFit([distribution], claim_counts).fit())
            except (ValueError, NotImplementedError):
                # e.g. Negative Binomial requires overdispersed data; skip
                # if that's not met and fall back to whichever other
                # distribution(s) did succeed (typically Poisson-only).
                continue
        if not results:
            raise ValueError("No frequency distribution could be fit to the experience data")
        return min(results, key=lambda r: r.aic)

    def run(
        self,
        n_simulations: int = 10_000,
        random_seed: Optional[int] = None,
        chunk_size: Optional[int] = None,
    ) -> "SimulationResults":
        """Fit, simulate and return the results; a fixed ``random_seed`` makes it reproducible."""
        return self.simulate(n_simulations, random_seed, chunk_size).output()

    def fit_distributions(self) -> Tuple[FitResult, FitResult]:
        """``(frequency_fit, severity_fit)``: the lowest-AIC frequency and severity fits to
        the experience data. Depends only on the data, never on the layers' terms, so a
        caller can cache it (and the ground-up simulation) across layer changes."""
        claim_counts = list(self._claim_counts_by_modelling_year().values())
        best_severity = self._fit_best_severity(self._ibner_pattern())
        best_frequency = self._fit_best_frequency(claim_counts)
        return best_frequency, best_severity

    def simulate(
        self,
        n_simulations: int = 10_000,
        random_seed: Optional[int] = None,
        chunk_size: Optional[int] = None,
    ) -> "Simulation":
        """Fit frequency/severity by AIC and return the run :class:`Simulation`, so callers
        can inspect its ``ceded_losses`` and ``ground_up`` as well as its ``output()``."""
        from .simulation_engine import Simulation

        best_frequency, best_severity = self.fit_distributions()
        simulation = Simulation(
            frequency_fit=best_frequency,
            severity_fit=best_severity,
            ri_contract=self._experience_data.ri_contract,
            assumptions=self._assumptions,
            n_simulations=n_simulations,
            random_seed=random_seed,
            chunk_size=chunk_size,
        )
        simulation.run()
        return simulation
