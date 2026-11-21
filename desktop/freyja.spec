# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: the Freyja desktop app as a one-folder build, dist/Freyja/Freyja(.exe).

Build from the repository root, in a venv that has the pyre wheel installed with the
panel, excel, curve-fitting and desktop extras plus pyinstaller (desktop/build_windows.ps1
does all of it on Windows):

    pyinstaller --noconfirm --clean desktop/freyja.spec

What goes in besides the Python code PyInstaller finds by itself:

* the workbench's own files, at the paths ``app/`` resolves from ``__file__``:
  ``app/assets/`` (brand CSS/JS, self-hosted fonts, wordmark), ``app/static/`` (the new
  front end, built from ``ui/`` and committed, so building the app needs no Node.js) and
  ``examples/panel_demo/`` ("Load demo data", the demo project);
* every JS/CSS/font file Bokeh and Panel serve -- the contrib hooks for bokeh and panel
  collect ``bokeh/server/static`` and ``panel/dist`` (Panel's bundled Bootstrap, Font
  Awesome, Tabulator, ...), which is what keeps the app offline (tests/test_offline.py);
* the Rust core ``pyre._core`` (an extension module of the installed wheel);
* modules that are only imported dynamically: every ``app`` module, HoloViews' Bokeh
  plotting backend, and Panel's models (contrib hook).
"""

import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is set by PyInstaller
NAME = "Freyja"

if importlib.util.find_spec("pyre._core") is None:
    raise SystemExit(
        "pyre._core is not importable: build and install the pyre wheel first "
        "(maturin build --release, then pip install it; see desktop/README.md)."
    )


def _metadata(*dists):
    """Package metadata the frozen app may read (importlib.metadata.version)."""
    found = []
    for dist in dists:
        try:
            found += copy_metadata(dist)
        except Exception:  # not installed: nothing to copy
            pass
    return found


datas = [
    (str(ROOT / "app" / "assets"), "app/assets"),
    (str(ROOT / "app" / "static"), "app/static"),
    (str(ROOT / "examples" / "panel_demo"), "examples/panel_demo"),
]
datas += collect_data_files("hvplot")
datas += _metadata(
    "pyre", "panel", "bokeh", "param", "holoviews", "hvplot", "pyviz_comms", "pywebview",
    "narwhals", "xyzservices", "pandas", "numpy", "openpyxl",
)

hiddenimports = [
    "pyre._core",
    "hvplot.pandas",
    *collect_submodules("app"),
    *collect_submodules("desktop"),
    *collect_submodules("holoviews.plotting.bokeh"),
]

a = Analysis(  # noqa: F821 - PyInstaller spec globals
    [str(ROOT / "desktop" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    # Never used by the served app; Qt bindings in particular would add hundreds of MB
    # (pywebview uses WebView2 through pythonnet on Windows, Cocoa on macOS).
    excludes=[
        "tkinter", "IPython", "ipykernel", "ipywidgets", "jupyter_client", "jupyter_core",
        "notebook", "pytest", "PyQt5", "PyQt6", "PySide2", "PySide6", "qtpy",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    debug=False,
    strip=False,
    upx=False,
    console=False,  # a window app; its output goes to ~/.freyja/logs/desktop.log
    icon=str(ROOT / "desktop" / "freyja.ico"),  # the Freyja "F" mark, 16-256 px
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
