//! Python bindings for pyRE, compiled as `pyre._core`.
use pyo3::prelude::*;

pub mod convert;
mod treaty;

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    treaty::register(m)?;
    Ok(())
}
