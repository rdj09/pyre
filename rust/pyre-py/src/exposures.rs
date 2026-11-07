//! Bindings for `ExposureMetaData` and `ExposureValues`.
use chrono::NaiveDate;
use pyo3::basic::CompareOp;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple, PyType};
use pyre_core::exposures::{check_period, check_values, ExposureMeta};
use pyre_core::treaty::ExposureBasis;

use crate::convert::{enum_from_obj, name_to_enum};
use crate::dataclass::{bool_result, dataclass_repr, dataclass_to_dict, kwargs_from_dict, reduce};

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
    #[new]
    #[pyo3(signature = (
        exposure_id, exposure_name, exposure_period_start, exposure_period_end, currency,
        aggregate = false, line_of_business = None, stacking_id = None,
        exposure_type = ExposureTypeArg::Default, location = None, peril = None,
        occupancy = None
    ))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        exposure_id: String,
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
    ) -> PyResult<Self> {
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
                exposure_id,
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
    fn set_exposure_id(&mut self, v: String) {
        self.inner.exposure_id = v;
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
    #[new]
    #[pyo3(signature = (exposure_value, attachment_point, limit))]
    fn new(exposure_value: f64, attachment_point: f64, limit: f64) -> PyResult<Self> {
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

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ExposureMetaData>()?;
    m.add_class::<ExposureValues>()?;
    Ok(())
}
