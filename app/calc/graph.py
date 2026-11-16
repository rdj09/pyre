"""A generic, content-keyed memo graph (spec §5.1). Panel-free and pricing-agnostic.

A node is a pure function of named dependencies. Its **key** is
``sha256(node name, node version, [(dependency name, dependency key), ...])``; an input's
key is the sha256 of its content (canonical JSON), or a caller-supplied identity that
changes exactly when the content does. Values are memoised under their key, so:

- changing an input changes its key, and only the keys downstream of it;
- an unchanged branch keeps its keys and hits the memo (no manual dirty flags);
- going back to earlier content (undo) finds the earlier values again.

A node may be **keyed by value** (``key_by_value``): downstream nodes then see the
sha256 of (a projection of) its value instead of its structural key. A cheap selector
such as "the trend rate out of the burn-cost settings" stops a change to an unrelated
setting from rippling further ("early cutoff"). Such nodes are evaluated to learn their
key, so they must be cheap and must not depend on an ``expensive`` node.

Nodes flagged ``persist=True`` are also written to a ``DiskCache`` (``app.calc.cache``)
when one is attached, and read back from it before being recomputed. The in-memory memo
is an LRU (``Memo``) bounded by entry count and by an estimated weight; two graphs may
share one memo, so identical sub-calculations (same key) are computed once.

The graph is not thread-safe: use it from one thread.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import enum
import hashlib
import json
import math
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence

__all__ = [
    "MISSING",
    "Codec",
    "Graph",
    "GraphError",
    "Memo",
    "Node",
    "content_key",
    "canonical",
]


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "MISSING"


MISSING: Any = _Missing()
DEFAULT_WEIGHT = 1_000  # bytes assumed for a value without a ``weight`` function


class GraphError(KeyError):
    """An unknown node, a duplicate name or a structural error (cycle, dangling dep)."""


# ---------------------------------------------------------------------------------------
# Hashing


def _default(value: Any) -> Any:
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return value.to_dict()
        except TypeError:  # pandas: DataFrame.to_dict needs no args, but be defensive
            pass
    if isinstance(value, enum.Enum):
        return f"{type(value).__name__}.{value.name}"
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if hasattr(value, "item") and callable(value.item):  # numpy scalars
        return value.item()
    if hasattr(value, "tolist") and callable(value.tolist):  # numpy arrays
        return value.tolist()
    raise TypeError(f"cannot hash a {type(value).__name__} by content")


def _clean(value: Any) -> Any:
    """Floats JSON cannot express become tagged strings (NaN/inf hash deterministically)."""
    if isinstance(value, float) and not math.isfinite(value):
        return f"float:{value!r}"
    if isinstance(value, Mapping):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def canonical(value: Any) -> str:
    """Canonical JSON text of ``value`` (sorted keys, compact); pyre objects via ``to_dict``."""
    plain = json.loads(json.dumps(value, default=_default, allow_nan=True))
    return json.dumps(_clean(plain), sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def content_key(value: Any) -> str:
    """The sha256 of ``value``'s canonical JSON: equal content, equal key."""
    return _sha("content", canonical(value))


# ---------------------------------------------------------------------------------------
# Nodes, codecs, memo


class Codec(Protocol):
    """How a ``persist=True`` node's value is stored in the disk cache."""

    suffix: str  # file extension, e.g. ".json" or ".parquet"

    def dump(self, value: Any, path: Any) -> None: ...

    def load(self, path: Any) -> Any: ...


@dataclass(frozen=True)
class Node:
    name: str
    fn: Optional[Callable[..., Any]]  # None: an input
    deps: tuple[str, ...] = ()
    version: str = "1"
    persist: bool = False
    expensive: bool = False
    key_by_value: Optional[Callable[[Any], Any]] = None
    codec: Optional[Codec] = None
    weight: Optional[Callable[[Any], int]] = None

    @property
    def is_input(self) -> bool:
        return self.fn is None


@dataclass(frozen=True)
class _Failed:
    """A node function raised: memoised like a value and re-raised on every ``get``."""

    error: BaseException


class Memo:
    """LRU ``key -> value`` store bounded by entry count and by total estimated weight."""

    def __init__(self, max_entries: int = 1024, max_weight: int = 1 << 30) -> None:
        self.max_entries = max_entries
        self.max_weight = max_weight
        self._data: OrderedDict[str, tuple[Any, int]] = OrderedDict()
        self._weight = 0

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: str) -> bool:
        return key in self._data

    @property
    def weight(self) -> int:
        return self._weight

    def get(self, key: str) -> Any:
        hit = self._data.get(key)
        if hit is None:
            return MISSING
        self._data.move_to_end(key)
        return hit[0]

    def put(self, key: str, value: Any, weight: int = DEFAULT_WEIGHT) -> None:
        old = self._data.pop(key, None)
        if old is not None:
            self._weight -= old[1]
        self._data[key] = (value, weight)
        self._weight += weight
        while len(self._data) > 1 and (
            len(self._data) > self.max_entries or self._weight > self.max_weight
        ):
            _, (_, w) = self._data.popitem(last=False)
            self._weight -= w

    def discard(self, key: str) -> None:
        old = self._data.pop(key, None)
        if old is not None:
            self._weight -= old[1]

    def clear(self) -> None:
        self._data.clear()
        self._weight = 0


class _Disk(Protocol):
    def load(self, key: str, codec: Codec) -> Any: ...

    def store(self, key: str, value: Any, codec: Codec) -> None: ...


# ---------------------------------------------------------------------------------------
# The graph


class Graph:
    """Named inputs and derived nodes over a (possibly shared) ``Memo``.

    ``recompute_log`` lists, in order, every node whose function ran (tests clear it and
    inspect it); ``disk_log`` lists nodes read back from the disk cache.
    """

    def __init__(
        self,
        memo: Optional[Memo] = None,
        disk: Optional[_Disk] = None,
        name: str = "graph",
    ) -> None:
        self.name = name
        self.memo = memo if memo is not None else Memo()
        self.disk = disk
        self.recompute_log: list[str] = []
        self.disk_log: list[str] = []
        self._nodes: dict[str, Node] = {}
        self._dependents: dict[str, set[str]] = {}
        self._input_keys: dict[str, str] = {}
        self._input_values: dict[str, Any] = {}
        self._keys: dict[str, str] = {}  # cached effective keys
        self._value_keys: dict[str, str] = {}  # structural key -> value key (key_by_value)

    # -- structure ------------------------------------------------------------------------

    def __contains__(self, name: str) -> bool:
        return name in self._nodes

    @property
    def names(self) -> list[str]:
        return list(self._nodes)

    def spec(self, name: str) -> Node:
        try:
            return self._nodes[name]
        except KeyError:
            raise GraphError(f"{self.name}: no node {name!r}") from None

    def input(self, name: str, value: Any = MISSING, *, key: Optional[str] = None) -> None:
        """Declare input ``name`` (and set it when ``value`` is given)."""
        if name in self._nodes and not self._nodes[name].is_input:
            raise GraphError(f"{self.name}: {name!r} is a derived node, not an input")
        if name not in self._nodes:
            self._nodes[name] = Node(name, None)
            self._dependents.setdefault(name, set())
        if value is not MISSING:
            self.set_input(name, value, key=key)

    def node(
        self,
        name: str,
        fn: Callable[..., Any],
        deps: Sequence[str] = (),
        *,
        version: str = "1",
        persist: bool = False,
        expensive: bool = False,
        key_by_value: Optional[Callable[[Any], Any]] | bool = None,
        codec: Optional[Codec] = None,
        weight: Optional[Callable[[Any], int]] = None,
    ) -> None:
        """Add (or replace) derived node ``name`` = ``fn(*dep_values)``.

        Every dependency must already exist (so the graph is acyclic by construction).
        Replacing a node changes the keys of everything downstream of it.
        """
        deps = tuple(deps)
        for dep in deps:
            if dep not in self._nodes:
                raise GraphError(f"{self.name}: {name!r} depends on unknown node {dep!r}")
            if dep == name or name in self.ancestors(dep):
                raise GraphError(f"{self.name}: {name!r} would form a cycle via {dep!r}")
        projection: Optional[Callable[[Any], Any]]
        projection = (lambda v: v) if key_by_value is True else (key_by_value or None)
        if projection is not None and any(
            self._nodes[a].expensive for a in self.ancestors_of(deps) | set(deps)
        ):
            raise GraphError(f"{self.name}: value-keyed {name!r} depends on an expensive node")
        old = self._nodes.get(name)
        if old is not None and old.is_input:
            raise GraphError(f"{self.name}: {name!r} is an input")
        new = Node(name, fn, deps, version, persist, expensive, projection, codec, weight)
        if old == new:
            return
        if old is not None:
            for dep in old.deps:
                self._dependents[dep].discard(name)
            self._invalidate_keys(name)
        self._nodes[name] = new
        self._dependents.setdefault(name, set())
        for dep in deps:
            self._dependents[dep].add(name)

    def remove(self, name: str) -> None:
        """Remove a node that nothing depends on any more."""
        node = self.spec(name)
        if self._dependents.get(name):
            raise GraphError(
                f"{self.name}: cannot remove {name!r}; still needed by "
                f"{sorted(self._dependents[name])}"
            )
        for dep in node.deps:
            self._dependents[dep].discard(name)
        del self._nodes[name]
        self._dependents.pop(name, None)
        self._keys.pop(name, None)
        self._input_keys.pop(name, None)
        self._input_values.pop(name, None)

    def dependents(self, name: str) -> set[str]:
        """Every node downstream of ``name`` (transitively), excluding ``name``."""
        out: set[str] = set()
        stack = list(self._dependents.get(name, ()))
        while stack:
            n = stack.pop()
            if n not in out:
                out.add(n)
                stack.extend(self._dependents.get(n, ()))
        return out

    def ancestors(self, name: str) -> set[str]:
        """Every node ``name`` depends on (transitively), excluding ``name``."""
        return self.ancestors_of(self.spec(name).deps) | set(self.spec(name).deps)

    def ancestors_of(self, names: Iterable[str]) -> set[str]:
        out: set[str] = set()
        stack = [d for n in names for d in self._nodes[n].deps]
        while stack:
            n = stack.pop()
            if n not in out:
                out.add(n)
                stack.extend(self._nodes[n].deps)
        return out

    def _invalidate_keys(self, name: str) -> None:
        self._keys.pop(name, None)
        for n in self.dependents(name):
            self._keys.pop(n, None)

    # -- inputs ---------------------------------------------------------------------------

    def set_input(self, name: str, value: Any, *, key: Optional[str] = None) -> set[str]:
        """Set input ``name``; returns the derived nodes whose structural key changed (the
        affected nodes -- everything that must be recomputed before it is current again).
        A ``key_by_value`` node whose value did not change cuts the set off below it.

        ``key`` is an identity that changes exactly when the content does (e.g.
        ``ReplayState.input_keys()``); by default the content is hashed.
        """
        node = self.spec(name)
        if not node.is_input:
            raise GraphError(f"{self.name}: {name!r} is not an input")
        new_key = _sha("input", name, key if key is not None else content_key(value))
        old_key = self._input_keys.get(name)
        self._input_values[name] = value
        if old_key == new_key:
            return set()
        downstream = self.dependents(name)
        before = {n: self._try_key(n) for n in downstream} if old_key is not None else {}
        self._input_keys[name] = new_key
        self._invalidate_keys(name)
        affected = set()
        for n in downstream:
            now = self._try_key(n)
            if now is None or before.get(n) != now:
                affected.add(n)
        return affected

    def _try_key(self, name: str) -> Optional[str]:
        try:
            return self.structural_key(name)
        except GraphError:  # an input upstream has not been set yet
            return None

    def has_value(self, name: str) -> bool:
        """True once input ``name`` has been set."""
        return name in self._input_keys

    def input_value(self, name: str) -> Any:
        return self._input_values.get(name, MISSING)

    # -- keys -----------------------------------------------------------------------------

    def structural_key(self, name: str) -> str:
        """``sha256(name, version, dep keys)``: the key the node's value is memoised under."""
        node = self.spec(name)
        if node.is_input:
            try:
                return self._input_keys[name]
            except KeyError:
                raise GraphError(f"{self.name}: input {name!r} has not been set") from None
        parts = [f"{dep}={self.key(dep)}" for dep in node.deps]
        return _sha("node", name, node.version, *parts)

    def key(self, name: str) -> str:
        """The key downstream nodes see (the value key for a ``key_by_value`` node)."""
        cached = self._keys.get(name)
        if cached is not None:
            return cached
        skey = self.structural_key(name)
        node = self._nodes[name]
        if node.key_by_value is None:
            key = skey
        else:
            key = self._value_keys.get(skey) or ""
            if not key:
                value = self._lookup(name, skey)
                if value is MISSING:
                    value = self._compute(name, skey)
                key = self._value_key(node, skey, value)
        self._keys[name] = key
        return key

    def _value_key(self, node: Node, skey: str, value: Any) -> str:
        assert node.key_by_value is not None
        if isinstance(value, _Failed):
            key = _sha("failed", node.name, skey)
        else:
            key = _sha("value", node.name, canonical(node.key_by_value(value)))
        if len(self._value_keys) > 50_000:  # a bound, not a policy: they are cheap to redo
            self._value_keys.clear()
        self._value_keys[skey] = key
        return key

    # -- values ---------------------------------------------------------------------------

    def _lookup(self, name: str, skey: str) -> Any:
        value = self.memo.get(skey)
        if value is not MISSING:
            return value
        node = self._nodes[name]
        if node.persist and node.codec is not None and self.disk is not None:
            value = self.disk.load(skey, node.codec)
            if value is not MISSING:
                self.disk_log.append(name)
                self._remember(node, skey, value)
                return value
        return MISSING

    def _remember(self, node: Node, skey: str, value: Any) -> None:
        weight = DEFAULT_WEIGHT
        if node.weight is not None and not isinstance(value, _Failed):
            try:
                weight = int(node.weight(value))
            except Exception:  # pragma: no cover - a weight estimate must never fail a run
                weight = DEFAULT_WEIGHT
        self.memo.put(skey, value, weight)

    def _compute(self, name: str, skey: str) -> Any:
        node = self._nodes[name]
        assert node.fn is not None
        try:
            args = [self.get(dep) for dep in node.deps]
        except GraphError:
            raise
        except Exception as exc:  # a dependency failed: so does this node (the dependency's
            return _Failed(exc)  # failure is memoised, so this is cheap to redo)
        self.recompute_log.append(name)
        try:
            value = node.fn(*args)
        except Exception as exc:  # memoised: re-raised by get() until the key changes
            value = _Failed(exc)
        self._remember(node, skey, value)
        if (
            node.persist
            and node.codec is not None
            and self.disk is not None
            and not isinstance(value, _Failed)
        ):
            self.disk.store(skey, value, node.codec)
        return value

    def get(self, name: str) -> Any:
        """The node's current value, computing it (and what it needs) on demand.

        Raises what the node's function raised (memoised: it is not retried until the
        node's key changes).
        """
        node = self.spec(name)
        if node.is_input:
            if name not in self._input_keys:
                raise GraphError(f"{self.name}: input {name!r} has not been set")
            return self._input_values[name]
        skey = self.structural_key(name)
        value = self._lookup(name, skey)
        if value is MISSING:
            value = self._compute(name, skey)
        if node.key_by_value is not None and skey not in self._value_keys:
            self._value_key(node, skey, value)
        if isinstance(value, _Failed):
            raise value.error
        return value

    def peek(self, name: str, default: Any = None) -> Any:
        """The current value if it is memoised (memory or disk), else ``default``; never
        computes. A failed node peeks as ``default``."""
        try:
            skey = self.structural_key(name)
        except GraphError:
            return default
        if self.spec(name).is_input:
            return self._input_values.get(name, default)
        value = self._lookup(name, skey)
        return default if value is MISSING or isinstance(value, _Failed) else value

    def error(self, name: str) -> Optional[BaseException]:
        """The memoised failure of ``name`` at its current key, if it failed."""
        value = self.memo.get(self.structural_key(name))
        return value.error if isinstance(value, _Failed) else None

    def is_fresh(self, name: str) -> bool:
        """True when the node's value for its current key is in memory (or on disk)."""
        try:
            skey = self.structural_key(name)
        except GraphError:
            return False
        if self.spec(name).is_input:
            return True
        return self._lookup(name, skey) is not MISSING

    def provide(self, name: str, value: Any, key: Optional[str] = None) -> bool:
        """Store ``value`` as ``name``'s value for ``key`` (default: its current structural
        key), e.g. a result computed by the background worker. Returns True when ``key``
        is still the node's current key."""
        node = self.spec(name)
        if node.is_input:
            raise GraphError(f"{self.name}: cannot provide input {name!r}")
        current = self.structural_key(name)
        skey = key or current
        self._remember(node, skey, value)
        if node.persist and node.codec is not None and self.disk is not None:
            self.disk.store(skey, value, node.codec)
        return skey == current

    def missing(self, name: str, predicate: Optional[Callable[[Node], bool]] = None) -> set[str]:
        """Nodes in ``name``'s closure (``name`` included) matching ``predicate`` (default:
        ``expensive``) whose current value is not memoised -- what ``get(name)`` would have
        to compute first. Stops at memoised nodes (their inputs are not needed)."""
        test = predicate or (lambda n: n.expensive)
        out: set[str] = set()
        seen: set[str] = set()
        stack = [name]
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            node = self._nodes[n]
            if node.is_input or self.is_fresh(n):
                continue
            if test(node):
                out.add(n)
            stack.extend(node.deps)
        return out

    def clear_memo(self) -> None:
        """Forget every memoised value (of every graph sharing this memo)."""
        self.memo.clear()
        self._keys.clear()
        self._value_keys.clear()
