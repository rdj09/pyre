//! Helpers shared by all bindings: Python enum <-> member name, and
//! construction of `pyre.exceptions.*` errors.
//!
//! Python modules are imported lazily and cached in a `GILOnceCell`, so
//! `pyre._core` can be imported by `pyre/__init__.py` without a circular import.

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::sync::GILOnceCell;
use pyo3::types::PyType;

static ENUMS_MODULE: GILOnceCell<Py<PyModule>> = GILOnceCell::new();
static EXCEPTIONS_MODULE: GILOnceCell<Py<PyModule>> = GILOnceCell::new();

fn cached_module<'py>(
    py: Python<'py>,
    cell: &'static GILOnceCell<Py<PyModule>>,
    name: &str,
) -> PyResult<Bound<'py, PyModule>> {
    Ok(cell
        .get_or_try_init(py, || PyModule::import(py, name).map(Bound::unbind))?
        .bind(py)
        .clone())
}

/// Return the `.name` of `obj`, which must be a member of `pyre.enums.<enum_cls>`.
/// Raises `TypeError` for non-members.
pub fn enum_to_name(obj: &Bound<'_, PyAny>, enum_cls: &str) -> PyResult<String> {
    let py = obj.py();
    let cls = cached_module(py, &ENUMS_MODULE, "pyre.enums")?.getattr(enum_cls)?;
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
    let cls = cached_module(py, &ENUMS_MODULE, "pyre.enums")?.getattr(enum_cls)?;
    Ok(cls.get_item(name)?.unbind())
}

/// Build (not raise) a `pyre.exceptions.<cls>` error. `cls` is one of
/// `ClaimsException`, `ExposureException`, `ContractException`, `GeneralException`.
/// `id` is the second constructor argument (`None` when absent).
pub fn pyre_exc(py: Python<'_>, cls: &str, message: &str, id: Option<&str>) -> PyErr {
    let build = || -> PyResult<PyErr> {
        let exc_cls = cached_module(py, &EXCEPTIONS_MODULE, "pyre.exceptions.exceptions")?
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

/// Map a pure-Rust kernel error to the Python exception it must raise.
pub fn core_err(e: pyre_core::CoreError) -> PyErr {
    match e {
        pyre_core::CoreError::MissingSumInsured { .. } => PyValueError::new_err(e.to_string()),
    }
}
