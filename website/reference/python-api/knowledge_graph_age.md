# `mempalace.knowledge_graph_age`

Source: [`mempalace/knowledge_graph_age.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/knowledge_graph_age.py)

AGE-backed implementation of KnowledgeGraph (Apache AGE on Postgres).

Companion to `mempalace.knowledge_graph.KnowledgeGraph` (SQLite). Selectable
via `MEMPALACE_KG_BACKEND=age` once the config-routing layer is wired up.
Mirrors the public interface of the SQLite KG so callers can swap backends
without code changes.

The graph itself is `mempalace_kg` registered in AGE's `ag_catalog`. It is
created on first init and reused thereafter — initialization is idempotent.

## Classes

### `class KnowledgeGraphAGE`

Cypher-queryable KG using Apache AGE on a Postgres connection.

Public surface mirrors the SQLite ``KnowledgeGraph``:

- ``add_triple(subject, relation_type, object_, ...)`` — write a triple.
  Validates inputs (sanitize_kg_value, sanitize_iso_temporal) and rejects
  inverted temporal intervals at write time.
- ``query_triples(subject=..., **filters)`` — read triples matching the
  filter. Filter set is intentionally small for now; temporal ``as_of``
  filtering arrives in the as_of-filter feature.
- ``clear()`` — drop + recreate the graph (test isolation).

Routing via ``MempalaceConfig.kg_backend`` arrives in the kg_backend feature.

#### `__init__`

```python
def __init__(self, dsn: str)
```

Open a Postgres connection and ensure `mempalace_kg` exists.

Args:
    dsn: PostgreSQL DSN. Must point at a database where the AGE
        extension is installed (CREATE EXTENSION succeeds). The
        ``apache/age:release_PG16_1.6.0`` image we deploy on the
        homelab already has the .so files baked in; bare-metal
        Postgres requires source-build of AGE first.

#### `forget_index_skips`

```python
def forget_index_skips(cls, cur, graph: str) -> None
```

The index is built: the next busy spell starts counting at one again.

#### `close`

```python
def close(self) -> None
```

Close the underlying Postgres connection.

#### `clear`

```python
def clear(self) -> None
```

Drop and recreate the graph. Intended for test isolation only.

Production callers should use targeted deletes; this nukes every
triple in the graph. The graph is re-registered immediately so
the instance remains usable for subsequent writes.

#### `add_triple`

```python
def add_triple(self, subject: str, relation_type: str, object_: str, source: Optional[str] = None, valid_from: Optional[str] = None, valid_to: Optional[str] = None, confidence: float = 1.0, context: Optional[str] = None) -> None
```

Write a triple ``(subject)-[relation_type]->(object_)`` to AGE.

Sanitizes the three positional values via ``sanitize_kg_value`` and
the two temporal fields via ``sanitize_iso_temporal``. Rejects
inverted intervals (``valid_to < valid_from``) at write time so
bad data never reaches the graph.

Entities are MERGE'd (created if absent, reused if present);
the relation itself is always CREATE'd so multiple temporally-
distinct facts between the same entities co-exist as parallel
edges (matches the SQLite KG semantics — see knowledge_graph.py).

``context`` is the SPOC fourth-axis: a free-form anchor naming
where this fact was witnessed (e.g. ``drawer:abc123``,
``conversation:2026-05-28``). Distinct from ``source`` (which
carries provenance for human-curated edits) in that ``context`` is
meant to be set by the extraction pipeline on every auto-derived
triple. Stored as an optional property and surfaced through every
read path. See techempower-org/mempalace#161.

#### `query_triples`

```python
def query_triples(self, subject: Optional[str] = None, as_of: Optional[str] = None, **_filters) -> list
```

Return triples matching ``subject`` and active ``as_of`` a date.

``as_of`` filters to triples whose temporal interval contains the
given date: ``valid_from <= as_of <= valid_to``, with NULL on
either end interpreted as open (NULL valid_from = active since
forever; NULL valid_to = still active).

Empty list when no match. Each triple is a dict with keys:
``subject, relation_type, object, source, valid_from, valid_to,
confidence, context``. ``context`` is the SPOC anchor (see
``add_triple``); ``None`` for triples written before the slot was
introduced.

#### `add_entity`

```python
def add_entity(self, name: str, entity_type: str = 'unknown', properties: Optional[dict] = None) -> str
```

Add or update an entity node.

Mirrors ``KnowledgeGraph.add_entity`` in the SQLite backend. MERGE
creates the node if absent, and sets ``type``/``properties`` on
creation only — AGE doesn't support ``ON CREATE SET``, so the
property setting happens via ``MATCH ... SET`` in a follow-up
Cypher call to keep semantics close to the SQLite ``INSERT OR
REPLACE``.

Returns the entity id (``name.lower().replace(' ', '_')``) for
SQLite-callsite source compatibility.

#### `invalidate`

```python
def invalidate(self, subject: str, predicate: str, obj: str, ended: Optional[str] = None) -> int
```

Mark active triples matching (subject, predicate, object) as expired.

Sets ``valid_to`` to ``ended`` (or today if None) on every RELATION
whose ``valid_to`` is currently NULL. Mirrors SQLite KG's
``invalidate`` exactly.

Returns the number of triples affected.

Inverted-interval check: if the resulting ``valid_to`` would precede
an existing ``valid_from`` on any affected triple, raises ValueError
before any write happens.

#### `query_entity`

```python
def query_entity(self, name: str, as_of: Optional[str] = None, direction: str = 'both') -> list
```

Return all triples touching ``name`` (entity name, not id).

Mirrors ``KnowledgeGraph.query_entity``:

- ``direction``: "outgoing" (entity → ?), "incoming" (? → entity), "both"
- ``as_of``: only return facts whose interval covers this date

Each result dict has: ``direction``, ``subject``, ``predicate``,
``object``, ``valid_from``, ``valid_to``, ``confidence``,
``source_closet`` (None on AGE — not yet plumbed), ``current``.

#### `query_relationship`

```python
def query_relationship(self, predicate: str, as_of: Optional[str] = None) -> list
```

Return all triples with the given relation type.

Mirrors SQLite ``KnowledgeGraph.query_relationship``.

#### `timeline`

```python
def timeline(self, entity_name: Optional[str] = None, limit: int = 100, offset: int = 0, as_of: Optional[str] = None) -> list
```

Return triples in chronological order, optionally filtered by entity.

Mirrors SQLite ``KnowledgeGraph.timeline``, including ``limit``/``offset`` pagination (upstream added it to
SQLite in the 2026-10 sync). Limit defaults to 100 for parity; ``id(r)`` breaks ``valid_from`` ties so pages
are stable, like SQLite's ``t.id`` tie-break. AGE ``ORDER BY ... LIMIT`` works inside cypher() so no
workaround needed.

``as_of`` (P5 / #161) filters to triples whose temporal interval
contains the given date; NULL ends are treated as open intervals
(same semantics as ``query_triples``). Default (None) returns the
full timeline including expired facts.

#### `timeline_total`

```python
def timeline_total(self, entity_name: Optional[str] = None, as_of: Optional[str] = None) -> int
```

Total number of triples a :meth:`timeline` query matches (all pages), with the same entity/as_of filters.

#### `add_mention`

```python
def add_mention(self, drawer_id: str, entity_name: str, *, entity_type: str = 'unknown', count: int = 1, confidence: float = 0.5, commit: bool = True) -> None
```

Add a (Drawer)-[:MENTIONS]->(Entity) edge.

Connects the palace-structure layer (Drawer nodes from
``palace_graph_age``) to the entity layer (Entity nodes).
MERGE pattern on the nodes — re-running for the same
(drawer, entity) pair creates a *new parallel edge* rather
than incrementing count.

CREATE-ALWAYS edge semantics is intentional and matches the
SQLite KG's triples-table behavior (each ``add_triple`` inserts
a new row, no UPSERT). Callers that need idempotency should
track write state externally (e.g. ``backfill_age``'s
``mempalace_kg_backfill_state`` table) and skip the call if the
drawer was already processed.

AGE 1.6.0 Cypher dialect gaps respected:
  - No SET on edge properties inline (parser errors at '=').
  - No ON CREATE SET.
  - No coalesce() in SET.
Edge properties are set at CREATE time and never modified after.

#### `replace_mentions`

```python
def replace_mentions(self, drawer_id: str, mentions: list, *, confidence: float = 0.5, commit: bool = True) -> int
```

Make a drawer's MENTIONS edges exactly ``mentions``. Returns the number of edges written.

``mentions`` is a list of ``(entity_name, entity_type, count)``. Repeated names collapse to one edge (the
highest count wins, the first type is kept), so a drawer never holds two edges to one entity.

This is the write-through's rewrite-safe path. :meth:`add_mention` always CREATEs, and an incremental re-mine
upserts a changed drawer under its old id with no delete-through, so each re-file used to add a full second
set of edges (2026-10-24: one live-session drawer held 16,872 edges over 36 entities). Here the drawer's old
edges go first (one indexed SQL delete, :meth:`_delete_drawer_mentions`), the drawer node is MERGEd on its
own (the write-through can run before the palace-structure layer creates it), and every edge is written in
ONE ``UNWIND`` statement instead of one ``MERGE``/``CREATE`` round trip per mention: three statements per
drawer, whatever its entity count. The UNWIND is ``backfill_age``'s production form (``4fbd8c6``).

The entity list is rendered as an explicit Cypher list of maps. ``_cypher_literal`` would turn a Python list
into a JSON *string*.

#### `merge_drawer`

```python
def merge_drawer(self, drawer_id: str, *, commit: bool = True) -> None
```

Make sure the Drawer vertex exists, once, whoever else is writing the same id.

#### `lock_drawer_id`

```python
def lock_drawer_id(self, drawer_id: str) -> None
```

While the unique index is missing, hold this drawer id until the transaction ends.

``MERGE`` reads and then creates, so without the index two transactions writing one id each create a
vertex. An advisory lock per id makes the second wait for the first to commit; its MERGE, a later
statement, then sees the vertex. Other ids are not held up. Every writer of a Drawer vertex must come
through here.

Once the index is there the lock is not needed, and after the first look that finds it this connection's
writes cost no extra statement. Two transactions that take the same ids in opposite orders can deadlock
(Postgres aborts one), as they can on the index itself; the batch write-through sorts its ids.

#### `commit`

```python
def commit(self) -> None
```

Commit the pending KG-write transaction.

Used by bulk-write callers (``backfill_age``) that pass
``commit=False`` to ``add_mention``/``_run_cypher`` to batch many
statements into one transaction, then call ``kg.commit()`` once
per batch. The single-statement default still commits per call.

#### `delete_drawer`

```python
def delete_drawer(self, drawer_id: str, *, commit: bool = True) -> int
```

Remove a Drawer node and all its edges from the AGE graph.

Returns the number of Drawer nodes removed (0 if the id wasn't
present). Idempotent: calling on an already-deleted id is a no-op.
Same path as :meth:`delete_drawers`.

#### `delete_drawers`

```python
def delete_drawers(self, drawer_ids: list, *, commit: bool = True) -> int
```

Remove Drawer nodes and every edge that touches them. Returns the number of Drawer nodes removed.

Plain SQL on AGE's label tables, never a Cypher ``DELETE``: AGE PG16 1.6.0 can open a table by a
garbage label name inside one (``check_for_connected_edges`` reads edge-label names through pointers
into heap tuples it holds no pin on; apache/age#2588, fixed on master by PR #2351, not on the PG16
branch). The orphan sweep's batched ``DETACH DELETE`` died on it on 2026-11-16 with ``UndefinedTable:
relation "mempalace_kg.&lt;garbage>" does not exist``.

AGE keeps no foreign keys between edges and vertices, so endpoint integrity is this method's job:

* The edges and the vertices go in ONE statement (data-modifying CTEs share one snapshot). The doomed
  vertices are chosen once, by ``drawer_id_unique``, and the edge delete and the vertex delete both use
  that set; a Drawer created with the same id by another transaction is never deleted here without its
  edges.
* Before it, ``LOCK _ag_label_edge IN SHARE ROW EXCLUSIVE MODE`` (it reaches every edge label table):
  an edge insert in flight commits first, so its edge is visible to the delete, and a writer whose
  statement is parsed while the lock is held takes it before its snapshot, so it no longer sees the
  deleted Drawer once let through. Readers are not blocked. :attr:`DELETE_LOCK_TIMEOUT_MS` bounds the
  wait for the lock (``LockNotAvailable`` then, nothing deleted); the caller's own ``lock_timeout`` is
  restored for the delete. The lock is held until the transaction ends: about 1.5 s for a 500-id batch
  on the production graph (2026-12-11), and for as long as a ``commit=False`` caller keeps it open.
* The lock does not cover every writer: a statement run from a cached plan (``prepare=True``, or
  psycopg's auto-prepare after five runs of the same text) takes its label lock after its snapshot and
  can still attach an edge to the deleted vertex (measured on AGE PG16 1.6.0, 2026-12-11). So the same
  statement records each deleted vertex's graphid in :attr:`TOMBSTONES`; AGE never reuses a graphid,
  so any edge that points at one is garbage, and :meth:`collect_dangling_edges` removes it later.

Conditions this rests on, true of every writer in this package (2026-12-11): a Drawer vertex's ``id``
property is never changed (a concurrent change would make the vertex delete skip a vertex whose edges
were already removed), and no writer updates a Drawer row and then writes an edge in one transaction
(that order against this one is a deadlock; PostgreSQL aborts one side, and the sweep leaves its batch
queued).

Every edge label table inherits ``_ag_label_edge``, so one DELETE on the parent reaches all of them;
MENTIONS and RELATION are searched through their ``start_id``/``end_id`` indexes, the small CONTAINS and
SHARED_VIA tables by a scan. A graph with no Drawer label table has nothing to delete. With ``commit``
(the default) the transaction is committed whatever was found, including after a bare probe, so the
connection is never left idle in one; an empty ``drawer_ids`` touches nothing.

#### `create_tombstones`

```python
def create_tombstones(cls, cur, graph: str) -> None
```

The tombstone table lives in the graph's schema, so ``clear()`` (drop_graph) takes it with the graph.

#### `collect_dangling_edges`

```python
def collect_dangling_edges(self, *, batch: int = 5000, max_batches: int = 1000, budget_s: float = 600.0) -> dict
```

Remove edges that point at vertices :meth:`delete_drawers` deleted, and forget those vertices once no
writer can still attach an edge to them.

A writer that can attach an edge to a deleted vertex saw the vertex, so its transaction began before the
delete committed. Retirement waits for every such transaction to end, using virtual transaction ids
(the barrier ``CREATE INDEX CONCURRENTLY`` uses), not clocks: every open transaction holds a lock on its
own vxid until it ends, ``pg_locks`` lists it to any role, and a vxid is never reused by a later
transaction.

1. **Mark**, one statement: the vxids of every other open transaction, read from ``pg_locks`` while the
   statement runs, are stored as a mark, and every unmarked tombstone the statement's snapshot sees gets
   that mark. Those tombstones committed before the snapshot, so a writer that saw their vertex began
   before it and is either in the mark or already ended.
2. **Horizon**, two statements in this order. First, the marks none of whose vxids is still held. A
   vxid is released only after its transaction is visible as committed or aborted, or, for PREPARE
   TRANSACTION, after it is listed in ``pg_prepared_xacts`` (PG16: ``EndPrepare`` marks it valid before
   ``LockReleaseAll``). Then, in the next statement, none at all while ``pg_prepared_xacts`` has a row:
   a writer that prepared is still listed there, and one that has since finished is visible as
   finished (``COMMIT PREPARED`` leaves the proc array before it leaves that list). Checked the other
   way round, a writer could prepare between the two checks and pass both.
3. **Retire**, the next statement (a fresh snapshot, so it sees every commit of transactions that had
   ended by step 2): a batch of those marks' tombstones, and every edge that points at them, in one
   statement, committed per batch; then the emptied marks.

A writer idle in its transaction holds its mark back until it ends; a later call collects it. Returns
``&#123;"marked": n, "tombstones": n, "edges": m}`` (plus ``"stopped": "budget"``), or ``&#123;}`` when the graph has
no tombstone table yet.

#### `seed_from_entity_facts`

```python
def seed_from_entity_facts(self, entity_facts: dict) -> int
```

Seed the graph from fact_checker.py ENTITY_FACTS dict.

Mirrors SQLite ``KnowledgeGraph.seed_from_entity_facts``. ENTITY_FACTS
is a dict of &#123;entity_name: &#123;fact_label: value, ...}} — each
non-empty value becomes a (entity_name, fact_label, value) triple
with no temporal bounds and confidence 1.0.

Returns the number of triples written.

#### `stats`

```python
def stats(self, allow_slow: bool = False) -> dict
```

Return aggregate counts mirroring the SQLite KG's ``stats()`` shape.

Result keys match ``mempalace/knowledge_graph.py::KnowledgeGraph.stats``
so callers (``tool_kg_stats``, palace-daemon's ``/graph`` panel) get
the same envelope regardless of backend:

- ``entities`` — total Entity nodes
- ``triples`` — total RELATION edges (active + expired)
- ``current_facts`` — RELATIONs with ``valid_to IS NULL`` (still active)
- ``expired_facts`` — triples − current_facts
- ``relationship_types`` — sorted distinct ``relation_type`` values

Runs ``_stats_fast`` (SQL against the AGE backing label tables —
sub-ms on ≥1M edges because Postgres serves plain ``count(*)``
straight off the visibility map without unwrapping every value
through agtype). A label that has not been created yet counts 0.

It never walks the graph unless ``allow_slow`` (#513): a full walk
took 10-20 s on ~1.6M RELATION edges, ran under ``self._lock``, and
under mine load stats() calls queued behind it for hours. When a
field's backing-table query fails, that field is ``None`` and
``reason`` says which and why (``expired_facts`` is ``None`` with
``current_facts``); when the counts themselves fail, every field is
``None``. A dead connection is reconnected once and otherwise
raised, so ``tool_kg_stats`` still answers ``backend_unavailable``.
``allow_slow=True`` restores the Cypher fallbacks, for offline tools.

Implemented to close techempower-org/mempalace#96 (envelope
shape) and #266 (performance — replaces the ~9s slow path with
sub-100ms).

## Functions

### `kg_statement_timeout_ms`

```python
def kg_statement_timeout_ms() -> int
```

The request-path KG statement limit in ms: the env override, else 5000; 0 means no limit.

### `dsn_with_statement_timeout`

```python
def dsn_with_statement_timeout(dsn: str, timeout_ms: int) -> str
```

``dsn`` whose connections cancel any statement running longer than ``timeout_ms`` (0: ``dsn`` unchanged).

The setting is appended to any ``options`` the DSN already carries, so a
``search_path`` or other ``-c`` setting there survives; Postgres applies
``-c`` settings in order, so this limit wins over an earlier
``statement_timeout`` in the same options. Without the driver installed the
DSN is returned unchanged: the KG cannot connect without it anyway.
