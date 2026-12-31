# `mempalace.stage_trace`

Source: [`mempalace/stage_trace.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/stage_trace.py)

Per-stage wall-clock timing for one hybrid search call (``include_trace``).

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

## Classes

### `class StageTrace`

Accumulated exclusive milliseconds per stage for one search call.

#### `__init__`

```python
def __init__(self) -> None
```

#### `report`

```python
def report(self) -> dict
```

## Functions

### `stage`

```python
def stage(name: str) -> _Stage
```

Time the enclosed work as ``name`` when a trace is active (else do nothing).

### `tracing`

```python
def tracing()
```

Record stage times for the enclosed search; yields the :class:`StageTrace`.
