//! Shared list-like behaviour for `Claims` and `Exposures`: the original (possibly
//! subclassed) items are stored and returned, never copies.
use pyo3::exceptions::{PyIndexError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PySlice};

/// Result of indexing: a single item or the selected items (for a slice).
pub enum Picked<T> {
    One(Py<T>),
    Many(Vec<Py<T>>),
}

/// Resolve `index` (int, negative int or slice) against `items`.
pub fn pick<T>(py: Python<'_>, items: &[Py<T>], index: &Bound<'_, PyAny>) -> PyResult<Picked<T>> {
    let len = items.len();
    if let Ok(slice) = index.downcast::<PySlice>() {
        let ix = slice.indices(len as isize)?;
        let mut picked = Vec::with_capacity(ix.slicelength);
        let mut i = ix.start;
        for _ in 0..ix.slicelength {
            picked.push(items[i as usize].clone_ref(py));
            i += ix.step;
        }
        return Ok(Picked::Many(picked));
    }
    let i: isize = index.extract().map_err(|_| {
        PyTypeError::new_err(format!(
            "indices must be integers or slices, not {}",
            index
                .get_type()
                .name()
                .map(|n| n.to_string())
                .unwrap_or_default()
        ))
    })?;
    let j = if i < 0 { i + len as isize } else { i };
    if j < 0 || j >= len as isize {
        return Err(PyIndexError::new_err("list index out of range"));
    }
    Ok(Picked::One(items[j as usize].clone_ref(py)))
}

/// `container[index]`: an item, or `type(container)(selected_items)` for a slice.
/// `items` must be cloned out of the container first so no borrow is held while a
/// (possibly Python-level) subclass constructor runs.
pub fn getitem<T>(
    container: &Bound<'_, PyAny>,
    items: &[Py<T>],
    index: &Bound<'_, PyAny>,
) -> PyResult<PyObject> {
    let py = container.py();
    match pick(py, items, index)? {
        Picked::One(item) => Ok(item.into_any()),
        Picked::Many(list) => {
            let list = PyList::new(py, list)?;
            Ok(container.get_type().call1((list,))?.unbind())
        }
    }
}

/// `TypeName([item, ...])`.
pub fn repr<T>(container: &Bound<'_, PyAny>, items: &[Py<T>]) -> PyResult<String> {
    let py = container.py();
    let list = PyList::new(py, items.iter().map(|c| c.clone_ref(py)))?;
    let name: String = container.get_type().getattr("__name__")?.extract()?;
    Ok(format!("{name}({})", list.repr()?))
}

/// Owned copy of the item handles (not the items themselves).
pub fn clone_items<T>(py: Python<'_>, items: &[Py<T>]) -> Vec<Py<T>> {
    items.iter().map(|c| c.clone_ref(py)).collect()
}
