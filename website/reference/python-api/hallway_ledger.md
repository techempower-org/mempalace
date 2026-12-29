# `mempalace.hallway_ledger`

Source: [`mempalace/hallway_ledger.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/hallway_ledger.py)

Incremental hallways on postgres: a delta table, a pair ledger, a drain.

Design: ``docs/designs/incremental-hallways.md``.

The full recompute (``hallways.compute_hallways_for_wing``) reads every
drawer of a wing on every mine. Here a statement trigger per event on the
drawer table records each change of a drawer that holds ``entities`` into
``&lt;drawer table>_hallway_delta``, in the writer's own transaction. A drain
applies one wing's deltas to a ledger of every pair's count (count 1
included, since the hallway table stores only pairs at ``min_count`` and
above) and of the wing's spellings, then updates only the hallway rows whose
pairs changed. It reads no drawer row.

The spelling map is wing-wide: a new spelling can change how *other*
drawers' spellings map. The drain recomputes the map for the basename keys
its deltas touch, before and after; if any spelling present both times maps
differently, the drain rebuilds the wing instead (counted, never silent).

A rebuild reads the wing's drawers by SQL in one REPEATABLE READ transaction
with the rewrite of the ledger and the hallway rows, and deletes the deltas
visible in that snapshot: a write that commits later keeps its delta for the
next drain. ``verify`` is a rebuild that first reports how far the ledger
had drifted from the full recompute.

Only the drain and the rebuild delete delta rows or write the ledger, and
both hold a session advisory lock on the wing.

``python -m mempalace.hallway_ledger install|uninstall|verify|status``.

## Functions

### `install`

```python
def install(conn, drawer_table: str) -> None
```

Create the ledger tables, the delta table and the three triggers. Idempotent.

Never drops anything. ``CREATE OR REPLACE TRIGGER`` (postgres 14+) makes
a re-install pick up a changed function without a gap in capture.

### `uninstall`

```python
def uninstall(conn, drawer_table: str) -> None
```

Drop the triggers and their function; forget which wings were seeded.

Writes made while the triggers are gone are not captured, so a later
install must seed every wing again: the wing stamps go too. The ledger
and delta tables stay, for whoever drops them deliberately.

### `is_installed`

```python
def is_installed(conn, drawer_table: str) -> bool
```

All three triggers are on the drawer table and the ledger tables exist.

### `rebuild_wing`

```python
def rebuild_wing(conn, drawer_table, wing, min_count, *, reason = 'rebuild', verify = False) -> dict
```

Recompute the wing in full and rewrite its ledger and hallway rows.

One REPEATABLE READ transaction: the drawers read, the ledger written,
the hallway rows replaced, and the deltas *visible in that snapshot*
deleted. A drawer write committing after the snapshot keeps its delta,
which the next drain applies on top of this rebuild.

### `verify_wing`

```python
def verify_wing(conn, drawer_table, wing, min_count) -> dict
```

Report the ledger's drift from the full recompute, then rebuild the wing.

### `refresh_wing`

```python
def refresh_wing(conn, drawer_table, wing, min_count) -> dict
```

Bring one wing's hallways up to date: drain its deltas, or rebuild it.

Returns ``&#123;"mode": "incremental"|"rebuild", "reason": …, "hallways": n}``.
``hallways`` is the number of hallway rows written or removed.

### `connect`

```python
def connect(dsn: str)
```

### `main`

```python
def main(argv: Optional[list] = None) -> int
```
