"""Per-stage wall-clock timing for one hybrid search call (``include_trace``).

A search is a pipeline of stages. When a caller asks for a trace, each stage
records how long it ran, so a slow search can be pinned on one stage:

* ``embed``   - turning the query text into a vector.
* ``vector``  - the vector-index queries (drawers and closets), without ``embed``.
* ``bm25``    - lexical work: BM25 candidate gathering, BM25 scoring, the keyword fallback.
* ``graph``   - knowledge-graph candidate expansion (``candidate_strategy="hybrid"``).
* ``rrf``     - the final fusion of the vector and BM25 orderings. This is the
  ``fusion_mode`` stage, so it is timed for ``"convex"`` as well as ``"rrf"``.
* ``filters`` - scope and filter work: the where-clause, the distance, date and
  tag checks, de-duplication and folding, and the judged-class filter.

Stages nest (``embed`` runs inside ``vector``). A stage's time is *exclusive*:
time spent in a nested stage is counted there and not in the outer one, so the
stages never double count. Work outside every stage is ``unattributed_ms``.

Tolerance: the stages cover the call except for glue code, so
``abs(total_ms - sum(stages_ms)) <= tolerance_ms`` where
``tolerance_ms = max(TOLERANCE_FLOOR_MS, TOLERANCE_FRACTION * total_ms)``.

With no trace active, :func:`stage` does nothing, so untraced searches pay one
context-variable read per stage.
"""

from __future__ import annotations

import contextvars
import time
from contextlib import contextmanager

STAGES = ("embed", "vector", "bm25", "graph", "rrf", "filters")
TOLERANCE_FLOOR_MS = 5.0
TOLERANCE_FRACTION = 0.10

_ACTIVE: contextvars.ContextVar = contextvars.ContextVar("mempalace_stage_trace", default=None)


class StageTrace:
    """Accumulated exclusive milliseconds per stage for one search call."""

    def __init__(self) -> None:
        self.ms = {name: 0.0 for name in STAGES}
        self._nested = []  # per open stage: time already spent in stages nested inside it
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

    def start(self) -> "_Stage":
        if self._trace is not None:
            self._trace._nested.append(0.0)
            self._began = time.perf_counter()
        return self

    def stop(self) -> None:
        trace = self._trace
        if trace is None:
            return
        elapsed = time.perf_counter() - self._began
        inner = trace._nested.pop()
        trace.ms[self._name] += max(0.0, elapsed - inner) * 1000.0
        if trace._nested:
            trace._nested[-1] += elapsed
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
