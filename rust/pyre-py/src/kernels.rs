//! Bindings for the curve-fitting kernels in `pyre_core::curve_fitting`.
use pyo3::exceptions::{PyOverflowError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use pyre_core::curve_fitting::{self, CurveError};

/// Map a kernel error to the Python exception (type and message) the old code raised.
pub(crate) fn curve_err(e: CurveError) -> PyErr {
    let msg = e.to_string();
    match e {
        CurveError::ZeroDivision | CurveError::FloatZeroDivision => {
            PyZeroDivisionError::new_err(msg)
        }
        CurveError::MathDomain => PyValueError::new_err(msg),
        CurveError::MathRange | CurveError::PowRange => PyOverflowError::new_err(msg),
    }
}

#[pyfunction]
fn linear_regression(x: Vec<f64>, y: Vec<f64>) -> PyResult<(f64, f64)> {
    curve_fitting::linear_regression(&x, &y).map_err(curve_err)
}

#[pyfunction]
fn exponential_fit(age_to_age_factors: Vec<f64>, time_periods: Vec<f64>) -> PyResult<(f64, f64)> {
    curve_fitting::exponential_fit(&age_to_age_factors, &time_periods).map_err(curve_err)
}

#[pyfunction]
fn power_fit(age_to_age_factors: Vec<f64>, time_periods: Vec<f64>) -> PyResult<(f64, f64)> {
    curve_fitting::power_fit(&age_to_age_factors, &time_periods).map_err(curve_err)
}

#[pyfunction]
fn weibull_fit(age_to_age_factors: Vec<f64>, time_periods: Vec<f64>) -> PyResult<(f64, f64)> {
    curve_fitting::weibull_fit(&age_to_age_factors, &time_periods).map_err(curve_err)
}

#[pyfunction]
fn inverse_power_fit(
    age_to_age_factors: Vec<f64>,
    time_periods: Vec<f64>,
    c_values: Vec<f64>,
) -> PyResult<(f64, f64, f64)> {
    curve_fitting::inverse_power_fit(&age_to_age_factors, &time_periods, &c_values)
        .map_err(curve_err)
}

#[pyfunction]
fn residuals_standardised(
    actual: Vec<f64>,
    expected: Vec<f64>,
    num_parameters: i64,
) -> PyResult<Vec<f64>> {
    curve_fitting::residuals_standardised(&actual, &expected, num_parameters).map_err(curve_err)
}

#[pyfunction]
fn r_squared(actual: Vec<f64>, expected: Vec<f64>) -> PyResult<f64> {
    curve_fitting::r_squared(&actual, &expected).map_err(curve_err)
}

#[pyfunction]
fn assess_error_assumptions<'py>(
    py: Python<'py>,
    actual: Vec<f64>,
    expected: Vec<f64>,
    num_parameters: i64,
) -> PyResult<Bound<'py, PyDict>> {
    let a = curve_fitting::assess_error_assumptions(&actual, &expected, num_parameters)
        .map_err(curve_err)?;
    let d = PyDict::new(py);
    d.set_item("proportion_positive", a.proportion_positive)?;
    d.set_item("proportion_outside_range", a.proportion_outside_range)?;
    d.set_item("mean_residual", a.mean_residual)?;
    d.set_item("std_residual", a.std_residual)?;
    Ok(d)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(linear_regression, m)?)?;
    m.add_function(wrap_pyfunction!(exponential_fit, m)?)?;
    m.add_function(wrap_pyfunction!(power_fit, m)?)?;
    m.add_function(wrap_pyfunction!(weibull_fit, m)?)?;
    m.add_function(wrap_pyfunction!(inverse_power_fit, m)?)?;
    m.add_function(wrap_pyfunction!(residuals_standardised, m)?)?;
    m.add_function(wrap_pyfunction!(r_squared, m)?)?;
    m.add_function(wrap_pyfunction!(assess_error_assumptions, m)?)?;
    Ok(())
}
