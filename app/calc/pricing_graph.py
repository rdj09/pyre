"""The fine-grained pricing DAG (spec §5.2) over the workbench inputs. Panel-free.

Inputs: ``claims``, ``exposures``, ``contract``, ``layer[<id>]`` (plus ``layer_order``, the
contract's layer ids in order) and ``settings[<model>]`` (each model's effective settings,
defaults included). Every derived node reuses the functions ``app.models_service`` runs,
so a node's value equals what ``run_model`` gives for the same inputs.

::

    claims ── triangle_incurred ── dev_pattern ──────────────────────────┐
           ├─ triangle_paid, ibner_raw, charts.claims                    │
           └─ trended_claims ─┬─ model[freq_sev]                         │
              (trend)         ├─ freq_sev_fits ── ground_up_sims ──┐     │
                              ├─ ground_up_aggregates ──┐          │     │
                              └─ ceded_claims[L] ── layer_aggregates[L] ─┼─ burn_cost[L]
    exposures ── trended_exposures ── exposure_aggregates ─┤         │     └─ model[burn_cost]
             │                                             └─ by_layer_year[L] ── experience
             └─ exposure_rating[L] ── model[exposure]                │
    ground_up_sims + layer[L] ── ceded_sims[L] ── sim_results[L] ── programme_results

``by_layer_year[L]`` and ``burn_cost[L]`` also read ``layer[L]`` (its annual terms) and
``ground_up_aggregates`` (what a stop loss attaches to); burn cost applies the terms to each
year's reported loss before development.

``trend`` (from the burn-cost settings' claim/exposure trend) is the pricing trend: every
experience-based node (by layer-year, burn cost, fits, simulation) uses the trended data;
the triangles and the development pattern use the untrended claims. Selectors over the
settings (``trend``, ``dev_settings``, ``sim_settings``, ``assumptions``, ...) are keyed by
value, so changing one setting only reaches the nodes that read it.

``ground_up_sims`` is the one ``expensive`` node (the background worker computes it in
chunks, ``app.calc.worker``); it and ``freq_sev_fits`` are persisted to the disk cache.
It is keyed on the fits, ``n_simulations``, ``random_seed`` and ``SIM_CHUNK_SIZE`` only --
never on the layers -- so a layer edit re-prices that layer on the same simulated years.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Optional, Sequence

import pandas as pd

from app.calc.cache import GroundUpCodec, JsonCodec
from app.calc.graph import Graph, Memo
from app.chart_cache import ChartBundle, assemble_bundle, claims_chart_frames, layer_chart_frames
from app.models_service import (
    resolved_seed,
    DEFAULT_SETTINGS,
    MODEL_KEYS,
    MODEL_TITLES,
    SIM_CHUNK_SIZE,
    ModelOutput,
    TrendSpec,
    _year_map,
    aggregate_output,
    assumption_values,
    burn_cost_layer_id,
    burn_cost_output,
    data_years,
    development_pattern_from_triangle,
    experience_output,
    exposure_curve_choice,
    exposure_layer_shares,
    exposure_output,
    fit_simulation_distributions,
    freq_sev_output,
    ibner_for,
    layer_simulation,
    layer_simulation_result,
    modelling_assumptions,
    raw_ibner,
    simulate_ground_up_losses,
    trend_spec,
)
from app.service import PricingResults
from pyre import Claims, Exposures, RIContractMetadata, RILayer, Triangle
from pyre.enums import FrequencyDistribution, SeverityDistribution
from pyre.models.Experience.experience_preparer import (
    ExperienceModelData,
    _aggregate_by_year,
    summarize_by_layer_year,
    summarize_exposures_by_year,
)
from pyre.models.Experience.frequency_severity import FitResult

if TYPE_CHECKING:  # pragma: no cover
    from pyre._core import GroundUpLosses

__all__ = [
    "MODEL_NODES",
    "NotReady",
    "PricingGraph",
    "PricingInputs",
    "headline_metrics",
]

# The node holding each rating model's ModelOutput.
MODEL_NODES: dict[str, str] = {
    "experience": "model[experience]",
    "burn_cost": "model[burn_cost]",
    "freq_sev": "model[freq_sev]",
    "exposure": "model[exposure]",
    "aggregate": "programme_results",
}
EXPERIENCE_COLUMNS = [
    "layer_id", "layer_name", "modelling_year", "ceded_paid", "ceded_incurred",
    "claim_count", "earned_premium", "loss_ratio",
]
PER_LAYER = ("ceded_claims", "layer_aggregates", "by_layer_year", "burn_cost",
             "ceded_sims", "sim_results", "exposure_rating")


class NotReady(ValueError):  # noqa: N818 - reads as a state
    """The inputs are incomplete (no claims, exposures, contract or layers yet)."""


def layer_node(kind: str, layer_id: int) -> str:
    return f"{kind}[{layer_id}]"


def settings_node(model_key: str) -> str:
    return f"settings[{model_key}]"


def _require(value: Any, what: str) -> Any:
    if value is None:
        raise NotReady(f"no {what} yet")
    return value


# ---------------------------------------------------------------------------------------
# Inputs


@dataclass(frozen=True)
class PricingInputs:
    """One snapshot of everything the pricing depends on.

    ``settings`` are the effective settings per model (defaults included). ``keys`` may
    give a cheap identity for ``claims``/``exposures`` that changes exactly when their
    content does (``ReplayState.input_keys()``); otherwise they are hashed by content.
    """

    claims: Optional[Claims] = None
    exposures: Optional[Exposures] = None
    contract: Optional[RIContractMetadata] = None
    layers: tuple[RILayer, ...] = ()
    settings: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    keys: Mapping[str, str] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return (
            self.claims is not None
            and self.exposures is not None
            and self.contract is not None
            and bool(self.layers)
        )


def effective_settings(raw: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Every model's settings with its defaults filled in."""
    return {key: {**DEFAULT_SETTINGS[key](), **dict(raw.get(key, {}))} for key in MODEL_KEYS}


# ---------------------------------------------------------------------------------------
# Codecs for persisted nodes


def _fit_to_dict(fit: FitResult) -> dict[str, Any]:
    return {
        "distribution": fit.distribution.name,
        "kind": "frequency" if isinstance(fit.distribution, FrequencyDistribution) else "severity",
        "parameters": dict(fit.parameters),
        "log_likelihood": fit.log_likelihood,
        "aic": fit.aic,
    }


def _fit_from_dict(d: Mapping[str, Any]) -> FitResult:
    enum = FrequencyDistribution if d["kind"] == "frequency" else SeverityDistribution
    return FitResult(enum[d["distribution"]], dict(d["parameters"]), d["log_likelihood"],
                     d["aic"])


FITS_CODEC = JsonCodec(
    encode=lambda v: {
        "frequency": _fit_to_dict(v["frequency"]),
        "severity": _fit_to_dict(v["severity"]),
        "notes": list(v["notes"]),
    },
    decode=lambda d: {
        "frequency": _fit_from_dict(d["frequency"]),
        "severity": _fit_from_dict(d["severity"]),
        "notes": list(d["notes"]),
    },
)
GROUND_UP_CODEC = GroundUpCodec()


def _ground_up_weight(gu: Any) -> int:
    return 8 * (int(gu.n_losses) + int(gu.n_years) + 1)


def _sims_weight(sim: Any) -> int:
    return 64 * int(sim.n_simulations)  # two Python float lists per layer


# ---------------------------------------------------------------------------------------
# Node functions


def _years(claims: Optional[Claims], exposures: Optional[Exposures]) -> dict[str, list[int]]:
    claims, exposures = _require(claims, "claims"), _require(exposures, "exposures")
    return {
        "all": data_years(claims, exposures),
        "exposure": [int(y) for y in exposures.modelling_years],
    }


def _trend(settings: Mapping[str, Any], years: Mapping[str, list[int]],
           contract: Optional[RIContractMetadata]) -> TrendSpec:
    contract = _require(contract, "contract")
    return trend_spec(settings, years["all"], contract.inception_date.year)


def _trended_claims(claims: Optional[Claims], trend: TrendSpec) -> Claims:
    trended: Claims = trend.trending().trend_claims(_require(claims, "claims"))
    return trended


def _trended_exposures(exposures: Optional[Exposures], trend: TrendSpec) -> Exposures:
    trended: Exposures = trend.trending().trend_exposures(_require(exposures, "exposures"))
    return trended


def _exposure_aggregates(trended: Exposures) -> dict[int, dict[str, float]]:
    view = SimpleNamespace(trended_exposures=trended)
    return ExperienceModelData._compute_aggregate_exposures(view)  # type: ignore[arg-type]


def _exposures_by_year(aggregates: Mapping[int, Mapping[str, float]]) -> pd.DataFrame:
    rows = summarize_exposures_by_year(SimpleNamespace(aggregate_exposures=aggregates))  # type: ignore[arg-type]
    return pd.DataFrame(rows, columns=["modelling_year", "written", "earned"])


def _triangle(value_type: str) -> Callable[[Optional[Claims]], Triangle]:
    def build(claims: Optional[Claims]) -> Triangle:
        return Triangle.from_claims(_require(claims, "claims"), value_type=value_type)

    return build


def _dev_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    return {k: settings[k] for k in ("dev_source", "tail_factor", "manual_dev")}


def _dev_pattern(tri: Triangle, dev: Mapping[str, Any]) -> tuple[dict[int, float], list[str]]:
    return development_pattern_from_triangle(
        tri, dev["dev_source"], float(dev["tail_factor"]), _year_map(dev["manual_dev"])
    )


def _ibner_raw(claims: Optional[Claims]) -> tuple[Optional[dict[int, float]], Optional[str]]:
    return raw_ibner(_require(claims, "claims"))


def _freq_sev_fits(trended: Claims, years: Mapping[str, list[int]], raw: Any,
                   fit_settings: Mapping[str, Any]) -> dict[str, Any]:
    notes: list[str] = []
    ibner = ibner_for(trended, raw, bool(fit_settings["use_ibner"]), notes)
    frequency, severity = fit_simulation_distributions(trended, years["exposure"], ibner)
    return {"frequency": frequency, "severity": severity, "notes": notes}


def _sim_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "n_simulations": int(settings["n_simulations"]),
        "random_seed": resolved_seed(settings),
        "chunk_size": SIM_CHUNK_SIZE,
    }


def _ground_up(fits: Mapping[str, Any], sim: Mapping[str, Any]) -> "GroundUpLosses":
    return simulate_ground_up_losses(
        fits["frequency"], fits["severity"], sim["n_simulations"], sim["random_seed"]
    )


def _ceded_claims(trended: Claims, layer: RILayer) -> Claims:
    view = SimpleNamespace(trended_claims=trended, ri_contract=SimpleNamespace(layers=[layer]))
    by_layer = ExperienceModelData._compute_subject_contract_claims(view)  # type: ignore[arg-type]
    return by_layer[layer.layer_id]


def _by_layer_year(layer_agg: Mapping[int, Any], layer: RILayer,
                   exposure_agg: Mapping[int, Any], ground_up_agg: Mapping[int, Any]
                   ) -> list[dict[str, Any]]:
    view = SimpleNamespace(
        ri_contract=SimpleNamespace(layers=[layer]),
        aggregate_subject_contract_claims={layer.layer_id: layer_agg},
        aggregate_exposures=exposure_agg,
        aggregate_ground_up_claims=ground_up_agg,
    )
    return summarize_by_layer_year(view)  # type: ignore[arg-type]


def _burn_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in settings.items() if k != "layer_id"}


def _burn_cost(layer_id: int) -> Callable[..., ModelOutput]:
    def run(layer_agg, exposure_agg, years, pattern, trend, tri, settings, layer,
            ground_up_agg) -> ModelOutput:
        return burn_cost_output(
            settings, layer_id, years["exposure"], layer_agg, exposure_agg, pattern[0],
            pattern[1], trend.claim_multiplier, trend.exposure_multiplier, tri,
            layer=layer, ground_up_agg=ground_up_agg,
        )

    return run


def _exposure_curve(settings: Mapping[str, Any], claims: Optional[Claims]) -> Any:
    return exposure_curve_choice(settings, claims)


def _exposure_curve_identity(choice: Any) -> dict[str, Any]:
    return {
        **choice.identity(),
        "notes": choice.notes,
        "fit": choice.fit_headline,
        "frames": {name: frame.to_dict("list") for name, frame in choice.extra_frames.items()},
    }


def _exposure_rating(exposures: Optional[Exposures], contract: Optional[RIContractMetadata],
                     layer: RILayer, choice: Any) -> dict[str, float]:
    return exposure_layer_shares(
        _require(exposures, "exposures"), _require(contract, "contract"), layer, choice
    )


def _ceded_sims(ground_up: Any, contract: Optional[RIContractMetadata], layer: RILayer,
                assumptions: Mapping[str, Any]) -> Any:
    return layer_simulation(
        ground_up, _require(contract, "contract"), layer, modelling_assumptions(assumptions)
    )


def _layers(order: Sequence[int], *layers: RILayer) -> list[RILayer]:
    """The layer inputs in contract order."""
    by_id = {layer.layer_id: layer for layer in layers}
    return [by_id[lid] for lid in order if lid in by_id]


def headline_metrics(outputs: Mapping[str, ModelOutput]) -> dict[str, float]:
    """The figures the "As original vs current" panel compares: every model's headline,
    prefixed by its model key."""
    metrics: dict[str, float] = {}
    for key in MODEL_KEYS:
        output = outputs.get(key)
        if output is None:
            continue
        for name, value in output.headline.items():
            if isinstance(value, (int, float)) and math.isfinite(float(value)):
                metrics[f"{key}.{name}"] = float(value)
    return metrics


# ---------------------------------------------------------------------------------------
# The graph


class PricingGraph:
    """The §5.2 DAG on a ``Graph``. ``update(inputs)`` sets every input (adding/removing
    the per-layer nodes as layers come and go) and returns the affected node names."""

    def __init__(self, memo: Optional[Memo] = None, disk: Any = None, name: str = "current"):
        self.graph = Graph(memo=memo, disk=disk, name=name)
        self.name = name
        self.layer_ids: tuple[int, ...] = ()
        self._ordered_ids: tuple[int, ...] = ()
        self.inputs = PricingInputs()
        g = self.graph
        for name_ in ("claims", "exposures", "contract", "layer_order"):
            g.input(name_)
        for key in MODEL_KEYS:
            g.input(settings_node(key))
        bc, fs, ex, ag = (settings_node(k) for k in ("burn_cost", "freq_sev", "exposure",
                                                    "aggregate"))
        g.node("years", _years, ["claims", "exposures"], key_by_value=True)
        g.node("trend", _trend, [bc, "years", "contract"], key_by_value=lambda t: t.to_dict())
        g.node("trended_claims", _trended_claims, ["claims", "trend"])
        g.node("trended_exposures", _trended_exposures, ["exposures", "trend"])
        g.node("exposure_aggregates", _exposure_aggregates, ["trended_exposures"])
        g.node("exposures_by_year", _exposures_by_year, ["exposure_aggregates"])
        g.node("ground_up_aggregates", _aggregate_by_year, ["trended_claims"])
        g.node("triangle_incurred", _triangle("incurred"), ["claims"])
        g.node("triangle_paid", _triangle("paid"), ["claims"])
        g.node("dev_settings", _dev_settings, [bc], key_by_value=True)
        g.node("dev_pattern", _dev_pattern, ["triangle_incurred", "dev_settings"])
        g.node("burn_settings", _burn_settings, [bc], key_by_value=True)
        g.node("ibner_raw", _ibner_raw, ["claims"])
        g.node(MODEL_NODES["freq_sev"],
               lambda tc, years, raw, s: freq_sev_output(s, tc, years["exposure"], raw),
               ["trended_claims", "years", "ibner_raw", fs])
        g.node("sim_fit_settings", lambda s: {"use_ibner": bool(s["use_ibner"])}, [ag],
               key_by_value=True)
        g.node("freq_sev_fits", _freq_sev_fits,
               ["trended_claims", "years", "ibner_raw", "sim_fit_settings"],
               persist=True, codec=FITS_CODEC)
        g.node("sim_settings", _sim_settings, [ag], key_by_value=True)
        # version 2: chunk streams seeded splitmix64(splitmix64(seed) ^ k) (cached runs of
        # the old seeding must not be read back from a project's disk cache).
        g.node("ground_up_sims", _ground_up, ["freq_sev_fits", "sim_settings"], version="2",
               expensive=True, persist=True, codec=GROUND_UP_CODEC, weight=_ground_up_weight)
        g.node("assumptions", assumption_values, [ag], key_by_value=True)
        g.node("exposure_curve", _exposure_curve, [ex, "claims"],
               key_by_value=_exposure_curve_identity)
        g.node("charts.claims", lambda c: claims_chart_frames(_require(c, "claims")), ["claims"])
        self._register_aggregates(())
        g.node("charts.layer",
               lambda claims, layers, exp: layer_chart_frames(claims, layers, exp.by_layer_year),
               ["claims", "layers", "experience"])
        g.node("chart_bundle", self._bundle,
               ["charts.claims", "charts.layer", *MODEL_NODES.values()])
        g.node("report", self._report,
               ["contract", "layers", *(settings_node(k) for k in MODEL_KEYS),
                *MODEL_NODES.values(), "sim_results", "freq_sev_fits", "sim_settings",
                "triangle_incurred", "triangle_paid"])

    # -- structure ------------------------------------------------------------------------

    def _add_layer_nodes(self, lid: int) -> None:
        g = self.graph
        layer = layer_node("layer", lid)
        g.input(layer)
        g.node(layer_node("ceded_claims", lid), _ceded_claims, ["trended_claims", layer])
        g.node(layer_node("layer_aggregates", lid), _aggregate_by_year,
               [layer_node("ceded_claims", lid)])
        g.node(layer_node("by_layer_year", lid), _by_layer_year,
               [layer_node("layer_aggregates", lid), layer, "exposure_aggregates",
                "ground_up_aggregates"])
        # version 2: the layer's annual terms (and, for a stop loss, the ground-up totals)
        # are applied to each year's reported loss before development -- results of the
        # per-occurrence-only burn cost must not be reused.
        # version 3: Cape Cod uses the Stanard-Buhlmann ELR (sum C / sum P/LDF) -- results
        # of the old, unit-mixing prior must not be reused.
        # version 4: the Cape Cod ELR and the weighted burn cost each sum over their own
        # selected years (cape_cod_excluded_years / weighted_excluded_years); by_year gains
        # in_cape_cod_elr, in_weighted_burn_cost and cape_cod_elr, the headline cape_cod_elr.
        g.node(layer_node("burn_cost", lid), _burn_cost(lid),
               [layer_node("layer_aggregates", lid), "exposure_aggregates", "years",
                "dev_pattern", "trend", "triangle_incurred", "burn_settings", layer,
                "ground_up_aggregates"], version="4")
        g.node(layer_node("ceded_sims", lid), _ceded_sims,
               ["ground_up_sims", "contract", layer, "assumptions"], weight=_sims_weight)
        g.node(layer_node("sim_results", lid), layer_simulation_result,
               [layer_node("ceded_sims", lid), layer])
        g.node(layer_node("exposure_rating", lid), _exposure_rating,
               ["exposures", "contract", layer, "exposure_curve"])

    def _remove_layer_nodes(self, lid: int) -> None:
        for kind in reversed(PER_LAYER):
            self.graph.remove(layer_node(kind, lid))
        self.graph.remove(layer_node("layer", lid))

    def _register_aggregates(self, ids: Sequence[int]) -> None:
        g = self.graph
        layer_inputs = [layer_node("layer", lid) for lid in ids]
        g.node("layers", _layers, ["layer_order", *layer_inputs])
        g.node("experience", self._experience,
               ["layers", "exposures_by_year", *(layer_node("by_layer_year", i) for i in ids)])
        g.node(MODEL_NODES["experience"], experience_output, ["experience"])
        g.node(MODEL_NODES["burn_cost"], self._burn_cost_model,
               [settings_node("burn_cost"), "layers", "exposure_aggregates", "years",
                "dev_pattern", "trend", "triangle_incurred",
                *(layer_node("burn_cost", i) for i in ids)])
        g.node(MODEL_NODES["exposure"], self._exposure_model,
               [settings_node("exposure"), "exposures", "layers", "exposure_curve",
                *(layer_node("exposure_rating", i) for i in ids)])
        g.node("sim_results", lambda *results: {r["layer_id"]: r for r in results},
               [layer_node("sim_results", i) for i in ids])
        g.node(MODEL_NODES["aggregate"], self._programme,
               ["layers", "sim_results", "freq_sev_fits", "sim_settings"])

    def _sync_layers(self, ids: Sequence[int]) -> None:
        unique = tuple(dict.fromkeys(ids))
        old, new = set(self.layer_ids), set(unique)
        for lid in sorted(new - old):
            self._add_layer_nodes(lid)
        if new != old:
            self._register_aggregates(sorted(new))
        for lid in sorted(old - new):
            self._remove_layer_nodes(lid)
        self.layer_ids = tuple(sorted(new))
        self._ordered_ids = unique

    # -- inputs ---------------------------------------------------------------------------

    def update(self, inputs: PricingInputs) -> set[str]:
        """Point the graph at ``inputs``; returns the derived nodes whose key changed."""
        g = self.graph
        self.inputs = inputs
        affected: set[str] = set()
        layers = {layer.layer_id: layer for layer in inputs.layers}
        before = set(g.names)
        self._sync_layers([layer.layer_id for layer in inputs.layers])
        added = set(g.names) - before
        for name, value in (("claims", inputs.claims), ("exposures", inputs.exposures)):
            affected |= g.set_input(name, value, key=inputs.keys.get(name))
        affected |= g.set_input("contract", inputs.contract)
        for lid, layer in layers.items():
            affected |= g.set_input(layer_node("layer", lid), layer)
        affected |= g.set_input("layer_order", list(self._ordered_ids))
        settings = effective_settings(inputs.settings)
        for key in MODEL_KEYS:
            affected |= g.set_input(settings_node(key), settings[key])
        return (affected | {n for n in added if not g.spec(n).is_input}) & set(g.names)

    # -- reading --------------------------------------------------------------------------

    def get(self, name: str) -> Any:
        return self.graph.get(name)

    def model_output(self, key: str) -> ModelOutput:
        """``run_model``'s contract on the graph: a model failure becomes a note; raises
        ``NotReady`` when the inputs are incomplete."""
        if not self.inputs.ready:
            raise NotReady("load claims and exposures and configure a contract with a layer")
        try:
            output: ModelOutput = self.graph.get(MODEL_NODES[key])
            return output
        except NotReady:
            raise
        except Exception as exc:
            return ModelOutput(notes=[f"{MODEL_TITLES[key]} failed: {type(exc).__name__}: {exc}"])

    def needs_worker(self, key: str) -> set[str]:
        """The expensive nodes ``key``'s output is still waiting for."""
        return self.graph.missing(MODEL_NODES[key])

    def results(self) -> PricingResults:
        """Experience rating as ``PricingResults`` (raises what the calculation raises)."""
        if not self.inputs.ready:
            raise NotReady("load claims and exposures and configure a contract with a layer")
        results: PricingResults = self.graph.get("experience")
        return results

    def chart_frames(self) -> tuple[dict[str, pd.DataFrame], dict[str, list[str]]]:
        """The input-derived chart datasets (claims, development, layer views)."""
        frames: dict[str, pd.DataFrame] = {}
        notes: dict[str, list[str]] = {}
        if self.inputs.claims is not None:
            claims_frames, notes = self.graph.get("charts.claims")
            frames.update(claims_frames)
            if self.inputs.ready:
                try:
                    frames.update(self.graph.get("charts.layer"))
                except Exception:  # no experience results: no layer charts (as before)
                    pass
        return frames, notes

    def bundle(self, outputs: Mapping[str, ModelOutput], source: str = "live") -> ChartBundle:
        frames, notes = self.chart_frames()
        return assemble_bundle(frames, notes, dict(outputs), source)

    def ground_up_job(self) -> Optional[dict[str, Any]]:
        """What the worker needs to simulate ``ground_up_sims`` for the current key (the
        fits and the simulation settings), or ``None`` when it cannot be simulated yet."""
        try:
            fits = self.graph.get("freq_sev_fits")
            sim = self.graph.get("sim_settings")
        except Exception:
            return None
        return {
            "key": self.graph.structural_key("ground_up_sims"),
            "frequency": fits["frequency"].distribution.name,
            "frequency_params": dict(fits["frequency"].parameters),
            "severity": fits["severity"].distribution.name,
            "severity_params": dict(fits["severity"].parameters),
            "n_years": sim["n_simulations"],
            "seed": sim["random_seed"],
            "chunk_size": sim["chunk_size"],
        }

    # -- aggregate node functions --------------------------------------------------------

    @staticmethod
    def _experience(layers: list[RILayer], exposures_by_year: pd.DataFrame,
                    *per_layer: list[dict[str, Any]]) -> PricingResults:
        rows = [row for layer_rows in per_layer for row in layer_rows]
        frame = pd.DataFrame(rows, columns=EXPERIENCE_COLUMNS).sort_values(
            ["layer_id", "modelling_year"], ignore_index=True
        )
        return PricingResults(by_layer_year=frame, exposures_by_year=exposures_by_year)

    def _burn_cost_model(self, settings, layers, exposure_agg, years, pattern, trend, tri,
                         *per_layer: ModelOutput) -> ModelOutput:
        layers = _require(layers or None, "layers")
        layer_id = burn_cost_layer_id(settings, layers)
        outputs = dict(zip(self.layer_ids, per_layer, strict=True))
        if layer_id in outputs:
            return outputs[layer_id]
        return burn_cost_output(  # a layer that no longer exists: no claims, as run_model
            settings, layer_id, years["exposure"], {}, exposure_agg, pattern[0], pattern[1],
            trend.claim_multiplier, trend.exposure_multiplier, tri,
        )

    def _exposure_model(self, settings, exposures, layers, choice, *per_layer) -> ModelOutput:
        shares = dict(zip(self.layer_ids, per_layer, strict=True))
        return exposure_output(settings, _require(exposures, "exposures"), layers, shares, choice)

    @staticmethod
    def _programme(layers: list[RILayer], results: Mapping[int, Mapping[str, Any]],
                   fits: Mapping[str, Any], sim: Mapping[str, Any]) -> ModelOutput:
        return aggregate_output(
            sim, _require(layers or None, "layers"), results, fits["frequency"],
            fits["severity"], fits["notes"],
        )

    @staticmethod
    def _bundle(claims_charts, layer_charts, *outputs: ModelOutput) -> ChartBundle:
        frames, notes = claims_charts
        return assemble_bundle({**frames, **layer_charts}, notes,
                               dict(zip(MODEL_NODES, outputs, strict=True)))

    @staticmethod
    def _report(contract, layers, *rest) -> dict[str, Any]:
        n = len(MODEL_KEYS)
        settings = dict(zip(MODEL_KEYS, rest[:n], strict=True))
        outputs = dict(zip(MODEL_NODES, rest[n:2 * n], strict=True))
        sim_results, fits, sim, incurred, paid = rest[2 * n:]
        report = build_report(contract, layers, settings, outputs, sim_results, fits, sim)
        report["triangles"] = {"incurred": _triangle_json(incurred),
                               "paid": _triangle_json(paid)}
        return report


def _triangle_json(tri: Triangle) -> dict[str, dict[str, Optional[float]]]:
    return {
        str(origin): {str(dev): value for dev, value in row.items()}
        for origin, row in sorted(tri.triangle.items())
    }


def build_report(
    contract: Optional[RIContractMetadata],
    layers: Iterable[RILayer],
    settings: Mapping[str, Mapping[str, Any]],
    outputs: Mapping[str, ModelOutput],
    sim_results: Mapping[int, Mapping[str, Any]],
    fits: Mapping[str, Any],
    sim: Mapping[str, Any],
) -> dict[str, Any]:
    """Everything a pricing report shows, as plain JSON types (workstream D renders it)."""
    from pyre import __version__ as pyre_version

    return {
        "contract": None if contract is None else contract.to_dict(),
        "layers": [layer.to_dict() for layer in layers],
        "settings": {k: dict(v) for k, v in settings.items()},
        "models": {k: output.to_dict() for k, output in outputs.items()},
        "headline": headline_metrics(outputs),
        "simulation": {
            "layers": {str(lid): dict(r) for lid, r in sim_results.items()},
            "frequency_fit": _fit_to_dict(fits["frequency"]),
            "severity_fit": _fit_to_dict(fits["severity"]),
            "n_simulations": sim["n_simulations"],
            "random_seed": sim["random_seed"],
            "chunk_size": sim["chunk_size"],
        },
        "provenance": {"pyre_version": pyre_version},
    }
