//! Bindings for `ExposureMetaData`, `ExposureValues`, `Exposure` and `Exposures`.
use chrono::{Datelike, NaiveDate};
use pyo3::basic::CompareOp;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple, PyType};
use pyre_core::exposures::{check_period, check_values, earned_pct, written_value, ExposureMeta};
use pyre_core::treaty::ExposureBasis;

use crate::container::{self, clone_items};
use crate::convert::{enum_from_obj, name_to_enum, IdStr};
use crate::dataclass::{bool_result, dataclass_repr, dataclass_to_dict, kwargs_from_dict, reduce};
use crate::subclass::reject_extras_on_base;

const META_FIELDS: [&str; 12] = [
    "exposure_id",
    "exposure_name",
    "exposure_period_start",
    "exposure_period_end",
    "currency",
    "aggregate",
    "line_of_business",
    "stacking_id",
    "exposure_type",
    "location",
    "peril",
    "occupancy",
];
const META_DATES: [&str; 2] = ["exposure_period_start", "exposure_period_end"];
const VALUE_FIELDS: [&str; 3] = ["exposure_value", "attachment_point", "limit"];

fn basis_of(obj: &Bound<'_, PyAny>) -> PyResult<ExposureBasis> {
    enum_from_obj(obj, "ExposureBasis", ExposureBasis::from_name)
}

fn val_err(e: pyre_core::exposures::ExposureError) -> PyErr {
    PyValueError::new_err(e.message())
}

/// `exposure_type` argument: omitted (EARNED), explicit `None`, or a value to convert.
enum ExposureTypeArg {
    Default,
    None,
    Value(PyObject),
}

impl<'py> FromPyObject<'py> for ExposureTypeArg {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        if ob.is_none() {
            Ok(ExposureTypeArg::None)
        } else {
            Ok(ExposureTypeArg::Value(ob.clone().unbind()))
        }
    }
}

// ---- ExposureMetaData ------------------------------------------------------------------

#[pyclass(module = "pyre.exposures.exposures", subclass)]
pub struct ExposureMetaData {
    inner: ExposureMeta,
}

#[pymethods]
impl ExposureMetaData {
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
    #[pyo3(signature = (
        exposure_id, exposure_name, exposure_period_start, exposure_period_end, currency,
        aggregate = false, line_of_business = None, stacking_id = None,
        exposure_type = ExposureTypeArg::Default, location = None, peril = None,
        occupancy = None, *args, **kwargs))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        cls: &Bound<'_, PyType>,
        py: Python<'_>,
        exposure_id: IdStr,
        exposure_name: String,
        exposure_period_start: NaiveDate,
        exposure_period_end: NaiveDate,
        currency: String,
        aggregate: bool,
        line_of_business: Option<String>,
        stacking_id: Option<String>,
        exposure_type: ExposureTypeArg,
        location: Option<String>,
        peril: Option<String>,
        occupancy: Option<String>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 5, 12, args, kwargs)?;
        // Python's dataclass assigns start, then end, through a validating __setattr__,
        // so a reversed period raises the "start after end" message at construction.
        check_period(exposure_period_start, exposure_period_end).map_err(val_err)?;
        let exposure_type = match exposure_type {
            ExposureTypeArg::Default => Some(ExposureBasis::Earned),
            ExposureTypeArg::None => None,
            ExposureTypeArg::Value(o) => Some(basis_of(o.bind(py))?),
        };
        Ok(ExposureMetaData {
            inner: ExposureMeta {
                exposure_id: exposure_id.0,
                exposure_name,
                exposure_period_start,
                exposure_period_end,
                currency,
                aggregate,
                line_of_business,
                stacking_id,
                exposure_type,
                location,
                peril,
                occupancy,
            },
        })
    }

    #[getter]
    fn exposure_id(&self) -> String {
        self.inner.exposure_id.clone()
    }
    #[setter]
    fn set_exposure_id(&mut self, v: IdStr) {
        self.inner.exposure_id = v.0;
    }

    #[getter]
    fn exposure_name(&self) -> String {
        self.inner.exposure_name.clone()
    }
    #[setter]
    fn set_exposure_name(&mut self, v: String) {
        self.inner.exposure_name = v;
    }

    #[getter]
    fn exposure_period_start(&self) -> NaiveDate {
        self.inner.exposure_period_start
    }
    /// Rejects (without applying) a start after the current end.
    #[setter]
    fn set_exposure_period_start(&mut self, v: NaiveDate) -> PyResult<()> {
        check_period(v, self.inner.exposure_period_end).map_err(val_err)?;
        self.inner.exposure_period_start = v;
        Ok(())
    }

    #[getter]
    fn exposure_period_end(&self) -> NaiveDate {
        self.inner.exposure_period_end
    }
    /// Rejects (without applying) an end before the current start.
    #[setter]
    fn set_exposure_period_end(&mut self, v: NaiveDate) -> PyResult<()> {
        check_period(self.inner.exposure_period_start, v).map_err(val_err)?;
        self.inner.exposure_period_end = v;
        Ok(())
    }

    #[getter]
    fn currency(&self) -> String {
        self.inner.currency.clone()
    }
    #[setter]
    fn set_currency(&mut self, v: String) {
        self.inner.currency = v;
    }

    #[getter]
    fn aggregate(&self) -> bool {
        self.inner.aggregate
    }
    #[setter]
    fn set_aggregate(&mut self, v: bool) {
        self.inner.aggregate = v;
    }

    #[getter]
    fn line_of_business(&self) -> Option<String> {
        self.inner.line_of_business.clone()
    }
    #[setter]
    fn set_line_of_business(&mut self, v: Option<String>) {
        self.inner.line_of_business = v;
    }

    #[getter]
    fn stacking_id(&self) -> Option<String> {
        self.inner.stacking_id.clone()
    }
    #[setter]
    fn set_stacking_id(&mut self, v: Option<String>) {
        self.inner.stacking_id = v;
    }

    #[getter]
    fn exposure_type(&self, py: Python<'_>) -> PyResult<PyObject> {
        match self.inner.exposure_type {
            Some(b) => name_to_enum(py, "ExposureBasis", b.name()),
            None => Ok(py.None()),
        }
    }
    #[setter]
    fn set_exposure_type(&mut self, v: Option<&Bound<'_, PyAny>>) -> PyResult<()> {
        self.inner.exposure_type = match v {
            Some(o) if !o.is_none() => Some(basis_of(o)?),
            _ => None,
        };
        Ok(())
    }

    #[getter]
    fn location(&self) -> Option<String> {
        self.inner.location.clone()
    }
    #[setter]
    fn set_location(&mut self, v: Option<String>) {
        self.inner.location = v;
    }

    #[getter]
    fn peril(&self) -> Option<String> {
        self.inner.peril.clone()
    }
    #[setter]
    fn set_peril(&mut self, v: Option<String>) {
        self.inner.peril = v;
    }

    #[getter]
    fn occupancy(&self) -> Option<String> {
        self.inner.occupancy.clone()
    }
    #[setter]
    fn set_occupancy(&mut self, v: Option<String>) {
        self.inner.occupancy = v;
    }

    /// Number of days in the exposure period.
    #[getter]
    fn exposure_term_length_days(&self) -> i64 {
        self.inner.term_length_days()
    }

    fn to_dict<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyDict>> {
        let d = dataclass_to_dict(slf.as_any(), &META_FIELDS, &[], &META_DATES)?;
        let name: Option<&str> = slf.borrow().inner.exposure_type.map(|b| b.name());
        d.set_item("exposure_type", name)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let kwargs = kwargs_from_dict(d, &[("exposure_type", "ExposureBasis")], &META_DATES)?;
        cls.call((), Some(&kwargs))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        dataclass_repr(slf.as_any(), &META_FIELDS)
    }

    fn __richcmp__(
        slf: &Bound<'_, Self>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let py = slf.py();
        if !other.get_type().is(slf.get_type()) {
            return Ok(py.NotImplemented());
        }
        let eq = slf.borrow().inner == other.downcast::<Self>()?.borrow().inner;
        Ok(bool_result(py, eq, op))
    }
}

// ---- ExposureValues --------------------------------------------------------------------

#[pyclass(module = "pyre.exposures.exposures", subclass)]
pub struct ExposureValues {
    exposure_value: f64,
    attachment_point: f64,
    limit: f64,
}

#[pymethods]
impl ExposureValues {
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
    #[pyo3(signature = (exposure_value, attachment_point, limit, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        exposure_value: f64,
        attachment_point: f64,
        limit: f64,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 3, 3, args, kwargs)?;
        check_values(attachment_point, limit).map_err(val_err)?;
        Ok(ExposureValues {
            exposure_value,
            attachment_point,
            limit,
        })
    }

    #[getter]
    fn exposure_value(&self) -> f64 {
        self.exposure_value
    }
    #[setter]
    fn set_exposure_value(&mut self, v: f64) {
        self.exposure_value = v;
    }

    #[getter]
    fn attachment_point(&self) -> f64 {
        self.attachment_point
    }
    #[setter]
    fn set_attachment_point(&mut self, v: f64) -> PyResult<()> {
        check_values(v, 0.0).map_err(val_err)?;
        self.attachment_point = v;
        Ok(())
    }

    #[getter]
    fn limit(&self) -> f64 {
        self.limit
    }
    #[setter]
    fn set_limit(&mut self, v: f64) -> PyResult<()> {
        check_values(0.0, v).map_err(val_err)?;
        self.limit = v;
        Ok(())
    }

    fn to_dict<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyDict>> {
        dataclass_to_dict(slf.as_any(), &VALUE_FIELDS, &[], &[])
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let kwargs = kwargs_from_dict(d, &[], &[])?;
        cls.call((), Some(&kwargs))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        dataclass_repr(slf.as_any(), &VALUE_FIELDS)
    }

    fn __richcmp__(
        slf: &Bound<'_, Self>,
        other: &Bound<'_, PyAny>,
        op: CompareOp,
    ) -> PyResult<PyObject> {
        let py = slf.py();
        if !other.get_type().is(slf.get_type()) {
            return Ok(py.NotImplemented());
        }
        let o = other.downcast::<Self>()?.borrow();
        let s = slf.borrow();
        let eq = s.exposure_value == o.exposure_value
            && s.attachment_point == o.attachment_point
            && s.limit == o.limit;
        Ok(bool_result(py, eq, op))
    }
}

// ---- Exposure --------------------------------------------------------------------------

/// An exposure: shared (not copied) metadata and values.
#[pyclass(module = "pyre.exposures.exposures", subclass)]
pub struct Exposure {
    meta: Py<ExposureMetaData>,
    values: Py<ExposureValues>,
}

impl Exposure {
    fn pct(&self, py: Python<'_>, analysis_date: NaiveDate) -> f64 {
        let m = self.meta.borrow(py);
        earned_pct(
            m.inner.exposure_period_start,
            m.inner.exposure_period_end,
            analysis_date,
            m.inner.aggregate,
        )
    }

    fn year(&self, py: Python<'_>) -> i32 {
        self.meta.borrow(py).inner.exposure_period_start.year()
    }
}

#[pymethods]
impl Exposure {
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
    #[pyo3(signature = (exposure_meta, exposure_values, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        exposure_meta: Py<ExposureMetaData>,
        exposure_values: Py<ExposureValues>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 2, 2, args, kwargs)?;
        Ok(Exposure {
            meta: exposure_meta,
            values: exposure_values,
        })
    }

    #[getter]
    fn exposure_meta(&self, py: Python<'_>) -> Py<ExposureMetaData> {
        self.meta.clone_ref(py)
    }

    #[getter]
    fn exposure_values(&self, py: Python<'_>) -> Py<ExposureValues> {
        self.values.clone_ref(py)
    }

    /// Calendar year in which the exposure period starts.
    #[getter]
    fn modelling_year(&self, py: Python<'_>) -> i32 {
        self.year(py)
    }

    #[pyo3(name = "_earned_pct")]
    fn earned_pct_py(&self, py: Python<'_>, analysis_date: NaiveDate) -> f64 {
        self.pct(py, analysis_date)
    }

    fn earned_exposure_value(&self, py: Python<'_>, analysis_date: NaiveDate) -> f64 {
        self.values.borrow(py).exposure_value * self.pct(py, analysis_date)
    }

    fn written_exposure_value(&self, py: Python<'_>, analysis_date: NaiveDate) -> f64 {
        let pct = self.pct(py, analysis_date);
        written_value(
            self.meta.borrow(py).inner.exposure_type,
            self.values.borrow(py).exposure_value,
            pct,
        )
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let m = self.meta.borrow(py);
        let r = |s: &str| -> PyResult<String> { Ok(PyString::new(py, s).repr()?.to_string()) };
        Ok(format!(
            "Exposure(id={}, name={})",
            r(&m.inner.exposure_id)?,
            r(&m.inner.exposure_name)?
        ))
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("exposure_meta", self.meta.bind(py).call_method0("to_dict")?)?;
        d.set_item(
            "exposure_values",
            self.values.bind(py).call_method0("to_dict")?,
        )?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = cls.py();
        let key = |k: &str| -> PyResult<Bound<'py, PyAny>> {
            d.get_item(k)?
                .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err(k.to_string()))
        };
        let meta = py
            .get_type::<ExposureMetaData>()
            .call_method1("from_dict", (key("exposure_meta")?,))?;
        let values = py
            .get_type::<ExposureValues>()
            .call_method1("from_dict", (key("exposure_values")?,))?;
        cls.call1((meta, values))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }
}

// ---- Exposures -------------------------------------------------------------------------

/// Ordered container of `Exposure` objects (same contract as `Claims`).
#[pyclass(module = "pyre.exposures.exposures", subclass)]
pub struct Exposures {
    items: Vec<Py<Exposure>>,
}

#[pymethods]
impl Exposures {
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
    #[pyo3(signature = (exposures, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        exposures: Vec<Py<Exposure>>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 1, 1, args, kwargs)?;
        Ok(Exposures { items: exposures })
    }

    #[getter]
    fn exposures<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, self.items.iter().map(|c| c.clone_ref(py)))
    }

    #[setter]
    fn set_exposures(&mut self, value: Vec<Py<Exposure>>) {
        self.items = value;
    }

    fn append(&mut self, exposure: Py<Exposure>) {
        self.items.push(exposure);
    }

    fn __len__(&self) -> usize {
        self.items.len()
    }

    fn __iter__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.exposures(py)?.call_method0("__iter__")
    }

    fn __getitem__(slf: &Bound<'_, Self>, index: &Bound<'_, PyAny>) -> PyResult<PyObject> {
        let items = clone_items(slf.py(), &slf.borrow().items);
        container::getitem(slf.as_any(), &items, index)
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        let items = clone_items(slf.py(), &slf.borrow().items);
        container::repr(slf.as_any(), &items)
    }

    #[getter]
    fn modelling_years(&self, py: Python<'_>) -> Vec<i32> {
        let mut years: Vec<i32> = self.items.iter().map(|e| e.borrow(py).year(py)).collect();
        years.sort_unstable();
        years.dedup();
        years
    }

    #[getter]
    fn currencies<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PySet>> {
        let set = PySet::empty(py)?;
        for e in &self.items {
            set.add(e.borrow(py).meta.borrow(py).inner.currency.clone())?;
        }
        Ok(set)
    }

    #[getter]
    fn exposure_ids(&self, py: Python<'_>) -> Vec<String> {
        self.items
            .iter()
            .map(|e| e.borrow(py).meta.borrow(py).inner.exposure_id.clone())
            .collect()
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        let list = PyList::empty(py);
        for e in &self.items {
            list.append(e.bind(py).call_method0("to_dict")?)?;
        }
        d.set_item("exposures", list)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = cls.py();
        let exposure_cls = py.get_type::<Exposure>();
        let out = PyList::empty(py);
        let items = d
            .get_item("exposures")?
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("exposures"))?;
        for item in items.try_iter()? {
            out.append(exposure_cls.call_method1("from_dict", (item?,))?)?;
        }
        cls.call1((out,))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ExposureMetaData>()?;
    m.add_class::<ExposureValues>()?;
    m.add_class::<Exposure>()?;
    m.add_class::<Exposures>()?;
    Ok(())
}
