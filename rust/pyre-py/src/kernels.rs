//! Bindings for the curve-fitting kernels in `pyre_core::curve_fitting`.
use pyo3::exceptions::PyNotImplementedError;
use pyo3::exceptions::{PyOverflowError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use pyre_core::simulation::{self, Frequency, Severity, SimError};
use pyre_core::treaty::LayerSpec;

use crate::convert::core_err;
use crate::treaty::RILayer;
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

fn sim_err(e: SimError) -> PyErr {
    match e {
        SimError::Core(c) => core_err(c),
        SimError::InvalidParameter(m) => PyValueError::new_err(m),
    }
}

fn param(params: &Bound<'_, PyDict>, key: &str) -> PyResult<f64> {
    params
        .get_item(key)?
        .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(key.to_string()))?
        .extract()
}

/// Simulate aggregate ceded loss per layer: `{layer_id: [loss per simulated year]}`.
///
/// A seed is mapped to `u64` by two's-complement wrapping, so negative Python seeds are
/// deterministic. `seed=None` seeds from the OS.
#[pyfunction]
#[pyo3(signature = (freq, freq_params, sev, sev_params, layers, n_simulations, seed=None))]
#[allow(clippy::too_many_arguments)]
fn simulate_ceded_losses<'py>(
    py: Python<'py>,
    freq: &str,
    freq_params: &Bound<'py, PyDict>,
    sev: &str,
    sev_params: &Bound<'py, PyDict>,
    layers: Vec<Py<RILayer>>,
    n_simulations: usize,
    seed: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    let frequency = match freq {
        "POISSON" => Frequency::Poisson {
            lambda: param(freq_params, "lambda")?,
        },
        "NEGATIVE_BINOMIAL" => Frequency::NegativeBinomial {
            r: param(freq_params, "r")?,
            p: param(freq_params, "p")?,
        },
        other => {
            return Err(PyNotImplementedError::new_err(format!(
                "Sampling for frequency distribution {other} has not been implemented yet"
            )))
        }
    };
    let severity = match sev {
        "LOGNORMAL" => Severity::LogNormal {
            mu: param(sev_params, "mu")?,
            sigma: param(sev_params, "sigma")?,
        },
        "PARETO" => Severity::Pareto {
            x_m: param(sev_params, "x_m")?,
            alpha: param(sev_params, "alpha")?,
        },
        other => {
            return Err(PyNotImplementedError::new_err(format!(
                "Sampling for severity distribution {other} has not been implemented yet"
            )))
        }
    };
    let specs: Vec<LayerSpec> = layers.iter().map(|l| l.borrow(py).spec()).collect();
    let seed: Option<u64> = match seed {
        None => None,
        Some(s) if s.is_none() => None,
        Some(s) => Some(match s.extract::<u64>() {
            Ok(v) => v,
            Err(_) => s.extract::<i64>()? as u64,
        }),
    };
    let sims = py
        .allow_threads(|| {
            simulation::simulate_ceded_losses(frequency, severity, &specs, n_simulations, seed)
        })
        .map_err(sim_err)?;
    let out = PyDict::new(py);
    for (spec, losses) in specs.iter().zip(sims) {
        out.set_item(spec.layer_id, losses)?;
    }
    Ok(out)
}

/// Empirical VaR (or TVaR when `use_tvar`) of `losses` at `confidence`.
#[pyfunction]
fn tail_measure(
    py: Python<'_>,
    losses: Vec<f64>,
    confidence: f64,
    use_tvar: bool,
) -> PyResult<f64> {
    py.allow_threads(|| simulation::tail_measure(&losses, confidence, use_tvar))
        .ok_or_else(|| PyValueError::new_err("tail_measure of an empty list"))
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
    m.add_function(wrap_pyfunction!(simulate_ceded_losses, m)?)?;
    m.add_function(wrap_pyfunction!(tail_measure, m)?)?;
    Ok(())
}
