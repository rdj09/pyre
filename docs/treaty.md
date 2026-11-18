# Treaty Module

The Treaty module provides tools for modeling reinsurance contracts and layers. It includes classes for representing different types of reinsurance contracts, their metadata, and methods for calculating recoveries.

## Layer loss-to-layer formulas

`RILayer.loss_to_layer_fn(gross_amount)` dispatches on `layer_type` to one of
the functions in `treaty/layer_loss_functions.py`:

| `ContractType` | Formula | Notes |
|---|---|---|
| `EXCESS_OF_LOSS`, `AGGREGATE_STOP_LOSS` | `max(min(gross − attachment, limit), 0)` | Standard XOL layer recovery. |
| `FRANCHISE_DEDUCTIBLE` | `gross if gross > attachment else 0`, capped at `limit` | Franchise deductible: whole loss ceded once attachment is pierced, not just the excess. |
| `QUOTA_SHARE` | `cession × gross` | `RILayer.cession` defaults to `1.0` (the whole loss). Before the annual-terms change a QS layer ignored its cession and always ceded the whole loss. |
| `SURPLUS_SHARE` | `ceded = min(max(sum_insured − retained_line, 0), surplus_limit) / sum_insured * gross` | Per-risk cession percentage capped at the surplus treaty's limit (`retained_line` = `occurrence_attachment`, `surplus_limit` = `occurrence_limit`). Requires `RILayer.sum_insured` to be set — `loss_to_layer_fn` raises `ValueError` if it is `None`. See `layer_loss_functions.surplus_share_calculation`. |

These are **per-occurrence** formulas. The layer's annual terms are applied on top,
once per year — see the next section.

Reference: Clark, D.R. (1996/2014), *Basics of Reinsurance Pricing*, CAS Study
Note — [casact.org](https://www.casact.org/sites/default/files/old/studynotes_clark_2014.pdf).

## Annual terms: aggregate deductible, aggregate limit, reinstatements, stop loss

For each year (each simulated year in `Simulation`, each modelling year in
`summarize_by_layer_year` and in `BurnCostModel`) a layer's ceded loss is:

1. Per-occurrence recoveries `r_i = loss_to_layer_fn(x_i)` for the year's ground-up
   losses `x_i` (table above).
2. `AGGREGATE_STOP_LOSS`: the annual ground-up sum `S = Σ x_i`, then
   `C = min(max(S − aggregate_attachment, 0), cap)`. The occurrence terms are ignored.
3. Every other type: `R = Σ r_i`, then `C = min(max(R − aggregate_attachment, 0), cap)`.
4. The annual capacity `cap`, with `L = occurrence_limit` and `k = number_of_reinstatements`
   (counted only for an `EXCESS_OF_LOSS` or `FRANCHISE_DEDUCTIBLE` layer; `k = 0` for every
   other type):

   | `aggregate_limit` | `k` | `cap` |
   |---|---|---|
   | > 0 | > 0 | `min(aggregate_limit, L × (1 + k))` |
   | > 0 | 0 | `aggregate_limit` |
   | 0 | > 0 | `L × (1 + k)` |
   | 0 | 0 | unlimited |

   The reinstatements bound the capacity even when the aggregate limit is larger: 1m xs 1m
   with one reinstatement and an aggregate limit of 5m can pay at most 2m a year. So the
   legacy `aggregate_limit = 0` with no reinstatements stays unlimited, and default terms
   give exactly the old numbers.
5. Reinstatement premium factor, pro rata as to amount (not time), with
   `L = occurrence_limit`, `k = number_of_reinstatements` and
   `rate_j = reinstatement_cost[j]` (a missing `j` is a free reinstatement):

   `f = Σ_{j=1..k} rate_j × min(max(C − (j−1)·L, 0), L) / L`

   Reinstatement premium = `f × deposit premium`. Reinstatements apply only to the XoL
   family (`EXCESS_OF_LOSS`, `FRANCHISE_DEDUCTIBLE`); on a proportional layer or a
   stop loss `number_of_reinstatements` is ignored and `f = 0`.

`RILayer` exposes the annual terms directly:

| Member | Returns |
|---|---|
| `aggregate_capacity` | `cap` from step 4 (`inf` when unlimited); the workbench's layer-erosion chart measures against it too |
| `annual_ceded(recoveries_total, ground_up_total)` | `C` from steps 2–3 (uses `ground_up_total` for a stop loss, `recoveries_total` otherwise) |
| `reinstatement_premium_factor(annual_ceded)` | `f` from step 5 |

Worked example — 100 xs 50, two reinstatements, the first at 100% and the second at 50%
(`cap = 100 × 3 = 300`):

```python
from pyre.treaty import ContractType, RILayer

layer = RILayer(
    layer_id=1, layer_name="100 xs 50", layer_type=ContractType.EXCESS_OF_LOSS,
    occurrence_attachment=50, occurrence_limit=100,
    aggregate_attachment=0, aggregate_limit=0,
    subject_lines_of_business=[], subject_lob_exposure_amounts=[],
    full_subject_premium=0, written_line=1.0, signed_line=1.0,
    number_of_reinstatements=2, reinstatement_cost={1: 1.0, 2: 0.5},
)
# A year with losses 200 and 130: r = 100 + 80, so R = 180.
c = layer.annual_ceded(180.0, 330.0)       # 180.0 (below cap 300)
f = layer.reinstatement_premium_factor(c)  # 1.0 * 100/100 + 0.5 * 80/100 = 1.4
```

In experience rating the terms apply to each modelling year's **reported** losses.
`BurnCostModel` applies them before development: it develops the post-terms reported
amount, so a developed year can exceed the aggregate limit (or sit above 0 under BF inside
the aggregate deductible). That is the chosen convention — see
[Models: burn cost](models.md#burn-cost).

The same terms run in Rust over many years at once: `pyre._core.apply_layers(ground_up,
layers)` returns `{layer_id: {"ceded": [...], "reinstatement_premium_factor": [...]}}`
(see [Models: Aggregate Features](models.md#aggregate-features)). Every formula above
has a hand-computed test in `tests/test_engine_terms.py` and in the Rust unit tests of
`rust/pyre-core/src/treaty.rs`.

## Core Classes

### Treaty Data Structure

The module provides a hierarchical structure for representing reinsurance contracts:

- `ContractType`: An enumeration defining different types of reinsurance contracts (Quota Share, Excess of Loss, etc.)
- `ClaimTriggerBasis`: An enumeration defining different claim trigger bases
- `IndexationClauseType`: An enumeration defining different types of indexation clauses
- `RILayer`: Represents a reinsurance layer with properties like attachment points, limits, etc.
- `RIContractMetadata`: Contains metadata about reinsurance contracts
- `RIContract`: Combines metadata and layers to represent a complete reinsurance contract

## Examples

### Creating and Working with Reinsurance Contracts

```python
from pyre.treaty.contracts import RIContract, RIContractMetadata, RILayer, ClaimTriggerBasis, IndexationClauseType
from pyre.treaty.contract_types import ContractType
from datetime import date

# Create contract metadata
metadata = RIContractMetadata(
    contract_id="XL001",
    contract_description="Property Cat XL",
    cedent_name="ABC Insurance",
    trigger_basis=ClaimTriggerBasis.LOD,  # Losses Occurring During (-> accident year)
    indexation_clause=IndexationClauseType.FULL_INDEXATION,
    indexation_margin=0.0,
    inception_date=date(2022, 1, 1),
    expiration_date=date(2022, 12, 31),
    fx_rates={"USD": 1.0, "EUR": 1.1, "GBP": 1.3}
)

# Create a reinsurance layer
layer = RILayer(
    layer_id=1,
    layer_name="First Layer",
    layer_type=ContractType.EXCESS_OF_LOSS,
    occurrence_attachment=10000000,
    occurrence_limit=20000000,
    aggregate_attachment=0,
    aggregate_limit=0,  # Unlimited
    subject_lines_of_business=["Property"],
    subject_lob_exposure_amounts=[100000000],
    full_subject_premium=5000000,
    written_line=1.0,
    signed_line=0.1,  # 10% share
    number_of_reinstatements=1,
    reinstatement_cost={1: 1.0}  # 100% of premium for the first reinstatement
)

# Create a reinsurance contract
contract = RIContract(metadata, [layer])

# Access contract properties
print(f"Contract ID: {contract.contract_meta_data.contract_id}")
print(f"Contract Description: {contract.contract_meta_data.contract_description}")
print(f"Contract Period: {contract.contract_meta_data.inception_date} to {contract.contract_meta_data.expiration_date}")

# Access layer properties (layer_ids is a property, not a method)
for layer_id in contract.layer_ids:
    layer = contract.layers[layer_id - 1]  # Layer IDs are 1-based
    print(f"Layer {layer.layer_id}: {layer.layer_name}")
    print(f"  Attachment: {layer.occurrence_attachment}")
    print(f"  Limit: {layer.occurrence_limit}")
    print(f"  Written Line Premium: {layer.written_line_premium}")  # property
    print(f"  Signed Line Premium: {layer.signed_line_premium}")  # property

# Calculate recovery for a loss
loss_amount = 25000000
layer_recovery = layer.loss_to_layer_fn(loss_amount)
print(f"Recovery for loss of {loss_amount}: {layer_recovery}")
```

### Working with Multiple Layers

```python
from pyre.treaty.contracts import RIContract, RILayer
from pyre.treaty.contract_types import ContractType

# Assuming we have a contract metadata object called 'contract_metadata'

# Create multiple layers for a property cat program
layers = [
    RILayer(
        layer_id=1,
        layer_name="Layer 1: 10m xs 10m",
        layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=10000000,
        occurrence_limit=10000000,
        aggregate_attachment=0,
        aggregate_limit=20000000,  # 2 full limit losses
        subject_lines_of_business=["Property"],
        subject_lob_exposure_amounts=[100000000],
        full_subject_premium=2000000,
        written_line=1.0,
        signed_line=0.15,  # 15% share
        number_of_reinstatements=1,
        reinstatement_cost={"1": 1.0}
    ),
    RILayer(
        layer_id=2,
        layer_name="Layer 2: 30m xs 20m",
        layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=20000000,
        occurrence_limit=30000000,
        aggregate_attachment=0,
        aggregate_limit=60000000,  # 2 full limit losses
        subject_lines_of_business=["Property"],
        subject_lob_exposure_amounts=[100000000],
        full_subject_premium=3000000,
        written_line=1.0,
        signed_line=0.1,  # 10% share
        number_of_reinstatements=1,
        reinstatement_cost={"1": 1.0}
    ),
    RILayer(
        layer_id=3,
        layer_name="Layer 3: 50m xs 50m",
        layer_type=ContractType.EXCESS_OF_LOSS,
        occurrence_attachment=50000000,
        occurrence_limit=50000000,
        aggregate_attachment=0,
        aggregate_limit=100000000,  # 2 full limit losses
        subject_lines_of_business=["Property"],
        subject_lob_exposure_amounts=[100000000],
        full_subject_premium=1500000,
        written_line=1.0,
        signed_line=0.05,  # 5% share
        number_of_reinstatements=1,
        reinstatement_cost={"1": 1.0}
    )
]

# Create a reinsurance contract with multiple layers
contract = RIContract(contract_metadata, layers)

# Calculate total premium
total_premium = sum(layer.signed_line_premium for layer in contract.layers)
print(f"Total premium for all layers: {total_premium}")

# Calculate recovery for a large loss across multiple layers
# Note: loss_to_layer_fn raises ValueError for SURPLUS_SHARE layers that
# don't have RILayer.sum_insured set -- wrap in try/except if a contract
# might contain one without that field populated.
loss_amount = 75000000
total_recovery = 0
for layer in contract.layers:
    layer_recovery = layer.loss_to_layer_fn(loss_amount)
    total_recovery += layer_recovery
    print(f"Layer {layer.layer_id} recovery: {layer_recovery}")

print(f"Total recovery for loss of {loss_amount}: {total_recovery}")
```

## API Reference

::: pyre.treaty.contracts

::: pyre.treaty.contract_types

::: pyre.treaty.layer_loss_functions