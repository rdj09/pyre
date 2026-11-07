//! Bindings for `ClaimDevelopmentHistory` and `ClaimsMetaData`.
use chrono::NaiveDate;
use pyo3::basic::CompareOp;
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple, PyType};
use pyre_core::claims::{ClaimMeta, DevError, DevHistory};
use pyre_core::treaty::ClaimYearType;

use crate::convert::{enum_from_obj, name_to_enum, pyre_exc};
use crate::dataclass::{bool_result, dataclass_repr, dataclass_to_dict, kwargs_from_dict, reduce};

const HISTORY_FIELDS: [&str; 3] = [
    "development_months",
    "cumulative_dev_paid",
    "cumulative_dev_incurred",
];

const META_FIELDS: [&str; 11] = [
    "claim_id",
    "currency",
    "contract_limit",
    "contract_deductible",
    "claim_in_xs_of_deductible",
    "claim_year_basis",
    "loss_date",
    "policy_inception_date",
    "report_date",
    "line_of_business",
    "status",
];

const META_DATES: [&str; 3] = ["loss_date", "policy_inception_date", "report_date"];

fn dev_err(e: DevError) -> PyErr {
    match e {
        DevError::EmptyIndex => PyIndexError::new_err("list index out of range"),
        DevError::LengthMismatch => PyValueError::new_err(
            "All development lists (months, paid, incurred) must have the same length.",
        ),
    }
}

// ---- ClaimDevelopmentHistory -----------------------------------------------------------

#[pyclass(module = "pyre.claims.claims", subclass)]
pub struct ClaimDevelopmentHistory {
    inner: DevHistory,
}

#[pymethods]
impl ClaimDevelopmentHistory {
    #[new]
    #[pyo3(signature = (development_months = None, cumulative_dev_paid = None, cumulative_dev_incurred = None))]
    fn new(
        development_months: Option<Vec<i64>>,
        cumulative_dev_paid: Option<Vec<f64>>,
        cumulative_dev_incurred: Option<Vec<f64>>,
    ) -> Self {
        ClaimDevelopmentHistory {
            inner: DevHistory {
                months: development_months.unwrap_or_default(),
                paid: cumulative_dev_paid.unwrap_or_default(),
                incurred: cumulative_dev_incurred.unwrap_or_default(),
            },
        }
    }

    #[getter]
    fn development_months(&self) -> Vec<i64> {
        self.inner.months.clone()
    }

    #[setter]
    fn set_development_months(&mut self, value: Vec<i64>) {
        self.inner.months = value;
    }

    #[getter]
    fn cumulative_dev_paid(&self) -> Vec<f64> {
        self.inner.paid.clone()
    }

    #[setter]
    fn set_cumulative_dev_paid(&mut self, value: Vec<f64>) {
        self.inner.paid = value;
    }

    #[getter]
    fn cumulative_dev_incurred(&self) -> Vec<f64> {
        self.inner.incurred.clone()
    }

    #[setter]
    fn set_cumulative_dev_incurred(&mut self, value: Vec<f64>) {
        self.inner.incurred = value;
    }

    #[getter]
    fn cumulative_reserved_amount(&self) -> PyResult<Vec<f64>> {
        self.inner.reserved().map_err(dev_err)
    }

    #[getter]
    fn latest_paid(&self) -> f64 {
        self.inner.latest_paid()
    }

    #[getter]
    fn latest_incurred(&self) -> f64 {
        self.inner.latest_incurred()
    }

    #[getter]
    fn latest_reserved_amount(&self) -> PyResult<f64> {
        self.inner.latest_reserved().map_err(dev_err)
    }

    #[getter]
    fn latest_development_month(&self) -> i64 {
        self.inner.latest_month()
    }

    #[staticmethod]
    fn incremental_dev(cumulative_dev: Vec<f64>) -> PyResult<Vec<f64>> {
        DevHistory::incremental(&cumulative_dev).map_err(dev_err)
    }

    #[getter]
    fn incremental_dev_incurred(&self) -> PyResult<Vec<f64>> {
        DevHistory::incremental(&self.inner.incurred).map_err(dev_err)
    }

    #[getter]
    fn incremental_dev_paid(&self) -> PyResult<Vec<f64>> {
        DevHistory::incremental(&self.inner.paid).map_err(dev_err)
    }

    #[getter]
    fn mean_payment_duration(&self) -> PyResult<Option<f64>> {
        self.inner.mean_payment_duration().map_err(dev_err)
    }

    fn to_dict<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyDict>> {
        dataclass_to_dict(slf.as_any(), &HISTORY_FIELDS, &[], &[])
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        cls.call((), Some(&kwargs_from_dict(d, &[], &[])?))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        dataclass_repr(slf.as_any(), &HISTORY_FIELDS)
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

// ---- ClaimsMetaData --------------------------------------------------------------------

#[pyclass(module = "pyre.claims.claims", subclass)]
pub struct ClaimsMetaData {
    inner: ClaimMeta,
}

fn year_type_of(obj: &Bound<'_, PyAny>) -> PyResult<ClaimYearType> {
    enum_from_obj(obj, "ClaimYearType", ClaimYearType::from_name)
}

fn epoch_default() -> NaiveDate {
    NaiveDate::from_ymd_opt(1900, 1, 1).expect("valid date")
}

#[pymethods]
impl ClaimsMetaData {
    #[new]
    #[pyo3(signature = (
        claim_id, currency, contract_limit = 0.0, contract_deductible = 0.0,
        claim_in_xs_of_deductible = false, claim_year_basis = None, loss_date = None,
        policy_inception_date = None, report_date = None, line_of_business = None,
        status = Some("Open".to_string())
    ))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        claim_id: String,
        currency: String,
        contract_limit: f64,
        contract_deductible: f64,
        claim_in_xs_of_deductible: bool,
        claim_year_basis: Option<&Bound<'_, PyAny>>,
        loss_date: Option<NaiveDate>,
        policy_inception_date: Option<NaiveDate>,
        report_date: Option<NaiveDate>,
        line_of_business: Option<String>,
        status: Option<String>,
    ) -> PyResult<Self> {
        let basis = match claim_year_basis {
            Some(b) => year_type_of(b)?,
            None => ClaimYearType::AccidentYear,
        };
        Ok(ClaimsMetaData {
            inner: ClaimMeta {
                claim_id,
                currency,
                contract_limit,
                contract_deductible,
                claim_in_xs_of_deductible,
                claim_year_basis: basis,
                loss_date: loss_date.unwrap_or_else(epoch_default),
                policy_inception_date: policy_inception_date.unwrap_or_else(epoch_default),
                report_date: report_date.unwrap_or_else(epoch_default),
                line_of_business,
                status,
            },
        })
    }

    #[getter]
    fn claim_id(&self) -> String {
        self.inner.claim_id.clone()
    }
    #[setter]
    fn set_claim_id(&mut self, v: String) {
        self.inner.claim_id = v;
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
    fn contract_limit(&self) -> f64 {
        self.inner.contract_limit
    }
    #[setter]
    fn set_contract_limit(&mut self, v: f64) {
        self.inner.contract_limit = v;
    }

    #[getter]
    fn contract_deductible(&self) -> f64 {
        self.inner.contract_deductible
    }
    #[setter]
    fn set_contract_deductible(&mut self, v: f64) {
        self.inner.contract_deductible = v;
    }

    #[getter]
    fn claim_in_xs_of_deductible(&self) -> bool {
        self.inner.claim_in_xs_of_deductible
    }
    #[setter]
    fn set_claim_in_xs_of_deductible(&mut self, v: bool) {
        self.inner.claim_in_xs_of_deductible = v;
    }

    #[getter]
    fn claim_year_basis(&self, py: Python<'_>) -> PyResult<PyObject> {
        name_to_enum(py, "ClaimYearType", self.inner.claim_year_basis.name())
    }
    #[setter]
    fn set_claim_year_basis(&mut self, v: &Bound<'_, PyAny>) -> PyResult<()> {
        self.inner.claim_year_basis = year_type_of(v)?;
        Ok(())
    }

    #[getter]
    fn loss_date(&self) -> NaiveDate {
        self.inner.loss_date
    }
    #[setter]
    fn set_loss_date(&mut self, v: NaiveDate) {
        self.inner.loss_date = v;
    }

    #[getter]
    fn policy_inception_date(&self) -> NaiveDate {
        self.inner.policy_inception_date
    }
    #[setter]
    fn set_policy_inception_date(&mut self, v: NaiveDate) {
        self.inner.policy_inception_date = v;
    }

    #[getter]
    fn report_date(&self) -> NaiveDate {
        self.inner.report_date
    }
    #[setter]
    fn set_report_date(&mut self, v: NaiveDate) {
        self.inner.report_date = v;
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
    fn status(&self) -> Option<String> {
        self.inner.status.clone()
    }
    #[setter]
    fn set_status(&mut self, v: Option<String>) {
        self.inner.status = v;
    }

    /// Year selected by `claim_year_basis`. The "required date missing" branch is
    /// unreachable with strict enum typing but kept for parity.
    #[getter]
    fn modelling_year(&self, py: Python<'_>) -> PyResult<i32> {
        match self.inner.modelling_year() {
            Some(y) => Ok(y),
            None => Err(pyre_exc(
                py,
                "ClaimsException",
                "Required date missing from data",
                Some(&self.inner.claim_id),
            )),
        }
    }

    fn to_dict<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyDict>> {
        dataclass_to_dict(
            slf.as_any(),
            &META_FIELDS,
            &["claim_year_basis"],
            &META_DATES,
        )
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let kwargs = kwargs_from_dict(d, &[("claim_year_basis", "ClaimYearType")], &META_DATES)?;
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

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ClaimDevelopmentHistory>()?;
    m.add_class::<ClaimsMetaData>()?;
    Ok(())
}
