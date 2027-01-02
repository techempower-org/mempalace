# `mempalace.hallway_store`

Source: [`mempalace/hallway_store.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/hallway_store.py)

Hallway persistence — JSON file (default) or a postgres table (opt-in).

Why this module exists, measured on the production palace host 2026-09-10:

``hallways.json`` is growing fast enough that any single figure is stale on
arrival: **479 MB** (early evening) → **1,041,537,215 B / ~797K records /
21 wings** (20:03) → **1,142,562,893 B / 1,903,306 records / 50 wings**
(measured read-only at 23:0x the same night). No duplication — record count,
distinct ids and distinct (wing, sorted-pair) tuples all agree exactly, so
the growth is new wings plus the N(N-1)/2 pair combinatorics, not a writer
bug. Every hallway operation loads and JSON-parses the whole thing:

- ``list_hallways(wing=...)`` filters in Python *after* the full load, so the
  ``wing`` argument does not reduce the work at all. The daemon cannot
  fast-intercept it (palace-daemon#255): it runs under a 2 GB cgroup cap
  already sitting at 98.4%, and parsing a 1 GB JSON array materializes
  several GB of dicts.
- ``compute_hallways_for_wing`` loads it too, just to preserve four dynamics
  fields, and ``_compute_entity_tunnels_for_wing`` loads it a second time via
  ``list_hallways`` — so two parsed copies of the corpus are live at once,
  which is where the 1.6-4.1 GB RSS on a mine subprocess comes from.
- ``_save_hallways`` rewrites all 1.04 GB per mine that produces a hallway —
  O(total) per write, when the change is a handful of rows.

Sizing this honestly, because the issue's own numbers invite an overstatement:
measured at production scale (900K records / 396 MB synthetic) json.load is
3.1 s and json.dump 8.4 s, so the two-loads-plus-one-save per mine is
**~37 s of JSON I/O**, not the 29 minutes #442's comment reports for the
post-mine block. That 29 minutes is ``create_tunnel`` doing a full
``_load_tunnels`` + atomic ``_save_tunnels`` per call from inside a loop
(``palace_graph.py`` :840/:861, called at :1145 and :1278) — O(n^2) in the
tunnel count, against a *tunnels.json* that is only 837 KB at 2000 tunnels.
The sweep's open file was ``tunnels.json.tmp``, which says so directly.
Measured by the #474 lane, mechanism confirmed here. Moving hallways to
postgres removes the ~37 s and the RSS and unblocks the daemon's
fast-intercept; it does **not** fix the 29-minute mine.

The postgres store makes each of those proportional to the *wing* rather
than to the whole palace: an indexed ``WHERE wing = %s``, a wing-scoped
dynamics read, and a delete+insert of one wing.

**JSON remains the default.** The flag is ``hallway_backend`` (config.json)
or ``MEMPALACE_HALLWAY_BACKEND`` (env), and the production cutover is a
separate, deliberate step run after the migration is verified against real
data. Nothing here changes behaviour until someone opts in. That also keeps
the local-first promise intact: a chroma/sqlite install never needs postgres.

Connections are opened per operation rather than cached. Hallway reads and
writes are infrequent (a list call, one replace per wing per mine), so the
per-call connect is cheap — and it makes this store immune by construction
to the stale-cached-connection failure that #385 had to add a retry seam
for. The one high-volume caller, the migration script, passes its own
connection in and holds it open.

## Classes

### `class JsonHallwayStore`

The historical store: one JSON file, streamed record by record.

Kept as the default and as the fallback for non-postgres installs. Calls
back into ``hallways`` at call time rather than importing its helpers at
module scope, so the existing tests that monkeypatch
``hallways._get_hallway_file`` keep working unchanged.

Every method streams (#551). Reads hold only what they return. Writes
pass the other wings' records straight from the old file to the temp
file. Peak memory therefore tracks one wing's records, not the palace.
The old ``json.load`` of the whole file reached more than 8 GB at
2.6M records and got the daemon's mine subprocess memcg-killed. The
file is still rewritten in full on every write. Only the postgres
store makes writes O(wing) in I/O as well.

#### `__init__`

```python
def __init__(self, config = None, io = None)
```

#### `ensure_schema`

```python
def ensure_schema(self) -> None
```

#### `iter`

```python
def iter(self)
```

Stream every record. A truncated file ends the stream with a warning.

#### `list`

```python
def list(self, wing: Optional[str] = None, limit = None, offset = None) -> list[dict]
```

#### `count`

```python
def count(self, wing: Optional[str] = None) -> int
```

#### `dynamics_for_wing`

```python
def dynamics_for_wing(self, wing: str) -> dict
```

#### `replace_wing`

```python
def replace_wing(self, wing: str, records: list[dict]) -> None
```

#### `delete`

```python
def delete(self, hallway_id: str) -> bool
```

### `class PostgresHallwayStore`

Hallways in a postgres table: wing-scoped reads, wing-scoped writes.

#### `__init__`

```python
def __init__(self, dsn: str)
```

#### `ensure_schema`

```python
def ensure_schema(self, conn = None) -> None
```

Create the table and indexes if absent. Never drops, never rewrites.

#### `list`

```python
def list(self, wing: Optional[str] = None, limit = None, offset = None, conn = None) -> list[dict]
```

#### `iter`

```python
def iter(self, batch_size: int = 2000)
```

Stream every record through a server-side cursor (#551, #553).

``iter_hallways`` needs one pass over all wings, for the entity-tunnel
step of a derived-graph rebuild. Before, it fell back to ``list()``,
which sorts every row by count and fetches them all at once. On the
palace host that is 2.6M rows. It hit the statement timeout, so every
entity-tunnel rebuild failed, and without the timeout it would hold the
whole table in memory (the #551 cliff again). A named cursor keeps
``batch_size`` rows in the client. Each FETCH is a short statement,
and one cursor reads one snapshot, so every row comes back exactly once.
That is the guarantee separate OFFSET pages lack (#553). No ORDER BY:
the single caller aggregates, so order is irrelevant and the sort is
pure cost.

#### `count`

```python
def count(self, wing: Optional[str] = None, conn = None) -> int
```

#### `dynamics_for_wing`

```python
def dynamics_for_wing(self, wing: str, conn = None) -> dict
```

The four accumulated fields for one wing, keyed by sorted entity pair.

Keyed the same way ``_hallway_id`` hashes — sorted — so a record
stored with the pair in the other order still matches and keeps its
accumulated weights instead of silently resetting them on recompute.

#### `upsert_many`

```python
def upsert_many(self, records, conn = None) -> int
```

#### `replace_wing`

```python
def replace_wing(self, wing: str, records: list[dict], conn = None, batch_size: int = 2000) -> dict
```

Make one wing's rows equal ``records`` in ONE transaction, writing only what changed.

The recompute after a mine used to DELETE the wing and re-INSERT every pair, so an
unchanged wing of 300K pairs rewrote 300K rows on every mine. Now the wing's stored rows
are read, compared with ``records`` column by column
(with the stored ``created_at`` kept), and only the difference is written:

- a pair that is new is inserted;
- a pair whose columns changed is updated and keeps its stored ``created_at``;
- a pair that no longer appears is deleted;
- an identical pair is not written at all, so an identical recompute writes 0 rows.

Still one transaction, so a wing is never observed half-written. A transaction-scoped
advisory lock on the wing serializes two recomputes of the same wing (writers that take
that lock; this method always does). An empty ``records`` still clears the wing: a wing
whose pairs all fell below ``min_count`` must end up with no rows.

Other wings are not written, and this is checked rather than assumed: a record whose
``wing`` is not ``wing`` raises ``ValueError`` before any statement is sent, and an id
already stored in another wing raises ``ValueError`` instead of moving that row into this
wing (the store's own transaction is then rolled back). The read is wing-filtered and the
deletes go by ids from that read.

A caller's ``conn`` must be inside a transaction (autocommit off). In autocommit each
statement would commit alone, so the lock would end with its own statement and a failure
part-way would leave the wing half-written; such a connection raises ``ValueError``
before any statement is sent, even inside an explicit ``conn.transaction()`` block. The
caller's transaction governs: the caller commits, and
after an exception the caller rolls back; the lock is held until then. Run it at READ
COMMITTED (postgres's default): at REPEATABLE READ or SERIALIZABLE, a snapshot the caller
took before this call can read the wing as it was before another recompute committed.

Two differences from a DELETE and re-INSERT of the same records, both intended: a pair
already stored keeps its stored ``created_at`` (the record's is not written), and a stored
NULL in ``rooms``, ``dynamics`` or ``extra`` compares equal to an empty list or object, so
that row stays NULL there instead of being rewritten with the empty value.

Memory: when the store opens the connection, the stored rows stream through a server-side
cursor ``batch_size`` rows at a time, so the client holds the new records plus the
difference, never the wing's stored rows. On a caller's connection the read is a plain
cursor (the caller's transaction mode may not allow a named one), so the driver may
buffer the wing's stored rows and ``batch_size`` is not used.

Writes go ``batch_size`` rows to a statement (fewer when that would pass postgres's
65,535 parameters), so a wing's first recompute of 20,000 pairs is a few statements, not
20,000. On the store's own connection the pairs this wing does not hold go in as plain
multi-row INSERTs, with no primary-key lookup per row; if one meets a key already stored
(another wing's, or one written since the read), the whole transaction is rolled back
and run again with the same-wing upsert for every write. On a caller's connection every
write is that upsert from the start, since a collision would abort the caller's
transaction. Either way the result is what one upsert per pair left.

Returns ``&#123;"inserted", "updated", "deleted", "unchanged"}`` counts: what this call wrote,
and the pairs it found equal. An unchanged row is not locked, so an ``upsert`` or
``delete`` that does not take the wing's lock can still change it before the commit.
``deleted`` counts the pairs the read found gone; one that another wing took before the
DELETE stays in that wing and is still counted.

#### `delete`

```python
def delete(self, hallway_id: str, conn = None) -> bool
```

## Functions

### `get_hallway_store`

```python
def get_hallway_store(config = None, io = None)
```

Return the configured hallway store. JSON unless postgres is opted into.

A postgres selection with no DSN falls back to JSON with a warning rather
than raising: a misconfigured flag must not take down a mine, and silently
returning an empty store would look like "this wing has no hallways",
which is worse than slow.
