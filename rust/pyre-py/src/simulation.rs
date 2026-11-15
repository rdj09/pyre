//! Bindings for the Monte Carlo kernels in `pyre_core::simulation`: ground-up sampling
//! (`GroundUpLosses`, `simulate_ground_up`, `simulate_ground_up_chunk`), layer
//! application (`apply_layers`) and the one-shot `simulate_ceded_losses`.
use pyo3::exceptions::{PyIndexError, PyKeyError, PyNotImplementedError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple, PyType};
use pyre_core::simulation::{self, Frequency, GroundUp, Severity, SimError};
use pyre_core::treaty::LayerTerms;

use crate::convert::core_err;
use crate::treaty::RILayer;

pub(crate) fn sim_err(e: SimError) -> PyErr {
    match e {
        SimError::Core(c) => core_err(c),
        SimError::InvalidParameter(m) => PyValueError::new_err(m),
    }
}

fn param(params: &Bound<'_, PyDict>, key: &str) -> PyResult<f64> {
    params
        .get_item(key)?
        .ok_or_else(|| PyKeyError::new_err(key.to_string()))?
        .extract()
}

fn frequency(freq: &str, params: &Bound<'_, PyDict>) -> PyResult<Frequency> {
    Ok(match freq {
        "POISSON" => Frequency::Poisson {
            lambda: param(params, "lambda")?,
        },
        "NEGATIVE_BINOMIAL" => Frequency::NegativeBinomial {
            r: param(params, "r")?,
            p: param(params, "p")?,
        },
        other => {
            return Err(PyNotImplementedError::new_err(format!(
                "Sampling for frequency distribution {other} has not been implemented yet"
            )))
        }
    })
}

fn severity(sev: &str, params: &Bound<'_, PyDict>) -> PyResult<Severity> {
    Ok(match sev {
        "LOGNORMAL" => Severity::LogNormal {
            mu: param(params, "mu")?,
            sigma: param(params, "sigma")?,
        },
        "PARETO" => Severity::Pareto {
            x_m: param(params, "x_m")?,
            alpha: param(params, "alpha")?,
        },
        other => {
            return Err(PyNotImplementedError::new_err(format!(
                "Sampling for severity distribution {other} has not been implemented yet"
            )))
        }
    })
}

/// A Python int seed as `u64`; negative seeds wrap (two's complement).
fn seed_u64(s: &Bound<'_, PyAny>) -> PyResult<u64> {
    match s.extract::<u64>() {
        Ok(v) => Ok(v),
        Err(_) => Ok(s.extract::<i64>()? as u64),
    }
}

fn optional_seed(seed: Option<&Bound<'_, PyAny>>) -> PyResult<Option<u64>> {
    match seed {
        None => Ok(None),
        Some(s) if s.is_none() => Ok(None),
        Some(s) => seed_u64(s).map(Some),
    }
}

fn layer_terms(py: Python<'_>, layers: &[Py<RILayer>]) -> Vec<LayerTerms> {
    layers.iter().map(|l| l.borrow(py).terms()).collect()
}

// ---- GroundUpLosses --------------------------------------------------------------------

/// Simulated ground-up losses, CSR layout: year `i` owns
/// `losses[year_offsets[i]:year_offsets[i + 1]]`. Immutable.
#[pyclass(
    module = "pyre.models.AggregateFeatures.simulation_engine",
    name = "GroundUpLosses",
    frozen,
    eq
)]
#[derive(PartialEq)]
pub struct GroundUpLosses {
    inner: GroundUp,
}

impl GroundUpLosses {
    fn wrap(inner: GroundUp) -> Self {
        GroundUpLosses { inner }
    }
}

#[pymethods]
impl GroundUpLosses {
    #[new]
    #[pyo3(signature = (year_offsets = None, losses = None))]
    fn new(year_offsets: Option<Vec<usize>>, losses: Option<Vec<f64>>) -> PyResult<Self> {
        let inner = match (year_offsets, losses) {
            (None, None) => GroundUp::empty(),
            (offsets, losses) => GroundUp::new(
                offsets.unwrap_or_else(|| vec![0]),
                losses.unwrap_or_default(),
            )
            .map_err(sim_err)?,
        };
        Ok(GroundUpLosses::wrap(inner))
    }

    #[getter]
    fn n_years(&self) -> usize {
        self.inner.n_years()
    }

    #[getter]
    fn n_losses(&self) -> usize {
        self.inner.losses.len()
    }

    /// Copy of the CSR offsets (`n_years + 1` entries, starting at 0).
    #[getter]
    fn year_offsets(&self) -> Vec<usize> {
        self.inner.year_offsets.clone()
    }

    /// Copy of all ground-up losses, year after year.
    #[getter]
    fn losses(&self) -> Vec<f64> {
        self.inner.losses.clone()
    }

    /// Ground-up losses of year `index` (negative indexes count from the end).
    fn year(&self, index: isize) -> PyResult<Vec<f64>> {
        let n = self.inner.n_years() as isize;
        let i = if index < 0 { index + n } else { index };
        if i < 0 || i >= n {
            return Err(PyIndexError::new_err("year index out of range"));
        }
        Ok(self.inner.year(i as usize).to_vec())
    }

    /// Annual ground-up totals (one per year).
    fn annual_totals(&self) -> Vec<f64> {
        self.inner.annual_totals()
    }

    /// The years of `parts`, in order, as one `GroundUpLosses`.
    #[staticmethod]
    fn concat(parts: Vec<Py<GroundUpLosses>>) -> GroundUpLosses {
        GroundUpLosses::wrap(GroundUp::concat(parts.iter().map(|p| &p.get().inner)))
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("n_years", self.inner.n_years())?;
        d.set_item("year_offsets", &self.inner.year_offsets)?;
        d.set_item("losses", &self.inner.losses)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let missing = |k: &str| PyKeyError::new_err(k.to_string());
        let offsets = d
            .get_item("year_offsets")?
            .ok_or_else(|| missing("year_offsets"))?;
        let losses = d.get_item("losses")?.ok_or_else(|| missing("losses"))?;
        let obj = cls.call1((offsets, losses))?;
        if let Some(n) = d.get_item("n_years")? {
            let n: usize = n.extract()?;
            let got: usize = obj.getattr("n_years")?.extract()?;
            if n != got {
                return Err(PyValueError::new_err(format!(
                    "invalid ground-up losses: n_years is {n} but year_offsets hold {got} years"
                )));
            }
        }
        Ok(obj)
    }

    fn __len__(&self) -> usize {
        self.inner.n_years()
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        let py = slf.py();
        let me = slf.get();
        let args = (me.inner.year_offsets.clone(), me.inner.losses.clone());
        PyTuple::new(
            py,
            [
                slf.get_type().into_any(),
                args.into_pyobject(py)?.into_any(),
            ],
        )
    }

    fn __repr__(&self) -> String {
        format!(
            "GroundUpLosses(n_years={}, n_losses={})",
            self.inner.n_years(),
            self.inner.losses.len()
        )
    }
}

// ---- kernels ---------------------------------------------------------------------------

/// Simulate `n_years` years of ground-up losses (see `pyre_core::simulation`).
#[pyfunction]
#[pyo3(signature = (freq, freq_params, sev, sev_params, n_years, seed=None, chunk_size=None))]
#[allow(clippy::too_many_arguments)]
fn simulate_ground_up(
    py: Python<'_>,
    freq: &str,
    freq_params: &Bound<'_, PyDict>,
    sev: &str,
    sev_params: &Bound<'_, PyDict>,
    n_years: usize,
    seed: Option<&Bound<'_, PyAny>>,
    chunk_size: Option<usize>,
) -> PyResult<GroundUpLosses> {
    let (f, s) = (frequency(freq, freq_params)?, severity(sev, sev_params)?);
    let seed = optional_seed(seed)?;
    py.allow_threads(|| simulation::simulate_ground_up(f, s, n_years, seed, chunk_size))
        .map(GroundUpLosses::wrap)
        .map_err(sim_err)
}

/// Chunk `chunk_index` (`chunk_size` years) of the chunked run seeded with `seed`.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn simulate_ground_up_chunk(
    py: Python<'_>,
    freq: &str,
    freq_params: &Bound<'_, PyDict>,
    sev: &str,
    sev_params: &Bound<'_, PyDict>,
    seed: &Bound<'_, PyAny>,
    chunk_index: usize,
    chunk_size: usize,
) -> PyResult<GroundUpLosses> {
    let (f, s) = (frequency(freq, freq_params)?, severity(sev, sev_params)?);
    let seed = seed_u64(seed)?;
    py.allow_threads(|| simulation::simulate_ground_up_chunk(f, s, seed, chunk_index, chunk_size))
        .map(GroundUpLosses::wrap)
        .map_err(sim_err)
}

/// `{layer_id: {"ceded": [...], "reinstatement_premium_factor": [...]}}`, one entry per
/// simulated year, applying each layer's occurrence and annual terms.
#[pyfunction]
fn apply_layers<'py>(
    py: Python<'py>,
    ground_up: &Bound<'py, GroundUpLosses>,
    layers: Vec<Py<RILayer>>,
) -> PyResult<Bound<'py, PyDict>> {
    let terms = layer_terms(py, &layers);
    let gu = &ground_up.get().inner;
    let results = py
        .allow_threads(|| simulation::apply_layers(gu, &terms))
        .map_err(core_err)?;
    let out = PyDict::new(py);
    for (t, ly) in terms.iter().zip(results) {
        let d = PyDict::new(py);
        d.set_item("ceded", ly.ceded)?;
        d.set_item(
            "reinstatement_premium_factor",
            ly.reinstatement_premium_factor,
        )?;
        out.set_item(t.occurrence.layer_id, d)?;
    }
    Ok(out)
}

/// Simulate annual ceded loss per layer: `{layer_id: [loss per simulated year]}`.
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
    let (f, s) = (frequency(freq, freq_params)?, severity(sev, sev_params)?);
    let terms = layer_terms(py, &layers);
    let seed = optional_seed(seed)?;
    let sims = py
        .allow_threads(|| simulation::simulate_ceded_losses(f, s, &terms, n_simulations, seed))
        .map_err(sim_err)?;
    let out = PyDict::new(py);
    for (t, losses) in terms.iter().zip(sims) {
        out.set_item(t.occurrence.layer_id, losses)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<GroundUpLosses>()?;
    m.add_function(wrap_pyfunction!(simulate_ground_up, m)?)?;
    m.add_function(wrap_pyfunction!(simulate_ground_up_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(apply_layers, m)?)?;
    m.add_function(wrap_pyfunction!(simulate_ceded_losses, m)?)?;
    Ok(())
}
