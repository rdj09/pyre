//! Dataclass-style helpers shared by the binding modules: repr, `to_dict` /
//! `from_dict`, `__reduce__` and `__eq__` results.

use chrono::NaiveDate;
use pyo3::basic::CompareOp;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

use crate::convert::name_to_enum;

/// `Name(field=value!r, ...)`, using the runtime type's `__qualname__`.
pub fn dataclass_repr(slf: &Bound<'_, PyAny>, names: &[&str]) -> PyResult<String> {
    let qualname: String = slf.get_type().getattr("__qualname__")?.extract()?;
    let mut parts = Vec::with_capacity(names.len());
    for name in names {
        parts.push(format!("{name}={}", slf.getattr(*name)?.repr()?));
    }
    Ok(format!("{qualname}({})", parts.join(", ")))
}

/// Field dict in declaration order; `enum_fields` become member names and
/// `date_fields` ISO strings.
pub fn dataclass_to_dict<'py>(
    slf: &Bound<'py, PyAny>,
    names: &[&str],
    enum_fields: &[&str],
    date_fields: &[&str],
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(slf.py());
    for name in names {
        let v = slf.getattr(*name)?;
        let v = if enum_fields.contains(name) {
            v.getattr("name")?
        } else if date_fields.contains(name) {
            v.call_method0("isoformat")?
        } else {
            v
        };
        d.set_item(*name, v)?;
    }
    Ok(d)
}

pub fn parse_iso(s: &str) -> PyResult<NaiveDate> {
    s.parse::<NaiveDate>()
        .map_err(|_| PyValueError::new_err(format!("Invalid isoformat string: '{s}'")))
}

/// Copy `d` into kwargs, mapping enum-name strings to members and ISO strings to dates.
pub fn kwargs_from_dict<'py>(
    d: &Bound<'py, PyDict>,
    enum_fields: &[(&str, &str)],
    date_fields: &[&str],
) -> PyResult<Bound<'py, PyDict>> {
    let py = d.py();
    let kwargs = PyDict::new(py);
    for (k, v) in d.iter() {
        let key: String = k.extract()?;
        if let Some((_, cls)) = enum_fields.iter().find(|(f, _)| *f == key) {
            if let Ok(name) = v.extract::<String>() {
                kwargs.set_item(&key, name_to_enum(py, cls, &name)?)?;
                continue;
            }
        } else if date_fields.contains(&key.as_str()) {
            if let Ok(s) = v.extract::<String>() {
                kwargs.set_item(&key, parse_iso(&s)?.into_pyobject(py)?)?;
                continue;
            }
        }
        kwargs.set_item(&key, v)?;
    }
    Ok(kwargs)
}

pub fn reduce<'py>(slf: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyTuple>> {
    let from_dict = slf.get_type().getattr("from_dict")?;
    let args = PyTuple::new(slf.py(), [slf.call_method0("to_dict")?])?;
    PyTuple::new(slf.py(), [from_dict, args.into_any()])
}

pub fn bool_result(py: Python<'_>, eq: bool, op: CompareOp) -> PyObject {
    match op {
        CompareOp::Eq => eq.into_pyobject(py).unwrap().to_owned().into_any().unbind(),
        CompareOp::Ne => (!eq)
            .into_pyobject(py)
            .unwrap()
            .to_owned()
            .into_any()
            .unbind(),
        _ => py.NotImplemented(),
    }
}
