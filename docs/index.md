# pyRE - Python Reinsurance

## Overview
`pyre` is a comprehensive Python package designed to provide pricing tools and utilities for non-life reinsurance professionals. It offers a wide range of actuarial and statistical methods for analyzing claims data, managing exposures, and pricing reinsurance contracts.

## Features
- **Claims Analysis**: Tools for managing and analyzing claims data, including development triangles and IBNER pattern extraction
- **Exposure Management**: Classes for handling exposure data with various bases (earned, written)
- **Treaty Modeling**: Functionality for modeling reinsurance contracts and layers
- **Experience Rating**: Methods for burn cost analysis, frequency-severity modeling, and curve fitting
- **Rate Monitoring**: Tools for tracking rate adequacy and rate changes
- **Treaty Pricing Workbench**: An optional [Panel](https://panel.holoviz.org/) dashboard for configuring a contract, loading claims/exposures, and viewing ceded-loss results — see [Treaty Pricing Workbench](workbench.md)

## Installation

Install a prebuilt wheel from [GitHub Releases](https://github.com/rdj09/pyre/releases)
(no Rust toolchain needed; one `abi3` wheel per platform covers Python 3.10+):

```bash
pip install pyre-0.0.1-<platform>.whl
```

Building from source needs a [Rust toolchain](https://rustup.rs/) and
[maturin](https://www.maturin.rs/):

```bash
git clone https://github.com/rdj09/pyre.git
cd pyre
pip install maturin
maturin develop --release     # compiles the Rust core into src/pyre/_core*
pip install -e ".[panel,excel]"   # optional extras (maturin does not install them)
```

Optional extras: `[panel]` for the [Treaty Pricing Workbench](workbench.md), `[excel]`
for headless Excel I/O, `[panel,excel]` for both (the latter is required for
the workbench's "Export to Excel" button).

The core `pyre` package has **zero runtime Python dependencies**; the numerical
core is a compiled Rust extension (`pyre._core`), shipped inside the wheel.

## Quick Start
Here's a simple example of how to use the package to analyze claims data:

```python
# Import the claims module
from pyre.claims.claims import Claim, Claims, ClaimsMetaData, ClaimDevelopmentHistory
from pyre.claims.triangles import Triangle
from datetime import date

# Create a claim with metadata and development history
# (contract_limit must be set -- it defaults to 0.0, which would silently
# cap every value below to zero in the triangle built from it)
metadata = ClaimsMetaData(
    claim_id="CL001",
    currency="USD",
    contract_limit=1_000_000,
    loss_date=date(2022, 1, 15),
    report_date=date(2022, 2, 1),
    line_of_business="Property"
)

development = ClaimDevelopmentHistory(
    development_months=[0, 3, 6, 9, 12],
    cumulative_dev_paid=[0, 10000, 25000, 40000, 50000],
    cumulative_dev_incurred=[100000, 90000, 75000, 60000, 50000]
)

claim = Claim(metadata, development)

# Create a collection of claims
claims_collection = Claims([claim])

# Create a triangle from claims data
triangle = Triangle.from_claims(claims_collection, value_type="incurred")

# Calculate age-to-age factors
factors = triangle.calculate_age_to_age_factors()
print(factors)
```

See [Claims](claims.md#working-with-claims-triangles) for the full triangle
walkthrough, including IBNER extraction and curve fitting.

## Directory Structure
```
pyre/
├── docs/               # Documentation
├── src/                # Source code
│   └── pyre/
│       ├── claims/     # Claims analysis tools
│       ├── exposures/  # Exposure management
│       ├── models/     # Pricing models
│       ├── treaty/     # Reinsurance contract modeling
│       └── rate_monitoring/ # Rate monitoring tools
└── tests/              # Test suite
```

## Contributing
Contributions are welcome! Please follow these steps:
1. Fork the repository.
2. Create a new branch for your feature or bug fix.
3. Submit a pull request with a detailed description of your changes.

## License
`pyre` is distributed under the terms of the [MIT](https://spdx.org/licenses/MIT.html) license.
