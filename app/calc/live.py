"""Keeps a ``WorkbenchState``'s results current (R5, spec §5.3). Panel-free.

``LiveCalc`` owns two ``PricingGraph``s sharing one memo -- ``current`` (the working data)
and ``original`` (the original datasets under the current settings, for "as original vs
current") -- and, optionally, the background ``Worker``.

After every material change (``refresh()``, called by the state on each input/settings
change and by the open project's ``subscribe`` hook), the cheap nodes are recomputed
synchronously and pushed into the state (``state.results``, ``state.model_outputs``). The
expensive node (``ground_up_sims``) is simulated by the worker once the inputs have been
quiet for ``debounce`` seconds; meanwhile the last good output stays on screen and
``status(model)`` says "updating · n / N". ``poll()`` (a periodic callback in the app)
starts debounced jobs, folds in worker progress and pushes finished results. Without a
worker every node is computed inline (tests, scripts, reports).

Watchers (``watch(name, fn)``) are called with the set of changed model keys (plus
``"results"`` and ``"original"``) whenever something new was pushed.
"""

from __future__ import annotations

import itertools
import logging
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Optional

import pandas as pd

from app.calc.cache import CACHE_SUBDIR, DiskCache
from app.calc.graph import GraphError, Memo
from app.calc.pricing_graph import (
    MODEL_NODES,
    NotReady,
    PricingGraph,
    PricingInputs,
    headline_metrics,
)
from app.calc.worker import Job, Progress, SimulationSpec, Worker, spec_layers
from app.models_service import MODEL_KEYS, MODEL_TITLES, ModelOutput
from app.service import PricingResults

if TYPE_CHECKING:  # pragma: no cover
    from app.chart_cache import ChartBundle
    from app.project.events import ReplayState
    from app.project.session import ProjectSession

log = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 0.15
_SERIALS = itertools.count(1)
GRAPHS = ("current", "original")
FRESH, UPDATING, FAILED, IDLE = "fresh", "updating", "failed", "idle"


@dataclass(frozen=True)
class Status:
    """Per-node freshness of one model's shown output."""

    state: str = IDLE  # fresh | updating | failed | idle (inputs not ready)
    progress: Optional[Progress] = None
    message: str = ""

    @property
    def fresh(self) -> bool:
        return self.state == FRESH

    @property
    def updating(self) -> bool:
        return self.state == UPDATING

    def badge(self) -> str:
        """``""`` when fresh, ``"updating · 4,000 / 10,000"`` while simulating."""
        if self.state == UPDATING:
            if self.progress is not None and self.progress.n_total:
                return self.progress.badge()
            return "updating"
        if self.state == FAILED:
            return "failed"
        return ""


class _IdentityKeys:
    """Cheap identities for objects that are rebuilt, never mutated (claims/exposures
    outside a project): the same object gets the same key; a few recent ones are kept so
    reverting to an earlier object finds its key again."""

    def __init__(self, size: int = 6) -> None:
        self._seen: list[tuple[Any, str]] = []
        self._next = 0
        self._size = size

    def key(self, obj: Any) -> str:
        if obj is None:
            return "none"
        for seen, key in self._seen:
            if seen is obj:
                return key
        self._next += 1
        key = f"object:{self._next}"
        self._seen = [(obj, key), *self._seen][: self._size]
        return key


def replay_inputs(rs: "ReplayState", *, original: bool = False) -> PricingInputs:
    """The pricing inputs of a project's replayed state (current data, or the original
    datasets) with its per-input keys (no hashing of claims/exposures)."""
    keys = rs.input_keys()
    if original:
        keys = rs.original_input_keys()
        return PricingInputs(
            rs.original_claims, rs.original_exposures, rs.original_contract,
            tuple(rs.original_layers), rs.settings,
            {e: keys[e] for e in ("claims", "exposures") if e in keys},
        )
    return PricingInputs(
        rs.claims, rs.exposures, rs.contract_metadata, tuple(rs.layers), rs.settings,
        {e: keys[e] for e in ("claims", "exposures") if e in keys},
    )


class LiveCalc:
    def __init__(
        self,
        worker: Optional[Worker] = None,
        *,
        debounce: float = DEBOUNCE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        memo: Optional[Memo] = None,
    ) -> None:
        self.memo = memo if memo is not None else Memo(max_entries=2048, max_weight=1 << 29)
        self.graphs: dict[str, PricingGraph] = {
            name: PricingGraph(self.memo, name=name) for name in GRAPHS
        }
        self.worker = worker
        self.debounce = debounce
        self.clock = clock
        self.state: Any = None
        self.session: Optional["ProjectSession"] = None
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._ids = _IdentityKeys()
        self._outputs: dict[str, dict[str, ModelOutput]] = {g: {} for g in GRAPHS}
        self._status: dict[str, dict[str, Status]] = {g: {} for g in GRAPHS}
        self._results: Optional[PricingResults] = None
        self._results_error: Optional[str] = None
        self._pushed: dict[str, Any] = {}
        self._due: dict[str, float] = {}  # graph -> when its simulation may start
        self._jobs: dict[str, Job] = {}
        self._watchers: dict[str, Callable[[set[str]], None]] = {}
        self.last_refresh_seconds = 0.0
        self.refresh_count = 0
        self._serial = next(_SERIALS)  # names this calculator's worker channels

    @property
    def current(self) -> PricingGraph:
        return self.graphs["current"]

    @property
    def original(self) -> PricingGraph:
        return self.graphs["original"]

    # -- wiring ---------------------------------------------------------------------------

    def bind(self, state: Any) -> None:
        """Push results into ``state`` (a ``WorkbenchState``)."""
        self.state = state

    def use_worker(self, worker: Optional[Worker]) -> None:
        """Simulate in ``worker`` from now on (``None``: inline)."""
        self.cancel_jobs()
        self.worker = worker

    def attach(self, session: Optional["ProjectSession"]) -> None:
        """Follow an open project: recalculate after each of its commits, and keep the
        fits and simulations in its ``cache/calc/`` folder."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self.session = session
        disk = None
        if session is not None:
            self._unsubscribe = session.subscribe(self._on_commit)
            disk = DiskCache(session.store.cache_dir / CACHE_SUBDIR)
        for pg in self.graphs.values():
            pg.graph.disk = disk

    def _on_commit(self, rs: "ReplayState", events: Any) -> None:
        self.refresh()

    def close(self) -> None:
        """Stop following the project and cancel this calculator's jobs."""
        self.attach(None)
        self.cancel_jobs()

    def watch(self, name: str, fn: Callable[[set[str]], None]) -> Callable[[], None]:
        """Call ``fn(changed)`` after each push (one watcher per ``name``: a rebuilt page
        replaces its old watcher)."""
        self._watchers[name] = fn

        def stop() -> None:
            if self._watchers.get(name) is fn:
                del self._watchers[name]

        return stop

    def forget_pushed(self) -> None:
        """The state's results were reset elsewhere: push everything again next time."""
        self._pushed = {}

    def _channel(self, graph: str) -> str:
        return f"{self._serial}:{graph}"

    # -- inputs ---------------------------------------------------------------------------

    def inputs(self, which: str = "current") -> PricingInputs:
        state = self.state
        project = self.session or (getattr(state, "project", None) if state is not None
                                   else None)
        if project is not None:
            return replay_inputs(project.state, original=which == "original")
        if state is None:
            return PricingInputs()
        settings = dict(getattr(state, "model_settings", {}))
        if which == "original":
            claims = state.original_claims if state.original_claims is not None else state.claims
            exposures = (state.original_exposures if state.original_exposures is not None
                         else state.exposures)
            layers = state.original_layers if state.original_layers is not None else state.layers
        else:
            claims, exposures, layers = state.claims, state.exposures, state.layers
        return PricingInputs(
            claims, exposures, state.contract_metadata, tuple(layers or ()), settings,
            {"claims": self._ids.key(claims), "exposures": self._ids.key(exposures)},
        )

    # -- the synchronous path -------------------------------------------------------------

    def refresh(self, *, force: bool = False, notify: bool = False) -> set[str]:
        """Recalculate after a change: cheap nodes now, the simulation after the debounce
        (at once with ``force``, which also drops every memoised value -- "Recalculate
        now"). Returns the changed keys. Watchers are told only with ``notify`` (a
        change made in a callback is followed by that callback's own page rebuild)."""
        started = time.perf_counter()
        if force:
            self.memo.clear()
            for pg in self.graphs.values():
                pg.graph.clear_memo()
        changed: set[str] = set()
        for name, pg in self.graphs.items():
            pg.update(self.inputs(name))
            changed |= self._evaluate(name, immediate=force)
        changed |= self._push()
        self.last_refresh_seconds = time.perf_counter() - started
        self.refresh_count += 1
        if force:
            changed |= self.poll()
        if notify:
            self._notify(changed)
        return changed

    def _evaluate(self, name: str, *, immediate: bool = False) -> set[str]:
        """Compute what can be computed now for graph ``name``; schedule the rest."""
        pg = self.graphs[name]
        outputs, status = self._outputs[name], self._status[name]
        changed: set[str] = set()
        if name == "current":
            self._evaluate_results(pg)
        if not pg.inputs.ready:
            self._cancel(name)
            for key in MODEL_KEYS:
                if outputs.pop(key, None) is not None:
                    changed.add(key)
                status[key] = Status(IDLE)
            return changed
        simulable: Optional[bool] = None
        for key in MODEL_KEYS:
            waiting = pg.needs_worker(key) if self.worker is not None else set()
            if waiting and simulable is None:
                simulable = pg.ground_up_job() is not None
            if waiting and simulable:
                self._schedule(name, immediate)
                job = self._jobs.get(name)
                progress = job.latest if job is not None and not job.finished else None
                status[key] = Status(UPDATING, progress)
                continue
            output = self._model_output(pg, key)
            if outputs.get(key) is not output:
                outputs[key] = output
                changed.add(key)
            status[key] = Status(FRESH if output.headline or not output.notes else FAILED,
                                 message="; ".join(output.notes) if not output.headline else "")
        if not any(s.updating for s in status.values()):
            self._cancel(name)
        return changed

    @staticmethod
    def _model_output(pg: PricingGraph, key: str) -> ModelOutput:
        try:
            return pg.model_output(key)
        except NotReady:
            return ModelOutput()

    def _evaluate_results(self, pg: PricingGraph) -> None:
        if not pg.inputs.ready:
            self._results, self._results_error = None, None
            return
        try:
            self._results, self._results_error = pg.results(), None
        except NotReady:
            self._results, self._results_error = None, None
        except NotImplementedError as exc:
            self._results, self._results_error = None, f"Unsupported layer configuration: {exc}"
        except ValueError as exc:
            self._results, self._results_error = None, f"Could not run pricing: {exc}"
        except Exception as exc:
            self._results, self._results_error = None, f"Pricing run failed: {exc}"

    def _push(self) -> set[str]:
        """Copy new results into the bound state; returns what changed there."""
        state = self.state
        changed: set[str] = set()
        if state is None:
            return changed
        if self._pushed.get("results", _NOTHING) is not self._results:
            state.results = self._results
            self._pushed["results"] = self._results
            changed.add("results")
        current = self._outputs["current"]
        for key in MODEL_KEYS:
            output = current.get(key)
            if self._pushed.get(key, _NOTHING) is output:
                continue
            self._pushed[key] = output
            if output is None:
                state.model_outputs.pop(key, None)
            else:
                state.model_outputs[key] = output
            changed.add(key)
        original = self._outputs["original"]
        if self._pushed.get("original") != {k: id(v) for k, v in original.items()}:
            self._pushed["original"] = {k: id(v) for k, v in original.items()}
            changed.add("original")
        return changed

    def _notify(self, changed: set[str]) -> None:
        if not changed:
            return
        for name, fn in list(self._watchers.items()):
            try:
                fn(set(changed))
            except Exception:  # pragma: no cover - one broken view must not stop the rest
                log.exception("calculation watcher %r failed", name)

    # -- the background path --------------------------------------------------------------

    def _schedule(self, name: str, immediate: bool) -> None:
        pg = self.graphs[name]
        key = pg.graph.structural_key("ground_up_sims")
        job = self._jobs.get(name)
        if job is not None and job.spec.key == key and not job.cancelled and job.error is None:
            return  # already simulating exactly this
        if job is not None:
            self._cancel(name)
        if self._running(key) is not None:
            return  # the other graph simulates the same years (the memo is shared)
        self._due[name] = self.clock() + (0.0 if immediate else self.debounce)

    def _running(self, key: str) -> Optional[Job]:
        return next((j for j in self._jobs.values() if j.spec.key == key and not j.finished),
                    None)

    def _cancel(self, name: str) -> None:
        self._due.pop(name, None)
        job = self._jobs.pop(name, None)
        if job is not None and not job.finished and self.worker is not None:
            self.worker.cancel(self._channel(name))

    def cancel_jobs(self) -> None:
        for name in GRAPHS:
            self._cancel(name)

    def _start_due(self) -> None:
        now = self.clock()
        for name, due in list(self._due.items()):
            if due > now or self.worker is None:
                continue
            del self._due[name]
            pg = self.graphs[name]
            job_spec = pg.ground_up_job()
            if job_spec is None or not pg.needs_worker("aggregate"):
                continue
            if self._running(job_spec["key"]) is not None:
                continue
            spec = SimulationSpec(
                job_spec["frequency"], job_spec["frequency_params"], job_spec["severity"],
                job_spec["severity_params"], job_spec["n_years"], job_spec["seed"],
                job_spec["chunk_size"], spec_layers(pg.inputs.layers), job_spec["key"],
            )
            self._jobs[name] = self.worker.submit(spec, self._channel(name))

    def poll(self) -> set[str]:
        """Start debounced simulations and fold in worker progress (cheap when idle)."""
        if self.worker is None:
            return set()
        self._start_due()
        progress = self.worker.poll()
        changed: set[str] = set()
        for name, job in list(self._jobs.items()):
            mine = [p for p in progress if p.channel == job.channel and
                    p.generation == job.generation]
            if not mine:
                continue
            pg = self.graphs[name]
            if job.done:
                pg.graph.provide("ground_up_sims", job.ground_up(), key=job.spec.key)
                del self._jobs[name]
                for graph in GRAPHS:  # the memo is shared: both graphs may use it
                    changed |= self._evaluate(graph)
            elif job.error is not None:
                del self._jobs[name]
                for key in MODEL_KEYS:
                    if self._status[name].get(key, Status()).updating:
                        self._status[name][key] = Status(FAILED, job.latest, job.error)
                changed.add("aggregate" if name == "current" else "original")
            else:
                for key, st in self._status[name].items():
                    if st.updating:
                        self._status[name][key] = Status(UPDATING, job.latest)
                changed.add("progress" if name == "current" else "original")
        changed |= self._push()
        self._notify(changed)
        return changed

    def tick(self) -> None:
        """``poll()`` for a periodic callback (no return value)."""
        self.poll()

    def busy(self) -> bool:
        """True while a simulation is pending or running."""
        return bool(self._due) or any(not j.finished for j in self._jobs.values())

    def wait(self, timeout: float = 60.0) -> None:
        """Poll until nothing is pending or running (tests and scripts)."""
        deadline = time.monotonic() + timeout
        while self.busy():
            if time.monotonic() > deadline:
                raise TimeoutError("calculations still running")
            # Debounced work is due by the injected clock; a test clock may never move.
            for name in list(self._due):
                self._due[name] = min(self._due[name], self.clock())
            self.poll()
            time.sleep(0.002)
        self.poll()

    def settle(self, timeout: float = 120.0) -> None:
        """Make every output current now (before saving or reporting): wait for a
        simulation already under way, compute anything else inline."""
        for name in GRAPHS:
            job = self._jobs.get(name)
            if job is not None and not job.finished:
                try:
                    job.wait(timeout)
                except TimeoutError:
                    pass
        if self.worker is not None:
            self.poll()
        self.cancel_jobs()
        worker, self.worker = self.worker, None
        try:
            changed = set()
            for name in GRAPHS:
                changed |= self._evaluate(name)
            changed |= self._push()
        finally:
            self.worker = worker
        self._notify(changed)

    # -- reading --------------------------------------------------------------------------

    def status(self, model_key: str, graph: str = "current") -> Status:
        return self._status[graph].get(model_key, Status(IDLE))

    def outputs(self, graph: str = "current") -> dict[str, ModelOutput]:
        return dict(self._outputs[graph])

    @property
    def results_error(self) -> Optional[str]:
        return self._results_error

    def stale_models(self) -> set[str]:
        """Models whose shown output is not (yet) current."""
        return {k for k in MODEL_KEYS if self.status(k).updating}

    def progress(self, graph: str = "current") -> Optional[Progress]:
        job = self._jobs.get(graph)
        return None if job is None or job.finished else job.latest

    def bundle(self, outputs: Mapping[str, ModelOutput], claims: Any, layers: Iterable[Any]
               ) -> Optional["ChartBundle"]:
        """The live chart bundle from the graph's memoised chart frames, or ``None`` when
        the graph is not looking at these claims/layers (then build it directly)."""
        pg = self.current
        if pg.inputs.claims is not claims or list(pg.inputs.layers) != list(layers):
            return None
        try:
            return pg.bundle(outputs)
        except Exception:
            return None

    def experience_rows(self) -> tuple[list[dict], list[dict]]:
        """The current experience rows (by layer-year, exposures by year) as plain dicts,
        ``None`` for a missing loss ratio -- what ``app.db.save_results`` stores."""
        results = self._results
        if results is None:
            return [], []
        return _records(results.by_layer_year), _records(results.exposures_by_year)

    def comparison(self) -> pd.DataFrame:
        """As original vs current: one row per headline metric of either side."""
        current = headline_metrics(self._outputs["current"])
        original = headline_metrics(self._outputs["original"])
        rows = []
        for metric in sorted(current.keys() | original.keys(), key=_metric_order):
            model = metric.split(".", 1)[0]
            now, then = current.get(metric), original.get(metric)
            change = None if now is None or then is None else now - then
            pct = (change / then) if change is not None and then else None
            states = {self.status(model).state, self.status(model, "original").state}
            rows.append({
                "model": MODEL_TITLES.get(model, model),
                "metric": metric.split(".", 1)[1],
                "as_original": then,
                "current": now,
                "change": change,
                "change_pct": pct,
                "status": UPDATING if UPDATING in states else "",
            })
        return pd.DataFrame(rows, columns=["model", "metric", "as_original", "current",
                                           "change", "change_pct", "status"])

    def has_edits(self) -> bool:
        """True when the current and original inputs differ (the comparison is non-trivial).

        ``False`` while an input has not been set yet (nothing to compare); any other
        failure is logged and also reads as ``False``."""
        cur, orig = self.current.graph, self.original.graph
        names = ["claims", "exposures", "contract", "layer_order",
                 *(n for n in cur.names if n.startswith("layer["))]
        try:
            return any(n not in orig or cur.key(n) != orig.key(n) for n in names) or (
                set(n for n in orig.names if n.startswith("layer["))
                != set(n for n in cur.names if n.startswith("layer["))
            )
        except GraphError:  # an input not set yet: there is nothing to compare
            return False
        except Exception:
            log.exception("could not compare the current and original inputs")
            return False

    def report(self) -> dict[str, Any]:
        """The current pricing as plain JSON types (``PricingGraph`` node ``report``),
        settled first; raises ``NotReady`` when the inputs are incomplete."""
        self.settle()
        if not self.current.inputs.ready:
            raise NotReady("load claims and exposures and configure a contract with a layer")
        report: dict[str, Any] = dict(self.current.get("report"))
        graph = self.current.graph
        report["provenance"] = {
            **report.get("provenance", {}),
            "input_keys": {n: graph.key(n) for n in graph.names if graph.spec(n).is_input},
            "node_keys": {n: graph.key(n) for n in (*MODEL_NODES.values(), "ground_up_sims")},
        }
        return report


_NOTHING = object()


def _records(frame: pd.DataFrame) -> list[dict]:
    rows = frame.to_dict("records")
    return [
        {k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in row.items()}
        for row in rows
    ]


def _metric_order(metric: str) -> tuple[int, str]:
    model = metric.split(".", 1)[0]
    return (MODEL_KEYS.index(model) if model in MODEL_KEYS else len(MODEL_KEYS), metric)
