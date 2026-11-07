//! Helpers shared by all bindings: Python enum <-> member name, and
//! construction of `pyre.exceptions.*` errors.
//!
//! Python modules are imported lazily on every use (a `sys.modules` lookup), never
//! cached: `pyre._core` can then be imported by `pyre/__init__.py` without a circular
//! import, and a purge + re-import of `pyre.*` (Panel `--autoreload`) is picked up.

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyInt, PyString, PyType};

const ENUMS_MODULE: &str = "pyre.enums";
const EXCEPTIONS_MODULE: &str = "pyre.exceptions.exceptions";

/// Return the `.name` of `obj`, which must be a member of `pyre.enums.<enum_cls>`.
/// Raises `TypeError` for non-members.
pub fn enum_to_name(obj: &Bound<'_, PyAny>, enum_cls: &str) -> PyResult<String> {
    let py = obj.py();
    let cls = PyModule::import(py, ENUMS_MODULE)?.getattr(enum_cls)?;
    if !obj.is_instance(&cls)? {
        return Err(PyTypeError::new_err(format!(
            "expected a member of {enum_cls}, got {}",
            obj.get_type().name()?
        )));
    }
    obj.getattr("name")?.extract()
}

/// Look up the member called `name` on `pyre.enums.<enum_cls>`.
/// Raises `KeyError` for an unknown name.
pub fn name_to_enum(py: Python<'_>, enum_cls: &str, name: &str) -> PyResult<PyObject> {
    let cls = PyModule::import(py, ENUMS_MODULE)?.getattr(enum_cls)?;
    Ok(cls.get_item(name)?.unbind())
}

/// Build (not raise) a `pyre.exceptions.<cls>` error. `cls` is one of
/// `ClaimsException`, `ExposureException`, `ContractException`, `GeneralException`.
/// `id` is the second constructor argument (`None` when absent).
pub fn pyre_exc(py: Python<'_>, cls: &str, message: &str, id: Option<&str>) -> PyErr {
    let build = || -> PyResult<PyErr> {
        let exc_cls = PyModule::import(py, EXCEPTIONS_MODULE)?
            .getattr(cls)?
            .downcast_into::<PyType>()?;
        let inst = exc_cls.call1((message, id))?;
        Ok(PyErr::from_value(inst))
    };
    build().unwrap_or_else(|e| e)
}

/// Convert a Python enum member to its Rust mirror via the member name.
pub fn enum_from_obj<T>(
    obj: &Bound<'_, PyAny>,
    enum_cls: &str,
    from_name: fn(&str) -> Option<T>,
) -> PyResult<T> {
    let name = enum_to_name(obj, enum_cls)?;
    from_name(&name)
        .ok_or_else(|| PyTypeError::new_err(format!("unsupported {enum_cls} member {name}")))
}

/// An id field (`claim_id`, `exposure_id`, `contract_id`): a `str`, or an `int` stored
/// as its decimal string. `bool` is rejected even though it subclasses `int`.
pub struct IdStr(pub String);

impl<'py> FromPyObject<'py> for IdStr {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        if ob.is_instance_of::<PyString>() {
            Ok(IdStr(ob.extract()?))
        } else if ob.is_instance_of::<PyInt>() && !ob.is_instance_of::<PyBool>() {
            Ok(IdStr(ob.str()?.extract()?))
        } else {
            Err(PyTypeError::new_err(format!(
                "id must be a str or int, got {}",
                ob.get_type().name()?
            )))
        }
    }
}

/// Map a pure-Rust kernel error to the Python exception it must raise.
pub fn core_err(e: pyre_core::CoreError) -> PyErr {
    match e {
        pyre_core::CoreError::MissingSumInsured { .. } => PyValueError::new_err(e.to_string()),
    }
}

/// Test hook: raise `pyre.exceptions.<cls>(message, id)` exactly as the bindings do.
#[pyfunction]
#[pyo3(signature = (cls, message, id = None))]
pub fn _raise_pyre_exception(
    py: Python<'_>,
    cls: &str,
    message: &str,
    id: Option<&str>,
) -> PyResult<()> {
    Err(pyre_exc(py, cls, message, id))
}
