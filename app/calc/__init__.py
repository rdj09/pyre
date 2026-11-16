"""Reactive calculation graph and background worker (Panel-free).

- ``graph``: a generic content-keyed memo graph (``Graph``, ``Memo``).
- ``cache``: the deletable disk cache in ``<project>/cache/calc/`` (``DiskCache``).
- ``pricing_graph``: the fine-grained pricing DAG over the workbench inputs.
- ``worker``: the single background process running chunked, progressive simulations.
- ``live``: ``LiveCalc`` -- keeps a ``WorkbenchState``'s results current (R5).

This package-level module stays import-light: the worker process imports
``app.calc.worker`` and must not pull in pandas or Panel through it.
"""
