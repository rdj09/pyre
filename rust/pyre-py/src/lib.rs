//! Python bindings for pyRE, compiled as `pyre._core`.
use pyo3::prelude::*;

mod claims;
mod container;
pub mod convert;
mod dataclass;
mod exposures;
mod kernels;
mod simulation;
mod subclass;
mod treaty;
mod trending;
mod triangle;

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(convert::_raise_pyre_exception, m)?)?;
    treaty::register(m)?;
    claims::register(m)?;
    exposures::register(m)?;
    kernels::register(m)?;
    simulation::register(m)?;
    triangle::register(m)?;
    trending::register(m)?;
    Ok(())
}
