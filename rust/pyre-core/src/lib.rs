//! Pure-Rust actuarial kernels for pyRE. Contains no Python types; the
//! `pyre-py` crate wraps this for Python as `pyre._core`.

pub mod claims;
pub mod credibility;
pub mod curve_fitting;
pub mod exposure_curves;
pub mod exposures;
pub mod fits;
pub mod simulation;
pub mod treaty;
pub mod trending;
pub mod triangle;

use std::fmt;

/// Errors raised by pure-Rust kernels; the binding layer maps them to Python exceptions.
#[derive(Debug, Clone, PartialEq)]
pub enum CoreError {
    /// A SURPLUS_SHARE layer was evaluated without `sum_insured`.
    MissingSumInsured { layer_id: i64 },
}

impl fmt::Display for CoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            CoreError::MissingSumInsured { layer_id } => {
                write!(
                    f,
                    "SURPLUS_SHARE layer {layer_id} requires sum_insured to be set"
                )
            }
        }
    }
}

impl std::error::Error for CoreError {}
