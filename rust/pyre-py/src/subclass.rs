//! Python-subclass support shared by every pyclass (controller Ruling 16).
//!
//! Two pieces make the standard idiom work:
//!
//! ```text
//! class MyClaim(Claim):
//!     def __init__(self, meta, hist, tag):
//!         super().__init__(meta, hist)
//!         self.tag = tag
//! ```
//!
//! 1. Every pyclass defines a no-op `__init__(self, *args, **kwargs)` (`__new__` has
//!    already built the object), so `super().__init__(...)` does not fall through to
//!    `object.__init__`, which rejects arguments.
//! 2. Every `#[new]` takes `cls` plus trailing `*args, **kwargs` and calls
//!    [`reject_extras_on_base`]: a Python subclass may pass extra constructor
//!    arguments (they are ignored by `__new__`), while the base class itself still
//!    raises the TypeError PyO3 would have raised without the trailing catch-alls.
use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple, PyType};
use pyo3::PyTypeInfo;

/// Reject `args`/`kwargs` left over after `T::__new__`'s named parameters when `cls`
/// is exactly `T` (not a Python subclass). `required`/`total` are the counts of
/// required and of all positional parameters, used only for PyO3-identical messages.
pub fn reject_extras_on_base<T: PyTypeInfo>(
    cls: &Bound<'_, PyType>,
    required: usize,
    total: usize,
    args: &Bound<'_, PyTuple>,
    kwargs: Option<&Bound<'_, PyDict>>,
) -> PyResult<()> {
    if !cls.is(T::type_object(cls.py())) {
        return Ok(());
    }
    let name = format!("{}.__new__()", T::NAME);
    if !args.is_empty() {
        let given = total + args.len();
        let was = if given == 1 { "was" } else { "were" };
        let takes = if required == total {
            format!("{total}")
        } else {
            format!("from {required} to {total}")
        };
        return Err(PyTypeError::new_err(format!(
            "{name} takes {takes} positional arguments but {given} {was} given"
        )));
    }
    if let Some((key, _)) = kwargs.and_then(|kw| kw.iter().next()) {
        return Err(PyTypeError::new_err(format!(
            "{name} got an unexpected keyword argument '{key}'"
        )));
    }
    Ok(())
}
