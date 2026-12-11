# `mempalace.kg_delete_queue`

Source: [`mempalace/kg_delete_queue.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/kg_delete_queue.py)

Deferred AGE delete-through (#558, #610).

Deleting a drawer must also remove its AGE ``Drawer`` vertex, or the graph fills
with orphans. Doing that inline is too slow on a large graph: AGE 1.6's
``DETACH DELETE`` paid ~16 s per statement plus ~1 s per vertex on the
production graph (2026-11-13: 17.0 s for one vertex, 21.1 s for four), and the
miners delete stale drawers while holding the palace mine lock.

So the delete hook only records the ids in a small table (one upsert), and
:func:`sweep` removes the queued vertices later in batches: one graph delete
per batch, so the fixed cost is paid once per batch rather than once per
delete. The nightly dream run calls :func:`sweep_from_env`.

The graph delete is ``KnowledgeGraphAGE.delete_drawers``: plain SQL on the
label tables, never a Cypher ``DETACH DELETE``, which on AGE PG16 1.6.0 can
open a table by a garbage label name (apache/age#2588; the sweep died on it on
2026-11-16 with ``UndefinedTable: relation "mempalace_kg.&lt;garbage>"``).

Correctness rules the sweep keeps:

* The production caller, ``PostgresCollection.delete``, runs on an autocommit
  connection: its DELETE has committed before the hook is called, so a row the
  sweep still sees was re-added (deterministic ids re-mined) and is live. As
  defence in depth for any caller that does hold a transaction open, a visible
  row is still left queued until its entry is older than ``SETTLE_HOURS``, and
  only then acknowledged WITHOUT touching its vertex.
* Every enqueue takes a fresh ``version`` from a sequence (never repeats, even
  after the row was dequeued and re-created); the sweep acknowledges only the
  (id, version) pairs it selected, so a delete of the same id that lands while
  a batch is in flight stays queued.
* One sweeper at a time (a session advisory lock); a second one skips.
* Only ids that still have a vertex reach the graph delete. Drawer vertices
  are created only for drawers whose row exists (write-through on add,
  backfill_age from rows), so a vertex that appears for a queued id after the
  probe belongs to a re-added, live drawer and is right to keep. Residual (same
  class as the re-add race above): a backfill that read the row before its
  delete and writes the vertex after the probe leaves an orphan.
* A batch leaves the queue only after its graph delete returned. Residual: a
  drawer re-added between the liveness check and the graph delete loses its
  vertex; with write-through off a re-added drawer has none anyway.

## Functions

### `make_queued_deletethrough`

```python
def make_queued_deletethrough(dsn: str, table: Optional[str] = None, connect: Optional[Callable[[str], Any]] = None)
```

Delete hook that enqueues the deleted drawer ids. Never raises: the
caller's relational delete stands either way, and a failed enqueue only
leaves an orphan vertex behind (logged), exactly what an absent hook would.

### `sweep`

```python
def sweep(dsn: str, kg: Any = None, *, batch: int = BATCH, max_batches: int = MAX_BATCHES, budget_s: float = BUDGET_S, connect: Optional[Callable[[str], Any]] = None, settle_hours: int = SETTLE_HOURS) -> dict
```

Remove queued Drawer vertices, oldest first, ``batch`` queue entries at a
time; only ids that still have a vertex reach the (one per batch) graph
delete. Stops when the queue is empty, after ``max_batches``, or once
``budget_s`` has passed. Each batch's wall time is logged and returned. An
error stops the sweep; the failing batch and everything after it stay queued.
``kg`` is built lazily with its own statement limit.

First, edges that point at vertices an earlier sweep deleted are collected
(``KnowledgeGraphAGE.collect_dangling_edges``: a writer running from a cached
plan can attach an edge to a vertex as it is deleted). It shares
``budget_s``; a ``kg`` without the method skips it.

### `sweep_from_env`

```python
def sweep_from_env(env: Optional[dict] = None, **kw) -> dict
```

The nightly step. Skips (never fails the night) when the switch is off,
there is no Postgres DSN, or the graph does not exist.
