//! Bindings for the curve-fitting kernels in `pyre_core::curve_fitting`.
use pyo3::exceptions::PyNotImplementedError;
use pyo3::exceptions::{PyOverflowError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt};
use pyre_core::simulation::{self, Frequency, Severity, SimError};
use pyre_core::treaty::LayerSpec;

use crate::convert::core_err;
use crate::treaty::RILayer;
use pyre_core::credibility;
use pyre_core::curve_fitting::{self, CurveError};
use pyre_core::exposure_curves::{self, CurveError as ExpoCurveError, CurveSpec};
use pyre_core::fits::{self, Fit, FitError};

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

/// Map an exposure-curve kernel error to the Python exception the old code raised.
fn expo_err(e: ExpoCurveError) -> PyErr {
    let msg = e.to_string();
    match e {
        ExpoCurveError::Domain => PyValueError::new_err(msg),
        ExpoCurveError::Range | ExpoCurveError::PowRange => PyOverflowError::new_err(msg),
        ExpoCurveError::ZeroDiv | ExpoCurveError::ZeroPowNeg => PyZeroDivisionError::new_err(msg),
    }
}

#[pyfunction]
fn mbbefd_curve_c(c: f64, curve_position: f64) -> PyResult<f64> {
    exposure_curves::mbbefd_curve_c(c, curve_position).map_err(expo_err)
}

#[pyfunction]
fn mixed_exponential_curve(
    parameters_mus: Vec<f64>,
    parameter_weights: Vec<f64>,
    curve_position_value: f64,
) -> PyResult<f64> {
    exposure_curves::mixed_exponential_curve(
        &parameters_mus,
        &parameter_weights,
        curve_position_value,
    )
    .map_err(expo_err)
}

#[pyfunction]
fn riebesell_curve(
    attachment: f64,
    limit: Option<f64>,
    z_value: f64,
    base_limit: f64,
) -> PyResult<f64> {
    exposure_curves::riebesell_curve(attachment, limit, z_value, base_limit).map_err(expo_err)
}

#[pyfunction]
fn pareto_limited_severity(x: f64, alpha: f64, x_m: f64) -> PyResult<f64> {
    let _ = x_m; // unused by the formula, kept for signature parity
    exposure_curves::pareto_limited_severity(x, alpha).map_err(expo_err)
}

#[pyfunction]
fn pareto_ilf(limit_1: f64, limit_2: f64, alpha: f64, x_m: f64) -> PyResult<f64> {
    let _ = x_m;
    exposure_curves::pareto_ilf(limit_1, limit_2, alpha).map_err(expo_err)
}

#[pyfunction]
fn power_ilf(limit: Option<f64>, basic_limit: f64, power_parameter: f64) -> PyResult<f64> {
    exposure_curves::power_ilf(limit, basic_limit, power_parameter).map_err(expo_err)
}

/// Shares of one policy `(attachment, limit)` ceded to each `(occ_attachment, occ_limit)`
/// layer. `curve` is `("MBBEFD", c)`, `("MIXED_EXPONENTIAL", mus, weights)` or
/// `("RIEBESELL", z_value, base_limit)`.
#[pyfunction]
fn exposure_layer_shares(
    curve: &Bound<'_, pyo3::types::PyTuple>,
    policy_attachment: f64,
    policy_limit: f64,
    layers: Vec<(f64, f64)>,
) -> PyResult<Vec<f64>> {
    let kind: String = curve.get_item(0)?.extract()?;
    let spec = match kind.as_str() {
        "MBBEFD" => CurveSpec::Mbbefd {
            c: curve.get_item(1)?.extract()?,
        },
        "MIXED_EXPONENTIAL" => CurveSpec::MixedExponential {
            mus: curve.get_item(1)?.extract()?,
            weights: curve.get_item(2)?.extract()?,
        },
        "RIEBESELL" => CurveSpec::Riebesell {
            z_value: curve.get_item(1)?.extract()?,
            base_limit: curve.get_item(2)?.extract()?,
        },
        other => {
            return Err(PyValueError::new_err(format!(
                "Unsupported curve type: {other}"
            )))
        }
    };
    exposure_curves::exposure_layer_shares(&spec, policy_attachment, policy_limit, &layers)
        .map_err(expo_err)
}

// ---- Distribution fits and credibility variance helpers --------------------------------------

fn fit_err(py: Python<'_>, e: FitError) -> PyErr {
    match e {
        FitError::Statistics(m) => match py
            .import("statistics")
            .and_then(|module| module.getattr("StatisticsError"))
        {
            Ok(cls) => match cls.call1((m,)) {
                Ok(exc) => PyErr::from_value(exc),
                Err(err) => err,
            },
            Err(err) => err,
        },
        FitError::Value(m) => PyValueError::new_err(m),
        FitError::Math(c) => curve_err(c),
    }
}

/// `(parameters, log_likelihood, aic)` as the Python `FitResult` builder expects.
fn fit_tuple<'py>(
    py: Python<'py>,
    result: Result<Fit, FitError>,
) -> PyResult<(Bound<'py, PyDict>, f64, f64)> {
    let fit = result.map_err(|e| fit_err(py, e))?;
    let params = PyDict::new(py);
    for (name, value) in &fit.parameters {
        params.set_item(name, value)?;
    }
    Ok((params, fit.log_likelihood, fit.aic))
}

#[pyfunction]
fn fit_lognormal<'py>(py: Python<'py>, data: Vec<f64>) -> PyResult<(Bound<'py, PyDict>, f64, f64)> {
    let result = py.allow_threads(|| fits::fit_lognormal(&data));
    fit_tuple(py, result)
}

#[pyfunction]
fn fit_pareto<'py>(py: Python<'py>, data: Vec<f64>) -> PyResult<(Bound<'py, PyDict>, f64, f64)> {
    let result = py.allow_threads(|| fits::fit_pareto(&data));
    fit_tuple(py, result)
}

#[pyfunction]
fn fit_poisson<'py>(py: Python<'py>, data: Vec<f64>) -> PyResult<(Bound<'py, PyDict>, f64, f64)> {
    let result = py.allow_threads(|| fits::fit_poisson(&data));
    fit_tuple(py, result)
}

#[pyfunction]
fn fit_negative_binomial<'py>(
    py: Python<'py>,
    data: Vec<Bound<'py, PyAny>>,
) -> PyResult<(Bound<'py, PyDict>, f64, f64)> {
    let all_int = data.iter().all(|x| x.is_instance_of::<PyInt>());
    let values = data
        .iter()
        .map(|x| x.extract::<f64>())
        .collect::<PyResult<Vec<f64>>>()?;
    let result = py.allow_threads(|| fits::fit_negative_binomial(&values, all_int));
    fit_tuple(py, result)
}

/// The values of a `{group: [observations]}` mapping, in insertion order.
fn group_values(groups: &Bound<'_, PyAny>) -> PyResult<Vec<Vec<f64>>> {
    groups
        .call_method0("values")?
        .try_iter()?
        .map(|values| values?.extract::<Vec<f64>>())
        .collect()
}

#[pyfunction]
fn sample_variance(data: Vec<f64>) -> PyResult<f64> {
    credibility::sample_variance(&data).map_err(curve_err)
}

#[pyfunction]
fn process_variance(groups: &Bound<'_, PyAny>) -> PyResult<f64> {
    credibility::process_variance(&group_values(groups)?).map_err(curve_err)
}

#[pyfunction]
fn vhm(groups: &Bound<'_, PyAny>) -> PyResult<f64> {
    credibility::variance_of_hypothetical_means(&group_values(groups)?).map_err(curve_err)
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
    m.add_function(wrap_pyfunction!(mbbefd_curve_c, m)?)?;
    m.add_function(wrap_pyfunction!(mixed_exponential_curve, m)?)?;
    m.add_function(wrap_pyfunction!(riebesell_curve, m)?)?;
    m.add_function(wrap_pyfunction!(pareto_limited_severity, m)?)?;
    m.add_function(wrap_pyfunction!(pareto_ilf, m)?)?;
    m.add_function(wrap_pyfunction!(power_ilf, m)?)?;
    m.add_function(wrap_pyfunction!(exposure_layer_shares, m)?)?;
    m.add_function(wrap_pyfunction!(fit_lognormal, m)?)?;
    m.add_function(wrap_pyfunction!(fit_pareto, m)?)?;
    m.add_function(wrap_pyfunction!(fit_poisson, m)?)?;
    m.add_function(wrap_pyfunction!(fit_negative_binomial, m)?)?;
    m.add_function(wrap_pyfunction!(sample_variance, m)?)?;
    m.add_function(wrap_pyfunction!(process_variance, m)?)?;
    m.add_function(wrap_pyfunction!(vhm, m)?)?;
    Ok(())
}
