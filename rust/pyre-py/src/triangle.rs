//! `Triangle` bindings (`pyre.claims.triangles.Triangle`).
use indexmap::IndexMap;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyTuple, PyType};
use pyre_core::triangle::{
    self as core, Cells, CurveType, IbnerPatternExtractor as CoreIbner, TriangleError, ValueType,
};

use crate::claims::{snapshot_claims, Claims};
use crate::convert::enum_from_obj;
use crate::dataclass::reduce;
use crate::kernels::curve_err;
use crate::subclass::reject_extras_on_base;

fn type_repr(obj: &Bound<'_, PyAny>) -> PyResult<String> {
    obj.get_type().repr().map(|r| r.to_string())
}

fn tri_err(e: TriangleError, curve: &Bound<'_, PyAny>) -> PyErr {
    match e {
        TriangleError::Curve(c) => curve_err(c),
        TriangleError::UnknownCurveType => PyValueError::new_err(format!(
            "Unknown curve type: {}",
            curve.str().map(|s| s.to_string()).unwrap_or_default()
        )),
    }
}

/// Parse and validate a Python triangle dict, with the Python's error messages.
fn parse_cells(d: &Bound<'_, PyDict>, lenient_keys: bool) -> PyResult<Cells> {
    let mut cells = Cells::new();
    for (ok, row) in d.iter() {
        let oy = key_to_i64(&ok, lenient_keys).ok_or_else(|| {
            PyValueError::new_err(format!(
                "Origin year must be an integer, got {}",
                type_repr(&ok).unwrap_or_default()
            ))
        })?;
        let row = row
            .downcast::<PyDict>()
            .map_err(|_| PyTypeError::new_err("triangle rows must be dicts"))?;
        let mut out = indexmap::IndexMap::new();
        for (dk, v) in row.iter() {
            let dp = key_to_i64(&dk, lenient_keys).ok_or_else(|| {
                PyValueError::new_err(format!(
                    "Development period must be an integer, got {}",
                    type_repr(&dk).unwrap_or_default()
                ))
            })?;
            let val = if v.is_none() {
                None
            } else if v.is_instance_of::<PyInt>() || v.is_instance_of::<PyFloat>() {
                Some(v.extract::<f64>()?)
            } else {
                return Err(PyValueError::new_err(format!(
                    "Triangle values must be numeric or None, got {}",
                    type_repr(&v)?
                )));
            };
            out.insert(dp, val);
        }
        cells.insert(oy, out);
    }
    Ok(cells)
}

fn key_to_i64(k: &Bound<'_, PyAny>, lenient: bool) -> Option<i64> {
    if k.is_instance_of::<PyInt>() {
        k.extract().ok()
    } else if lenient {
        k.extract::<String>().ok().and_then(|s| s.parse().ok())
    } else {
        None
    }
}

fn cells_to_dict<'py>(py: Python<'py>, cells: &Cells) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (oy, row) in cells {
        let r = PyDict::new(py);
        for (dp, v) in row {
            r.set_item(dp, v)?;
        }
        d.set_item(oy, r)?;
    }
    Ok(d)
}

fn map_to_dict<'py, V: for<'a> IntoPyObject<'a> + Copy>(
    py: Python<'py>,
    m: &IndexMap<i64, V>,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, v) in m {
        d.set_item(k, *v)?;
    }
    Ok(d)
}

fn curve_of(obj: &Bound<'_, PyAny>) -> PyResult<CurveType> {
    // The Python raised ValueError("Unknown curve type: ...") for any non-fittable
    // value, including non-members, so a non-member is a ValueError here, not TypeError.
    enum_from_obj(obj, "CurveType", CurveType::from_name).map_err(|e| {
        if e.is_instance_of::<PyTypeError>(obj.py()) {
            PyValueError::new_err(format!("Unknown curve type: {}", obj))
        } else {
            e
        }
    })
}

#[pyclass(module = "pyre.claims.triangles", subclass)]
pub struct Triangle {
    pub(crate) inner: core::Triangle,
}

#[pymethods]
impl Triangle {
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
    #[pyo3(signature = (triangle=None, origin_years=None, dev_periods=None, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        triangle: Option<&Bound<'_, PyDict>>,
        origin_years: Option<Vec<i64>>,
        dev_periods: Option<Vec<i64>>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 0, 3, args, kwargs)?;
        let cells = match triangle {
            Some(d) => parse_cells(d, false)?,
            None => Cells::new(),
        };
        Ok(Triangle {
            inner: core::Triangle::new(cells, origin_years, dev_periods),
        })
    }

    #[getter]
    fn triangle<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        cells_to_dict(py, &self.inner.cells)
    }

    #[setter(triangle)]
    fn set_triangle(&mut self, triangle: &Bound<'_, PyDict>) -> PyResult<()> {
        self.inner.cells = parse_cells(triangle, false)?;
        Ok(())
    }

    #[getter]
    fn origin_years(&self) -> Vec<i64> {
        self.inner.origin_years.clone()
    }

    #[setter(origin_years)]
    fn set_origin_years(&mut self, v: Vec<i64>) {
        self.inner.origin_years = v;
    }

    #[getter]
    fn dev_periods(&self) -> Vec<i64> {
        self.inner.dev_periods.clone()
    }

    #[setter(dev_periods)]
    fn set_dev_periods(&mut self, v: Vec<i64>) {
        self.inner.dev_periods = v;
    }

    fn __repr__(&self) -> String {
        format!(
            "Triangle(origin_years={:?}, dev_periods={:?})",
            self.inner.origin_years, self.inner.dev_periods
        )
    }

    fn __str__(&self) -> String {
        self.inner.display()
    }

    fn __getitem__(&self, key: (i64, i64)) -> Option<f64> {
        self.inner.get_value(key.0, key.1)
    }

    fn __setitem__(&mut self, key: (i64, i64), value: Option<f64>) {
        self.inner.set_value(key.0, key.1, value);
    }

    fn get_value(&self, origin_year: i64, dev_period: i64) -> Option<f64> {
        self.inner.get_value(origin_year, dev_period)
    }

    fn set_value(&mut self, origin_year: i64, dev_period: i64, value: Option<f64>) {
        self.inner.set_value(origin_year, dev_period, value);
    }

    fn get_latest_diagonal<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        map_to_dict(py, &self.inner.latest_diagonal())
    }

    fn to_incremental(&self) -> Triangle {
        Triangle {
            inner: self.inner.to_incremental(),
        }
    }

    fn to_cumulative(&self) -> Triangle {
        Triangle {
            inner: self.inner.to_cumulative(),
        }
    }

    #[classmethod]
    #[pyo3(signature = (claims, value_type=None))]
    fn from_claims<'py>(
        cls: &Bound<'py, PyType>,
        claims: &Bound<'py, Claims>,
        value_type: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = cls.py();
        let vt = match value_type {
            None => ValueType::Incurred,
            Some(v) => match v.extract::<String>().ok().as_deref() {
                Some("incurred") => ValueType::Incurred,
                Some("paid") => ValueType::Paid,
                _ => {
                    return Err(PyValueError::new_err(format!(
                        "value_type must be 'incurred' or 'paid', got '{}'",
                        v.str()?
                    )))
                }
            },
        };
        let data = snapshot_claims(py, claims)?;
        let tri = py.allow_threads(|| core::Triangle::from_claims(&data, vt));
        let kwargs = PyDict::new(py);
        kwargs.set_item("triangle", cells_to_dict(py, &tri.cells)?)?;
        kwargs.set_item("origin_years", &tri.origin_years)?;
        kwargs.set_item("dev_periods", &tri.dev_periods)?;
        cls.call((), Some(&kwargs))
    }

    fn calculate_age_to_age_factors<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        for (oy, row) in self.inner.age_to_age_factors() {
            d.set_item(oy, map_to_dict(py, &row)?)?;
        }
        Ok(d)
    }

    #[pyo3(signature = (method="simple"))]
    fn get_average_age_to_age_factors<'py>(
        &self,
        py: Python<'py>,
        method: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        map_to_dict(py, &self.inner.average_age_to_age_factors(method))
    }

    #[pyo3(signature = (curve_type, c_values=None))]
    fn fit_curve<'py>(
        &self,
        py: Python<'py>,
        curve_type: &Bound<'py, PyAny>,
        c_values: Option<Vec<f64>>,
    ) -> PyResult<(Bound<'py, PyDict>, Bound<'py, PyDict>)> {
        let ct = curve_of(curve_type)?;
        let fit = self
            .inner
            .fit_curve(ct, c_values.as_deref())
            .map_err(|e| tri_err(e, curve_type))?;
        let params = PyDict::new(py);
        for (k, v) in &fit.params {
            params.set_item(k, v)?;
        }
        let m = PyDict::new(py);
        m.set_item("r_squared", fit.r_squared)?;
        m.set_item("proportion_positive", fit.errors.proportion_positive)?;
        m.set_item(
            "proportion_outside_range",
            fit.errors.proportion_outside_range,
        )?;
        m.set_item("mean_residual", fit.errors.mean_residual)?;
        m.set_item("std_residual", fit.errors.std_residual)?;
        Ok((params, m))
    }

    #[pyo3(signature = (curve_type, tail_factor=1.0, c_values=None))]
    fn get_selected_development_pattern<'py>(
        &self,
        py: Python<'py>,
        curve_type: &Bound<'py, PyAny>,
        tail_factor: f64,
        c_values: Option<Vec<f64>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let ct = curve_of(curve_type)?;
        let p = self
            .inner
            .selected_development_pattern(ct, tail_factor, c_values.as_deref())
            .map_err(|e| tri_err(e, curve_type))?;
        map_to_dict(py, &p)
    }

    #[pyo3(signature = (curve_type, tail_factor=1.0, c_values=None))]
    fn get_selected_development_pattern_by_origin_year<'py>(
        &self,
        py: Python<'py>,
        curve_type: &Bound<'py, PyAny>,
        tail_factor: f64,
        c_values: Option<Vec<f64>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let ct = curve_of(curve_type)?;
        let p = self
            .inner
            .selected_development_pattern_by_origin_year(ct, tail_factor, c_values.as_deref())
            .map_err(|e| tri_err(e, curve_type))?;
        map_to_dict(py, &p)
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("triangle", cells_to_dict(py, &self.inner.cells)?)?;
        d.set_item("origin_years", PyList::new(py, &self.inner.origin_years)?)?;
        d.set_item("dev_periods", PyList::new(py, &self.inner.dev_periods)?)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = cls.py();
        let kwargs = PyDict::new(py);
        if let Some(t) = d.get_item("triangle")? {
            let t = t.downcast_into::<PyDict>()?;
            let cells = parse_cells(&t, true)?;
            kwargs.set_item("triangle", cells_to_dict(py, &cells)?)?;
        }
        for k in ["origin_years", "dev_periods"] {
            if let Some(v) = d.get_item(k)? {
                kwargs.set_item(k, v)?;
            }
        }
        cls.call((), Some(&kwargs))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        reduce(slf.as_any())
    }
}

///
/// Extracts an IBNER-sensitive development pattern from a claims `Triangle`.
///
/// The N-triangle / D-triangle terminology and the underlying idea of
/// separating genuine IBNR emergence from IBNER (incurred-but-not-enough-
/// reported) development on already-known claims follow:
///
///     Schnieper, R. (1991), "Separating True IBNR and IBNER Claims,"
///     ASTIN Bulletin, 21(1), pp. 111-127.
///     https://www.casact.org/sites/default/files/database/astin_vol21no1_111.pdf
///
/// **This class approximates, rather than reimplements, Schnieper's
/// estimator.** In his paper, N_ij is the amount of genuinely new (IBNR)
/// claims first recorded in development year j, and D_ij is the net
/// decrease in already-known claims amount between development year j-1
/// and j (the IBNER component) -- both derived from claim-level detail
/// (which individual claims were already known versus newly reported
/// each period). That decomposition is not recoverable from an
/// already-aggregated cumulative triangle alone, which is the only input
/// this class ever receives.
///
/// This was checked directly against Schnieper's own worked example
/// (Section 2.1, p.113-114: 3 accident years, E_1=20, E_2=25, E_3=32
/// claims; X-triangle rows [3, 5, 6.5], [2.5, 5], [5.5]; his N-triangle
/// rows [3, 3, 1], [2.5, 3.5], [5.5]; his D-triangle rows [-, 1, -0.5],
/// [-, 1], [-]). Feeding his X-triangle into this class reproduces his
/// X-triangle as `_N_triangle` (because this class's `_N_triangle` is
/// just the raw cumulative input), not his N-triangle, and produces
/// age-to-age *ratios* as `_D_triangle`, not his absolute IBNER
/// decreases -- so no golden-value test against that example is included
/// here; it would not (and should not be made to) pass against this
/// simplified implementation.
///
/// In other words: `_N_triangle` here is the cumulative triangle itself,
/// and `_D_triangle` is the ordinary age-to-age development factor
/// between consecutive cumulative values. `get_IBNER_pattern` applies the
/// average of those ratios across every development period beyond each
/// origin year's latest observation -- a simplified, chain-ladder-style
/// proxy for Schnieper's claim-level IBNER adjustment, useful as a quick
/// IBNER-aware development pattern but not a statistically equivalent
/// estimator to the one in the cited paper.
#[pyclass(module = "pyre.claims.triangles", subclass)]
pub struct IBNERPatternExtractor {
    inner: CoreIbner,
}

#[pymethods]
impl IBNERPatternExtractor {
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
    #[pyo3(signature = (triangle, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        triangle: &Bound<'_, Triangle>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 1, 1, args, kwargs)?;
        let tri = triangle.borrow();
        Ok(IBNERPatternExtractor {
            inner: CoreIbner::new(&tri.inner).map_err(curve_err)?,
        })
    }

    #[getter]
    fn triangle<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        cells_to_dict(py, &self.inner.cells)
    }

    #[getter]
    fn origin_years(&self) -> Vec<i64> {
        self.inner.origin_years.clone()
    }

    #[getter]
    fn dev_periods(&self) -> Vec<i64> {
        self.inner.dev_periods.clone()
    }

    #[getter(_N_triangle)]
    fn n_triangle_cells<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        cells_to_dict(py, &self.inner.n_triangle)
    }

    #[getter(_D_triangle)]
    fn d_triangle_cells<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        cells_to_dict(py, &self.inner.d_triangle)
    }

    #[allow(non_snake_case)]
    /// Compute the N (cumulative) and D (age-to-age development factor) triangles.
    fn _compute_N_and_D(&mut self) -> PyResult<()> {
        self.inner.compute_n_and_d().map_err(curve_err)
    }

    /// Returns the N triangle (cumulative values) as a Triangle instance.
    #[pyo3(name = "get_N_triangle")]
    fn get_n_triangle(&self) -> Triangle {
        Triangle {
            inner: self.inner.n_triangle(),
        }
    }

    /// Returns the D triangle (age-to-age development factors, first period normalized to 1.0).
    #[pyo3(name = "get_D_triangle")]
    fn get_d_triangle(&self) -> Triangle {
        Triangle {
            inner: self.inner.d_triangle_normalized(),
        }
    }

    /// Returns, per origin year, the product of the average age-to-age development
    /// factors for every development period after that year's latest available data.
    #[pyo3(name = "get_IBNER_pattern")]
    fn get_ibner_pattern<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        map_to_dict(py, &self.inner.ibner_pattern())
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let tri = Triangle {
            inner: core::Triangle::new(
                self.inner.cells.clone(),
                Some(self.inner.origin_years.clone()),
                Some(self.inner.dev_periods.clone()),
            ),
        };
        let d = PyDict::new(py);
        d.set_item("triangle", Bound::new(py, tri)?.call_method0("to_dict")?)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = cls.py();
        let t = d
            .get_item("triangle")?
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("triangle"))?;
        let tri = py.get_type::<Triangle>().call_method1("from_dict", (t,))?;
        cls.call1((tri,))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
        reduce(slf.as_any())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Triangle>()?;
    m.add_class::<IBNERPatternExtractor>()?;
    Ok(())
}
