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
``"results"``, ``"original"``, ``"progress"``, ``"saving"`` and ``"saved"``) whenever
something new was pushed.

Nothing here makes the caller wait for the worker except ``settle()`` / ``report()``
(scripts and tests). The workbench reads finished results with ``result_now()`` (or
``provisional_result()``: the years simulated so far) and pins the inputs of a saved
version with ``snapshot()``: its own two graphs over the shared memo, simulated by a running
job of the same key (handed over rather than cancelled when the live inputs move on) or a
job of its own, and reported through ``on_done`` once final.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Collection, Iterable, Mapping, Optional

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

    SnapshotCallback = Callable[["Snapshot"], None]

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


class NotFinal(Exception):  # noqa: N818 - reads as a state, like NotReady
    """A simulation is still running for these inputs: there is no final result yet
    (``progress``: how far it is, if it has started)."""

    def __init__(self, progress: Optional[Progress] = None,
                 message: str = "the simulation is still running"):
        super().__init__(message)
        self.progress = progress


@dataclass
class CalcResult:
    """One consistent calculation of a set of inputs -- the current data and the originals
    -- as reports and saved versions use it.

    ``outputs`` maps ``"current"`` / ``"original"`` to every model's output (empty when that
    side's inputs are incomplete); ``report`` is the current graph's ``report`` node with
    its calculation keys (``None``: incomplete inputs, or ``report_error``). ``provisional``
    is ``None`` for a final result, else ``{"n_done", "n_total"}`` of the current data's
    simulation (and ``"original"``: the same for the originals', when it is still running).
    """

    outputs: dict[str, dict[str, ModelOutput]]
    report: Optional[dict[str, Any]]
    report_error: Optional[str]
    results: Optional[PricingResults]
    comparison: pd.DataFrame
    has_edits: bool
    bundle: Optional["ChartBundle"]
    provisional: Optional[dict[str, Any]] = None


def comparison_frame(
    current: Mapping[str, ModelOutput],
    original: Mapping[str, ModelOutput],
    updating: Callable[[str], bool] = lambda model: False,
) -> pd.DataFrame:
    """As original vs current: one row per headline metric of either side (``updating``:
    whether a model's figures are still being simulated, for the ``status`` column)."""
    now_metrics, then_metrics = headline_metrics(current), headline_metrics(original)
    rows = []
    for metric in sorted(now_metrics.keys() | then_metrics.keys(), key=_metric_order):
        model = metric.split(".", 1)[0]
        now, then = now_metrics.get(metric), then_metrics.get(metric)
        change = None if now is None or then is None else now - then
        pct = (change / then) if change is not None and then else None
        rows.append({
            "model": MODEL_TITLES.get(model, model),
            "metric": metric.split(".", 1)[1],
            "as_original": then,
            "current": now,
            "change": change,
            "change_pct": pct,
            "status": UPDATING if updating(model) else "",
        })
    return pd.DataFrame(rows, columns=["model", "metric", "as_original", "current",
                                       "change", "change_pct", "status"])


def inputs_differ(current: PricingGraph, original: PricingGraph) -> bool:
    """True when the two graphs' claims, exposures, contract or layers differ.

    ``False`` while an input has not been set yet (nothing to compare); any other
    failure is logged and also reads as ``False``."""
    cur, orig = current.graph, original.graph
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


def graph_report(pg: PricingGraph) -> dict[str, Any]:
    """The graph's ``report`` node with the keys of its inputs and results (computes what
    is missing: check ``needs_worker`` first where that would simulate)."""
    report: dict[str, Any] = dict(pg.get("report"))
    graph = pg.graph
    report["provenance"] = {
        **report.get("provenance", {}),
        "input_keys": {n: graph.key(n) for n in graph.names if graph.spec(n).is_input},
        "node_keys": {n: graph.key(n) for n in (*MODEL_NODES.values(), "ground_up_sims")},
    }
    return report


def _model_output(pg: PricingGraph, key: str) -> ModelOutput:
    try:
        return pg.model_output(key)
    except NotReady:
        return ModelOutput()


def _results_of(pg: PricingGraph) -> tuple[Optional[PricingResults], Optional[str]]:
    """The experience results, or the message the results tab shows instead."""
    if not pg.inputs.ready:
        return None, None
    try:
        return pg.results(), None
    except NotReady:
        return None, None
    except NotImplementedError as exc:
        return None, f"Unsupported layer configuration: {exc}"
    except ValueError as exc:
        return None, f"Could not run pricing: {exc}"
    except Exception as exc:
        return None, f"Pricing run failed: {exc}"


def compute_result(
    current: PricingGraph,
    original: PricingGraph,
    *,
    provisional: Optional[dict[str, Any]] = None,
    skip_original: Collection[str] = (),
) -> CalcResult:
    """A ``CalcResult`` of two graphs, computing what is not memoised (``skip_original``:
    models left out of the original side, e.g. a simulation with no years yet)."""
    outputs: dict[str, dict[str, ModelOutput]] = {}
    for name, pg, skip in (("current", current, ()), ("original", original, skip_original)):
        outputs[name] = ({k: _model_output(pg, k) for k in MODEL_KEYS if k not in skip}
                         if pg.inputs.ready else {})
    report: Optional[dict[str, Any]] = None
    report_error: Optional[str] = None
    if current.inputs.ready:
        try:
            report = graph_report(current)
        except NotReady:
            pass
        except Exception as exc:  # e.g. an unsupported layer: the report says why
            report_error = f"{type(exc).__name__}: {exc}"
    bundle = None
    if current.inputs.claims is not None:
        try:
            bundle = current.bundle(outputs["current"])
        except Exception:  # pragma: no cover - chart data must never stop a result
            log.exception("could not assemble the chart data")
    return CalcResult(
        outputs=outputs,
        report=report,
        report_error=report_error,
        results=_results_of(current)[0],
        comparison=comparison_frame(outputs["current"], outputs["original"]),
        has_edits=inputs_differ(current, original),
        bundle=bundle,
        provisional=provisional,
    )


def _waiting(pg: PricingGraph) -> Optional[dict[str, Any]]:
    """The simulation ``pg`` still needs (``ground_up_job``), or ``None`` when its results
    can be computed now (nothing missing, or nothing that can be simulated)."""
    if not pg.inputs.ready or not pg.needs_worker("aggregate"):
        return None
    return pg.ground_up_job()


def _simulation_spec(pg: PricingGraph, job_spec: Mapping[str, Any]) -> SimulationSpec:
    return SimulationSpec(
        job_spec["frequency"], job_spec["frequency_params"], job_spec["severity"],
        job_spec["severity_params"], job_spec["n_years"], job_spec["seed"],
        job_spec["chunk_size"], spec_layers(pg.inputs.layers), job_spec["key"],
    )


class Snapshot:
    """The calculation of one set of inputs, held until its simulations are done (Save
    Version: the version's results come from exactly its inputs, whatever is edited next).

    ``graphs`` are two ``PricingGraph``s of its own (current data and originals) over the
    calculator's shared memo and disk cache, so everything already calculated is reused.
    ``LiveCalc.poll`` lends a snapshot a running job of the same simulation (a graph's job
    is handed over, not cancelled, when the live inputs move on) or starts one; once nothing
    needs the worker, ``result`` is set and every ``on_done`` callback runs (``error``:
    the simulation failed twice; there is no result)."""

    def __init__(self, serial: int, graphs: dict[str, PricingGraph], *, label: str,
                 owner: Any) -> None:
        self.serial = serial
        self.graphs = graphs
        self.label = label
        self.owner = owner  # the project session it belongs to (None: none)
        self.jobs: dict[str, Job] = {}  # graph name -> the job simulating it
        self.seen: dict[str, Progress] = {}  # graph name -> the progress last reported
        self.failures = 0
        self.error: Optional[str] = None
        self.result: Optional[CalcResult] = None
        self._callbacks: list["SnapshotCallback"] = []

    @property
    def done(self) -> bool:
        return self.result is not None or self.error is not None

    def on_done(self, fn: "SnapshotCallback") -> None:
        """Call ``fn(self)`` once it is done (at once if it already is)."""
        if self.done:
            fn(self)
        else:
            self._callbacks.append(fn)

    def waiting(self) -> dict[str, dict[str, Any]]:
        """Graph name -> the simulation it still needs."""
        out = {}
        for name, pg in self.graphs.items():
            job_spec = _waiting(pg)
            if job_spec is not None:
                out[name] = job_spec
        return out

    def progress(self) -> Optional[Progress]:
        """How far the simulation it waits for is (``None``: not started, or done)."""
        for name in GRAPHS:
            job = self.jobs.get(name)
            if job is not None and not job.finished:
                return job.latest
        return None

    def _finish(self) -> None:
        callbacks, self._callbacks = self._callbacks, []
        for fn in callbacks:
            try:
                fn(self)
            except Exception:
                log.exception("snapshot %r callback failed", self.label)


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
        self._snapshots: list[Snapshot] = []
        self._snapshot_serials = itertools.count(1)
        self._watchers: dict[str, Callable[[set[str]], None]] = {}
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
        """Simulate in ``worker`` from now on (``None``: inline). Snapshots keep waiting
        and simulate in the new worker (inline: they finish now)."""
        self.cancel_jobs()
        for snap in self._snapshots:
            self._cancel_snapshot_jobs(snap)
        self.worker = worker
        self._advance_snapshots()

    def attach(self, session: Optional["ProjectSession"]) -> None:
        """Follow an open project: recalculate after each of its commits, and keep the
        fits and simulations in its ``cache/calc/`` folder. Snapshots of another project
        are dropped (their versions resume when that project is opened again)."""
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
        self._drop_snapshots(lambda snap: snap.owner is not None and snap.owner is not session)

    def _on_commit(self, rs: "ReplayState", events: Any) -> None:
        self.refresh()

    def close(self) -> None:
        """Stop following the project, cancel this calculator's jobs and drop its
        snapshots."""
        self.attach(None)
        self.cancel_jobs()
        self._drop_snapshots(lambda snap: True)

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

    def _snapshot_channel(self, snap: Snapshot, graph: str) -> str:
        return f"{self._serial}:snapshot-{snap.serial}:{graph}"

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
        if force:
            self.memo.clear()
            for pg in self.graphs.values():
                pg.graph.clear_memo()
        changed: set[str] = set()
        for name, pg in self.graphs.items():
            pg.update(self.inputs(name))
            changed |= self._evaluate(name, immediate=force)
        changed |= self._push()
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
            self._results, self._results_error = _results_of(pg)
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
                job = self._serving(name)
                status[key] = Status(UPDATING, job.latest if job is not None else None)
                continue
            output = _model_output(pg, key)
            if outputs.get(key) is not output:
                outputs[key] = output
                changed.add(key)
            status[key] = Status(FRESH if output.headline or not output.notes else FAILED,
                                 message="; ".join(output.notes) if not output.headline else "")
        if not any(s.updating for s in status.values()):
            self._cancel(name)
        return changed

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

    def _ground_up_key(self, name: str) -> Optional[str]:
        try:
            return self.graphs[name].graph.structural_key("ground_up_sims")
        except GraphError:  # no inputs yet
            return None

    def _schedule(self, name: str, immediate: bool) -> None:
        pg = self.graphs[name]
        key = pg.graph.structural_key("ground_up_sims")
        job = self._jobs.get(name)
        if job is not None and job.spec.key == key and not job.cancelled and job.error is None:
            return  # already simulating exactly this
        if job is not None:
            self._cancel(name)
        if self._running(key) is not None:
            return  # another graph or a snapshot simulates the same years (shared memo)
        self._due[name] = self.clock() + (0.0 if immediate else self.debounce)

    def _running(self, key: str) -> Optional[Job]:
        """An unfinished job simulating ``key``: a graph's or a snapshot's."""
        jobs = [*self._jobs.values(), *(j for s in self._snapshots for j in s.jobs.values())]
        return next((j for j in jobs if j.spec.key == key and not j.finished), None)

    def _serving(self, name: str) -> Optional[Job]:
        """The unfinished job simulating graph ``name``'s current ground-up key."""
        key = self._ground_up_key(name)
        return None if key is None else self._running(key)

    def _cancel(self, name: str) -> None:
        """Stop graph ``name``'s simulation -- or hand it to a snapshot that needs those
        very years (a saved version keeps its simulation when the live inputs move on)."""
        self._due.pop(name, None)
        job = self._jobs.pop(name, None)
        if job is None or job.finished or self.worker is None:
            return
        for snap in self._snapshots:
            wanted = next((g for g, spec in snap.waiting().items()
                           if spec["key"] == job.spec.key), None)
            if wanted is not None:
                self.worker.move(job.channel, self._snapshot_channel(snap, wanted))
                snap.jobs[wanted] = job
                return
        self.worker.cancel(job.channel)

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
            self._jobs[name] = self.worker.submit(_simulation_spec(pg, job_spec),
                                                  self._channel(name))

    def poll(self) -> set[str]:
        """Start debounced simulations, fold in worker progress and move snapshots on
        (cheap when idle)."""
        if self.worker is None:
            return set()
        self._start_due()
        # The worker may be shared with other sessions' calculators, and whichever polls
        # first drains its one event queue and folds the progress into the jobs: so what is
        # new is read from each job's own state, not from what this call happened to drain.
        self.worker.poll()
        changed: set[str] = set()
        provided = False
        for name, job in list(self._jobs.items()):
            if job.done:
                self.graphs[name].graph.provide("ground_up_sims", job.ground_up(),
                                                key=job.spec.key)
                del self._jobs[name]
                provided = True
            elif job.error is not None:
                del self._jobs[name]
                changed |= self._fail(job)
        for snap in list(self._snapshots):
            for gname, job in list(snap.jobs.items()):
                if job.channel != self._snapshot_channel(snap, gname):
                    continue  # a graph's job lent to the snapshot: the graph folds it in
                if job.done:
                    snap.graphs[gname].graph.provide("ground_up_sims", job.ground_up(),
                                                     key=job.spec.key)
                    del snap.jobs[gname]
                    provided = True
                elif job.error is not None:
                    del snap.jobs[gname]
                    snap.failures += 1
                    if snap.failures >= 2:
                        snap.error = job.error
                    changed |= self._fail(job)
                elif snap.seen.get(gname) is not job.latest:
                    snap.seen[gname] = job.latest
                    changed.add("saving")
        if provided:
            for graph in GRAPHS:  # the memo is shared: both graphs may use it
                changed |= self._evaluate(graph)
        for name in GRAPHS:
            serving = self._serving(name)
            if serving is None:
                continue
            moved = False
            for key, st in self._status[name].items():
                if st.updating and st.progress is not serving.latest:
                    self._status[name][key] = Status(UPDATING, serving.latest)
                    moved = True
            if moved:
                changed.add("progress" if name == "current" else "original")
        changed |= self._advance_snapshots()
        changed |= self._push()
        self._notify(changed)
        return changed

    def _fail(self, job: Job) -> set[str]:
        """A failed simulation: the graphs still waiting for its years show the error."""
        changed: set[str] = set()
        for name in GRAPHS:
            if self._ground_up_key(name) != job.spec.key or name in self._jobs:
                continue
            for key in MODEL_KEYS:
                if self._status[name].get(key, Status()).updating:
                    self._status[name][key] = Status(FAILED, job.latest, job.error or "")
            changed.add("aggregate" if name == "current" else "original")
        return changed

    def tick(self) -> None:
        """``poll()`` for a periodic callback (no return value)."""
        self.poll()

    def busy(self) -> bool:
        """True while a simulation is pending or running (a snapshot's included)."""
        return (bool(self._due) or any(not j.finished for j in self._jobs.values())
                or bool(self._snapshots))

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
            if self.worker is None:
                self._advance_snapshots()
            time.sleep(0.002)
        self.poll()

    def settle(self, timeout: float = 120.0) -> None:
        """Make every output current now, snapshots included: wait for a simulation already
        under way, compute anything else inline. Blocks: for scripts and tests only -- the
        workbench never calls it (see ``result_now`` / ``snapshot``)."""
        jobs = [*self._jobs.values(), *(j for s in self._snapshots for j in s.jobs.values())]
        for job in jobs:
            if not job.finished:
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
            changed |= self._advance_snapshots()
            changed |= self._push()
        finally:
            self.worker = worker
        self._notify(changed)

    # -- results that never wait ------------------------------------------------------------

    def final(self) -> bool:
        """True when no output of either graph is still being simulated."""
        return not any(st.updating for g in GRAPHS for st in self._status[g].values())

    def export_progress(self) -> Optional[Progress]:
        """How far the simulation a final result waits for is (the current data's first,
        then the originals'); ``None`` when final or not started yet."""
        for name in GRAPHS:
            if any(st.updating for st in self._status[name].values()):
                job = self._serving(name)
                return job.latest if job is not None else None
        return None

    def result_now(self) -> CalcResult:
        """The current pricing as one final ``CalcResult``, from memoised values. Never
        waits: ``NotFinal`` while a simulation is still running for the current data or
        the originals."""
        if not self.final():
            raise NotFinal(self.export_progress())
        if self.worker is not None and any(_waiting(pg) for pg in self.graphs.values()):
            for name in GRAPHS:  # memoised years were dropped: simulate them again
                self._evaluate(name)
            raise NotFinal(None)
        return compute_result(self.current, self.original)

    def provisional_result(self) -> CalcResult:
        """Never waits: the final result if there is one, else the current pricing with
        each running simulation cut to the years simulated so far (``provisional``:
        ``{"n_done", "n_total"}``; exactly the result of a simulation of that many years).
        ``NotFinal`` while the current data's simulation has no years yet."""
        try:
            return self.result_now()
        except NotFinal as pending:
            progress = pending.progress
        partial: dict[str, PricingGraph] = {}
        marks: dict[str, Any] = {}
        skip: set[str] = set()
        for name in GRAPHS:
            pg = self.graphs[name]
            if _waiting(pg) is None:
                partial[name] = pg
                continue
            job = self._serving(name)
            if job is None or job.n_done == 0:
                if name == "current":
                    raise NotFinal(progress, "no simulated years yet")
                partial[name], skip = pg, {"aggregate"}
                marks[name] = {"n_done": 0, "n_total": job.spec.n_years if job else 0}
                continue
            partial[name] = self._partial(pg, job)
            marks[name] = {"n_done": job.n_done, "n_total": job.spec.n_years}
        provisional = dict(marks.get("current") or {"n_done": None, "n_total": None})
        if "original" in marks and self._ground_up_key("original") != self._ground_up_key(
                "current"):  # the originals' own simulation (not the same years)
            provisional["original"] = marks["original"]
        return compute_result(partial["current"], partial["original"],
                              provisional=provisional, skip_original=skip)

    def _partial(self, pg: PricingGraph, job: Job) -> PricingGraph:
        """``pg``'s inputs simulated for only the ``job.n_done`` years done so far."""
        settings = {k: dict(v) for k, v in pg.inputs.settings.items()}
        settings["aggregate"] = {**settings.get("aggregate", {}), "n_simulations": job.n_done}
        partial = PricingGraph(self.memo, name=f"{pg.name}-partial")
        partial.update(dataclasses.replace(pg.inputs, settings=settings))
        partial.graph.provide("ground_up_sims", job.ground_up())
        return partial

    # -- snapshots (Save Version) -------------------------------------------------------------

    def snapshot(
        self,
        on_done: Optional["SnapshotCallback"] = None,
        *,
        inputs: Optional[Mapping[str, PricingInputs]] = None,
        label: str = "",
        owner: Any = None,
    ) -> Snapshot:
        """Pin ``inputs`` (default: what the graphs price now; ``{"current", "original"}``)
        until their simulations are done; returns at once. ``on_done(snapshot)`` runs when
        it is done -- before this returns if nothing needs simulating (or there is no
        worker: then everything is computed inline). ``owner``: the project session the
        snapshot belongs to (dropped when another project is attached)."""
        serial = next(self._snapshot_serials)
        graphs = {}
        for name in GRAPHS:
            pg = PricingGraph(self.memo, name=f"snapshot-{serial}-{name}")
            pg.graph.disk = self.graphs[name].graph.disk
            pg.update(inputs[name] if inputs is not None else self.graphs[name].inputs)
            graphs[name] = pg
        snap = Snapshot(serial, graphs, label=label, owner=owner)
        if on_done is not None:
            snap.on_done(on_done)
        self._snapshots.append(snap)
        self._advance_snapshots()
        return snap

    def snapshots(self) -> list[Snapshot]:
        """The snapshots still waiting for a simulation."""
        return list(self._snapshots)

    def _advance_snapshots(self) -> set[str]:
        """Lend each waiting snapshot a running job of its simulation (or start one);
        finish those that need nothing more (all of them, inline, without a worker)."""
        changed: set[str] = set()
        for snap in list(self._snapshots):
            if snap.error is None and self.worker is not None:
                waiting = snap.waiting()
                for gname, job_spec in waiting.items():
                    job = snap.jobs.get(gname)
                    if job is not None and not job.finished and job.spec.key == job_spec["key"]:
                        continue
                    shared = self._running(job_spec["key"])
                    snap.jobs[gname] = shared if shared is not None else self.worker.submit(
                        _simulation_spec(snap.graphs[gname], job_spec),
                        self._snapshot_channel(snap, gname),
                    )
                if waiting:
                    continue
            self._snapshots.remove(snap)
            self._cancel_snapshot_jobs(snap)
            if snap.error is None:
                snap.result = compute_result(snap.graphs["current"], snap.graphs["original"])
            snap._finish()
            changed.add("saved")
        return changed

    def _cancel_snapshot_jobs(self, snap: Snapshot) -> None:
        for gname, job in list(snap.jobs.items()):
            if job.channel == self._snapshot_channel(snap, gname) and not job.finished:
                if self.worker is not None:
                    self.worker.cancel(job.channel)
                else:
                    job.cancel()
        snap.jobs.clear()

    def _drop_snapshots(self, which: Callable[[Snapshot], bool]) -> None:
        for snap in [s for s in self._snapshots if which(s)]:
            self._snapshots.remove(snap)
            self._cancel_snapshot_jobs(snap)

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
        job = self._serving(graph) if self.status("aggregate", graph).updating else None
        return None if job is None else job.latest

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
        return comparison_frame(
            self._outputs["current"], self._outputs["original"],
            lambda model: UPDATING in {self.status(model).state,
                                       self.status(model, "original").state},
        )

    def has_edits(self) -> bool:
        """True when the current and original inputs differ (the comparison is non-trivial).

        ``False`` while an input has not been set yet (nothing to compare); any other
        failure is logged and also reads as ``False``."""
        return inputs_differ(self.current, self.original)

    def report(self) -> dict[str, Any]:
        """The current pricing as plain JSON types (``PricingGraph`` node ``report``),
        settled first -- so this waits for a running simulation (scripts and tests; the
        workbench reads ``result_now().report``). ``NotReady`` when the inputs are
        incomplete."""
        self.settle()
        if not self.current.inputs.ready:
            raise NotReady("load claims and exposures and configure a contract with a layer")
        return graph_report(self.current)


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
