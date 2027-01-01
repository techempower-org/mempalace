"""One Drawer vertex per drawer id again: the repair behind ``mempalace kg dedup``.

AGE's ``MERGE (d:Drawer {id: X})`` reads and then creates, so two writers of one
id can each create a vertex while the ``drawer_id_unique`` index is missing. KG
setup cannot build that index over duplicates, so one duplicate used to keep it
off for good. :func:`dedup_drawers` removes the extra vertices and builds it.

* **Which copy stays:** the earliest one (the lowest graphid: AGE takes them from
  a sequence).
* **No edge is lost.** An edge of a later copy moves to the kept vertex, unless
  the kept vertex already has the same one (same label, same other end, same
  properties). Parallel edges the kept vertex already had are not touched.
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
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from .kg_delete_queue import GRAPH, TOMBSTONES, _long_statements

_LOCK_TRY = "500ms"
_RETRY_SLEEP_S = 0.5
# SQLSTATEs of a lock that could not be had: lock_not_available, deadlock_detected.
_BUSY = frozenset({"55P03", "40P01"})
_ID = "((d.properties::text)::jsonb->>'id')"


class DedupBusy(RuntimeError):
    """Writers kept the graph's tables for the whole wait; nothing was changed."""


def _sql(graph: str) -> Dict[str, str]:
    drawer, edge = f'"{graph}"."Drawer"', f'"{graph}"._ag_label_edge'
    # The work tables are analyzed and indexed, and everything is reached by a join on them. A list of ids
    # (``= ANY(ARRAY(SELECT ...))``) is compared one by one when Postgres picks a scan: with 4,000 copies and 1.2 M
    # edges that did not finish in 90 s, against 10 s for the whole run with the joins.
    copies = (
        "CREATE TEMP TABLE dedup_copies ON COMMIT DROP AS SELECT * FROM ("
        f"SELECT d.id AS vid, {_ID} AS did, first_value(d.id) OVER (PARTITION BY {_ID} ORDER BY d.id) AS keeper,"
        " count(*) OVER p AS n,"
        " min(d.properties::text) OVER p IS DISTINCT FROM max(d.properties::text) OVER p AS differs"
        f" FROM {drawer} d WHERE {_ID} IS NOT NULL WINDOW p AS (PARTITION BY {_ID})) c WHERE n > 1"
    )
    # Every edge at any copy, where its ends go, and its place among the edges it would then equal: the kept
    # vertex's own edges come first, so a moved edge is dropped only when an equal one stays.
    touched = " UNION ".join(
        "SELECT x.tableoid AS label, x.id, x.start_id, x.end_id, x.properties::text AS props"
        f" FROM dedup_copies c JOIN {edge} x ON x.{end} = c.vid WHERE NOT c.differs"
        for end in ("start_id", "end_id")
    )
    edges = (
        "CREATE TEMP TABLE dedup_edges ON COMMIT DROP AS SELECT q.*, row_number() OVER"
        " (PARTITION BY label, new_start, new_end, props ORDER BY moved, id) AS place FROM ("
        " SELECT x.*, coalesce(s.keeper, x.start_id) AS new_start, coalesce(e.keeper, x.end_id) AS new_end,"
        " (coalesce(s.vid <> s.keeper, false) OR coalesce(e.vid <> e.keeper, false)) AS moved"
        f" FROM ({touched}) x"
        " LEFT JOIN dedup_copies s ON s.vid = x.start_id AND NOT s.differs"
        " LEFT JOIN dedup_copies e ON e.vid = x.end_id AND NOT e.differs) q"
    )
    # An edge table has no index on its id, only on its ends: name both ends, so that an index on either serves.
    same_edge = "x.id = p.id AND x.start_id = p.start_id AND x.end_id = p.end_id AND p.moved"
    return {
        "lock_edges": f"LOCK TABLE {edge} IN SHARE ROW EXCLUSIVE MODE",
        "lock_drawers": f"LOCK TABLE {drawer} IN SHARE ROW EXCLUSIVE MODE",
        "copies": copies,
        "copies_index": "CREATE INDEX ON dedup_copies (vid)",
        "copies_stats": "ANALYZE dedup_copies",
        "edges": edges,
        "edges_index": "CREATE INDEX ON dedup_edges (id)",
        "edges_stats": "ANALYZE dedup_edges",
        "counts": "SELECT (SELECT count(DISTINCT did) FROM dedup_copies WHERE NOT differs),"
        " (SELECT count(*) FROM dedup_copies WHERE NOT differs AND vid <> keeper),"
        " (SELECT count(*) FROM dedup_edges WHERE moved AND place = 1),"
        " (SELECT count(*) FROM dedup_edges WHERE moved AND place > 1),"
        " (SELECT coalesce(array_agg(DISTINCT did), '{}') FROM dedup_copies WHERE differs)",
        "drop": f"DELETE FROM {edge} x USING dedup_edges p WHERE {same_edge} AND p.place > 1",
        "move": f"UPDATE {edge} x SET start_id = p.new_start, end_id = p.new_end FROM dedup_edges p"
        f" WHERE {same_edge} AND p.place = 1",
        "remove": f"WITH gone AS (DELETE FROM {drawer} d USING dedup_copies c"
        " WHERE d.id = c.vid AND NOT c.differs AND c.vid <> c.keeper RETURNING d.id)"
        f' INSERT INTO "{graph}".{TOMBSTONES} (id) SELECT id FROM gone ON CONFLICT (id) DO NOTHING',
        "index": f"CREATE UNIQUE INDEX drawer_id_unique ON {drawer} (((properties::text)::jsonb->>'id'))",
    }


_COUNT = ("copies", "copies_index", "copies_stats", "edges", "edges_index", "edges_stats", "counts")


def _session(cur) -> None:
    cur.execute("LOAD 'age'")
    cur.execute('SET search_path = ag_catalog, "$user", public')


def _index_state(cur, graph: str) -> str:
    """``present``, ``missing``, or ``invalid`` (a concurrent build that failed half-way)."""
    cur.execute(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
        (f'"{graph}".drawer_id_unique',),
    )
    row = cur.fetchone()
    return "missing" if row is None else "present" if row[0] else "invalid"


def _lock(conn, cur, sql: Dict[str, str], wait_s: float) -> None:
    """Both table locks, in one fresh transaction, or :class:`DedupBusy` after ``wait_s``."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            _session(cur)
            cur.execute(f"SET LOCAL lock_timeout = '{_LOCK_TRY}'")
            cur.execute(sql["lock_edges"])
            cur.execute(sql["lock_drawers"])
            return
        except Exception as exc:  # noqa: BLE001 - only a lock that was not free is retried
            conn.rollback()
            if getattr(exc, "sqlstate", None) not in _BUSY:
                raise
            if time.monotonic() >= deadline:
                raise DedupBusy(
                    f"the graph's tables stayed busy for {wait_s:g} s; nothing was changed"
                ) from exc
        time.sleep(_RETRY_SLEEP_S)


def dedup_drawers(
    dsn: str,
    *,
    apply: bool = False,
    wait_s: float = 60.0,
    graph: str = GRAPH,
    connect: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Count (or, with ``apply``, merge) Drawer vertices that share an id, then build the unique index.

    Returns ``{"state": "no graph"}`` when the graph has no Drawer table; nothing is ever created in that case.
    Otherwise ``state`` is ``"ok"`` and:

    - ``applied``: whether anything could have been changed (``False`` for a dry run)
    - ``ids``, ``vertices``: duplicated ids, and the extra vertices beyond the one kept for each
    - ``edges_moved``, ``edges_dropped``: edges of the extra vertices that move to the kept one, and those it
      already has
    - ``conflicts``: ids whose copies have different properties, left alone
    - ``index``: ``present``, ``missing`` (dry run), ``built``, ``blocked`` by the conflicts, or ``invalid``: an
      index of that name exists but a concurrent build of it failed; drop it, then run this again

    Raises :class:`DedupBusy` when writers hold the tables for ``wait_s`` seconds.
    """
    if connect is None:
        from .knowledge_graph_age import _load_psycopg2

        connect = _load_psycopg2().connect
    sql = _sql(graph)
    conn = connect(_long_statements(dsn))
    try:
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f'"{graph}"."Drawer"',))
            found = cur.fetchone()[0]
            index = _index_state(cur, graph)
            conn.rollback()
            if not found:
                return {"state": "no graph"}
            if index == "present":  # it allows no duplicate: nothing to scan or to lock
                return _report(apply, (0, 0, 0, 0, []), index)
            if apply:
                _lock(conn, cur, sql, wait_s)
            else:
                _session(cur)
            index = _index_state(cur, graph)
            for step in _COUNT:
                cur.execute(sql[step])
            ids, vertices, moved, dropped, conflicts = cur.fetchone()
            if apply and vertices:
                _ensure_tombstones(cur, graph)
                cur.execute(sql["drop"])
                cur.execute(sql["move"])
                cur.execute(sql["remove"])
            if apply and index == "missing":
                index = "blocked" if conflicts else "built"
                if not conflicts:
                    cur.execute(sql["index"])
        conn.commit() if apply else conn.rollback()
    finally:
        conn.close()
    return _report(apply, (ids, vertices, moved, dropped, conflicts), index)


def _report(apply: bool, counts, index: str) -> Dict[str, Any]:
    ids, vertices, moved, dropped, conflicts = counts
    return {
        "state": "ok",
        "applied": apply,
        "ids": ids,
        "vertices": vertices,
        "edges_moved": moved,
        "edges_dropped": dropped,
        "conflicts": sorted(conflicts),
        "index": index,
    }


def _ensure_tombstones(cur, graph: str) -> None:
    """The removed vertices are recorded as ``delete_drawers`` records them: a writer running from a cached plan
    can still attach an edge to one, and ``collect_dangling_edges`` finds such edges through this table."""
    from .knowledge_graph_age import KnowledgeGraphAGE

    KnowledgeGraphAGE.create_tombstones(cur, graph)
