# Models Module

The Models module provides actuarial and statistical modeling tools for
reinsurance pricing: experience rating, exposure rating, trending, and
aggregate loss features.

!!! note "Maturity varies by submodule"
    `experience_preparer.py` (`ExperienceModelData`) and `trending.py` are
    the stable, tested entry points — they back the
    [treaty pricing workbench](workbench.md) and have unit test coverage.
    `SeverityFit`/`FrequencyFit` (distribution fitting) and
    `AggregateFeatures`/`Simulation` (the Monte Carlo DFA engine) now have
    real, tested implementations — see [Severity and frequency
    fitting](#severity-and-frequency-fitting) and [Aggregate
    Features](#aggregate-features) below. `Selections`' credibility
    formulas are implemented and tested; the one piece still outstanding is
    wiring experience/exposure *blending* through `AggregateFeatures.run()`
    (it accepts `exposure_data`/`selections` constructor arguments for
    interface completeness but does not yet use them — see that class's
    docstring). This page says so explicitly wherever a real limitation
    remains, rather than showing a fabricated "working" example.

## Submodules

| Submodule | Files | Purpose |
|---|---|---|
| `Experience/` | `experience_preparer.py`, `trending.py` (one level up), `burn_cost.py`, `frequency_severity.py`, `pareto_rating.py`, `resampling.py`, `curve_fitting.py` | Combine claims + exposures + contract into ceded-loss results; burn-cost and frequency/severity rating |
| `Exposure/` | `exposure_curve_functions.py`, `exposure_curve_fitting.py`, `exposure_ILF_functions.py`, `exposure_ILF_fitting.py`, `exposure_rating_cost.py` | Exposure (increased limit factor / exposure curve) rating |
| `AggregateFeatures/` | `aggregate_features.py`, `selections.py`, `simulation_engine.py` | Aggregate loss distribution modelling (Monte Carlo DFA simulation) and credibility-weighted selections |

## Experience Rating

### `ExperienceModelData` — the central entry point

`ExperienceModelData` ties `Claims` + `Exposures` + `RIContract` together,
applies [trending](#trending), applies each layer's loss-to-layer function
(see [Treaty: layer loss-to-layer formulas](treaty.md#layer-loss-to-layer-formulas)),
and aggregates the result by layer and modelling year. This is the same
calculation the [treaty pricing workbench](workbench.md) runs.

```python
from datetime import date

from pyre import (
    Claim, ClaimDevelopmentHistory, Claims, ClaimsMetaData,
    Exposure, ExposureMetaData, Exposures, ExposureValues,
    RIContract, RIContractMetadata, RILayer,
    ExperienceModelData,
)
from pyre.treaty import ClaimTriggerBasis, ContractType, IndexationClauseType

# One claim that exhausts a 200k xs 100k XOL layer in its second valuation
claim = Claim(
    ClaimsMetaData(claim_id="CL001", currency="USD", contract_limit=2_000_000,
                    loss_date=date(2023, 5, 15)),
    ClaimDevelopmentHistory(
        development_months=[12, 24],
        cumulative_dev_paid=[50_000, 350_000],
        cumulative_dev_incurred=[120_000, 350_000],
    ),
)
claims = Claims([claim])

exposure = Exposure(
    ExposureMetaData(exposure_id="EXP2023", exposure_name="2023 Premium",
                        exposure_period_start=date(2023, 1, 1),
                        exposure_period_end=date(2023, 12, 31), currency="USD"),
    ExposureValues(exposure_value=1_200_000, attachment_point=0, limit=0),
)
exposures = Exposures([exposure])

metadata = RIContractMetadata(
    contract_id="C-0001", contract_description="Demo XOL", cedent_name="Acme Re",
    trigger_basis=ClaimTriggerBasis.LOD, indexation_clause=IndexationClauseType.FULL_INDEXATION,
    indexation_margin=0.0, inception_date=date(2023, 1, 1), expiration_date=date(2023, 12, 31),
    fx_rates={"USD": 1.0},
)
layer = RILayer(
    layer_id=1, layer_name="XOL Layer", layer_type=ContractType.EXCESS_OF_LOSS,
    occurrence_attachment=100_000, occurrence_limit=200_000,
    aggregate_attachment=0, aggregate_limit=0, subject_lines_of_business=["Property"],
    subject_lob_exposure_amounts=[1_200_000], full_subject_premium=0,
    written_line=1.0, signed_line=1.0, number_of_reinstatements=0, reinstatement_cost={},
)
contract = RIContract(metadata, [layer])

data = ExperienceModelData(claims, exposures, contract)
# defaults: trend factors of 1.0 for every year, base_year = contract inception year

print(data.aggregate_subject_contract_claims[1][2023])
# {'latest_paid': 200000.0, 'latest_incurred': 200000.0,
#  'claim_counts': {'Open': 1}, 'total_count': 1}
print(data.aggregate_exposures[2023])
# {'written': 1200000.0, 'earned': 1200000.0}

loss_ratio = data.aggregate_subject_contract_claims[1][2023]["latest_incurred"] / \
    data.aggregate_exposures[2023]["earned"]
print(f"Loss ratio: {loss_ratio:.1%}")  # 16.7%
```

This mirrors `tests/test_app_service.py::TestRunPricing`, which asserts
these exact figures end-to-end.

`aggregate_subject_contract_claims` holds per-occurrence ceded amounts only.
`summarize_by_layer_year(data)` (the by-layer-year table of the workbench and the Excel
export) then applies each layer's **annual terms** to `ceded_paid` and `ceded_incurred`
for each (layer, modelling year): aggregate deductible, aggregate limit or reinstatement
capacity, and for `AGGREGATE_STOP_LOSS` the year's ground-up total
(`data.aggregate_ground_up_claims`). The formulas are in
[Treaty: annual terms](treaty.md#annual-terms-aggregate-deductible-aggregate-limit-reinstatements-stop-loss);
default terms leave the sums unchanged. `BurnCostModel` applies the same annual terms to
each year's reported layer loss before developing it (see [Burn cost](#burn-cost)).

!!! note "Cached derived values"
    `trended_claims`, `trended_exposures`, `subject_contract_claims`,
    `aggregate_subject_contract_claims`, `aggregate_ground_up_claims` and
    `aggregate_exposures` are computed once and cached — treat them as read-only.
    Assigning `claims`, `exposures` or `ri_contract`, or calling
    `update_trend_factors`, drops the values that depend on it, and an in-place edit of
    a layer's occurrence terms is detected. After editing claims, exposures or the
    `Trending` object in place, call `data.invalidate_cache()`. `BurnCostModel` reads
    each aggregate once, so trending runs once per burn-cost call.

!!! note "SURPLUS_SHARE layers"
    `loss_to_layer_fn` supports `SURPLUS_SHARE` layers — it raises
    `ValueError` (not `NotImplementedError`) if `RILayer.sum_insured` is not
    set, since the per-risk cession percentage cannot be computed without it.
    See [Treaty: layer loss-to-layer formulas](treaty.md#layer-loss-to-layer-formulas)
    for the formula, and the worked example below.

#### Worked example: SURPLUS_SHARE cession

Clark (1996/2014), *Basics of Reinsurance Pricing*, uses a risk with
sum insured 1,000,000, a retained line of 100,000, and a surplus treaty
limit of 400,000 to illustrate the cession percentage:

```python
from pyre.treaty.contracts import RILayer
from pyre.treaty.contract_types import ContractType

surplus_layer = RILayer(
    layer_id=1, layer_name="Surplus Treaty", layer_type=ContractType.SURPLUS_SHARE,
    occurrence_attachment=100_000,  # retained_line
    occurrence_limit=400_000,       # surplus_limit
    aggregate_attachment=0, aggregate_limit=0,
    subject_lines_of_business=["Property"], subject_lob_exposure_amounts=[1_000_000],
    full_subject_premium=0, written_line=1.0, signed_line=1.0,
    number_of_reinstatements=0, reinstatement_cost={},
    sum_insured=1_000_000,
)

cession_pct = surplus_layer.loss_to_layer_fn(1.0) / 1.0  # treat gross_amount=1.0 as a rate
print(f"Cession: {cession_pct:.0%}")  # Cession: 40%

# A ground-up loss of 250,000 on this risk:
print(surplus_layer.loss_to_layer_fn(250_000))  # 100000.0 (= 40% of 250,000)
```

`surplus_over_retention = max(sum_insured - retained_line, 0) = 900,000`;
`ceded_portion = min(surplus_over_retention, surplus_limit) = 400,000`;
`cession = ceded_portion / sum_insured = 40%` — matching Clark's own
worked numbers. See `pyre.treaty.layer_loss_functions.surplus_share_calculation`
for the implementation.

### Trending

`Trending` moves claims/exposures from their origin year to a common base
year using pre-computed cumulative trend indices.

Each dict value is a **cumulative index relative to `base_year`**, not a
standalone annual rate — `trend_factors[base_year]` is `1.0`, and
`calculate_trend_factor` is a direct lookup into these indices (it does not
itself compound annual rates). The caller is responsible for supplying the
correct cumulative index for every year it looks up, including years before
`base_year` (e.g. with 5% p.a. compounding and `base_year=2022`, year 2020's
entry is `1 / 1.05**2`).

```python
from pyre.models.trending import Trending

trending = Trending(
    exposure_trend_factors={2021: 1.02, 2022: 1.03},
    claim_trend_factors={2021: 1.04, 2022: 1.05},
    base_year=2023,
)
trended_exposures = trending.trend_exposures(exposures)
trended_claims = trending.trend_claims(claims)
factor = trending.calculate_trend_factor(2022, for_claims=False)  # 1.03
```

Citation for the underlying method: Deters, I. (2017),
*The Mathematics of On-Leveling* —
[casact.org](https://www.casact.org/sites/default/files/database/forum_17spforum_03-deters.pdf).

### Burn cost

`BurnCostModel` wraps an `ExperienceModelData` instance and a specific layer
to produce a burn cost (ceded loss / exposure) per modelling year:

```python
from pyre.models.Experience.burn_cost import BurnCostModel

model = BurnCostModel(model_data=data, layer_id=1)
print(model.calculate_burn_cost())  # {2023: 0.16666...}
```

For each modelling year the burn cost:

1. takes the year's **reported** (undeveloped) layer loss — the sum of the per-claim ceded
   `latest_incurred`, or for an `AGGREGATE_STOP_LOSS` layer the year's ground-up
   `latest_incurred` (`data.aggregate_ground_up_claims`);
2. applies the layer's **annual terms** to it — aggregate deductible, annual capacity
   (aggregate limit, bounded by the reinstatements for an XoL layer) and stop loss — with
   the same `RILayer.annual_ceded` that `summarize_by_layer_year` uses
   ([Treaty: annual terms](treaty.md#annual-terms-aggregate-deductible-aggregate-limit-reinstatements-stop-loss));
   `model.reported_layer_losses()` returns these post-terms amounts, which equal the
   by-layer-year table's `ceded_incurred` (except a negative year total -- net recoveries --
   under default terms: the burn cost keeps it as it always did, the table shows 0);
3. **then** develops that amount with the year's projection method (chain ladder, BF,
   Cape Cod — the Cape Cod ELR is built from the post-terms amounts too, see
   [below](#cape-cod-stanardbuhlmann-and-generalised-cape-cod)) and divides the ultimate by
   the earned exposure.

!!! note "Terms before development"
    Because the terms are applied to the reported loss **before** development, a developed
    year can exceed the aggregate limit (2m reported at the 2m limit, developed by 1.25,
    gives 2.5m), and a year inside the aggregate deductible stays at 0 under chain ladder
    however large its development factor. That is the chosen convention. Default terms
    (aggregate deductible 0, aggregate limit 0, no reinstatements) leave the numbers as they
    were. Hand-computed cases: `tests/test_burn_cost_terms.py`.

#### Cape Cod (Stanard–Bühlmann) and generalised Cape Cod

Per modelling year `j`: `C_j` the reported layer loss after the annual terms (at the year's
own cost level), `T_j` the trend factor from that level to the projection level, `P_j` the
on-level exposure, `LDF_j` the cumulative development factor to ultimate at the year's
current age (the factor chain ladder uses) and `q_j = 1 / LDF_j` the reported fraction, so
`P_j × q_j` is the year's used-up exposure.

`SIMPLE_CAPE_COD` (Stanard 1985; Bühlmann 1983) estimates one expected loss ratio from the
selected years `S` (every year unless you choose) and projects each year by
Bornhuetter–Ferguson with it (`cape_cod_prior_algo`, `cape_cod_method`; `selected=` is the
choice of `S`, one flag per year):

- `ELR = Σ_{j∈S} T_j × C_j / Σ_{j∈S} P_j × q_j` (projection level)
- `IBNR_i = ELR × P_i × (1 − q_i)`, `U_i = T_i × C_i + IBNR_i` (projection level; at year
  `i`'s own level, `C_i + IBNR_i / T_i`) — for **every** Cape Cod year `i`, in `S` or not
- identity: `Σ_{i∈S} U_i = ELR × Σ_{i∈S} P_i` when the years of `S` all use Cape Cod, so the
  burn-cost rate `Σ U / Σ P` of the selected years is the ELR (a year left out of `S` is
  projected with an ELR it is not part of, so it is outside the identity).

`GENERALISED_CAPE_COD` (Gluck 1997, *Balancing Development and Trend in Loss Reserve
Analyses*) gives year `i` its own ratio,
`ELR_i = Σ_{j∈S} w_ij × T_j × C_j / Σ_{j∈S} w_ij × P_j × q_j` with
`w_ij = exp(−decay_factor × |t_i − t_j|)` (`t` = the years). The target year `i` need not be
in `S`: it gets `ELR_i` from the selected years, weighted by their distance from it.
`decay_factor = 0` is the standard method; as it grows `ELR_i → T_i C_i / (P_i q_i)` (for
`i ∈ S`) and `U_i → C_i × LDF_i` (chain ladder).

In `BurnCostModel`, `C_j` and `P_j` are `ExperienceModelData`'s trended aggregates — already
at the projection level (`Trending` applies the claim and exposure trends once) — so
`T_j = 1` and every ultimate and burn cost is at the projection level. `S` is
`cape_cod_years` (default `None`: every year) among the years with claims for the layer and a
positive earned exposure (`model.cape_cod_elr_years()`; a year not in the data is ignored);
`model.cape_cod_elr()` is the ELR and `model.cape_cod_elrs()` the ELR each Cape Cod year is
projected with. The decay factor is 0 there, so both Cape Cod methods agree. A negative
reported year counts as it is; an `LDF < 1` is allowed (`q > 1`: a negative IBNR); a
non-positive LDF raises `ValueError` in the functions (`BurnCostModel` then projects its Cape
Cod years by chain ladder, as before). `Σ_{j∈S} P q = 0` (no year selected, no exposure, or
nothing reported) raises `ValueError` — from `calculate_burn_cost` too, when a year uses Cape
Cod: the workbench shows that as a note and leaves the Cape Cod years without a burn cost.
Hand-computed cases: `tests/test_cape_cod_stanard_buhlmann.py` and, for the selection,
`tests/test_cape_cod_year_selection.py`.

```python
model = BurnCostModel(data, layer_id=1, development_pattern=ldfs,
                      cape_cod_years=[2020, 2022, 2023])   # 2021 out of the ELR
model.cape_cod_elr()          # Σ C / Σ P q over 2020, 2022, 2023
model.calculate_burn_cost()   # 2021 still projected with that ELR
```

!!! note "Corrected Cape Cod prior"
    Before this correction the prior was `Σ T C LDF / P` (a sum of loss ratios) over
    `Σ P / LDF` (an amount): the units did not match, the prior was near zero and so was the
    Cape Cod IBNR. Burn costs projected with Cape Cod change accordingly; chain ladder and BF
    with a given a priori do not.

Projection method selection (`ProjectionMethods`), year weighting, a priori
loss ratios, development patterns and the Cape Cod years are constructor arguments — see
the API reference below for the full parameter set. The year weighting is not used by
`calculate_burn_cost`; the workbench's **weighted burn cost** is
`Σ_{i∈W} weight_i × burn_cost_i / Σ_{i∈W} weight_i` over its own selection `W` of years, chosen
independently of the Cape Cod years `S` (an excluded year contributes nothing, whatever its
weight). The standalone functions
`chainladder_method`, `bf_method` (Bornhuetter–Ferguson), `cape_cod_method`,
and `generalised_cape_cod_method` in the same module implement those
projection methods individually.

### Severity and frequency fitting

`SeverityFit` and `FrequencyFit` (in `frequency_severity.py`) fit parametric
distributions and return a `FitResult` (`distribution`, `parameters`,
`log_likelihood`, `aic`) per requested distribution:

```python
from pyre.enums import SeverityDistribution, FrequencyDistribution
from pyre.models.Experience.frequency_severity import SeverityFit, FrequencyFit

severity_results = SeverityFit(
    distributions=[SeverityDistribution.LOGNORMAL, SeverityDistribution.PARETO],
    data=data,  # an ExperienceModelData instance
    ibner_dev_pattern={2023: 1.0},
).fit()
best_severity = min(severity_results, key=lambda r: r.aic)

frequency_results = FrequencyFit(
    distributions=[FrequencyDistribution.POISSON, FrequencyDistribution.NEGATIVE_BINOMIAL],
    claim_counts=[3, 5, 2, 7],
).fit()
```

`SeverityFit.fit()` supports `LOGNORMAL` (method of moments) and `PARETO`
(single-parameter, maximum likelihood); `FrequencyFit.fit()` supports
`POISSON` (maximum likelihood) and `NEGATIVE_BINOMIAL` (method of moments,
requires overdispersed data — raises `ValueError` otherwise). Both raise
`NotImplementedError` for any other enum member (e.g.
`SeverityDistribution.OTHER`). See Klugman, Panjer & Willmot, *Loss Models:
From Data to Decisions*, 4th ed., Ch. 13 "Parameter Estimation", for the
estimation methods (already cited in the module's docstrings).

`SeverityFit`'s `ibner_dev_pattern` argument is designed to be populated
from `IBNERPatternExtractor.get_IBNER_pattern()`
(`pyre.claims.triangles` — see [Claims](claims.md#working-with-claims-triangles)).
Its N-triangle/D-triangle terminology follows the underlying method in
Schnieper, R. (1991), *Separating True IBNR and IBNER Claims*, ASTIN
Bulletin, 21(1), pp. 111-127 —
[casact.org](https://www.casact.org/sites/default/files/database/astin_vol21no1_111.pdf).
`IBNERPatternExtractor` approximates that method using only the
aggregated cumulative triangle rather than claim-level detail — see its
class docstring for the exact divergence, checked against Schnieper's own
worked numerical example in the paper.

## Exposure Rating

### Exposure curves

`exposure_curve_functions.py` implements three curve families used to
distribute loss cost across a layer relative to total sum insured:

```python
from pyre.models.Exposure.exposure_curve_functions import (
    mbbefd_curve, mixed_exponential_curve, riebesell_curve, swissRe_c_values,
)

# MBBEFD (Bernegger exposure curve), using a published Swiss Re c-value
g_value = mbbefd_curve(swissRe_c_values.COMMERCIAL_LINES_MEDIUM, curve_position=0.5)

# Riebesell power-curve approximation (z = ILF base for doubling the limit)
riebesell_value = riebesell_curve(attachment=0, limit=1_000_000, z_value=0.1, base_limit=1_000_000)
```

Citations (in source): Bernegger, S. (1997), *The Swiss Re Exposure
Curves and the MBBEFD Distribution Class* —
[casact.org](https://www.casact.org/sites/default/files/2021-03/8_Bernegger.pdf);
mixed-exponential fitting — [casact.org](https://www.casact.org/sites/default/files/database/proceed_proceed99_99578.pdf).
`ExposureCurveFitter` (`exposure_curve_fitting.py`) fits these curves to
empirical data but requires `scipy`, which is **not** installed by default
(see `test_exposure_curve_fitting.py`, always skipped/ignored in this repo's
test runs).

### Increased Limit Factors (ILFs)

```python
from pyre.models.Exposure.exposure_ILF_functions import pareto_ilf, power_ilf

# Pareto-distribution ILF moving from a 1M to a 5M limit
ilf = pareto_ilf(limit_1=1_000_000, limit_2=5_000_000, alpha=2.0, x_m=1.0)

# Simple power-curve ILF
ilf_power = power_ilf(limit=5_000_000, basic_limit=1_000_000, power_parameter=0.3)
```

`ILFFitter` (`exposure_ILF_fitting.py`) fits power-curve or Pareto ILF
parameters to observed `(limit, ILF)` pairs — its Pareto fit also requires
`scipy`.

### `ExposureModel`

`ExposureModel.calculate_exposure_curve(curve_type, parameters, position)`
is a thin dispatcher over the three curve functions above, driven by an
`ExposureCurveType` enum:

```python
from pyre.models.Exposure.exposure_rating_cost import ExposureModel
from pyre.models.Exposure.exposure_curve_functions import ExposureCurveType, swissRe_c_values

exposure_model = ExposureModel(
    exposures=exposures, ri_contract=contract,
    selected_curve=ExposureCurveType.MBBEFD,
    curve_parameters={"curve": swissRe_c_values.COMMERCIAL_LINES_MEDIUM},
)
value = exposure_model.calculate_exposure_curve(
    ExposureCurveType.MBBEFD, exposure_model._curve_parameters, position=0.5
)
```

`ExposureModel._calculate_single_exposure_share` (the per-risk,
stacking-aware share-of-layer calculation cited from
[casact.org](https://www.casact.org/sites/default/files/presentation/reinsure_2009_handouts_cs1-rosin.pdf))
now calls curves through the uniform `calculate_curve(curve_type, parameters,
position)` adapter (`exposure_curve_functions.calculate_curve`), so the
curve-call signature mismatch that previously broke `RIEBESELL`/
`MIXED_EXPONENTIAL` is fixed — all three `ExposureCurveType` members work.
`ExposureModel.calculate_ilf_adjusted_rate` additionally supports scaling a
base-limit rate to a target limit via an optional `ilf_function`, as a
separate, additive adjustment layered on top of the curve-based share.

Known remaining limitations: `_calculate_single_exposure_share` only
considers each layer's `occurrence_attachment`/`occurrence_limit` (aggregate
layer limits are not reflected in the per-risk share), and it divides by
`total_insured_value`, which raises `ZeroDivisionError` for a policy with
`attachment_point + limit == 0`. It remains `_`-prefixed/internal and is
not documented as a stable public API here.

## Aggregate Features

`AggregateFeatures` (`aggregate_features.py`) orchestrates a frequency/severity
fit from experience data into a Monte Carlo `Simulation` and returns its
`SimulationResults`:

```python
from pyre.models.AggregateFeatures.aggregate_features import AggregateFeatures, ModellingAssumptions

assumptions = ModellingAssumptions(
    cost_of_capital=0.10, required_rate_of_return=0.12,
)
features = AggregateFeatures(
    experience_data=data,  # an ExperienceModelData instance
    exposure_data=exposure_model,  # an ExposureModel instance
    selections=selections,  # a Selections instance
    assumptions=assumptions,
)
results = features.run(n_simulations=10_000)
```

`Simulation` (`simulation_engine.py`) is a fully implemented Monte Carlo
DFA engine: it samples claim counts and severities from the fitted
`FrequencyFit`/`SeverityFit` distributions (`POISSON`/`NEGATIVE_BINOMIAL`
and `LOGNORMAL`/`PARETO` respectively — the same ones `SeverityFit`/
`FrequencyFit` support, see
[above](#severity-and-frequency-fitting)), applies each layer's
occurrence and annual terms, and computes `loss_cost`, `required_capital` (VaR or
TVaR, per `ModellingAssumptions.use_tvar`), `investment_return`,
`cashflows`, `profit_commission`, `retrocession_benefits`/
`retrocession_cost`, `reinstatement_premium_factor`, and `required_premium_layer`/
`required_premium_programme`.

`AggregateFeatures.run()` currently only
drives experience-side fitting through `Simulation` — it accepts
`exposure_data`/`selections` constructor arguments for interface
completeness but does not yet blend them in via `Selections`' credibility
weighting (that blended run is separate, out-of-scope work — see the
class's own docstring).

`Selections` and its `CredibilityWeight` helper (`selections.py`)
implement standard credibility formulas (limited fluctuation, Bühlmann,
Bühlmann–Straub, greatest-accuracy, and Bayesian credibility) for blending
experience and exposure rating indications — see the class docstrings and
API reference below for exact signatures.

### Simulation in two stages

Sampling and layer application are separate, so a layer edit never re-samples:

1. **Ground-up sampling** — `pyre._core.simulate_ground_up(freq, freq_params, sev,
   sev_params, n_years, seed=None, chunk_size=None)` returns a `GroundUpLosses`
   (`pyre.models.AggregateFeatures.GroundUpLosses`): an immutable, picklable CSR block
   with `n_years`, `year_offsets` (`n_years + 1` offsets), `losses`, `year(i)`,
   `annual_totals()`, `concat(parts)` and `to_dict`/`from_dict`.
2. **Layer application** — `pyre._core.apply_layers(ground_up, layers)` returns
   `{layer_id: {"ceded": [...], "reinstatement_premium_factor": [...]}}`, one entry per
   year, using the [annual terms](treaty.md#annual-terms-aggregate-deductible-aggregate-limit-reinstatements-stop-loss).

Seeding: `chunk_size=None` uses one PCG64 stream seeded with `seed` — the stream the
one-shot `simulate_ceded_losses` has always used, so default-term results are
unchanged. With `chunk_size=c`, chunk `k` (`c` years) uses its own stream seeded with
`splitmix64(splitmix64(seed) ^ k)` (the seed is mixed first, so nearby seeds such as 42
and 43 never share a chunk's years); `simulate_ground_up_chunk(freq, freq_params, sev,
sev_params, seed, k, c)` computes one chunk, and concatenating chunks `0..m-1` equals
`simulate_ground_up(.., m * c, seed, c)` exactly (shorter runs are prefixes of longer
ones). That lets a background worker stream partial results that end at the one-shot
answer.

`Simulation.run()` does both stages and keeps the ground-up losses as
`simulation.ground_up`. `Simulation.from_ground_up(ground_up, ri_contract, assumptions)`
and `simulation.with_contract(new_contract)` run stage 2 only:

```python
from pyre.models.AggregateFeatures import Simulation

sim = features.simulate(n_simulations=10_000, random_seed=42)  # fits, samples, applies
cheaper = sim.with_contract(edited_contract)                   # same years, new layers
print(cheaper.output().required_premium_layer)
```

`AggregateFeatures.fit_distributions()` returns the `(frequency_fit, severity_fit)`
pair on its own; it depends only on the data, never on layer terms.

### Required premium

`required_premium_layer` is the deposit premium `P`. With `numerator` = loss cost +
capital charge − investment credit + net retrocession cost + profit commission, and
reinstatement premium `f × P` expected at `E[f] × P`, expected income net of expenses is
`P (1 + E[f]) (1 − expense_ratio)`. Equating it to `numerator` gives the closed form

`P = numerator / ((1 − expense_ratio) × (1 + E[f]))`

where `expense_ratio = acquisition_cost_ratio + brokerage_cost_ratio` and `E[f]` is
`Simulation.reinstatement_premium_factor()` (also in `SimulationResults`). Without paid
reinstatements `E[f] = 0` and this is the familiar `numerator / (1 − expense_ratio)`.
Capital stays on the ceded-loss distribution — reinstatement income is not netted
against it, which is conservative. Clark (1996/2014), *Basics of Reinsurance Pricing*,
covers the reinstatement and stop-loss conventions.

## API Reference

::: pyre.models.Experience.experience_preparer

::: pyre.models.Experience.burn_cost

::: pyre.models.Experience.curve_fitting

::: pyre.models.Experience.frequency_severity

::: pyre.models.Experience.pareto_rating

::: pyre.models.Experience.resampling

::: pyre.models.Exposure.exposure_curve_functions

::: pyre.models.Exposure.exposure_curve_fitting

::: pyre.models.Exposure.exposure_ILF_functions

::: pyre.models.Exposure.exposure_ILF_fitting

::: pyre.models.Exposure.exposure_rating_cost

::: pyre.models.AggregateFeatures.aggregate_features

::: pyre.models.AggregateFeatures.selections

::: pyre.models.AggregateFeatures.simulation_engine

::: pyre.models.trending
