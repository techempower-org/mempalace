"""
palace_graph.py — Graph traversal layer for MemPalace
======================================================

Builds a navigable graph from the palace structure:
  - Nodes = rooms (named ideas)
  - Edges = shared rooms across wings (tunnels)
  - Edge types = halls (the corridors)

Enables queries like:
  "Start at chromadb-setup in wing_code, walk to wing_myproject"
  "Find all rooms connected to riley-college-apps"
  "What topics bridge wing_hardware and wing_myproject?"

No external graph DB needed — built from ChromaDB metadata.
"""

# PEP 604 (``str | None``) needs 3.10+ at runtime; the project still
# supports 3.9, so defer annotation evaluation to keep the union syntax
# working on the older interpreter.
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import MempalaceConfig, normalize_wing_name, warn_sidecar_outside_palace
from .dynamics import initialize_dynamics_fields, potentiate
from .palace import get_collection as _get_palace_collection
from .palace import mine_lock
from .backends.base import BaseCollection

logger = logging.getLogger("mempalace_graph")


def _normalize_wing(wing: str | None) -> str | None:
    """Normalize a wing name for consistent lookup.

    ``init`` stores wing names with hyphens and spaces replaced by underscores
    (e.g. ``mempalace_public``).  Callers that pass the raw directory name
    (``mempalace-public``) would silently miss.  This helper aligns the lookup
    key with the stored metadata.

    Non-string inputs (from corrupt or hand-edited ``tunnels.json``) return
    ``None`` rather than raising, so a single malformed record cannot break
    the read-path filters that iterate the whole file.
    """
    if not isinstance(wing, str):
        return None
    wing = wing.strip()
    if not wing:
        return None
    return normalize_wing_name(wing)


# Module-level graph cache with TTL and write-invalidation.
# Warm cache serves build_graph() in O(1); invalidate_graph_cache() clears on writes.
_graph_cache_lock = threading.Lock()
_graph_cache_nodes = None
_graph_cache_edges = None
_graph_cache_time = 0.0
_GRAPH_CACHE_TTL = 60.0  # seconds — graph changes less often than metadata

# Postgres builds run one at a time. Measured on familiar 2026-10-20: up to 8
# graph_stats calls in flight (every SessionStart hook calls status), each
# running its own aggregate, and every mine write empties the cache above.
# Callers that queue behind a build read its result instead of repeating it.
_graph_build_lock = threading.Lock()
# The last graph a build produced. invalidate_graph_cache() keeps it: it is
# what a caller gets when the postgres aggregate fails, instead of a row walk.
_graph_last_good = None
# After a failed aggregate, callers within this many seconds get the last good
# graph (or the error) without retrying, so a timeout under load is not
# re-run by every waiter in turn.
_graph_pg_failed_at = 0.0
_GRAPH_PG_RETRY_AFTER = 30.0
# On postgres a graph a build produced serves for this long even after a write
# empties the cache above. Every mine write invalidates, so without it the
# aggregate re-ran on nearly every graph_stats call (about 85 an hour on
# familiar, 2026-10-20) and timed out under load. A new room shows up at most
# this late. Hourly since 2026-11-18: each background rebuild reads the whole
# drawers table (2.8 GB heap on familiar), and at 15 min that was ~3-4 MB/s of
# steady reads on a disk already stalling interactive work.
_graph_last_good_at = 0.0
_GRAPH_PG_SERVE_RECENT_S = 3600.0
# Once a graph exists, a rebuild never runs in a caller: it runs in ONE background
# thread with its own statement timeout, and callers get the last good graph at
# once. Measured on familiar 2026-11-18: the aggregate took 100 s (1.46M drawers,
# a 750 MB on-disk sort) against the role's 30 s statement_timeout, so every
# synchronous rebuild timed out (55 timeouts in 7 h, 100 s of I/O each) and the
# graph never refreshed. Only a caller with no graph at all still waits.
_GRAPH_PG_BACKGROUND_TIMEOUT_S = 300.0
# After a failed background rebuild, the next one waits this long.
_GRAPH_PG_BACKGROUND_RETRY_S = 600.0
_graph_refreshing = False
_graph_refresh_thread = None  # the running (or last) rebuild thread; tests join it
# (thread, ("ok", graph) | ("none", None) | ("err", text)): the last finished rebuild's outcome,
# read by a caller that had no graph and waited on that very thread.
_graph_bg_outcome = (None, None)
_graph_pg_last_error = ""
# How long a caller with no graph at all waits for the first (background) build.
_GRAPH_PG_COLD_WAIT_S = 25.0


class GraphUnavailableError(RuntimeError):
    """The postgres graph aggregate failed and no earlier graph exists."""


def sqlite_grouped_counts_reader(config=None):
    """Return the backend's grouped-counts function, or ``None``.

    ``None`` means the sqlite path cannot serve this palace and the caller
    should use the collection — which is also how a missing or unreadable
    palace keeps reporting a real diagnostic instead of an empty graph.

    The backend is resolved from *configuration*, not by sniffing the palace
    directory for db files: a directory holding artifacts for two backends is
    a ``BackendMismatchError`` on every normal path, and sniffing would quietly
    pick one instead of surfacing that.
    """
    config = config or MempalaceConfig()
    if not config.palace_path:
        return None
    try:
        from .palace import resolve_backend_name

        backend = resolve_backend_name(
            config.palace_path, explicit=os.environ.get("MEMPALACE_BACKEND_EXPLICIT")
        )
        if backend == "chroma":
            from .backends.chroma import sqlite_room_wing_hall_counts

            db_name = "chroma.sqlite3"
        elif backend in {"sqlite_exact", "rust_exact"}:
            from .backends.sqlite_exact import _DB_FILENAME as db_name
            from .backends.sqlite_exact import sqlite_room_wing_hall_counts
        else:
            return None
        if not os.path.isfile(os.path.join(config.palace_path, db_name)):
            return None
        return sqlite_room_wing_hall_counts
    except Exception:
        logger.debug("backend resolution for the sqlite graph path failed", exc_info=True)
    return None


def _try_sqlite_nodes_edges(config=None):
    """Build graph nodes/edges from backend sqlite metadata, no HNSW.

    Returns ``(nodes, edges)`` or ``None`` when the palace is not a sqlite
    backend we know how to read, so the caller falls back to client paging.
    """
    config = config or MempalaceConfig()
    reader = sqlite_grouped_counts_reader(config)
    if reader is None:
        return None
    try:
        rows = reader(config.palace_path, config.collection_name)
    except Exception:
        logger.debug("sqlite graph path failed; falling back to client paging", exc_info=True)
        return None
    if rows is None:
        return None
    return _nodes_edges_from_grouped_rows(rows)


def _nodes_edges_from_grouped_rows(rows):
    """Mirror ``build_graph``'s per-drawer filter from grouped rows.

    Rows are ``(room, wing, hall, n)`` with an optional fifth ``last_date``
    column — backends that cannot supply a date still work, they just leave
    ``dates`` empty as the client path does for undated drawers.
    """
    room_data = defaultdict(lambda: {"wings": set(), "halls": set(), "count": 0, "dates": set()})
    for row in rows:
        room, wing, hall, n = row[0], row[1], row[2], row[3]
        last_date = row[4] if len(row) > 4 else ""
        if not room or not wing:
            continue
        node = room_data[str(room)]
        node["wings"].add(str(wing))
        if hall:
            node["halls"].add(str(hall))
        if last_date:
            node["dates"].add(str(last_date))
        node["count"] += int(n)
    edges = []
    nodes = {}
    for room, data in room_data.items():
        wings = sorted(data["wings"])
        halls = sorted(data["halls"])
        nodes[room] = {
            "wings": wings,
            "halls": halls,
            "count": data["count"],
            "dates": sorted(data["dates"])[-5:] if data["dates"] else [],
        }
        if len(wings) >= 2:
            for i, wa in enumerate(wings):
                for wb in wings[i + 1 :]:
                    for hall in halls:
                        edges.append(
                            {
                                "room": room,
                                "wing_a": wa,
                                "wing_b": wb,
                                "hall": hall,
                                "count": data["count"],
                            }
                        )
    return nodes, edges


def invalidate_graph_cache():
    """Clear the graph cache. Called from mcp_server.py on writes."""
    global _graph_cache_nodes, _graph_cache_edges, _graph_cache_time
    with _graph_cache_lock:
        _graph_cache_nodes = None
        _graph_cache_edges = None
        _graph_cache_time = 0.0


def _last_good_or_raise(reason):
    if _graph_last_good is not None:
        logger.warning(
            "palace_graph: postgres aggregate failed (%s); serving the last good graph.", reason
        )
        return _graph_last_good
    raise GraphUnavailableError(f"postgres graph aggregate failed: {reason}")


def _build_graph_postgres_once(col, config=None):
    """Run the postgres aggregate behind ``_graph_build_lock``.

    Returns ``(nodes, edges)``, or ``None`` when the fast path is unavailable
    (the caller then walks). A failed aggregate returns the last good graph,
    or raises :class:`GraphUnavailableError` when there is none.
    """
    global _graph_cache_nodes, _graph_cache_edges, _graph_cache_time
    global _graph_last_good, _graph_last_good_at, _graph_pg_failed_at
    with _graph_build_lock:
        # A build that finished while this caller waited is the answer.
        with _graph_cache_lock:
            if (
                _graph_cache_nodes is not None
                and (time.time() - _graph_cache_time) < _GRAPH_CACHE_TTL
            ):
                return _graph_cache_nodes, _graph_cache_edges
        if _graph_last_good is not None:
            # A graph exists: never make a caller wait on (or time out in) a rebuild.
            if time.time() - _graph_last_good_at >= _GRAPH_PG_SERVE_RECENT_S:
                _start_background_rebuild(col, config)
            return _graph_last_good
        if time.time() - _graph_pg_failed_at < _GRAPH_PG_RETRY_AFTER:
            return _last_good_or_raise(
                "failed less than %ds ago (%s)" % (_GRAPH_PG_RETRY_AFTER, _graph_pg_last_error)
            )
        # No graph yet (a daemon restart): the first build runs in the background too, with
        # its own statement timeout, since under load it does not fit the role's 30 s
        # (familiar 2026-11-18: three graph_stats errors in the first 5 min after a restart).
        # This caller waits for it at most _GRAPH_PG_COLD_WAIT_S; concurrent callers share it.
        thread = _start_background_rebuild(col, config, min_gap_s=_GRAPH_PG_RETRY_AFTER)
    if thread is not None:
        thread.join(_GRAPH_PG_COLD_WAIT_S)
    with _graph_cache_lock:
        outcome_thread, outcome = _graph_bg_outcome
    if thread is None or thread.is_alive() or outcome_thread is not thread:
        if _graph_last_good is not None:
            return _graph_last_good
        if thread is None:
            raise GraphUnavailableError("the room graph build could not start; retry shortly")
        raise GraphUnavailableError(
            "the room graph is being built in the background (first build after a start); "
            "retry in a minute"
        )
    kind, value = outcome
    if kind == "ok":
        return value
    if kind == "none":
        return None  # the fast path is unavailable here: the caller walks
    return _last_good_or_raise(value)


def _store_graph(result) -> None:
    """Cache a graph an aggregate produced and keep it as the last good one (an empty one is not kept)."""
    global _graph_cache_nodes, _graph_cache_edges, _graph_cache_time
    global _graph_last_good, _graph_last_good_at
    nodes, edges = result
    if not nodes:
        return
    with _graph_cache_lock:
        _graph_cache_nodes = nodes
        _graph_cache_edges = edges
        _graph_cache_time = time.time()
        _graph_last_good = (nodes, edges)
        _graph_last_good_at = time.time()


def _start_background_rebuild(col, config=None, min_gap_s=None):
    """Start ONE background rebuild unless one is running or the last one failed within
    ``min_gap_s`` (default ``_GRAPH_PG_BACKGROUND_RETRY_S``). Returns the thread a caller may
    wait on (the running one, or the one just started), or ``None``. Best effort: never raises
    (a thread that cannot start clears the flag, so a later caller retries)."""
    global _graph_refreshing, _graph_refresh_thread
    gap = _GRAPH_PG_BACKGROUND_RETRY_S if min_gap_s is None else min_gap_s
    with _graph_cache_lock:
        if _graph_refreshing:
            return _graph_refresh_thread
        if time.time() - _graph_pg_failed_at < gap:
            return None
        _graph_refreshing = True
    try:
        t = threading.Thread(
            target=_background_rebuild, args=(col, config), name="palace-graph-rebuild", daemon=True
        )
        t.start()
    except Exception as e:  # noqa: BLE001 - e.g. "can't start new thread"
        with _graph_cache_lock:
            _graph_refreshing = False
        logger.warning("palace_graph: background rebuild could not start (%s)", type(e).__name__)
        return None
    with _graph_cache_lock:
        _graph_refresh_thread = t
    return t


def _background_rebuild(col, config=None) -> None:
    global _graph_refreshing, _graph_pg_failed_at, _graph_pg_last_error, _graph_bg_outcome
    outcome = ("err", "background rebuild did not finish")
    try:
        result = _build_graph_postgres(
            col, config, statement_timeout_s=_GRAPH_PG_BACKGROUND_TIMEOUT_S
        )
        if result is None:
            outcome = ("none", None)
        else:
            _store_graph(result)
            outcome = ("ok", result)
    except Exception as e:  # noqa: BLE001 - callers keep the last good graph
        _graph_pg_failed_at = time.time()
        try:
            text = f"{type(e).__name__}: {e}"[:300]
        except Exception:  # noqa: BLE001
            text = "unprintable error"
        _graph_pg_last_error = text
        outcome = ("err", text)
        try:
            logger.warning(
                "palace_graph: background rebuild failed (%s); serving the last good graph.", text
            )
        except Exception:  # noqa: BLE001
            pass
    finally:
        with _graph_cache_lock:
            _graph_bg_outcome = (threading.current_thread(), outcome)
            _graph_refreshing = False


def _get_collection(config=None):
    config = config or MempalaceConfig()
    try:
        return _get_palace_collection(
            config.palace_path,
            collection_name=config.collection_name,
            create=False,
        )
    except Exception:
        return None


def _build_graph_postgres(col, config=None, statement_timeout_s=None) -> tuple[dict, list]:
    """Postgres-direct aggregate path for build_graph.

    Replaces the chroma walk-and-accumulate pattern with a single SQL
    aggregate. The chroma path paginates ``col.get(limit=1000, offset=...)``
    and builds a per-room dict in memory — on the production 271k-drawer
    palace (techempower-org/mempalace#95) this OOM-killed palace-daemon
    because the dict accumulates a per-room set of wings/halls/dates
    that grows unbounded across the full walk.

    Postgres can do the same grouping in one query and hand back ~300
    rows (one per room) instead of ~270k rows of metadata. Memory drops
    from O(N drawers × per-row overhead) to O(N rooms × per-room arrays).

    Returns ``(nodes, edges)`` matching the chroma path's contract. The
    dates field carries at most 5 sorted dates per room (matches the
    chroma path's ``sorted(set)[-5:]`` spec).
    """
    psycopg2 = None
    try:
        # mempalace.backends.postgres imports psycopg2 lazily.
        from .backends.postgres import _load_psycopg2

        psycopg2, _ = _load_psycopg2()
    except Exception as e:
        logger.warning(
            "palace_graph: postgres aggregate path unavailable (%s); falling back to walk.",
            e,
        )
        return None  # caller handles fallthrough

    table_name = getattr(col, "table_name", None) or "mempalace_drawers"
    dsn = getattr(col, "dsn", None)
    if not dsn:
        logger.warning("palace_graph: col has no dsn attribute; skipping postgres aggregate path.")
        return None

    # One scan, group by room. Filter out the noise floor the chroma
    # path also drops (empty wing, empty room, room == 'general').
    # array_agg(DISTINCT wing ORDER BY wing) keeps wings sorted to match
    # the chroma path's ``sorted(data["wings"])`` spec.
    # Two levels: group the narrow (room, wing, hall, date) projection first,
    # then fold per room. One level sorted every drawer WITH its metadata by
    # (room, wing): 514 bytes a row, a 750 MB on-disk sort for 1.46M drawers
    # (familiar 2026-11-18). Same results: every outer array is DISTINCT, and
    # COUNT(*) becomes the sum of the group counts.
    sql = f"""
        WITH g AS (
            SELECT room, wing,
                   NULLIF(metadata->>'hall', '') AS hall,
                   NULLIF(metadata->>'date', '') AS d,
                   COUNT(*) AS n
            FROM "{table_name}"
            WHERE wing IS NOT NULL AND wing <> ''
              AND room IS NOT NULL AND room <> '' AND room <> 'general'
            GROUP BY 1, 2, 3, 4
        )
        SELECT
            room,
            array_agg(DISTINCT wing ORDER BY wing) AS wings,
            array_agg(DISTINCT hall) FILTER (WHERE hall IS NOT NULL) AS halls,
            SUM(n)::bigint AS cnt,
            (array_agg(DISTINCT d) FILTER (WHERE d IS NOT NULL))[1:5] AS dates_sample
        FROM g
        GROUP BY room
    """
    conn = psycopg2.connect(dsn)
    nodes: dict = {}
    edges: list = []
    try:
        with conn:
            with conn.cursor() as cur:
                if statement_timeout_s is not None:
                    # this transaction only; the role's default (30 s on familiar) stays for the rest
                    ms = max(1, int(round(float(statement_timeout_s) * 1000)))
                    cur.execute(f"SET LOCAL statement_timeout = {ms}")
                cur.execute(sql)
                for room, wings, halls, cnt, dates in cur.fetchall():
                    wings = list(wings or [])
                    halls_list = sorted(halls or [])
                    dates_list = sorted(dates or [])[-5:]
                    nodes[room] = {
                        "wings": wings,
                        "halls": halls_list,
                        "count": int(cnt),
                        "dates": dates_list,
                    }
                    if len(wings) >= 2:
                        # Edges: one per (wing_a, wing_b) cross × hall, same
                        # cartesian shape the chroma path emits.
                        edge_halls = halls_list or [""]
                        for i, wa in enumerate(wings):
                            for wb in wings[i + 1 :]:
                                for hall in edge_halls:
                                    edges.append(
                                        {
                                            "room": room,
                                            "wing_a": wa,
                                            "wing_b": wb,
                                            "hall": hall,
                                            "count": int(cnt),
                                        }
                                    )
    finally:
        conn.close()
    return nodes, edges


def _iter_all_metadata(col):
    """Yield every drawer's metadata using the backend's own cursor (#2452).

    ``get_all_metadata`` (#1796) is a single pass on every backend; the
    offset loop it replaces is O(n^2) on qdrant, where each page re-walks the
    collection from the start. The loop is kept only for collection objects
    that predate the contract method.
    """
    if isinstance(col, BaseCollection):
        yield from col.get_all_metadata()
        return
    total = col.count()
    offset = 0
    while offset < total:
        batch = col.get(limit=1000, offset=offset, include=["metadatas"])
        yield from batch["metadatas"]
        if not batch["ids"]:
            break
        offset += len(batch["ids"])


def build_graph(col=None, config=None):
    """
    Build the palace graph from ChromaDB metadata.

    Returns cached result if fresh (within TTL). Cache is invalidated
    on writes via invalidate_graph_cache(). Thread-safe via _graph_cache_lock.

    Note: warm cache ignores ``col`` and ``config`` arguments — this is
    intentional for the MCP server's single-palace use case. Callers
    switching collections should call ``invalidate_graph_cache()`` first.

    On postgres backends the implementation dispatches to
    ``_build_graph_postgres`` which does the grouping in one SQL
    aggregate — avoids the O(N) Python-dict accumulation that
    OOM-killed palace-daemon on the 271k-drawer palace
    (techempower-org/mempalace#95). The chroma walk path stays for
    chroma backends (and as a fallback if the postgres path errors).

    Returns:
        nodes: dict of {room: {wings: list, halls: list, count: int, dates: list}}
        edges: list of {room, wing_a, wing_b, hall, count} — one per tunnel crossing
    """
    global _graph_cache_nodes, _graph_cache_edges, _graph_cache_time
    now = time.time()
    # NOTE: warm cache ignores col/config args — intentional for the MCP server's
    # single-palace use case. Callers switching collections must invalidate first.
    with _graph_cache_lock:
        if _graph_cache_nodes is not None and (now - _graph_cache_time) < _GRAPH_CACHE_TTL:
            return _graph_cache_nodes, _graph_cache_edges

    # Only when the caller did not pass a collection: MCP tools. Tests that
    # inject ``col=`` keep the client paging path against that collection.
    if col is None:
        sqlite_graph = _try_sqlite_nodes_edges(config)
        if sqlite_graph is not None:
            nodes, edges = sqlite_graph
            if nodes:
                with _graph_cache_lock:
                    _graph_cache_nodes = nodes
                    _graph_cache_edges = edges
                    _graph_cache_time = time.time()
            return nodes, edges
        col = _get_collection(config)
    if not col:
        return {}, []

    # Postgres fast path. Identifies postgres collections via duck-typing
    # on `dsn` *and* `table_name` (both set by PostgresCollection.__init__);
    # chroma collections don't have either, and MagicMock collections in
    # tests don't have string-typed values. Isinstance check on the dsn
    # being a real str avoids the test-mock false positive (MagicMock
    # makes hasattr() match everything). Only an unavailable fast path
    # (no psycopg2, no dsn: it returns None) falls through to the walk.
    # A failed aggregate never does: on postgres the walk is an OFFSET
    # pagination over every drawer, O(n^2) in pages, and it ran exactly
    # when the aggregate had timed out under load (familiar 2026-10-20,
    # load 49). The caller gets the last good graph, or the error.
    pg_dsn = getattr(col, "dsn", None)
    if isinstance(pg_dsn, str) and pg_dsn and hasattr(col, "table_name"):
        pg_result = _build_graph_postgres_once(col, config)
        if pg_result is not None:
            return pg_result

    room_data = defaultdict(lambda: {"wings": set(), "halls": set(), "count": 0, "dates": set()})

    for meta in _iter_all_metadata(col):
        # ChromaDB can return ``None`` for drawers without metadata
        # (legacy data, partial writes — upstream #1020 territory).
        # Skip these silently rather than crash the whole graph
        # build — a single None drawer shouldn't take down /stats
        # or any caller of build_graph for the entire palace. Caught
        # 2026-04-25 by palace-daemon's verify-routes.sh smoke test
        # against the canonical 151K palace. Closes the same gap as
        # upstream #999 / fork PR #1094 in a different read path.
        if meta is None:
            continue
        room = meta.get("room", "")
        wing = meta.get("wing", "")
        hall = meta.get("hall", "")
        date = meta.get("date", "")
        if room and wing:
            room_data[room]["wings"].add(wing)
            if hall:
                room_data[room]["halls"].add(hall)
            if date:
                room_data[room]["dates"].add(date)
            room_data[room]["count"] += 1

    # Build edges from rooms that span multiple wings
    edges = []
    for room, data in room_data.items():
        wings = sorted(data["wings"])
        if len(wings) >= 2:
            for i, wa in enumerate(wings):
                for wb in wings[i + 1 :]:
                    for hall in data["halls"]:
                        edges.append(
                            {
                                "room": room,
                                "wing_a": wa,
                                "wing_b": wb,
                                "hall": hall,
                                "count": data["count"],
                            }
                        )

    # Convert sets to lists for JSON serialization
    nodes = {}
    for room, data in room_data.items():
        nodes[room] = {
            "wings": sorted(data["wings"]),
            "halls": sorted(data["halls"]),
            "count": data["count"],
            "dates": sorted(data["dates"])[-5:] if data["dates"] else [],
        }

    # Only cache non-empty graphs so new data is picked up immediately
    # when the palace is first populated.
    if nodes:
        with _graph_cache_lock:
            _graph_cache_nodes = nodes
            _graph_cache_edges = edges
            _graph_cache_time = time.time()

    return nodes, edges


def traverse(start_room: str, col=None, config=None, max_hops: int = 2):
    """
    Walk the graph from a starting room. Find connected rooms
    through shared wings.

    Returns list of paths: [{room, wing, hall, hop_distance}]
    """
    nodes, edges = build_graph(col, config)

    if start_room not in nodes:
        return {
            "error": f"Room '{start_room}' not found",
            "suggestions": _fuzzy_match(start_room, nodes),
        }

    start = nodes[start_room]
    visited = {start_room}
    results = [
        {
            "room": start_room,
            "wings": start["wings"],
            "halls": start["halls"],
            "count": start["count"],
            "hop": 0,
        }
    ]

    # BFS traversal
    frontier = [(start_room, 0)]
    while frontier:
        current_room, depth = frontier.pop(0)
        if depth >= max_hops:
            continue

        current = nodes.get(current_room, {})
        current_wings = set(current.get("wings", []))

        # Find all rooms that share a wing with current room
        for room, data in nodes.items():
            if room in visited:
                continue
            shared_wings = current_wings & set(data["wings"])
            if shared_wings:
                visited.add(room)
                results.append(
                    {
                        "room": room,
                        "wings": data["wings"],
                        "halls": data["halls"],
                        "count": data["count"],
                        "hop": depth + 1,
                        "connected_via": sorted(shared_wings),
                    }
                )
                if depth + 1 < max_hops:
                    frontier.append((room, depth + 1))

    # Sort by relevance (hop distance, then count)
    results.sort(key=lambda x: (x["hop"], -x["count"]))
    return results[:50]  # cap results


def find_tunnels(wing_a: str = None, wing_b: str = None, col=None, config=None):
    """
    Find rooms that connect two wings (or all tunnel rooms if no wings specified).
    These are the "hallways" — same named idea appearing in multiple domains.
    """
    nodes, edges = build_graph(col, config)

    norm_a = _normalize_wing(wing_a)
    norm_b = _normalize_wing(wing_b)

    tunnels = []
    for room, data in nodes.items():
        wings = data["wings"]
        if len(wings) < 2:
            continue

        if norm_a and norm_a not in wings:
            continue
        if norm_b and norm_b not in wings:
            continue

        tunnels.append(
            {
                "room": room,
                "wings": wings,
                "halls": data["halls"],
                "count": data["count"],
                "recent": data["dates"][-1] if data["dates"] else "",
            }
        )

    if not tunnels and (wing_a or wing_b):
        logger.warning(
            "No tunnels found for wing filter(s): wing_a=%r (normalized=%r), wing_b=%r (normalized=%r)",
            wing_a,
            norm_a,
            wing_b,
            norm_b,
        )

    tunnels.sort(key=lambda x: -x["count"])
    return tunnels[:50]


def graph_stats(col=None, config=None):
    """Summary statistics about the palace graph.

    ``total_rooms`` keeps its historical meaning: unique room-name nodes in
    the passive graph. ``total_room_instances`` counts distinct (wing, room)
    placements, which is the number users naturally compare with ``status``.
    Explicit tunnel records are reported separately so the overview does not
    silently omit agent-created graph connections.
    """
    nodes, edges = build_graph(col, config)

    passive_tunnel_rooms = sum(1 for n in nodes.values() if len(n["wings"]) >= 2)
    total_room_instances = sum(len(n["wings"]) for n in nodes.values())
    explicit_tunnel_count = len(_load_tunnels(config))
    wing_counts = Counter()
    for data in nodes.values():
        for wing in data["wings"]:
            wing_counts[wing] += 1

    return {
        "total_rooms": len(nodes),
        "total_room_instances": total_room_instances,
        "tunnel_rooms": passive_tunnel_rooms,
        "passive_tunnel_rooms": passive_tunnel_rooms,
        "explicit_tunnels": explicit_tunnel_count,
        "total_edges": len(edges),
        "total_connections": len(edges) + explicit_tunnel_count,
        "rooms_per_wing": dict(wing_counts.most_common()),
        "top_tunnels": [
            {"room": room, "wings": data["wings"], "count": data["count"]}
            for room, data in sorted(nodes.items(), key=lambda item: -len(item[1]["wings"]))[:10]
            if len(data["wings"]) >= 2
        ],
    }


def _fuzzy_match(query: str, nodes: dict, n: int = 5):
    """Find rooms that approximately match a query string."""
    query_lower = query.lower()
    scored = []
    for room in nodes:
        # Simple substring matching
        if query_lower in room:
            scored.append((room, 1.0))
        elif any(word in room for word in query_lower.split("-")):
            scored.append((room, 0.5))
    scored.sort(key=lambda x: -x[1])
    return [r for r, _ in scored[:n]]


# =============================================================================
# EXPLICIT TUNNELS — agent-created cross-wing links
# =============================================================================
# Passive tunnels are discovered from shared room names across wings.
# Explicit tunnels are created by agents when they notice a connection
# between two specific drawers or rooms in different wings/projects.
#
# Stored as a JSON file based on MempalaceConfig.palace_path (where the
# palace itself lives) so they persist across palace rebuilds (not in
# ChromaDB which can be recreated).


def _get_tunnel_file(config=None) -> str:
    """Return the path to the tunnels.json file, derived from MempalaceConfig.palace_path."""
    config = config or MempalaceConfig()
    return config.tunnel_file


def _legacy_tunnel_file() -> str:
    """The pre-3.3.6 hardcoded path. Kept only for one-time orphan detection."""
    return os.path.join(os.path.expanduser("~"), ".mempalace", "tunnels.json")


def _load_tunnels(config=None):
    """Load explicit tunnels from disk.

    Returns an empty list if the file is missing or corrupt (e.g. truncated
    by a crash mid-write on a system that lacks atomic-rename semantics).

    Backwards-compatibility: prior to 3.3.6 the tunnel file was hardcoded at
    ``~/.mempalace/tunnels.json`` regardless of the configured palace_path.
    If the configured tunnel file is missing but a legacy file exists at a
    different path, log a one-line warning naming both paths so users can
    move the file manually. We do NOT auto-migrate — auto-merging tunnel
    state across two locations is too magical for a bugfix and risks
    clobbering newer data.

    ``config`` may be passed in by the caller to avoid re-instantiating
    ``MempalaceConfig`` (which re-reads ``mempalace.yaml`` from disk) on
    every helper call within a single create_tunnel cycle.

    Since #488 the file is inside the palace dir. One still beside it, where
    sibling palaces shared it, is named once a process and never read
    (``warn_sidecar_outside_palace``), whether or not the palace dir has its own.
    """
    current_tunnel_file = _get_tunnel_file(config)
    outside = warn_sidecar_outside_palace(current_tunnel_file, logger)
    if os.path.exists(current_tunnel_file):
        try:
            with open(current_tunnel_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            logger.warning(
                "Mempalace tunnels file '%s' is corrupt or unreadable; starting empty.",
                current_tunnel_file,
            )
            return []
        return data if isinstance(data, list) else []

    legacy = _legacy_tunnel_file()
    if legacy not in (current_tunnel_file, outside) and os.path.exists(legacy):
        logger.warning(
            "Legacy tunnels file at '%s' is being ignored; configured location is '%s'. "
            "Move or copy the legacy file to the configured path to recover its tunnels.",
            legacy,
            current_tunnel_file,
        )
    return []


def _save_tunnels(tunnels, config=None):
    """Persist explicit tunnels atomically.

    Writes to ``tunnels.json.tmp`` then ``os.replace``s it into place, so
    a crash mid-write can never leave a partial/empty tunnels.json that
    silently wipes every tunnel on next read.

    Also restricts the parent directory to 0o700 and the file to 0o600 —
    tunnels reveal cross-wing connections (which projects/people/rooms
    the user has explicitly linked) and should not be world-readable on
    shared Linux/multi-user systems. Matches the file-permission pattern
    established by #814 for the other sensitive palace files.

    ``config`` may be passed in by the caller to avoid re-instantiating
    ``MempalaceConfig`` on every save.
    """
    tunnel_file = _get_tunnel_file(config)
    parent = os.path.dirname(tunnel_file)
    os.makedirs(parent, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except (OSError, NotImplementedError):
        # Windows / unsupported filesystems — tolerate.
        pass
    tmp_path = tunnel_file + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(tunnels, f, indent=2)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            # Not all filesystems (or Windows file handles) support fsync — tolerate.
            pass
    os.replace(tmp_path, tunnel_file)
    try:
        os.chmod(tunnel_file, 0o600)
    except (OSError, NotImplementedError):
        pass


def _endpoint_key(wing: str, room: str) -> str:
    return f"{wing}/{room}"


def _canonical_tunnel_id(
    source_wing: str, source_room: str, target_wing: str, target_room: str
) -> str:
    """Compute a symmetric tunnel ID.

    Tunnels are conceptually undirected — "auth relates to users" is the
    same connection as "users relates to auth". Sort the two endpoints
    before hashing so ``create_tunnel(A, B)`` and ``create_tunnel(B, A)``
    resolve to the same ID and dedup into one record.
    """
    src = _endpoint_key(source_wing, source_room)
    tgt = _endpoint_key(target_wing, target_room)
    a, b = sorted((src, tgt))
    return hashlib.sha256(f"{a}↔{b}".encode()).hexdigest()[:16]


def _require_name(value: str, field: str) -> str:
    """Reject empty / non-string endpoint identifiers."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _check_room_exists(wing: str, room: str, col) -> bool:
    """Check if at least one drawer exists for the given wing/room in ChromaDB."""
    if col is None:
        # If collection is unreachable, can't verify, so allow.
        logger.debug(
            "ChromaDB collection not reachable, skipping room existence validation for %s/%s",
            wing,
            room,
        )
        return True
    try:
        results = col.get(where={"$and": [{"wing": wing}, {"room": room}]}, limit=1, include=[])
        return len(results["ids"]) > 0
    except Exception:
        # If query fails, assume it's a temporary issue or permissions, and allow.
        logger.warning(
            "Error checking room existence in ChromaDB for %s/%s; allowing tunnel creation.",
            wing,
            room,
            exc_info=True,
        )
        return True


# Per-thread map of open tunnel batches, keyed by the normalized tunnel file.
# Thread-local so a batch never leaks unsaved state into another thread: a
# second thread's create_tunnel still takes mine_lock and waits for the batch
# to persist, exactly as it waits for another per-call create today.
_TUNNEL_BATCH = threading.local()


def _tunnel_batch_key(tunnel_file: str) -> str:
    return os.path.normcase(os.path.abspath(tunnel_file))


class _TunnelBatchState:
    """Tunnels held in memory for one :func:`tunnel_batch`.

    The file is read on first use, not on entry, so a batch that ends up
    creating nothing (no shared topics, no entity links) costs no load and
    no save — the same as the per-call path, which never touched the file.
    """

    def __init__(self, config):
        self.config = config
        self.tunnels = None
        self.index = None
        self.dirty = False

    def load(self):
        if self.tunnels is None:
            self.tunnels = _load_tunnels(self.config)
            # setdefault keeps the first record for a duplicated id, matching
            # the per-call path's linear scan.
            self.index = {}
            for t in self.tunnels:
                if isinstance(t, dict):
                    self.index.setdefault(t.get("id"), t)
        return self.tunnels


def _active_tunnel_batch(tunnel_file: str):
    batches = getattr(_TUNNEL_BATCH, "batches", None)
    if not batches:
        return None
    return batches.get(_tunnel_batch_key(tunnel_file))


@contextmanager
def tunnel_batch(config=None):
    """Load tunnels once, mutate them in memory, persist once on exit.

    Inside the batch, :func:`create_tunnel` calls for the same tunnel file
    insert or update through an id index instead of loading, scanning and
    rewriting the whole file per tunnel (#2683). The mine's tunnel passes
    run inside one; outside a batch every call still loads, mutates and
    saves on its own, so MCP tools and explicit user tunnels are unchanged.

    The tunnel file's ``mine_lock`` is held for the whole batch. The save
    runs in ``finally``, so a crash mid-batch persists what was created
    before it, as the per-call save did. Nesting on the same file reuses
    the outer batch.

    Only ``create_tunnel`` reads the in-memory state. Other tunnel helpers
    (``list_tunnels``, ``follow_tunnels``, ``delete_tunnel``,
    ``record_tunnel_traversal``) read the file and must not be called for
    the same file inside a batch: they would see the pre-batch state, and
    the writers would block on the lock this batch holds.
    """
    config = config or MempalaceConfig()
    tunnel_file = _get_tunnel_file(config)
    if _active_tunnel_batch(tunnel_file) is not None:
        yield
        return
    key = _tunnel_batch_key(tunnel_file)
    with mine_lock(tunnel_file):
        state = _TunnelBatchState(config)
        batches = getattr(_TUNNEL_BATCH, "batches", None)
        if batches is None:
            batches = _TUNNEL_BATCH.batches = {}
        batches[key] = state
        try:
            yield
        finally:
            del batches[key]
            if state.dirty:
                _save_tunnels(state.tunnels, config)


def _upsert_tunnel(tunnels: list, existing, tunnel: dict) -> dict:
    """Insert ``tunnel`` into ``tunnels``, or refresh ``existing`` in place.

    Shared by the per-call and batched paths of :func:`create_tunnel` so
    both store identical records. Returns the stored dict.
    """
    if existing is not None:
        # Preserve original creation timestamp on label updates.
        tunnel["created_at"] = existing.get("created_at", tunnel["created_at"])
        tunnel["updated_at"] = datetime.now(timezone.utc).isoformat()
        # Preserve L7 dynamics fields across re-creation events.
        # Without this, a label update (or any re-create) would
        # reset the connection's strength / stability / access_count
        # — defeating the living-connection layer. Backfill any
        # still-missing fields so legacy records also pick up
        # defaults on next touch. Per PR #1578 review
        # (gemini-code-assist, medium priority): use dict-update
        # with a comprehension so the field list lives in one place
        # and future schema expansion can't drop a field by accident.
        _dyn_fields = ("strength", "stability", "last_activated", "access_count")
        tunnel.update({k: existing[k] for k in _dyn_fields if k in existing})
        initialize_dynamics_fields(tunnel)
        existing.clear()
        existing.update(tunnel)
        return existing
    # Brand-new tunnel — initialize dynamics from defaults.
    initialize_dynamics_fields(tunnel)
    tunnels.append(tunnel)
    return tunnel


def create_tunnel(
    source_wing: str,
    source_room: str,
    target_wing: str,
    target_room: str,
    label: str = "",
    source_drawer_id: str = None,
    target_drawer_id: str = None,
    kind: str = "explicit",
    config=None,
):
    """Create an explicit (symmetric) tunnel between two locations in the palace.

    Tunnels are undirected: ``create_tunnel(A, B)`` and ``create_tunnel(B, A)``
    resolve to the same canonical ID. A second call with the same endpoints
    updates the stored label (and drawer IDs, if provided) rather than
    creating a duplicate. Endpoints are compared **verbatim** — ``"my-wing"``
    and ``"my_wing"`` are distinct (see Note below and #1504).

    The ``source`` / ``target`` fields on the returned dict preserve the
    argument order the caller used, so callers can display it directionally
    if they like. The ID and dedup are symmetric.

    Args:
        source_wing: Wing of the source (e.g., "project_api").
        source_room: Room in the source wing.
        target_wing: Wing of the target (e.g., "project_database").
        target_room: Room in the target wing.
        label: Description of the connection.
        source_drawer_id: Optional specific drawer ID.
        target_drawer_id: Optional specific drawer ID.
        kind: Tunnel category — ``"explicit"`` (default, user-created link
            between real rooms) or ``"topic"`` (auto-generated cross-wing
            topical link where rooms are synthetic ``topic:<name>``
            identifiers). Preserved on the stored dict so readers can
            distinguish real-room traversals from topic connections.
        config: Optional ``MempalaceConfig`` selecting the palace and its
            tunnel sidecar. Explicit-path callers must pass the matching
            config instead of falling back to the ambient default palace.

    Returns:
        The stored tunnel dict.

    Raises:
        ValueError: if any wing or room is empty or non-string, or if an explicit
                    tunnel points to a nonexistent room.

    Note:
        Wing slugs are stored verbatim — passing ``"my-wing"`` and ``"my_wing"``
        produces two distinct tunnels (canonical IDs differ). Read-path helpers
        (``list_tunnels`` / ``follow_tunnels``) normalize both sides at compare
        time so legacy underscore data and explicit-flag hyphen data both
        match queries in either form. See #1504.
    """
    source_wing = _require_name(source_wing, "source_wing")
    source_room = _require_name(source_room, "source_room")
    target_wing = _require_name(target_wing, "target_wing")
    target_room = _require_name(target_room, "target_room")

    return create_tunnels(
        [
            {
                "source_wing": source_wing,
                "source_room": source_room,
                "target_wing": target_wing,
                "target_room": target_room,
                "label": label,
                "source_drawer_id": source_drawer_id,
                "target_drawer_id": target_drawer_id,
                "kind": kind,
            }
        ],
        config=config,
    )[0]


def _build_tunnel(spec: dict) -> dict:
    """The tunnel record for one spec, before it meets what is on disk."""
    tunnel = {
        "id": _canonical_tunnel_id(
            spec["source_wing"], spec["source_room"], spec["target_wing"], spec["target_room"]
        ),
        "source": {"wing": spec["source_wing"], "room": spec["source_room"]},
        "target": {"wing": spec["target_wing"], "room": spec["target_room"]},
        "label": spec.get("label", ""),
        "kind": spec.get("kind", "explicit"),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if spec.get("source_drawer_id"):
        tunnel["source"]["drawer_id"] = spec["source_drawer_id"]
    if spec.get("target_drawer_id"):
        tunnel["target"]["drawer_id"] = spec["target_drawer_id"]
    return tunnel


def create_tunnels(specs: list, config=None) -> list:
    """Create or refresh many tunnels with ONE load and ONE save.

    ``create_tunnel`` persists on every call — a full ``_load_tunnels`` and a
    full atomic ``_save_tunnels`` each time — and it is called from inside the
    per-entity loop of :func:`entity_tunnels_for_wing` and the per-wing loop
    of :func:`compute_topic_tunnels`. N tunnels therefore cost N loads and N
    rewrites, and the per-tunnel cost grows with the tunnels already on disk.
    Measured on a throwaway palace: 100 tunnels 0.61 s, 1,000 tunnels 11.5 s,
    2,000 tunnels 37.9 s — O(n²), extrapolating to ~16 min at 10K tunnels,
    which is the 29-minute mine reported on #474. The file was 837 KB at
    2,000 tunnels; this was never a big-file problem.

    Batching makes it O(n). Each spec is a dict of the same arguments
    ``create_tunnel`` takes. Results come back in spec order; a spec whose
    endpoints resolve to a tunnel already in the batch refreshes it rather
    than duplicating it, exactly as two sequential calls would.

    Room validation for ``kind="explicit"`` runs for the whole batch BEFORE
    the lock is taken, so a rejected batch leaves the file untouched rather
    than half-written.
    """
    if not specs:
        return []

    # Single MempalaceConfig() for the batch — reused by _get_tunnel_file /
    # _load_tunnels / _save_tunnels below. Each MempalaceConfig() re-reads
    # mempalace.yaml from disk; before this the helpers each instantiated
    # their own, triggering redundant disk reads per call (flagged by
    # gemini-code-assist on #1469).
    config = config or MempalaceConfig()

    # Validate room existence for explicit tunnels only, and up front. Use the
    # verbatim wing slugs here so #1504's hyphen-preserving write path remains
    # intact. One _get_collection for the batch, not one per tunnel.
    explicit = [s for s in specs if s.get("kind", "explicit") == "explicit"]
    if explicit:
        col = _get_collection(config)
        for spec in explicit:
            if not _check_room_exists(spec["source_wing"], spec["source_room"], col):
                raise ValueError(
                    f"Source room '{spec['source_room']}' does not exist "
                    f"in wing '{spec['source_wing']}'"
                )
            if not _check_room_exists(spec["target_wing"], spec["target_room"], col):
                raise ValueError(
                    f"Target room '{spec['target_room']}' does not exist "
                    f"in wing '{spec['target_wing']}'"
                )

    # One load and one save, under the tunnel file's lock: upstream's tunnel_batch (#2683), which also makes a
    # create_tunnel inside an outer batch join it instead of waiting on the lock that batch holds. Results are
    # snapshots, as upstream's batched create_tunnel returns them.
    tunnel_file = _get_tunnel_file(config)

    def _apply(tunnels: list, index: dict) -> list:
        out = []
        for spec in specs:
            tunnel = _build_tunnel(spec)
            stored = _upsert_tunnel(tunnels, index.get(tunnel["id"]), tunnel)
            index[tunnel["id"]] = stored
            out.append(dict(stored))
        return out

    with tunnel_batch(config):
        batch = _active_tunnel_batch(tunnel_file)
        if batch is not None:
            results = _apply(batch.load(), batch.index)
            batch.dirty = True
            return results
    # No batch machinery (a caller replaced it): one locked load and save, the per-call path's contract.
    with mine_lock(tunnel_file):
        tunnels = _load_tunnels(config)
        index: dict = {}
        for t in tunnels:
            if isinstance(t, dict):
                index.setdefault(t.get("id"), t)
        results = _apply(tunnels, index)
        _save_tunnels(tunnels, config)
    return results


def list_tunnels(wing: str = None, include_passive: bool = False, col=None, config=None):
    """List cross-wing tunnels, optionally filtered by wing.

    Two kinds of tunnels exist in mempalace:

    - **Explicit tunnels** are agent-created cross-wing links persisted at
      ``~/.mempalace/tunnels.json``. Each is a directed pair of (wing, room)
      with optional drawer IDs, intentionally placed by something noticing
      "these two specific spots in different wings refer to the same thing".

    - **Passive tunnels** are emergent structure: rooms that appear in two or
      more wings. ``graph_stats(col)`` discovers these by inspecting the
      palace itself; no JSON file involved.

    Default behavior returns only explicit tunnels — the file-backed list.
    Pass ``include_passive=True`` to also include passive tunnels computed
    from ``graph_stats(col, config).top_tunnels``. Each result in the merged
    list is tagged with a ``kind`` key (``"explicit"`` or ``"passive"``) so
    consumers can render them differently.

    Returns tunnels where ``wing`` appears as either source or target
    (explicit tunnels are symmetric; passive tunnels are filtered by whether
    ``wing`` appears in their ``wings`` list). See techempower-org/mempalace#75
    for why this asymmetry mattered to downstream consumers.
    """
    norm_wing = _normalize_wing(wing)
    explicit = _load_tunnels()
    if norm_wing:
        # Normalize stored wings too: older tunnels.json records hold the
        # underscore form (from the prior write-path normalization), while
        # post-#1504 records hold whatever the caller passed. Comparing
        # normalized-on-both-sides matches either.
        # ``t.get(k) or {}`` (not ``t.get(k, {})``) handles ``"source": null``
        # from a hand-edited file — ``.get`` defaults only on missing keys.
        explicit = [
            t
            for t in explicit
            if _normalize_wing((t.get("source") or {}).get("wing")) == norm_wing
            or _normalize_wing((t.get("target") or {}).get("wing")) == norm_wing
        ]
    # Tunnels stored on disk already carry a kind field (set by create_tunnel
    # or compute_topic_tunnels — e.g. "explicit", "topic"). Don't clobber it;
    # only fill in "explicit" when missing for legacy rows written before kind
    # was introduced.
    explicit_tagged = [{"kind": "explicit", **t} for t in explicit]
    if not include_passive:
        return explicit_tagged

    # Safety guard for large palaces — keeps the chroma walk path from
    # OOMing on six-figure palaces. #98 made build_graph fast on postgres
    # backends (single SQL aggregate instead of per-row metadata walk),
    # so postgres collections skip the guard and go straight to the fast
    # path. Chroma backends still walk-and-accumulate; the 100k threshold
    # is what was empirically safe before the cascade. Tune downward if
    # the breakage point comes in lower on weaker hosts.
    LARGE_PALACE_PASSIVE_THRESHOLD = 100_000
    try:
        passive_col = col if col is not None else _get_collection(config)
        # Duck-type the postgres fast path: PostgresCollection has both
        # `dsn` (str) and `table_name`. Chroma collections have neither.
        # MagicMock collections in tests don't pass the str-typed check.
        is_postgres = (
            passive_col is not None
            and isinstance(getattr(passive_col, "dsn", None), str)
            and getattr(passive_col, "dsn", None)
            and hasattr(passive_col, "table_name")
        )
        if (
            passive_col is not None
            and not is_postgres
            and passive_col.count() > LARGE_PALACE_PASSIVE_THRESHOLD
        ):
            return explicit_tagged + [
                {
                    "kind": "passive_skipped",
                    "reason": "palace too large for in-process graph_stats walk",
                    "threshold": LARGE_PALACE_PASSIVE_THRESHOLD,
                }
            ]
    except Exception:
        # Couldn't determine size — fall through to the graph_stats call.
        # Better to risk the OOM than to silently drop passive tunnels on
        # palaces small enough not to need the guard.
        pass

    passive_raw = graph_stats(col=col, config=config).get("top_tunnels", []) or []
    if norm_wing:
        passive_raw = [t for t in passive_raw if norm_wing in t.get("wings", [])]
    # Passive tunnels never go through the file-backed store, so always tag.
    passive_tagged = [{**t, "kind": "passive"} for t in passive_raw]
    return explicit_tagged + passive_tagged


def delete_tunnel(tunnel_id: str):
    """Delete an explicit tunnel by ID. Returns ``{"deleted": <id>}``."""
    with mine_lock(_get_tunnel_file()):
        tunnels = _load_tunnels()
        tunnels = [t for t in tunnels if t.get("id") != tunnel_id]
        _save_tunnels(tunnels)
    return {"deleted": tunnel_id}


def record_tunnel_traversal(tunnel_ids, config=None) -> int:
    """Potentiate the tunnels an agent just followed; returns how many.

    This is the only place a tunnel's ``access_count`` / ``strength`` rises,
    so a palace where nothing ever calls it shows every tunnel as never
    traversed. Best-effort: a lock or write failure is logged and the read
    that triggered it still returns.
    """
    wanted = {t for t in tunnel_ids if t}
    if not wanted:
        return 0
    touched = 0
    try:
        with mine_lock(_get_tunnel_file(config)):
            tunnels = _load_tunnels(config)
            for t in tunnels:
                if isinstance(t, dict) and t.get("id") in wanted:
                    initialize_dynamics_fields(t)
                    potentiate(t)
                    touched += 1
            if touched:
                _save_tunnels(tunnels, config)
    except Exception:
        logger.debug("Recording tunnel traversal failed", exc_info=True)
        return 0
    return touched


def follow_tunnels(wing: str, room: str, col=None, config=None, record: bool = True):
    """Follow explicit tunnels from a room — returns connected drawers.

    Given a location (wing/room), finds all tunnels leading from or to it,
    and optionally fetches the connected drawer content. Following a tunnel
    is a traversal: unless ``record`` is off (a read-only server, a peer
    that does not hold the writer lock), each tunnel crossed is
    potentiated so navigation weights and the audit reflect real use.
    """
    # Fall back to raw ``wing`` so an empty/whitespace query string still
    # produces a value to compare with; ``_normalize_wing`` returns ``None``
    # for empty input. Stored wings are normalized on the read path so the
    # mempalace.yaml slug (underscore) and an explicit ``--wing`` slug
    # (verbatim) both resolve through the same comparison.
    norm_wing = _normalize_wing(wing) or wing
    tunnels = _load_tunnels(config)
    connections = []

    for t in tunnels:
        # ``or {}`` (not ``.get(k, {})``) handles ``"source": null`` from a
        # hand-edited file — ``.get`` defaults only on missing keys, not on
        # explicit ``null`` values.
        src = t.get("source") or {}
        tgt = t.get("target") or {}

        if _normalize_wing(src.get("wing")) == norm_wing and src.get("room") == room:
            connections.append(
                {
                    "direction": "outgoing",
                    "connected_wing": tgt["wing"],
                    "connected_room": tgt["room"],
                    "label": t.get("label", ""),
                    "drawer_id": tgt.get("drawer_id"),
                    "tunnel_id": t["id"],
                }
            )
        elif _normalize_wing(tgt.get("wing")) == norm_wing and tgt.get("room") == room:
            connections.append(
                {
                    "direction": "incoming",
                    "connected_wing": src["wing"],
                    "connected_room": src["room"],
                    "label": t.get("label", ""),
                    "drawer_id": src.get("drawer_id"),
                    "tunnel_id": t["id"],
                }
            )

    if not connections:
        logger.warning("No explicit tunnels found for %s/%s", wing, room)

    # If we have a collection, fetch drawer content for connected items
    if col and connections:
        drawer_ids = [c["drawer_id"] for c in connections if c.get("drawer_id")]
        if drawer_ids:
            try:
                results = col.get(ids=drawer_ids, include=["documents", "metadatas"])
                drawer_map = dict(zip(results["ids"], results["documents"]))
                for c in connections:
                    did = c.get("drawer_id")
                    if did and did in drawer_map:
                        c["drawer_preview"] = drawer_map[did][:300]
            except Exception:
                logger.debug("Drawer preview hydration failed", exc_info=True)

    if record and connections:
        record_tunnel_traversal([c["tunnel_id"] for c in connections], config)

    return connections


# =============================================================================
# TOPIC TUNNELS — auto-link wings that share confirmed TOPIC labels
# =============================================================================
# When two wings have one or more confirmed topics in common (e.g. both
# discuss "Angular" or "OpenAPI"), drop a symmetric tunnel between them.
# Topics come from the LLM-refined ``TOPIC`` bucket in the per-project
# ``entities.json`` and are persisted by wing in
# ``~/.mempalace/known_entities.json`` under ``topics_by_wing``.
#
# Tunnels are created via the existing ``create_tunnel`` API so they share
# storage and dedup with explicit tunnels. The room is a synthetic
# ``topic:<original-casing>`` identifier — the ``topic:`` prefix namespaces
# these tunnels away from literal folder-derived rooms so a wing with an
# auto-detected "Angular" folder room and a "shared topic: Angular" tunnel
# remain distinct at ``follow_tunnels`` / ``list_tunnels`` time. The prefix
# is also visible to any LLM scanning the tunnel list. The ``kind: "topic"``
# field on the stored dict gives callers a machine-readable discriminator.

TOPIC_ROOM_PREFIX = "topic:"


def _normalize_topic(name: str) -> str:
    """Lowercase + strip topics for case-insensitive overlap detection."""
    return str(name).strip().lower()


def topic_room(name: str) -> str:
    """Return the synthetic room identifier for a topic tunnel.

    Prefixing avoids collisions with literal folder-derived rooms of the
    same name (e.g. a wing that has both an "Angular" folder room and an
    "Angular" topic tunnel).
    """
    return f"{TOPIC_ROOM_PREFIX}{name}"


def compute_topic_tunnels(
    topics_by_wing: dict,
    min_count: int = 1,
    label_prefix: str = "shared topic",
    config=None,
) -> list[dict]:
    """Create tunnels for every pair of wings that share >= ``min_count`` topics.

    Args:
        topics_by_wing: ``{wing_name: [topic_name, ...]}`` mapping. Topic
            names are compared case-insensitively; the first observed
            casing is used for the tunnel room name.
        min_count: minimum number of overlapping topics required to drop
            any tunnel between a wing pair. ``1`` means a single shared
            topic is enough; bumping to e.g. ``2`` requires multiple
            overlaps and filters out coincidental single-topic links.
        label_prefix: human-readable string prefixed to the tunnel label.

    Returns:
        List of tunnel dicts as returned by ``create_tunnel`` — one per
        (wing_a, wing_b, topic) triple that crossed the threshold. A
        wing-pair below ``min_count`` produces no tunnels at all (not
        even for its single shared topic).

    No-op semantics:
      - empty/None ``topics_by_wing`` returns ``[]``.
      - wings whose topic list is empty are skipped.
      - ``min_count <= 0`` is clamped to 1.
    """
    if not topics_by_wing:
        return []

    min_count = max(1, int(min_count))

    # Build a normalized-topic -> first-seen casing map per wing so we
    # preserve display casing while still doing case-insensitive overlap.
    wing_topics: dict[str, dict[str, str]] = {}
    for wing, names in topics_by_wing.items():
        if not isinstance(wing, str) or not wing.strip():
            continue
        if not isinstance(names, (list, tuple)):
            continue
        bucket: dict[str, str] = {}
        for n in names:
            if not isinstance(n, str):
                continue
            key = _normalize_topic(n)
            if not key:
                continue
            bucket.setdefault(key, n.strip())
        if bucket:
            # Auto-generated topic tunnels normalize the wing key so repeated
            # mining runs with mixed slug forms (``my-wing`` vs ``my_wing``)
            # produce one canonical record, not two parallel ones. User-issued
            # ``create_tunnel`` calls (e.g. via MCP) preserve verbatim slugs;
            # only this auto-generation path canonicalizes the key.
            wing_topics[normalize_wing_name(wing.strip())] = bucket

    wings = sorted(wing_topics.keys())
    specs: list[dict] = []
    for i, wa in enumerate(wings):
        topics_a = wing_topics[wa]
        for wb in wings[i + 1 :]:
            topics_b = wing_topics[wb]
            shared_keys = set(topics_a.keys()) & set(topics_b.keys())
            if len(shared_keys) < min_count:
                continue
            # Stable sort for deterministic tunnel ordering across runs.
            for key in sorted(shared_keys):
                # Prefer the casing from whichever wing sorts first — both
                # are valid; this just keeps the displayed room consistent.
                topic_name = topics_a[key] if topics_a[key] else topics_b[key]
                room = topic_room(topic_name)
                specs.append(
                    {
                        "source_wing": wa,
                        "source_room": room,
                        "target_wing": wb,
                        "target_room": room,
                        "label": f"{label_prefix}: {topic_name}",
                        "kind": "topic",
                    }
                )
    # One load + one save for the whole pass (#474) -- see create_tunnels.
    created = create_tunnels(specs, config=config)
    return created


def topic_tunnels_for_wing(
    wing: str,
    topics_by_wing: dict,
    min_count: int = 1,
    label_prefix: str = "shared topic",
    config=None,
) -> list[dict]:
    """Compute topic tunnels involving a single wing.

    Used by the miner to incrementally update tunnels for the wing that
    just finished mining without recomputing pairs that don't involve it.
    Returns the list of tunnels created or refreshed.
    """
    if not topics_by_wing or not isinstance(wing, str) or not wing.strip():
        return []

    # Canonicalize the lookup key so a hyphenated arg still finds an
    # underscore-normalized entry (and vice versa). ``compute_topic_tunnels``
    # canonicalizes the keys it writes, so callers can pass either form.
    wing = normalize_wing_name(wing.strip())
    own = topics_by_wing.get(wing)
    if own is None:
        # Fallback: caller may have built ``topics_by_wing`` with verbatim
        # keys (unusual but allowed). Try every entry, normalized, before
        # giving up.
        for k, v in topics_by_wing.items():
            if isinstance(k, str) and normalize_wing_name(k.strip()) == wing:
                own = v
                break
    if not isinstance(own, (list, tuple)) or not own:
        return []

    # Restrict the pair-wise computation to (wing, other) pairs only by
    # building a 2-wing slice for each other wing. Reusing
    # ``compute_topic_tunnels`` keeps the threshold and casing logic in
    # one place.
    created: list[dict] = []
    # One batch across every per-pair call; each nested compute_topic_tunnels
    # batch reuses this one instead of saving per other wing.
    with tunnel_batch(config):
        for other, other_topics in topics_by_wing.items():
            if not isinstance(other, str) or not other.strip():
                continue
            if normalize_wing_name(other.strip()) == wing:
                continue
            if not isinstance(other_topics, (list, tuple)) or not other_topics:
                continue
            slice_map = {wing: list(own), other: list(other_topics)}
            created.extend(
                compute_topic_tunnels(
                    slice_map,
                    min_count=min_count,
                    label_prefix=label_prefix,
                    config=config,
                )
            )
    return created


ENTITY_TUNNEL_MIN_COUNT = 3
ENTITY_TUNNEL_MAX_PER_WING = 25
# An entity present in more wings than this share of all wings (and in more
# than ENTITY_TUNNEL_UBIQUITY_MIN_WINGS) is vocabulary, not a link: ``Server``
# shows up in every project, ``block_num`` in the two chain-indexer ones.
ENTITY_TUNNEL_UBIQUITY_SHARE = 0.25
ENTITY_TUNNEL_UBIQUITY_MIN_WINGS = 3


def entity_tunnel_candidates(hallways: list, min_count: int = ENTITY_TUNNEL_MIN_COUNT) -> dict:
    """``{entity: {wing_norm: (display_wing, strength)}}`` for entities in ≥2 wings.

    Strength is the entity's strongest hallway co-occurrence in that wing.
    Left out: generic tokens (``content``, ``WebFetch``, ``compose.yml``),
    entities below ``min_count`` in a wing, and ubiquitous entities — present
    in more than a quarter of all wings (and in more than three). A tunnel
    on any of them links nothing.

    Spellings of one entity merge under :func:`canonical_spelling`
    (``ChatStore.swift`` / ``ChatStore`` → ``ChatStore``, ``src/main.zig`` /
    ``main.zig`` → ``src/main.zig``),
    resolved across every wing the same way the hallway miner resolves them
    inside one. Two files that only share a basename (``src/models/user.py``
    in one wing, ``tests/fixtures/user.py`` in another) are two entities: a
    tunnel between them would link unrelated code.
    """
    from .hallways import (
        _spelling_clusters,
        canonical_spelling,
        entity_spelling_key,
        is_generic_entity,
    )

    def usable(ent) -> bool:
        return isinstance(ent, str) and bool(ent.strip()) and not is_generic_entity(ent)

    spellings_by_base: dict = defaultdict(set)
    for h in hallways:
        if isinstance(h, dict):
            for ent in (h.get("entity_a"), h.get("entity_b")):
                if usable(ent):
                    spellings_by_base[entity_spelling_key(ent)].add(ent)
    canonical: dict = {}
    for spellings in spellings_by_base.values():
        for cluster in _spelling_clusters(sorted(spellings)):
            name = canonical_spelling(cluster)
            for spelling in cluster:
                canonical[spelling] = name

    by_key: dict = {}
    for h in hallways:
        if not isinstance(h, dict):
            continue
        h_wing = h.get("wing")
        if not isinstance(h_wing, str) or not h_wing.strip():
            continue
        wing_norm = normalize_wing_name(h_wing.strip())
        # A record without a count is hand-made or legacy; it passes the bar.
        count = int(h["co_occurrence_count"]) if "co_occurrence_count" in h else min_count
        for ent_key in ("entity_a", "entity_b"):
            ent = h.get(ent_key)
            if not usable(ent):
                continue
            key = canonical.get(ent)
            if key is None:
                continue  # an ambiguous name: it identifies no single file
            wings = by_key.setdefault(key, {})
            prev = wings.get(wing_norm)
            if prev is None or count > prev[1]:
                wings[wing_norm] = (h_wing, count)
    all_wings = {
        normalize_wing_name(str(h.get("wing")).strip())
        for h in hallways
        if isinstance(h, dict) and h.get("wing")
    }
    ubiquity_cap = max(
        ENTITY_TUNNEL_UBIQUITY_MIN_WINGS, int(len(all_wings) * ENTITY_TUNNEL_UBIQUITY_SHARE)
    )
    out = {}
    for key, wings in by_key.items():
        if len(wings) > ubiquity_cap:
            continue
        strong = {w: v for w, v in wings.items() if v[1] >= min_count}
        if len(strong) >= 2:
            out[key] = strong
    return out


def entity_tunnels_for_wing(
    wing: str,
    hallways: list,
    label_prefix: str = "shared entity",
    config=None,
    min_count: int = ENTITY_TUNNEL_MIN_COUNT,
    max_per_wing: int = ENTITY_TUNNEL_MAX_PER_WING,
) -> list:
    """Compute entity tunnels involving a single wing.

    An entity tunnel bridges two wings when the same entity (person,
    project, concept, interest) appears in within-wing hallways of both.
    This is the architectural counterpart to ``topic_tunnels_for_wing`` —
    same storage path (``create_tunnel`` → ``~/.mempalace/tunnels.json``),
    same dedup, same listing API — but the substrate is hallway records
    rather than raw topic words. See v4 architecture doc, Wing →
    Drawer-entities → Hallway → Tunnel.

    Endpoints use the synthetic room id ``entity:<name>`` (mirrors
    ``topic:<slug>``) so they can't collide with literal folder-derived
    rooms of the same name. Casing of the entity is preserved.

    Topic tunnels are NOT replaced — both systems coexist for one release
    cycle while entity tunnels prove out. Deprecation is a separate PR.
    """
    if not hallways or not isinstance(wing, str) or not wing.strip():
        return []

    wing_norm = normalize_wing_name(wing.strip())
    candidates = entity_tunnel_candidates(hallways, min_count=min_count)
    if not candidates:
        return []

    # The cap counts links, not entities: an entity shared by five wings is
    # four links from this one, and capping entity names let a wing exceed
    # its budget several times over. Each (entity, other wing) link ranks by
    # its weaker side; ties break on the names so tunnels.json stays
    # diff-able across runs.
    links = []
    for entity, wings_for_entity in candidates.items():
        own = wings_for_entity.get(wing_norm)
        if own is None:
            continue
        for other_norm, other in wings_for_entity.items():
            if other_norm != wing_norm:
                links.append((-min(own[1], other[1]), entity, other_norm))
    links.sort()

    specs: list = []
    for _, entity, other_norm in links[: max(0, max_per_wing)]:
        wings_for_entity = candidates[entity]
        room = f"entity:{entity}"
        specs.append(
            {
                "source_wing": wings_for_entity[wing_norm][0],
                "source_room": room,
                "target_wing": wings_for_entity[other_norm][0],
                "target_room": room,
                "label": f"{label_prefix}: {entity}",
                "kind": "entity",
            }
        )
    # One load + one save for the whole wing (#474). Persisting per tunnel
    # made this O(n^2): measured 100 tunnels 0.61 s, 1,000 11.5 s, 2,000
    # 37.9 s, extrapolating to ~16 min at 10K.
    created = create_tunnels(specs, config=config)
    return created
