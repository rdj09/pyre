import dataclasses
import json
import statistics
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..._core import GroundUpLosses, apply_layers, simulate_ground_up, tail_measure
from ...enums import FrequencyDistribution, SeverityDistribution
from ...treaty.contracts import RIContract
from ..Experience.frequency_severity import FitResult
from .aggregate_features import ModellingAssumptions

__all__ = ["GroundUpLosses", "Simulation", "SimulationResults"]


@dataclass
class SimulationResults:
    """Snapshot of all per-layer and programme-level output of a
    :class:`Simulation`, as produced by :meth:`Simulation.output` and
    serialised to JSON by :meth:`Simulation.save`.

    ``reinstatement_premium_factor`` is the expected reinstatement premium
    factor ``E[f]`` per layer (reinstatement premium = ``f`` x deposit
    premium); ``0.0`` for a layer without paid reinstatements.
    """

    loss_cost: Dict[int, float]
    required_capital: Dict[int, float]
    required_premium_layer: Dict[int, float]
    required_premium_programme: float
    investment_return: Dict[int, float]
    retrocession_benefits: Dict[int, float]
    retrocession_cost: Dict[int, float]
    profit_commission: Dict[int, float]
    reinstatement_premium_factor: Dict[int, float] = field(default_factory=dict)


class Simulation:
    """Monte Carlo simulation of a reinsurance contract's aggregate loss
    experience, given a fitted frequency distribution and a fitted
    severity distribution.

    The simulation runs in two stages, so a layer change never re-samples:

    1. **Ground-up sampling** (:meth:`run`): for each of ``n_simulations``
       simulated years, a claim count is drawn from ``frequency_fit`` and that
       many individual ground-up severities from ``severity_fit``. The result
       is a :class:`GroundUpLosses` (CSR layout), kept as :attr:`ground_up`.
    2. **Layer application** (``pyre._core.apply_layers``): each layer's
       occurrence terms (:meth:`RILayer.loss_to_layer_fn`) and annual terms --
       aggregate deductible and limit, reinstatement capacity, stop loss on
       the annual ground-up sum -- give that year's annual ceded loss and
       reinstatement premium factor. See ``docs/treaty.md``.

    :meth:`from_ground_up` and :meth:`with_contract` build a simulation from
    an existing :class:`GroundUpLosses` (stage 2 only). The per-layer
    distributions of simulated annual ceded loss back :meth:`loss_cost` and
    :meth:`required_capital`.

    ``chunk_size=None`` (the default) samples one PCG64 stream seeded with
    ``random_seed`` -- the stream ``simulate_ceded_losses`` uses, so results
    for default layer terms are unchanged. ``chunk_size=c`` samples chunks of
    ``c`` years from independent streams (see
    ``pyre._core.simulate_ground_up_chunk``), so a run streamed chunk by chunk
    equals the one-shot chunked run exactly.
    """

    def __init__(
        self,
        frequency_fit: Optional[FitResult],
        severity_fit: Optional[FitResult],
        ri_contract: RIContract,
        assumptions: ModellingAssumptions,
        n_simulations: int = 10_000,
        random_seed: Optional[int] = None,
        retrocession_contract: Optional[RIContract] = None,
        chunk_size: Optional[int] = None,
    ) -> None:
        self.frequency_fit = frequency_fit
        self.severity_fit = severity_fit
        self.ri_contract = ri_contract
        self.assumptions = assumptions
        self.n_simulations = n_simulations
        self.random_seed = random_seed
        self.retrocession_contract = retrocession_contract
        self.chunk_size = chunk_size
        self._ground_up: Optional[GroundUpLosses] = None
        self._ceded_losses: Dict[int, List[float]] = {}
        self._reinstatement_factors: Dict[int, List[float]] = {}
        self._mean_cache: Dict[int, float] = {}

    @classmethod
    def from_ground_up(
        cls,
        ground_up: GroundUpLosses,
        ri_contract: RIContract,
        assumptions: ModellingAssumptions,
        *,
        frequency_fit: Optional[FitResult] = None,
        severity_fit: Optional[FitResult] = None,
        random_seed: Optional[int] = None,
        chunk_size: Optional[int] = None,
        retrocession_contract: Optional[RIContract] = None,
    ) -> "Simulation":
        """A simulation whose layers are applied to existing ground-up losses -- no
        sampling. ``n_simulations`` is ``ground_up.n_years``; the fits, seed and chunk
        size are recorded for provenance only. Use this to re-price a changed layer
        (or a whole new contract) on the same simulated years."""
        sim = cls(
            frequency_fit,
            severity_fit,
            ri_contract,
            assumptions,
            n_simulations=ground_up.n_years,
            random_seed=random_seed,
            retrocession_contract=retrocession_contract,
            chunk_size=chunk_size,
        )
        sim._apply(ground_up)
        return sim

    def with_contract(self, ri_contract: RIContract) -> "Simulation":
        """A new simulation of ``ri_contract`` on this run's ground-up losses (same
        assumptions, fits, seed and retrocession contract). Raises ``RuntimeError``
        before :meth:`run`."""
        return Simulation.from_ground_up(
            self._require_ground_up(),
            ri_contract,
            self.assumptions,
            frequency_fit=self.frequency_fit,
            severity_fit=self.severity_fit,
            random_seed=self.random_seed,
            chunk_size=self.chunk_size,
            retrocession_contract=self.retrocession_contract,
        )

    def run(self) -> None:
        """Sample the ground-up losses (stage 1) and apply the layers (stage 2),
        populating :attr:`ground_up`, :attr:`ceded_losses` and
        :attr:`reinstatement_premium_factors` for use by :meth:`loss_cost`,
        :meth:`required_capital` and :meth:`required_premium_layer`. Sampling
        runs in Rust (``pyre._core``); the seed selects a PCG64 stream, so
        seeded results differ from the pre-Rust stdlib ``random`` stream.
        ``random_seed=None`` uses OS entropy.
        """
        if self.frequency_fit is None or self.severity_fit is None:
            raise ValueError("run() needs frequency_fit and severity_fit")
        freq = self.frequency_fit.distribution
        if freq not in (FrequencyDistribution.POISSON, FrequencyDistribution.NEGATIVE_BINOMIAL):
            raise NotImplementedError(
                f"Sampling for frequency distribution {freq} has not been implemented yet"
            )
        sev = self.severity_fit.distribution
        if sev not in (SeverityDistribution.LOGNORMAL, SeverityDistribution.PARETO):
            raise NotImplementedError(
                f"Sampling for severity distribution {sev} has not been implemented yet"
            )
        layers = list(self.ri_contract.layers)
        for layer in layers:  # fail before sampling on a layer that cannot be evaluated
            layer.loss_to_layer_fn(0.0)
        self._apply(
            simulate_ground_up(
                freq.name,
                self.frequency_fit.parameters,
                sev.name,
                self.severity_fit.parameters,
                self.n_simulations,
                self.random_seed,
                self.chunk_size,
            )
        )

    def _apply(self, ground_up: GroundUpLosses) -> None:
        applied = apply_layers(ground_up, list(self.ri_contract.layers))
        self._ground_up = ground_up
        self._ceded_losses = {lid: r["ceded"] for lid, r in applied.items()}
        self._reinstatement_factors = {
            lid: r["reinstatement_premium_factor"] for lid, r in applied.items()
        }
        self._mean_cache = {}

    def _require_ground_up(self) -> GroundUpLosses:
        if self._ground_up is None:
            raise RuntimeError("no ground-up losses yet: call run() first")
        return self._ground_up

    @property
    def ground_up(self) -> Optional[GroundUpLosses]:
        """The simulated ground-up losses of the last :meth:`run` (immutable; ``None``
        before it). Pass to :meth:`from_ground_up` to re-price other layers on them."""
        return self._ground_up

    @property
    def ceded_losses(self) -> Dict[int, List[float]]:
        """Per-layer simulated annual ceded loss (one entry per simulated year) from the
        last :meth:`run`; a copy, so callers cannot disturb the simulation's own data."""
        return {layer_id: list(losses) for layer_id, losses in self._ceded_losses.items()}

    @property
    def reinstatement_premium_factors(self) -> Dict[int, List[float]]:
        """Per-layer reinstatement premium factor ``f`` (one entry per simulated year);
        a copy. Reinstatement premium = ``f`` x deposit premium."""
        return {
            layer_id: list(factors) for layer_id, factors in self._reinstatement_factors.items()
        }

    def reinstatement_premium_factor(self) -> Dict[int, float]:
        """Expected reinstatement premium factor ``E[f]`` per layer -- the mean of the
        per-year factors, pro rata as to amount (Clark, D.R. (1996/2014), *Basics of
        Reinsurance Pricing*, CAS Study Note): ``f = sum_j rate_j * min(max(C - (j-1) L,
        0), L) / L`` for annual ceded loss ``C`` and occurrence limit ``L``."""
        return {
            layer_id: statistics.fmean(factors) if factors else 0.0
            for layer_id, factors in self._reinstatement_factors.items()
        }

    def _mean_loss(self, layer_id: int) -> float:
        """``statistics.mean`` of one layer's ceded losses, computed once per run (it is
        exact, hence slow, and every premium component needs it)."""
        mean = self._mean_cache.get(layer_id)
        if mean is None:
            mean = statistics.mean(self._ceded_losses[layer_id])
            self._mean_cache[layer_id] = mean
        return mean

    def loss_cost(self) -> Dict[int, float]:
        """Mean simulated aggregate ceded loss per layer, across all
        simulated years."""
        return {layer_id: self._mean_loss(layer_id) for layer_id in self._ceded_losses}

    def required_capital(self) -> Dict[int, float]:
        """Risk-adjusted capital required per layer, computed as the
        *unexpected* loss -- the tail statistic (VaR or TVaR, per
        ``assumptions.use_tvar``) of the simulated ceded-loss distribution
        in excess of that distribution's mean -- floored at 0.0.

        This "capital held against losses beyond what's already priced
        for in the loss cost" framing follows Butsic, R.P. (1999),
        "Capital Allocation for Property-Liability Insurers: A
        Catastrophe Reinsurance Application," CAS Forum. Returning the
        raw VaR/TVaR itself (rather than netting off the mean) would
        double-count the expected loss once a required-premium
        calculation adds ``loss_cost + cost_of_capital * required_capital``.

        The ``capital_confidence_level`` default of 0.995 used by
        :class:`ModellingAssumptions` is a commonly used convention in
        practice (e.g. Solvency II's 1-in-200 standard) rather than a
        value mandated by Butsic or the DFA Handbook.

        VaR is the empirical ``capital_confidence_level``-th percentile of
        the sorted simulated ceded losses (index
        ``ceil(capital_confidence_level * n) - 1``, clamped to the sample).
        TVaR is the mean of all simulated ceded losses at or above that
        VaR (expected shortfall / conditional tail expectation).
        """
        return {layer_id: self._capital(layer_id) for layer_id in self._ceded_losses}

    def _capital(self, layer_id: int) -> float:
        tail = tail_measure(
            self._ceded_losses[layer_id],
            self.assumptions.capital_confidence_level,
            self.assumptions.use_tvar,
        )
        return max(tail - self._mean_loss(layer_id), 0.0)

    def investment_return(self) -> Dict[int, float]:
        """Investment income earned by holding the expected loss cost for
        ``assumptions.mean_payment_duration_years`` before payment, at
        ``assumptions.investment_yield``. Cites Clark, D.R. (1996/2014),
        Basics of Reinsurance Pricing, CAS Study Note, Section B
        (investment income treatment) -- same citation already used for
        SURPLUS_SHARE elsewhere in this repo.
        """
        loss_cost = self.loss_cost()
        factor = self._investment_factor()
        return {layer_id: lc * factor for layer_id, lc in loss_cost.items()}

    def _investment_factor(self) -> float:
        factor: float = (
            1 + self.assumptions.investment_yield
        ) ** self.assumptions.mean_payment_duration_years - 1
        return factor

    def cashflows(self) -> Dict[int, Dict[str, float]]:
        """Purely informational/documentary summary of the premium inflow
        and (mean-duration) claims outflow timing per layer -- not
        load-bearing for :meth:`required_premium_layer`, which uses
        :meth:`investment_return` directly.
        """
        loss_cost = self.loss_cost()
        return {
            layer_id: {
                "premium_inflow_t0": lc,
                "claims_outflow_mean_duration_years": self.assumptions.mean_payment_duration_years,
            }
            for layer_id, lc in loss_cost.items()
        }

    def profit_commission(self) -> Dict[int, float]:
        """Simplified: a configurable rate
        (``assumptions.profit_commission_rate``, default 0.0) applied to
        ``loss_cost``, approximating an expected profit-share cost without
        the circularity of computing it against the premium this method's
        own output feeds into. No source mandates a specific rate.
        """
        loss_cost = self.loss_cost()
        return {
            layer_id: self.assumptions.profit_commission_rate * lc
            for layer_id, lc in loss_cost.items()
        }

    def retrocession_benefits(self) -> Dict[int, float]:
        """Mean amount recovered from the retrocession program per primary
        layer, for primary layers with a same-``layer_id`` counterpart in
        ``retrocession_contract``.

        Convention (a documented simplification -- no source pins a
        number): a retrocession layer protects the primary layer with the
        SAME ``layer_id``. The caller is responsible for constructing
        ``retrocession_contract`` with layers whose ``layer_id``s match the
        primary layers they're meant to protect.

        Simplified convention: retro applies to each year's AGGREGATE
        ceded loss for that primary layer (not per-claim), matching how a
        real aggregate/annual retro program would sit over a primary
        treaty's ceded result.
        """
        return {layer_id: self._retro_benefit(layer_id) for layer_id in self._ceded_losses}

    def _retro_benefit(self, layer_id: int) -> float:
        if self.retrocession_contract is None:
            return 0.0
        retro_layers_by_id = {layer.layer_id: layer for layer in self.retrocession_contract.layers}
        retro_layer = retro_layers_by_id.get(layer_id)
        if retro_layer is None:
            return 0.0
        recoveries = retro_layer.loss_to_layer_many(self._ceded_losses[layer_id])
        benefit: float = statistics.mean(recoveries)
        return benefit

    def retrocession_cost(self) -> Dict[int, float]:
        """Simplified expected cost of the retrocession program: a
        configurable loading (``assumptions.retrocession_premium_loading``,
        default 1.0 -- break-even, no source mandates a specific number)
        applied to expected recoveries.
        """
        benefits = self.retrocession_benefits()
        return {
            layer_id: self.assumptions.retrocession_premium_loading * benefit
            for layer_id, benefit in benefits.items()
        }

    def required_premium_layer(self, layer_id: int) -> float:
        """Required (deposit) premium for one layer: loss cost plus a capital
        charge, net of investment income and retrocession, grossed up for
        premium-based expense ratios (acquisition + brokerage) per the
        standard CAS expense-loading treatment (Werner & Modlin, Basic
        Ratemaking, 5th ed., CAS) and for expected reinstatement premium.
        ``profit_commission`` is treated as an additional premium-based cost
        here too, folded into the same grossing-up (it's computed off
        ``loss_cost``, not premium, avoiding circularity -- see
        :meth:`profit_commission`).

        Since expense ratios are ratios OF premium, and reinstatement
        premium is ``f`` x the deposit premium ``P``, expected premium income
        net of expenses is ``P * (1 + E[f]) * (1 - expense_ratio)``. Setting
        it equal to the cost ``numerator`` solves the circularity in closed
        form: ``P = numerator / ((1 - expense_ratio) * (1 + E[f]))``, with
        ``E[f]`` from :meth:`reinstatement_premium_factor` (0 without paid
        reinstatements, giving the familiar ``numerator / (1 - expense_ratio)``).
        Capital stays on the ceded-loss distribution: reinstatement income is
        not netted against it (conservative). Clark, D.R. (1996/2014),
        *Basics of Reinsurance Pricing*, CAS Study Note, covers the
        reinstatement-premium convention.
        """
        # Only this layer's components (each identical to the public per-layer methods).
        loss_cost = self._mean_loss(layer_id)
        capital_charge = self.assumptions.cost_of_capital * self._capital(layer_id)
        investment_credit = loss_cost * self._investment_factor()
        benefit = self._retro_benefit(layer_id)
        net_retro = self.assumptions.retrocession_premium_loading * benefit - benefit
        profit_comm = self.assumptions.profit_commission_rate * loss_cost

        numerator = loss_cost + capital_charge - investment_credit + net_retro + profit_comm
        expense_ratio = (
            self.assumptions.acquisition_cost_ratio + self.assumptions.brokerage_cost_ratio
        )
        if expense_ratio >= 1.0:
            raise ValueError(
                f"acquisition_cost_ratio + brokerage_cost_ratio ({expense_ratio}) must be < 1.0"
            )
        expected_factor = self.reinstatement_premium_factor().get(layer_id, 0.0)
        return numerator / ((1.0 - expense_ratio) * (1.0 + expected_factor))

    def required_premium_programme(self) -> float:
        """Sum of :meth:`required_premium_layer` across all layers."""
        return sum(self.required_premium_layer(layer_id) for layer_id in self._ceded_losses)

    def output(self) -> SimulationResults:
        """Snapshot all per-layer and programme-level output into a
        :class:`SimulationResults` dataclass."""
        premiums = {lid: self.required_premium_layer(lid) for lid in self._ceded_losses}
        return SimulationResults(
            loss_cost=self.loss_cost(),
            required_capital=self.required_capital(),
            required_premium_layer=premiums,
            required_premium_programme=sum(premiums.values()),
            investment_return=self.investment_return(),
            retrocession_benefits=self.retrocession_benefits(),
            retrocession_cost=self.retrocession_cost(),
            profit_commission=self.profit_commission(),
            reinstatement_premium_factor=self.reinstatement_premium_factor(),
        )

    def save(self, path: str) -> None:
        """Write :meth:`output` to ``path`` as JSON via the stdlib ``json``
        module (no new dependency)."""
        with open(path, "w") as f:
            json.dump(dataclasses.asdict(self.output()), f, indent=2)
