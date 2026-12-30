"""Per-stage wall-clock timing for one hybrid search call (``include_trace``).

A search is a pipeline of stages. When a caller asks for a trace, each stage
records how long it ran, so a slow search can be pinned on one stage:

* ``embed``   - turning the query text into a vector.
* ``vector``  - the vector-index queries (drawers and closets), without ``embed``.
* ``bm25``    - lexical work: BM25 candidate gathering, BM25 scoring, the keyword fallback.
* ``graph``   - knowledge-graph candidate expansion (``candidate_strategy="hybrid"``).
* ``rrf``     - the final fusion of the vector and BM25 orderings. This is the
  ``fusion_mode`` stage, so it is timed for ``"convex"`` as well as ``"rrf"``.
* ``rerank``  - the optional cross-encoder rerank of the fused candidates.
* ``filters`` - scope and filter work: the where-clause, the distance, date and
  tag checks, de-duplication and folding, and the judged-class filter.

Stages nest (``embed`` runs inside ``vector``). A stage's time is *exclusive*:
time spent in a nested stage is counted there and not in the outer one, so the
stages never double count. Work outside every stage is ``unattributed_ms``.
Nesting follows the execution context: the innermost open stage is a context
variable, so a child task or a thread run in a copy of the context nests under
the stage that was open when it was made, and never pops another context's
stage. Stages that run at the same time in two contexts are each timed by
their own wall clock, so then the stages can add up to more than the call.

Tolerance is a target, not a guarantee: when the stages cover the call except for
glue code, ``abs(total_ms - sum(stages_ms)) <= tolerance_ms`` where
``tolerance_ms = max(TOLERANCE_FLOOR_MS, TOLERANCE_FRACTION * total_ms)``. Work no
stage times shows as ``unattributed_ms`` and can exceed it.

With no trace active, :func:`stage` does nothing beyond a context-variable
read.
"""

from __future__ import annotations

import contextvars
import threading
import time
from contextlib import contextmanager

STAGES = ("embed", "vector", "bm25", "graph", "rrf", "rerank", "filters")
TOLERANCE_FLOOR_MS = 5.0
TOLERANCE_FRACTION = 0.10

_ACTIVE: contextvars.ContextVar = contextvars.ContextVar("mempalace_stage_trace", default=None)
# the innermost open stage in this context (None outside every stage)
_OPEN: contextvars.ContextVar = contextvars.ContextVar("mempalace_stage_open", default=None)


class StageTrace:
    """Accumulated exclusive milliseconds per stage for one search call."""

    def __init__(self) -> None:
        self.ms = {name: 0.0 for name in STAGES}
        self._lock = threading.Lock()  # stages in two threads may stop at once
        self._started = time.perf_counter()

    def report(self) -> dict:
        total_ms = (time.perf_counter() - self._started) * 1000.0
        stages_ms = {name: round(value, 3) for name, value in self.ms.items()}
        return {
            "stages_ms": stages_ms,
            "total_ms": round(total_ms, 3),
            "unattributed_ms": round(total_ms - sum(self.ms.values()), 3),
            "tolerance_ms": round(max(TOLERANCE_FLOOR_MS, TOLERANCE_FRACTION * total_ms), 3),
        }


class _Stage:
    """A running stage; use as a context manager, or call ``start``/``stop``."""

    def __init__(self, name: str) -> None:
        if name not in STAGES:
            raise ValueError(f"unknown search stage {name!r}; expected one of {STAGES}")
        self._name = name
        self._trace = _ACTIVE.get()
        self._began = 0.0
        self._inner = 0.0  # time already spent in stages nested inside this one
        self._parent = None
        self._token = None

    def start(self) -> "_Stage":
        if self._trace is not None:
            parent = _OPEN.get()
            # a stage left open from another trace is not this one's parent
            self._parent = parent if parent is not None and parent._trace is self._trace else None
            self._token = _OPEN.set(self)
            self._began = time.perf_counter()
        return self

    def stop(self) -> None:
        trace = self._trace
        if trace is None:
            return
        elapsed = time.perf_counter() - self._began
        try:
            _OPEN.reset(self._token)
        except ValueError:  # stopped in another context than the one it started in
            if _OPEN.get() is self:
                _OPEN.set(self._parent)
        with trace._lock:
            trace.ms[self._name] += max(0.0, elapsed - self._inner) * 1000.0
            if self._parent is not None:
                self._parent._inner += elapsed
        self._trace = None  # a second stop() is a no-op

    def __enter__(self) -> "_Stage":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def stage(name: str) -> _Stage:
    """Time the enclosed work as ``name`` when a trace is active (else do nothing)."""
    return _Stage(name)


@contextmanager
def tracing():
    """Record stage times for the enclosed search; yields the :class:`StageTrace`."""
    trace = StageTrace()
    token = _ACTIVE.set(trace)
    try:
        yield trace
    finally:
        _ACTIVE.reset(token)
