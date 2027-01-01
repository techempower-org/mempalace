# `mempalace.kg_dedup`

Source: [`mempalace/kg_dedup.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/kg_dedup.py)

One Drawer vertex per drawer id again: the repair behind ``mempalace kg dedup``.

AGE's ``MERGE (d:Drawer &#123;id: X})`` reads and then creates, so two writers of one
id can each create a vertex while the ``drawer_id_unique`` index is missing. KG
setup cannot build that index over duplicates, so one duplicate used to keep it
off for good. :func:`dedup_drawers` removes the extra vertices and builds it.

* **Which copy stays:** the earliest one (the lowest graphid: AGE takes them from
  a sequence).
* **No edge is lost.** An edge of a later copy moves to the kept vertex, unless
  the kept vertex already has the same one (same label, same other end, same
  properties). Parallel edges the kept vertex already had are not touched; equal parallel edges that only
  later copies have end up as one.
* **Copies that differ** in any property are not merged: which one is right is not
  this tool's call. They are named, and the index stays off until they agree.
* **All or nothing.** Everything, the index build included, is one transaction. It
  holds the edge tables and the Drawer table against writers; readers go on.
* **Lock waits are short and repeated.** Writers take the two tables in either
  order, so a long wait while holding one could deadlock with a writer, and
  Postgres might then abort the writer. Each attempt gives up before the
  server's deadlock check (1 s by default) and lets go of everything.

A dry run (the default) runs the same counting, writes only its own temporary
tables, rolls back, and takes no lock a writer could wait for.

## Classes

### `class DedupBusy(RuntimeError)`

Writers kept the graph's tables for the whole wait; nothing was changed.

## Functions

### `dedup_drawers`

```python
def dedup_drawers(dsn: str, *, apply: bool = False, wait_s: float = 60.0, graph: str = GRAPH, connect: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]
```

Count (or, with ``apply``, merge) Drawer vertices that share an id, then build the unique index.

Returns ``&#123;"state": "no graph"}`` when the graph has no Drawer table; nothing is ever created in that case.
Otherwise ``state`` is ``"ok"`` and:

- ``applied``: whether anything could have been changed (``False`` for a dry run)
- ``ids``, ``vertices``: duplicated ids, and the extra vertices beyond the one kept for each
- ``edges_moved``, ``edges_dropped``: edges of the extra vertices that move to the kept one, and those it
  already has
- ``conflicts``: ids whose copies have different properties, left alone
- ``index``: ``present``, ``missing`` (dry run), ``built``, ``blocked`` by the conflicts, or ``invalid``: an
  index of that name exists but a concurrent build of it failed; drop it, then run this again

Raises :class:`DedupBusy` when writers hold the tables for ``wait_s`` seconds.
