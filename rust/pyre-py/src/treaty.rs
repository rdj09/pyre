//! Bindings for the scalar layer loss functions.
use pyo3::prelude::*;
use pyre_core::treaty;

#[pyfunction]
fn xol_calculation(gross_amount: f64, attachment: f64, limit: f64) -> f64 {
    treaty::xol(gross_amount, attachment, limit)
}

#[pyfunction]
fn qs_calculation(gross_amount: f64, cession: f64) -> f64 {
    treaty::qs(gross_amount, cession)
}

#[pyfunction]
fn franchise_calculation(gross_amount: f64, attachment: f64, limit: f64) -> f64 {
    treaty::franchise(gross_amount, attachment, limit)
}

#[pyfunction]
fn surplus_share_calculation(
    gross_amount: f64,
    sum_insured: f64,
    retained_line: f64,
    surplus_limit: f64,
) -> f64 {
    treaty::surplus_share(gross_amount, sum_insured, retained_line, surplus_limit)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(xol_calculation, m)?)?;
    m.add_function(wrap_pyfunction!(qs_calculation, m)?)?;
    m.add_function(wrap_pyfunction!(franchise_calculation, m)?)?;
    m.add_function(wrap_pyfunction!(surplus_share_calculation, m)?)?;
    Ok(())
}
