"""The background compute process (spec §5.3). Panel-free.

One process (``ProcessPoolExecutor(max_workers=1)``, spawn context) runs simulations in
chunks of ``chunk_size`` years (``pyre._core.simulate_ground_up_chunk``); each chunk is
its own task, so the process is never busy for longer than one chunk. As chunks come
back, in order, the job's running results -- per layer the mean, standard error and
percentiles of the annual ceded loss over the years simulated so far, with
``n_done / n_total`` -- are published as ``Progress``.

Every ``submit`` on a channel bumps that channel's **generation**: the previous job on
the channel is cancelled (its queued chunks never run) and anything it still delivers is
discarded. Concatenating a job's chunks equals the one-shot chunked run
``simulate_ground_up(.., n_years, seed, chunk_size)`` exactly.

Nothing here is thread-hungry: futures complete on the executor's own thread, which only
queues them; ``Worker.poll()`` -- called from the UI thread (a periodic callback) or from
``Job.wait`` -- folds them into the jobs. The child process imports only this module and
``pyre._core`` (no pandas, no Panel); a program using the worker must keep its main
module import-safe (``if __name__ == "__main__":``), as for any spawned process.
"""

from __future__ import annotations

import atexit
import itertools
import logging
import math
import multiprocessing
import queue
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

log = logging.getLogger(__name__)

PERCENTILES = (0.5, 0.75, 0.9, 0.95, 0.99, 0.995)
DEFAULT_CHUNK_SIZE = 1_000

__all__ = [
    "Job",
    "LayerStats",
    "Progress",
    "SimulationSpec",
    "Worker",
    "shared_worker",
    "shutdown_shared_worker",
]


# ---------------------------------------------------------------------------------------
# What runs in the child process


@dataclass(frozen=True)
class SimulationSpec:
    """A ground-up simulation (fitted distributions, years, seed, chunk size) plus the
    layers (``RILayer.to_dict()`` payloads) whose running statistics to publish."""

    frequency: str
    frequency_params: dict[str, float]
    severity: str
    severity_params: dict[str, float]
    n_years: int
    seed: int
    chunk_size: int = DEFAULT_CHUNK_SIZE
    layers: tuple[dict[str, Any], ...] = ()
    key: str = ""  # the caller's identity for this run (e.g. a graph node key)

    @property
    def n_chunks(self) -> int:
        return max(1, math.ceil(self.n_years / self.chunk_size)) if self.n_years else 0

    def chunk_years(self, index: int) -> int:
        return min(self.chunk_size, self.n_years - index * self.chunk_size)


@dataclass(frozen=True)
class ChunkResult:
    index: int
    ground_up: Any  # GroundUpLosses of this chunk's years
    ceded: dict[int, list[float]]  # layer_id -> annual ceded loss per year of the chunk


def run_chunk(spec: SimulationSpec, index: int) -> ChunkResult:
    """Chunk ``index`` of ``spec`` (the child process runs this)."""
    from pyre._core import RILayer, apply_layers, simulate_ground_up_chunk

    # Chunk k's stream depends only on (seed, k): a shorter last chunk is a prefix of a
    # full one, so the concatenation equals the one-shot run of n_years.
    ground_up = simulate_ground_up_chunk(
        spec.frequency, spec.frequency_params, spec.severity, spec.severity_params,
        int(spec.seed), index, spec.chunk_years(index),
    )
    ceded: dict[int, list[float]] = {}
    if spec.layers:
        layers = [RILayer.from_dict(d) for d in spec.layers]
        ceded = {lid: r["ceded"] for lid, r in apply_layers(ground_up, layers).items()}
    return ChunkResult(index, ground_up, ceded)


def _ping() -> int:
    import os

    import pyre._core  # noqa: F401  (warm the import)

    return os.getpid()


# ---------------------------------------------------------------------------------------
# Progress and jobs (main process)


@dataclass(frozen=True)
class LayerStats:
    """Running statistics of one layer's simulated annual ceded loss."""

    mean: float
    std_error: float
    percentiles: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Progress:
    channel: str
    generation: int
    key: str
    n_done: int
    n_total: int
    chunk_index: int  # the chunk this update added (-1: none)
    stats: dict[int, LayerStats] = field(default_factory=dict)
    done: bool = False
    error: Optional[str] = None

    @property
    def fraction(self) -> float:
        return self.n_done / self.n_total if self.n_total else 1.0

    def badge(self) -> str:
        """``"updating · 4,000 / 10,000"`` (or ``"failed"``)."""
        if self.error:
            return "failed"
        return f"updating · {self.n_done:,} / {self.n_total:,}"


def _stats(values: list[float]) -> LayerStats:
    import numpy as np

    arr = np.asarray(values, dtype=float)
    n = arr.size
    if n == 0:
        return LayerStats(0.0, 0.0, ())
    se = float(arr.std(ddof=1) / math.sqrt(n)) if n > 1 else 0.0
    pct = tuple((p, float(np.quantile(arr, p))) for p in PERCENTILES)
    return LayerStats(float(arr.mean()), se, pct)


class Job:
    """One submitted simulation. ``latest`` is its newest ``Progress``; ``history`` all of
    them in order. ``ground_up()`` is the concatenated result once ``done``."""

    def __init__(self, worker: "Worker", channel: str, generation: int, spec: SimulationSpec):
        self.worker = worker
        self.channel = channel
        self.generation = generation
        self.spec = spec
        self.futures: list[Future] = []
        self.history: list[Progress] = []
        self.cancelled = False
        self.error: Optional[str] = None
        self.started_at = time.perf_counter()
        self.finished_at: Optional[float] = None
        self._chunks: list[Any] = []
        self._buffer: dict[int, ChunkResult] = {}
        self._ceded: dict[int, list[float]] = {}
        self._ground_up: Any = None
        self.latest = Progress(channel, generation, spec.key, 0, spec.n_years, -1)

    @property
    def done(self) -> bool:
        return self.latest.done

    @property
    def finished(self) -> bool:
        """Done, failed or cancelled: nothing more will come."""
        return self.done or self.cancelled or self.error is not None

    @property
    def n_done(self) -> int:
        return self.latest.n_done

    def ground_up(self) -> Any:
        """The ground-up losses simulated so far (all of them once ``done``)."""
        from pyre._core import GroundUpLosses

        if self._ground_up is None or self._ground_up.n_years != self.n_done:
            self._ground_up = GroundUpLosses.concat(self._chunks)
        return self._ground_up

    def ceded(self, layer_id: int) -> list[float]:
        return list(self._ceded.get(layer_id, []))

    def cancel(self) -> None:
        if self.finished:
            return
        self.cancelled = True
        for future in self.futures:
            future.cancel()

    def wait(self, timeout: Optional[float] = None) -> Progress:
        """Poll the worker until this job is finished; ``TimeoutError`` after ``timeout``."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            self.worker.poll()
            if self.finished:
                return self.latest
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"simulation {self.channel!r} not finished in {timeout}s")
            time.sleep(0.002)

    # -- folding chunk results (called by Worker.poll) -----------------------------------

    def _accept(self, result: ChunkResult) -> list[Progress]:
        self._buffer[result.index] = result
        out = []
        while len(self._chunks) in self._buffer:
            chunk = self._buffer.pop(len(self._chunks))
            self._chunks.append(chunk.ground_up)
            for lid, values in chunk.ceded.items():
                self._ceded.setdefault(lid, []).extend(values)
            n_done = sum(c.n_years for c in self._chunks)
            done = len(self._chunks) == self.spec.n_chunks
            if done:
                self.finished_at = time.perf_counter()
            self.latest = Progress(
                self.channel, self.generation, self.spec.key, n_done, self.spec.n_years,
                chunk.index, {lid: _stats(v) for lid, v in self._ceded.items()}, done,
            )
            self.history.append(self.latest)
            out.append(self.latest)
        return out

    def _fail(self, message: str) -> Progress:
        self.error = message
        for future in self.futures:
            future.cancel()
        self.latest = Progress(
            self.channel, self.generation, self.spec.key, self.latest.n_done,
            self.spec.n_years, -1, self.latest.stats, False, message,
        )
        self.history.append(self.latest)
        return self.latest


# ---------------------------------------------------------------------------------------
# The worker


class Worker:
    """The single background compute process and its jobs, one current job per channel.

    ``submit`` returns at once; call ``poll()`` (cheap when idle) to receive progress.
    ``on_progress`` callbacks run inside ``poll``, on the polling thread.
    """

    def __init__(self, *, start: bool = True) -> None:
        self._lock = threading.Lock()
        self._events: "queue.SimpleQueue[tuple[Job, int, Future]]" = queue.SimpleQueue()
        self._executor: Optional[ProcessPoolExecutor] = None
        self._generations: dict[str, int] = {}
        self._jobs: dict[str, Job] = {}
        self._listeners: list[Callable[[Progress], None]] = []
        self._ids = itertools.count(1)
        self.closed = False
        if start:
            self.start()

    # -- lifecycle ------------------------------------------------------------------------

    def start(self) -> None:
        """Start the process (if not running) and warm it up (non-blocking)."""
        with self._lock:
            self._ensure_executor()

    def _ensure_executor(self) -> ProcessPoolExecutor:
        if self.closed:
            raise RuntimeError("the worker has been shut down")
        if self._executor is None or getattr(self._executor, "_broken", False):
            if self._executor is not None:
                self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = ProcessPoolExecutor(
                max_workers=1, mp_context=multiprocessing.get_context("spawn")
            )
            self._executor.submit(_ping)
        return self._executor

    def pid(self, timeout: float = 60.0) -> int:
        """The worker process id (starts it if needed; blocks until it answers)."""
        with self._lock:
            executor = self._ensure_executor()
            future = executor.submit(_ping)
        return int(future.result(timeout=timeout))

    def shutdown(self, wait: bool = True) -> None:
        """Cancel every job and stop the process. Safe to call twice."""
        with self._lock:
            if self.closed:
                return
            self.closed = True
            for job in self._jobs.values():
                job.cancel()
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=True)

    def __enter__(self) -> "Worker":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.shutdown()

    # -- jobs -----------------------------------------------------------------------------

    def generation(self, channel: str) -> int:
        return self._generations.get(channel, 0)

    def job(self, channel: str) -> Optional[Job]:
        return self._jobs.get(channel)

    def on_progress(self, listener: Callable[[Progress], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def submit(self, spec: SimulationSpec, channel: str = "default") -> Job:
        """Start ``spec`` on ``channel``; the channel's previous job is cancelled."""
        with self._lock:
            generation = self._generations.get(channel, 0) + 1
            self._generations[channel] = generation
            previous = self._jobs.get(channel)
            if previous is not None:
                previous.cancel()
            job = Job(self, channel, generation, spec)
            self._jobs[channel] = job
            for attempt in (1, 2):
                executor = self._ensure_executor()
                try:
                    job.futures = [
                        executor.submit(run_chunk, spec, index)
                        for index in range(spec.n_chunks)
                    ]
                    break
                except BrokenProcessPool:  # the process died: start a fresh one, once
                    if attempt == 2:
                        raise
                    self._executor = None
            for index, future in enumerate(job.futures):
                future.add_done_callback(self._queue_event(job, index))
        if spec.n_chunks == 0:
            job.latest = Progress(channel, generation, spec.key, 0, 0, -1, {}, True)
            job.history.append(job.latest)
        return job

    def _queue_event(self, job: Job, index: int) -> Callable[[Future], None]:
        def queued(future: Future) -> None:  # runs on the executor's thread: just queue it
            self._events.put((job, index, future))

        return queued

    def cancel(self, channel: str) -> None:
        """Cancel the channel's job (bumping its generation, so late results are dropped)."""
        with self._lock:
            self._generations[channel] = self._generations.get(channel, 0) + 1
            job = self._jobs.pop(channel, None)
        if job is not None:
            job.cancel()

    def move(self, channel: str, new_channel: str) -> Optional[Job]:
        """Hand ``channel``'s job to ``new_channel`` without cancelling it (e.g. a saved
        version keeps the simulation of its inputs when the live inputs move on). The job
        continues under a new generation of ``new_channel`` (whose previous job is
        cancelled); ``channel`` gets a new generation too, so nothing more arrives there."""
        with self._lock:
            self._generations[channel] = self._generations.get(channel, 0) + 1
            job = self._jobs.pop(channel, None)
            if job is None:
                return None
            previous = self._jobs.get(new_channel)
            if previous is not None:
                previous.cancel()
            generation = self._generations.get(new_channel, 0) + 1
            self._generations[new_channel] = generation
            job.channel, job.generation = new_channel, generation
            self._jobs[new_channel] = job
        return job

    def busy(self) -> bool:
        return any(not job.finished for job in self._jobs.values())

    def poll(self) -> list[Progress]:
        """Fold every finished chunk into its job; returns the new progress of current
        (not superseded or cancelled) jobs, in order."""
        out: list[Progress] = []
        while True:
            try:
                job, index, future = self._events.get_nowait()
            except queue.Empty:
                break
            if job.cancelled or job.generation != self._generations.get(job.channel):
                continue  # superseded: its results are discarded
            if future.cancelled():
                continue
            exc = future.exception()
            if exc is not None:
                if job.error is None:
                    out.append(job._fail(f"{type(exc).__name__}: {exc}"))
                continue
            if job.error is None:
                out.extend(job._accept(future.result()))
        for progress in out:
            for listener in list(self._listeners):
                try:
                    listener(progress)
                except Exception:  # pragma: no cover - a listener must not stop the others
                    log.exception("worker progress listener failed")
        return out

    def run(self, spec: SimulationSpec, channel: str = "default",
            timeout: Optional[float] = None) -> Job:
        """Submit and wait (tests, scripts and reports)."""
        job = self.submit(spec, channel)
        job.wait(timeout)
        return job


def spec_layers(layers: Sequence[Any]) -> tuple[dict[str, Any], ...]:
    """``RILayer`` objects as the payloads a ``SimulationSpec`` carries."""
    return tuple(layer.to_dict() for layer in layers)


# ---------------------------------------------------------------------------------------
# The process-wide worker

_SHARED: Optional[Worker] = None
_SHARED_LOCK = threading.Lock()


def shared_worker() -> Worker:
    """The application's one background worker, started on first use and stopped at
    interpreter exit (or by ``shutdown_shared_worker``)."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None or _SHARED.closed:
            _SHARED = Worker()
            atexit.register(shutdown_shared_worker)
        return _SHARED


def shutdown_shared_worker(wait: bool = True) -> None:
    global _SHARED
    with _SHARED_LOCK:
        worker, _SHARED = _SHARED, None
    if worker is not None:
        worker.shutdown(wait=wait)
