"""The disk cache of derived results: ``<project>/cache/calc/`` (spec §5.1). Panel-free.

Only graph nodes flagged ``persist=True`` (distribution fits, ground-up simulations) are
written here, one file per node key: ``calc/<key[:2]>/<key><suffix>``. Files are plain
JSON or Parquet (open formats, R4) written atomically (temp file + rename). Everything
here is derived: the folder is safe to delete at any time, and an unreadable file is
treated as a miss (and removed), never as an error.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from app.calc.graph import MISSING, Codec

log = logging.getLogger(__name__)

CACHE_SUBDIR = "calc"
README = """Freyja calculation cache
========================

Derived results the workbench can rebuild at any time (distribution fits and simulated
ground-up losses), stored so reopening a project does not redo them. Each file is named
by the SHA-256 key of the calculation and its inputs. JSON files are plain text; .parquet
files are Apache Parquet tables (columns year, loss; metadata n_years).

Safe to delete: Freyja recomputes whatever is missing.
"""


class DiskCache:
    """``key -> file`` store under ``root`` (created on first write)."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def path(self, key: str, codec: Codec) -> Path:
        return self.root / key[:2] / f"{key}{codec.suffix}"

    def load(self, key: str, codec: Codec) -> Any:
        path = self.path(key, codec)
        if not path.exists():
            return MISSING
        try:
            return codec.load(path)
        except Exception as exc:  # a corrupt/partial/foreign file is a miss
            log.warning("ignoring unreadable cache file %s (%s)", path, exc)
            try:
                path.unlink()
            except OSError:
                pass
            return MISSING

    def store(self, key: str, value: Any, codec: Codec) -> None:
        path = self.path(key, codec)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            readme = self.root / "README.txt"
            if not readme.exists():
                readme.write_text(README, encoding="utf-8")
            fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=codec.suffix, dir=path.parent)
            os.close(fd)
            try:
                codec.dump(value, Path(tmp))
                os.replace(tmp, path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        except OSError as exc:  # a read-only or full disk must never fail a calculation
            log.warning("could not write cache file %s (%s)", path, exc)

    def files(self) -> list[Path]:
        if not self.root.exists():
            return []
        return sorted(p for p in self.root.glob("*/*") if p.is_file())


class JsonCodec:
    """A value stored as UTF-8 JSON via ``encode``/``decode`` (JSON-able form)."""

    suffix = ".json"

    def __init__(
        self,
        encode: Callable[[Any], Any] = lambda v: v,
        decode: Callable[[Any], Any] = lambda v: v,
    ) -> None:
        self.encode = encode
        self.decode = decode

    def dump(self, value: Any, path: Path) -> None:
        path.write_text(
            json.dumps(self.encode(value), sort_keys=True, indent=1), encoding="utf-8"
        )

    def load(self, path: Path) -> Any:
        return self.decode(json.loads(path.read_text(encoding="utf-8")))


def _pyarrow() -> Optional[Any]:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover - pyarrow ships with the panel extra
        return None
    return pa, pq


class GroundUpCodec:
    """``GroundUpLosses`` as Parquet (columns ``year`` uint32 and ``loss`` float64, the year
    count in the schema metadata), or as JSON (``to_dict``) when pyarrow is missing."""

    def __init__(self) -> None:
        self._arrow = _pyarrow()
        self.suffix = ".parquet" if self._arrow is not None else ".json"

    def dump(self, value: Any, path: Path) -> None:
        if self._arrow is None:
            path.write_text(json.dumps(value.to_dict()), encoding="utf-8")
            return
        import numpy as np

        pa, pq = self._arrow
        offsets = np.asarray(value.year_offsets, dtype=np.int64)
        counts = np.diff(offsets)
        years = np.repeat(np.arange(value.n_years, dtype=np.uint32), counts)
        table = pa.table({"year": years, "loss": np.asarray(value.losses, dtype=np.float64)})
        table = table.replace_schema_metadata({"n_years": str(value.n_years), "format": "1"})
        pq.write_table(table, path)

    def load(self, path: Path) -> Any:
        from pyre._core import GroundUpLosses

        if self._arrow is None:
            return GroundUpLosses.from_dict(json.loads(path.read_text(encoding="utf-8")))
        import numpy as np

        _, pq = self._arrow
        table = pq.read_table(path)
        meta = table.schema.metadata or {}
        n_years = int(meta[b"n_years"])
        years = table.column("year").to_numpy()
        counts = np.bincount(years, minlength=n_years) if len(years) else np.zeros(n_years, int)
        offsets = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
        losses = table.column("loss").to_numpy()
        return GroundUpLosses(offsets.tolist(), losses.tolist())
