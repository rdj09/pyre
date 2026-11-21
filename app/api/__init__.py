"""Local API for the new Freyja front end (``ui/``).

``app.api.service`` is Panel-free and Tornado-free: a ``WorkbenchApi`` over one
``WorkbenchState`` that takes and returns plain JSON types, unit-tested without a server.
``app.api.server`` mounts it as Tornado handlers on the workbench's Panel server (the
desktop launcher passes them as ``extra_patterns``) and serves the built front end.
"""

from app.api.service import ApiError, WorkbenchApi

__all__ = ["ApiError", "WorkbenchApi"]
