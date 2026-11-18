//! Bindings for the scalar layer loss functions and the treaty classes.
use chrono::NaiveDate;
use pyo3::basic::CompareOp;
use pyo3::exceptions::{PyKeyError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple, PyType};
use pyre_core::treaty::{
    self, ClaimTriggerBasis, ContractType, IndexationClauseType, LayerSpec, LayerTerms,
};

use crate::convert::{core_err, enum_from_obj, name_to_enum, pyre_exc, IdStr};
use crate::dataclass::{bool_result, dataclass_repr, dataclass_to_dict, kwargs_from_dict, reduce};
use crate::subclass::reject_extras_on_base;

const LAYER_FIELDS: [&str; 18] = [
    "layer_id",
    "layer_name",
    "layer_type",
    "occurrence_attachment",
    "occurrence_limit",
    "aggregate_attachment",
    "aggregate_limit",
    "subject_lines_of_business",
    "subject_lob_exposure_amounts",
    "full_subject_premium",
    "written_line",
    "signed_line",
    "number_of_reinstatements",
    "reinstatement_cost",
    "cession",
    "inures_to_benefit_of",
    "interlocking_classes",
    "sum_insured",
];

const META_FIELDS: [&str; 9] = [
    "contract_id",
    "contract_description",
    "cedent_name",
    "trigger_basis",
    "indexation_clause",
    "indexation_margin",
    "inception_date",
    "expiration_date",
    "fx_rates",
];

// ---- scalar functions ------------------------------------------------------------------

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

// ---- argument extraction helpers -------------------------------------------------------

/// `dict[int, float]`; int or numeric-string keys, insertion order kept.
struct IntKeyed(Vec<(i64, f64)>);

impl<'py> FromPyObject<'py> for IntKeyed {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        let dict = ob
            .downcast::<PyDict>()
            .map_err(|_| PyTypeError::new_err("expected a dict[int, float]"))?;
        let mut out: Vec<(i64, f64)> = Vec::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            let key: i64 = if k.is_instance_of::<PyInt>() {
                k.extract()?
            } else if let Ok(s) = k.downcast::<PyString>() {
                s.to_str()?.trim().parse().map_err(|_| {
                    PyTypeError::new_err(format!("reinstatement_cost key {k} is not an integer"))
                })?
            } else {
                return Err(PyTypeError::new_err("reinstatement_cost keys must be int"));
            };
            let val: f64 = v.extract()?;
            match out.iter_mut().find(|(k2, _)| *k2 == key) {
                Some(slot) => slot.1 = val,
                None => out.push((key, val)),
            }
        }
        Ok(IntKeyed(out))
    }
}

/// `dict[str, float]`, insertion order kept.
struct StrKeyed(Vec<(String, f64)>);

impl<'py> FromPyObject<'py> for StrKeyed {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        let dict = ob
            .downcast::<PyDict>()
            .map_err(|_| PyTypeError::new_err("expected a dict[str, float]"))?;
        let mut out = Vec::with_capacity(dict.len());
        for (k, v) in dict.iter() {
            out.push((k.extract::<String>()?, v.extract::<f64>()?));
        }
        Ok(StrKeyed(out))
    }
}

fn to_dict_obj<'py, K: IntoPyObject<'py> + Clone>(
    py: Python<'py>,
    items: &[(K, f64)],
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    for (k, v) in items {
        d.set_item(k.clone(), v)?;
    }
    Ok(d)
}

/// Order-insensitive dict equality.
fn map_eq<K: PartialEq>(a: &[(K, f64)], b: &[(K, f64)]) -> bool {
    a.len() == b.len()
        && a.iter()
            .all(|(k, v)| b.iter().any(|(k2, v2)| k == k2 && v == v2))
}

fn collect_layers(layers: &Bound<'_, PyAny>) -> PyResult<Vec<Py<RILayer>>> {
    layers
        .try_iter()?
        .map(|item| Ok(item?.downcast_into::<RILayer>()?.unbind()))
        .collect()
}

// ---- RILayer ---------------------------------------------------------------------------

#[pyclass(module = "pyre.treaty.contracts", subclass)]
pub struct RILayer {
    #[pyo3(get, set)]
    layer_id: i64,
    #[pyo3(get, set)]
    layer_name: String,
    layer_type: ContractType,
    #[pyo3(get, set)]
    occurrence_attachment: f64,
    #[pyo3(get, set)]
    occurrence_limit: f64,
    #[pyo3(get, set)]
    aggregate_attachment: f64,
    #[pyo3(get, set)]
    aggregate_limit: f64,
    #[pyo3(get, set)]
    subject_lines_of_business: Vec<String>,
    #[pyo3(get, set)]
    subject_lob_exposure_amounts: Vec<f64>,
    #[pyo3(get, set)]
    full_subject_premium: f64,
    #[pyo3(get, set)]
    written_line: f64,
    #[pyo3(get, set)]
    signed_line: f64,
    #[pyo3(get, set)]
    number_of_reinstatements: i64,
    reinstatement_cost: Vec<(i64, f64)>,
    #[pyo3(get, set)]
    cession: f64,
    #[pyo3(get, set)]
    inures_to_benefit_of: Vec<i64>,
    #[pyo3(get, set)]
    interlocking_classes: Vec<String>,
    #[pyo3(get, set)]
    sum_insured: Option<f64>,
}

impl RILayer {
    pub(crate) fn spec(&self) -> LayerSpec {
        LayerSpec {
            layer_id: self.layer_id,
            layer_type: self.layer_type,
            attachment: self.occurrence_attachment,
            limit: self.occurrence_limit,
            sum_insured: self.sum_insured,
            cession: self.cession,
        }
    }

    /// Occurrence plus annual terms (aggregate deductible/limit, reinstatements).
    pub(crate) fn terms(&self) -> LayerTerms {
        LayerTerms::new(
            self.spec(),
            self.aggregate_attachment,
            self.aggregate_limit,
            self.number_of_reinstatements,
            &self.reinstatement_cost,
        )
    }
}

fn contract_type_of(obj: &Bound<'_, PyAny>) -> PyResult<ContractType> {
    enum_from_obj(obj, "ContractType", ContractType::from_name)
}

#[pymethods]
impl RILayer {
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
        layer_id, layer_name, layer_type, occurrence_attachment, occurrence_limit,
        aggregate_attachment, aggregate_limit, subject_lines_of_business,
        subject_lob_exposure_amounts, full_subject_premium, written_line, signed_line,
        number_of_reinstatements, reinstatement_cost, cession = 1.0,
        inures_to_benefit_of = None, interlocking_classes = None, sum_insured = None, *args, **kwargs))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        cls: &Bound<'_, PyType>,
        layer_id: i64,
        layer_name: String,
        layer_type: &Bound<'_, PyAny>,
        occurrence_attachment: f64,
        occurrence_limit: f64,
        aggregate_attachment: f64,
        aggregate_limit: f64,
        subject_lines_of_business: Vec<String>,
        subject_lob_exposure_amounts: Vec<f64>,
        full_subject_premium: f64,
        written_line: f64,
        signed_line: f64,
        number_of_reinstatements: i64,
        reinstatement_cost: IntKeyed,
        cession: f64,
        inures_to_benefit_of: Option<Vec<i64>>,
        interlocking_classes: Option<Vec<String>>,
        sum_insured: Option<f64>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 14, 18, args, kwargs)?;
        Ok(RILayer {
            layer_id,
            layer_name,
            layer_type: contract_type_of(layer_type)?,
            occurrence_attachment,
            occurrence_limit,
            aggregate_attachment,
            aggregate_limit,
            subject_lines_of_business,
            subject_lob_exposure_amounts,
            full_subject_premium,
            written_line,
            signed_line,
            number_of_reinstatements,
            reinstatement_cost: reinstatement_cost.0,
            cession,
            inures_to_benefit_of: inures_to_benefit_of.unwrap_or_default(),
            interlocking_classes: interlocking_classes.unwrap_or_default(),
            sum_insured,
        })
    }

    #[getter]
    fn layer_type(&self, py: Python<'_>) -> PyResult<PyObject> {
        name_to_enum(py, "ContractType", self.layer_type.name())
    }

    #[setter]
    fn set_layer_type(&mut self, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.layer_type = contract_type_of(value)?;
        Ok(())
    }

    #[getter]
    fn reinstatement_cost<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        to_dict_obj(py, &self.reinstatement_cost)
    }

    #[setter]
    fn set_reinstatement_cost(&mut self, value: IntKeyed) {
        self.reinstatement_cost = value.0;
    }

    #[getter]
    fn written_line_premium(&self) -> f64 {
        self.cession * self.written_line * self.full_subject_premium
    }

    #[getter]
    fn signed_line_premium(&self) -> f64 {
        self.cession * self.signed_line * self.full_subject_premium
    }

    /// Per-occurrence loss to the layer for one gross amount (QUOTA_SHARE applies
    /// `cession`; inuring is the caller's job).
    fn loss_to_layer_fn(&self, gross_amount: f64) -> PyResult<f64> {
        self.spec().loss(gross_amount).map_err(core_err)
    }

    /// Annual capacity: for an XoL-family layer with `k > 0` reinstatements,
    /// `min(aggregate_limit, occurrence_limit * (1 + k))` (just `occurrence_limit * (1 + k)`
    /// when `aggregate_limit` is 0); otherwise `aggregate_limit` if > 0, else `inf`.
    #[getter]
    fn aggregate_capacity(&self) -> f64 {
        self.terms().capacity()
    }

    /// Annual ceded loss for one year: `min(max(base - aggregate_attachment, 0), capacity)`
    /// where `base` is `ground_up_total` for AGGREGATE_STOP_LOSS, else `recoveries_total`.
    fn annual_ceded(&self, recoveries_total: f64, ground_up_total: f64) -> f64 {
        self.terms().annual_ceded(recoveries_total, ground_up_total)
    }

    /// Reinstatement premium factor for one year's annual ceded loss (pro rata as to
    /// amount): reinstatement premium = factor * deposit premium.
    fn reinstatement_premium_factor(&self, annual_ceded: f64) -> f64 {
        self.terms().reinstatement_premium_factor(annual_ceded)
    }

    /// `loss_to_layer_fn` applied elementwise. The layer is borrowed only long enough to
    /// copy its spec, so no `PyRef` is held while the GIL is released.
    fn loss_to_layer_many(slf: &Bound<'_, Self>, amounts: Vec<f64>) -> PyResult<Vec<f64>> {
        let spec = slf.borrow().spec();
        let py = slf.py();
        py.allow_threads(|| {
            amounts
                .iter()
                .map(|&a| spec.loss(a))
                .collect::<Result<Vec<f64>, _>>()
        })
        .map_err(core_err)
    }

    #[classmethod]
    fn field_names(_cls: &Bound<'_, PyType>) -> Vec<&'static str> {
        LAYER_FIELDS.to_vec()
    }

    fn to_dict<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyDict>> {
        dataclass_to_dict(slf.as_any(), &LAYER_FIELDS, &["layer_type"], &[])
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let kwargs = kwargs_from_dict(d, &[("layer_type", "ContractType")], &[])?;
        cls.call((), Some(&kwargs))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<String> {
        dataclass_repr(slf.as_any(), &LAYER_FIELDS)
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
        let (a, b) = (slf.borrow(), other.downcast::<RILayer>()?.borrow());
        let eq = a.layer_id == b.layer_id
            && a.layer_name == b.layer_name
            && a.layer_type == b.layer_type
            && a.occurrence_attachment == b.occurrence_attachment
            && a.occurrence_limit == b.occurrence_limit
            && a.aggregate_attachment == b.aggregate_attachment
            && a.aggregate_limit == b.aggregate_limit
            && a.subject_lines_of_business == b.subject_lines_of_business
            && a.subject_lob_exposure_amounts == b.subject_lob_exposure_amounts
            && a.full_subject_premium == b.full_subject_premium
            && a.written_line == b.written_line
            && a.signed_line == b.signed_line
            && a.number_of_reinstatements == b.number_of_reinstatements
            && map_eq(&a.reinstatement_cost, &b.reinstatement_cost)
            && a.cession == b.cession
            && a.inures_to_benefit_of == b.inures_to_benefit_of
            && a.interlocking_classes == b.interlocking_classes
            && a.sum_insured == b.sum_insured;
        Ok(bool_result(py, eq, op))
    }
}

// ---- RIContractMetadata ----------------------------------------------------------------

#[pyclass(module = "pyre.treaty.contracts", subclass)]
pub struct RIContractMetadata {
    contract_id: String,
    #[pyo3(get, set)]
    contract_description: String,
    #[pyo3(get, set)]
    cedent_name: String,
    trigger_basis: ClaimTriggerBasis,
    indexation_clause: IndexationClauseType,
    #[pyo3(get, set)]
    indexation_margin: f64,
    #[pyo3(get, set)]
    inception_date: NaiveDate,
    #[pyo3(get, set)]
    expiration_date: NaiveDate,
    fx_rates: Vec<(String, f64)>,
}

fn trigger_basis_of(obj: &Bound<'_, PyAny>) -> PyResult<ClaimTriggerBasis> {
    enum_from_obj(obj, "ClaimTriggerBasis", ClaimTriggerBasis::from_name)
}

fn indexation_of(obj: &Bound<'_, PyAny>) -> PyResult<IndexationClauseType> {
    enum_from_obj(obj, "IndexationClauseType", IndexationClauseType::from_name)
}

#[pymethods]
impl RIContractMetadata {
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
    #[pyo3(signature = (contract_id, contract_description, cedent_name, trigger_basis, indexation_clause, indexation_margin, inception_date, expiration_date, fx_rates, *args, **kwargs))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        cls: &Bound<'_, PyType>,
        contract_id: IdStr,
        contract_description: String,
        cedent_name: String,
        trigger_basis: &Bound<'_, PyAny>,
        indexation_clause: &Bound<'_, PyAny>,
        indexation_margin: f64,
        inception_date: NaiveDate,
        expiration_date: NaiveDate,
        fx_rates: StrKeyed,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 9, 9, args, kwargs)?;
        Ok(RIContractMetadata {
            contract_id: contract_id.0,
            contract_description,
            cedent_name,
            trigger_basis: trigger_basis_of(trigger_basis)?,
            indexation_clause: indexation_of(indexation_clause)?,
            indexation_margin,
            inception_date,
            expiration_date,
            fx_rates: fx_rates.0,
        })
    }

    #[getter]
    fn contract_id(&self) -> String {
        self.contract_id.clone()
    }

    #[setter]
    fn set_contract_id(&mut self, value: IdStr) {
        self.contract_id = value.0;
    }

    #[getter]
    fn trigger_basis(&self, py: Python<'_>) -> PyResult<PyObject> {
        name_to_enum(py, "ClaimTriggerBasis", self.trigger_basis.name())
    }

    #[setter]
    fn set_trigger_basis(&mut self, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.trigger_basis = trigger_basis_of(value)?;
        Ok(())
    }

    #[getter]
    fn indexation_clause(&self, py: Python<'_>) -> PyResult<PyObject> {
        name_to_enum(py, "IndexationClauseType", self.indexation_clause.name())
    }

    #[setter]
    fn set_indexation_clause(&mut self, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.indexation_clause = indexation_of(value)?;
        Ok(())
    }

    #[getter]
    fn fx_rates<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        to_dict_obj(py, &self.fx_rates)
    }

    #[setter]
    fn set_fx_rates(&mut self, value: StrKeyed) {
        self.fx_rates = value.0;
    }

    #[getter]
    fn claim_year_basis(&self, py: Python<'_>) -> PyResult<PyObject> {
        match self.trigger_basis.claim_year() {
            Some(y) => name_to_enum(py, "ClaimYearType", y.name()),
            None => Err(pyre_exc(
                py,
                "ContractException",
                "Trigger basis missing in data",
                Some(&self.contract_id),
            )),
        }
    }

    fn to_dict<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyDict>> {
        dataclass_to_dict(
            slf.as_any(),
            &META_FIELDS,
            &["trigger_basis", "indexation_clause"],
            &["inception_date", "expiration_date"],
        )
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let kwargs = kwargs_from_dict(
            d,
            &[
                ("trigger_basis", "ClaimTriggerBasis"),
                ("indexation_clause", "IndexationClauseType"),
            ],
            &["inception_date", "expiration_date"],
        )?;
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
        let (a, b) = (
            slf.borrow(),
            other.downcast::<RIContractMetadata>()?.borrow(),
        );
        let eq = a.contract_id == b.contract_id
            && a.contract_description == b.contract_description
            && a.cedent_name == b.cedent_name
            && a.trigger_basis == b.trigger_basis
            && a.indexation_clause == b.indexation_clause
            && a.indexation_margin == b.indexation_margin
            && a.inception_date == b.inception_date
            && a.expiration_date == b.expiration_date
            && map_eq(&a.fx_rates, &b.fx_rates);
        Ok(bool_result(py, eq, op))
    }
}

// ---- RIContract ------------------------------------------------------------------------

/// Holds its metadata and layers by reference: identity and live edits are preserved.
#[pyclass(module = "pyre.treaty.contracts", subclass)]
pub struct RIContract {
    meta: Py<RIContractMetadata>,
    layers: Vec<Py<RILayer>>,
}

#[pymethods]
impl RIContract {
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
    #[pyo3(signature = (contract_meta_data, layers, *args, **kwargs))]
    fn new(
        cls: &Bound<'_, PyType>,
        contract_meta_data: Py<RIContractMetadata>,
        layers: &Bound<'_, PyAny>,
        args: &Bound<'_, PyTuple>,
        kwargs: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        reject_extras_on_base::<Self>(cls, 2, 2, args, kwargs)?;
        Ok(RIContract {
            meta: contract_meta_data,
            layers: collect_layers(layers)?,
        })
    }

    #[getter]
    fn contract_meta_data(&self, py: Python<'_>) -> Py<RIContractMetadata> {
        self.meta.clone_ref(py)
    }

    #[setter]
    fn set_contract_meta_data(&mut self, value: Py<RIContractMetadata>) {
        self.meta = value;
    }

    #[getter]
    fn layers<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, self.layers.iter().map(|l| l.clone_ref(py)))
    }

    #[setter]
    fn set_layers(&mut self, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.layers = collect_layers(value)?;
        Ok(())
    }

    #[getter]
    fn layer_ids(&self, py: Python<'_>) -> Vec<i64> {
        self.layers.iter().map(|l| l.borrow(py).layer_id).collect()
    }

    fn to_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item(
            "contract_meta_data",
            self.meta.bind(py).call_method0("to_dict")?,
        )?;
        let layers = self
            .layers
            .iter()
            .map(|l| l.bind(py).call_method0("to_dict"))
            .collect::<PyResult<Vec<_>>>()?;
        d.set_item("layers", PyList::new(py, layers)?)?;
        Ok(d)
    }

    #[classmethod]
    fn from_dict<'py>(
        cls: &Bound<'py, PyType>,
        d: &Bound<'py, PyDict>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let py = cls.py();
        let missing = |k: &str| PyKeyError::new_err(k.to_string());
        let meta_d = d
            .get_item("contract_meta_data")?
            .ok_or_else(|| missing("contract_meta_data"))?;
        let layers_d = d.get_item("layers")?.ok_or_else(|| missing("layers"))?;
        let meta = py
            .get_type::<RIContractMetadata>()
            .call_method1("from_dict", (meta_d,))?;
        let layer_cls = py.get_type::<RILayer>();
        let layers = layers_d
            .try_iter()?
            .map(|l| layer_cls.call_method1("from_dict", (l?,)))
            .collect::<PyResult<Vec<_>>>()?;
        cls.call1((meta, PyList::new(py, layers)?))
    }

    fn __reduce__<'py>(slf: &Bound<'py, Self>) -> PyResult<Bound<'py, PyTuple>> {
        reduce(slf.as_any())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(xol_calculation, m)?)?;
    m.add_function(wrap_pyfunction!(qs_calculation, m)?)?;
    m.add_function(wrap_pyfunction!(franchise_calculation, m)?)?;
    m.add_function(wrap_pyfunction!(surplus_share_calculation, m)?)?;
    m.add_class::<RILayer>()?;
    m.add_class::<RIContractMetadata>()?;
    m.add_class::<RIContract>()?;
    Ok(())
}
