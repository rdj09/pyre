//! `Trending`: trends claims and exposures to a common base year.
use indexmap::IndexMap;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple, PyType};
use pyre_core::trending::{self as core, TrendError};

use crate::claims::{Claim, ClaimDevelopmentHistory, Claims};
use crate::subclass::reject_extras_on_base;
use crate::dataclass::reduce;
use crate::exposures::{Exposure, ExposureValues, Exposures};

type Factors = IndexMap<i64, f64>;

/// `dict[int, float]`; int or numeric-string keys.
struct TrendMap(Factors);

impl<'py> FromPyObject<'py> for TrendMap {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        let dict = ob
            .downcast::<PyDict>()
            .map_err(|_| PyTypeError::new_err("trend factors must be a dict[int, float]"))?;
        let mut out = Factors::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            let key: i64 = if k.is_instance_of::<PyInt>() {
                k.extract()?
            } else if let Ok(s) = k.downcast::<PyString>() {
                s.to_str()?.trim().parse().map_err(|_| {
                    PyTypeError::new_err(format!("trend factor key {k} is not an integer"))
                })?
            } else {
                return Err(PyTypeError::new_err("trend factor keys must be int"));
            };
            out.insert(key, v.extract::<f64>()?);
        }
        Ok(TrendMap(out))
    }
}

fn to_py_dict<'py>(py: Python<'py>, m: &Factors) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, v) in m {
        d.set_item(k, v)?;
    }
    Ok(d)
}

fn opt_dict(py: Python<'_>, m: &Option<Factors>) -> PyResult<PyObject> {
    Ok(match m {
        Some(m) => to_py_dict(py, m)?.into_any().unbind(),
        None => py.None(),
    })
}

fn zero_div() -> PyErr {
    PyZeroDivisionError::new_err("float division by zero")
}

#[pyclass(module = "pyre.models.trending", subclass)]
pub struct Trending {
    exposure_trend_factors: Factors,
    claim_trend_factors: Option<Factors>,
    base_year: Option<i64>,
}

#[pymethods]
impl Trending {
    /// `trend_factors` is accepted for backward compatibility and ignored.
    /// No-op so Python subclasses can call `super().__init__(...)` (see `subclass.rs`).
    #[pyo3(signature = (*_args, **_kwargs))]
    fn __init__(
        _slf: &Bound<'_, Self>,
        _args: &Bound<'_, PyTuple>,
        _kwargs: Option<&Bound<'_, PyDict>>,
    ) {
    }

    #[new]
    #[classmethod]
    #[pyo3(signature = (exposure_trend_factors, claim_trend_factors=None, trend_factors=None, base_year=None, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        exposure_trend_factors: TrendMap,
        claim_trend_factors: Option<TrendMap>,
        trend_factors: Option<&Bound<'_, PyAny>>,
        base_year: Option<i64>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 1, 4, args, kwargs)?;
        let _ = trend_factors;
        Ok(Trending {
            exposure_trend_factors: exposure_trend_factors.0,
            claim_trend_factors: claim_trend_factors.map(|m| m.0),
            base_year,
        })
    }

    #[getter]
    fn exposure_trend_factors<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        to_py_dict(py, &self.exposure_trend_factors)
    }

    #[setter]
    fn set_exposure_trend_factors(&mut self, value: TrendMap) {
        self.exposure_trend_factors = value.0;
    }

    #[getter]
    fn claim_trend_factors(&self, py: Python<'_>) -> PyResult<PyObject> {
        opt_dict(py, &self.claim_trend_factors)
    }

    #[setter]
    fn set_claim_trend_factors(&mut self, value: Option<TrendMap>) {
        self.claim_trend_factors = value.map(|m| m.0);
    }

    #[getter]
    fn base_year(&self) -> Option<i64> {
        self.base_year
    }

    #[setter]
    fn set_base_year(&mut self, value: Option<i64>) {
        self.base_year = value;
    }

    fn _validate_inputs(&self) -> PyResult<()> {
        if self.exposure_trend_factors.is_empty() {
            return Err(PyValueError::new_err(
                "Exposure trend factors dictionary cannot be empty",
            ));
        }
        if self
            .claim_trend_factors
            .as_ref()
            .is_none_or(|m| m.is_empty())
        {
            return Err(PyValueError::new_err(
                "Claim trend factors dictionary cannot be empty",
            ));
        }
        if self.base_year.is_none() {
            return Err(PyValueError::new_err("Base year must be an integer"));
        }
        Ok(())
    }

    /// 1.0 at the base year; a missing year raises `KeyError`; `claim_trend_factors is None`
    /// with `for_claims=True` raises `TypeError` (as the old `None[year]` did).
    #[pyo3(signature = (origin_year, for_claims=false))]
    fn calculate_trend_factor(&self, origin_year: i64, for_claims: bool) -> PyResult<f64> {
        let factors = if for_claims {
            match &self.claim_trend_factors {
                Some(f) => f,
                None if self.base_year == Some(origin_year) => return Ok(1.0),
                None => {
                    return Err(PyTypeError::new_err(
                        "'NoneType' object is not subscriptable",
                    ))
                }
            }
        } else {
            &self.exposure_trend_factors
        };
        core::trend_factor(factors, self.base_year, origin_year)
            .map_err(|TrendError::MissingYear(y)| PyKeyError::new_err(y))
    }

    fn trend_exposures<'py>(
        &self,
        py: Python<'py>,
        exposures: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut out: Vec<Bound<'py, PyAny>> = Vec::new();
        for exposure in exposures.try_iter()? {
            let exposure = exposure?;
            let year: i64 = exposure.getattr("modelling_year")?.extract()?;
            let factor = self.calculate_trend_factor(year, false)?;
            let values = exposure.getattr("exposure_values")?;
            let value: f64 = values.getattr("exposure_value")?.extract()?;
            if factor == 0.0 {
                return Err(zero_div());
            }
            let new_values = py.get_type::<ExposureValues>().call1((
                value / factor,
                values.getattr("attachment_point")?,
                values.getattr("limit")?,
            ))?;
            let meta = exposure.getattr("exposure_meta")?;
            out.push(py.get_type::<Exposure>().call1((meta, new_values))?);
        }
        py.get_type::<Exposures>().call1((PyList::new(py, out)?,))
    }

    fn get_trend_factors<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("exposure", to_py_dict(py, &self.exposure_trend_factors)?)?;
        d.set_item("claim", opt_dict(py, &self.claim_trend_factors)?)?;
        d.set_item("base_year", self.base_year)?;
        Ok(d)
    }

    /// Trends the UNCAPPED development history; the new claims share the old metadata objects.
    fn trend_claims<'py>(
        &self,
        py: Python<'py>,
        claims: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let mut out: Vec<Bound<'py, PyAny>> = Vec::new();
        for claim in claims.getattr("claims")?.try_iter()? {
            let claim = claim?;
            let meta = claim.getattr("claims_meta_data")?;
            let year: i64 = meta.getattr("modelling_year")?.extract()?;
            let factor = self.calculate_trend_factor(year, true)?;
            let hist = claim.getattr("uncapped_claim_development_history")?;
            let paid: Vec<f64> = hist.getattr("cumulative_dev_paid")?.extract()?;
            let incurred: Vec<f64> = hist.getattr("cumulative_dev_incurred")?.extract()?;
            let paid = core::detrend(&paid, factor).ok_or_else(zero_div)?;
            let incurred = core::detrend(&incurred, factor).ok_or_else(zero_div)?;
            let kwargs = PyDict::new(py);
            kwargs.set_item("development_months", hist.getattr("development_months")?)?;
            kwargs.set_item("cumulative_dev_paid", paid)?;
            kwargs.set_item("cumulative_dev_incurred", incurred)?;
            let new_hist = py
                .get_type::<ClaimDevelopmentHistory>()
                .call((), Some(&kwargs))?;
            out.push(py.get_type::<Claim>().call1((meta, new_hist))?);
        }
        py.get_type::<Claims>().call1((PyList::new(py, out)?,))
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item(
            "exposure_trend_factors",
            to_py_dict(py, &self.exposure_trend_factors)?,
        )?;
        d.set_item(
            "claim_trend_factors",
            opt_dict(py, &self.claim_trend_factors)?,
        )?;
        d.set_item("base_year", self.base_year)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        cls.call((), Some(d))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Trending>()
}
