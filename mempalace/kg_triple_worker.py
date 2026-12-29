"""Async worker that drains ``mempalace_kg_extraction_queue``.

The worker pulls drawer_ids from the postgres queue, calls the LLM
extractor on each drawer's text, and writes the resulting triples into
the AGE knowledge graph via a per-coroutine connection from an
``AsyncConnectionPool``.

Concurrency model:
  - One ``httpx.AsyncClient`` shared across the loop.
  - ``asyncio.Semaphore(max_concurrency)`` caps in-flight LLM calls so
    we never overrun ``llama-server --parallel N``.
  - Postgres I/O uses psycopg3 ``AsyncConnectionPool``. Each coroutine
    acquires its own connection for queue ops and AGE triple writes, so
    there is no global write lock. Pool size matches the LLM concurrency
    cap so the worker can overlap N drawer extractions with N writes.

Queue claim uses ``FOR UPDATE SKIP LOCKED`` so multiple worker
processes (or threads) can drain the queue without colliding.

Migration note: this module previously serialized triple writes through
a single psycopg2 connection wrapped in an ``asyncio.Lock``. After
``llm_refine`` ReDoS fix #206 raised the LLM throughput ~10×, that lock
became the binding constraint. The pool-per-coroutine design replaces
both the lock and the per-call ``asyncio.to_thread`` hop.

The CLI entry point is exposed as ``mempalace-kg-extract`` via
pyproject.toml; see ``cli_main`` at the bottom of this module.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import socket
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from .kg_llm_extractor import extract_triples_or_none
from .knowledge_graph_age import _cypher_literal, _inline_cypher_params

# Canonical predicate mapping (mempalace #281). The seam is a pure, env-gated
# decision function: when PALACE_KG_CANONICAL_MAPPING is unset (default),
# map_for_write returns pass-through, so importing it changes nothing until
# the flag is flipped. The modules now live inside the mempalace package
# (ported from palace-daemon in #281) so the import is package-relative and
# immune to PYTHONPATH stripping in mempalace/__init__.py. The try/except
# stays as defense-in-depth for older mid-migration deploys; in modern
# installs the relative import always resolves.
try:
    from .kg_canonical_writepass import MappedPredicate, map_for_write
except ImportError:

    @dataclass(frozen=True)
    class MappedPredicate:
        relation_type: Optional[str]
        raw_relation_type: Optional[str]
        dropped: bool
        mapped: bool

    def map_for_write(raw_predicate: str) -> "MappedPredicate":
        """Identity fallback when palace-daemon's canonical mapper isn't importable."""
        return MappedPredicate(
            relation_type=raw_predicate,
            raw_relation_type=None,
            dropped=False,
            mapped=False,
        )


logger = logging.getLogger("mempalace.kg_triple_worker")


DEFAULT_ENDPOINT = "http://familiar:11436"
DEFAULT_MODEL = "phi-4-mini"
DEFAULT_BATCH_SIZE = 20
DEFAULT_POLL_INTERVAL = 30
DEFAULT_CONCURRENCY = 24
DEFAULT_TRIPLE_CONFIDENCE = 0.7

# Claim lease / visibility-timeout. A row that was claimed (started_at set)
# but never completed or errored is presumed orphaned by a dead worker once
# its claim is older than this, and becomes re-claimable. The success path
# sets completed_at and the error path resets started_at, so this only ever
# recovers HARD deaths (SIGKILL, host OOM, dropped connection) where no Python
# handler ran. It must comfortably exceed the longest time a live worker holds
# a row mid-flight, otherwise a slow-but-alive worker's batch could be stolen
# and double-processed. Override via MEMPALACE_KG_CLAIM_LEASE_SECONDS.
# How often a drawer whose edges the database refuses is claimed again, a model call each time, before its row is
# completed with the error.
MAX_WRITE_ATTEMPTS = 3
DEFAULT_CLAIM_LEASE_SECONDS = 900  # 15 min
try:
    CLAIM_LEASE_SECONDS = int(
        os.getenv("MEMPALACE_KG_CLAIM_LEASE_SECONDS", str(DEFAULT_CLAIM_LEASE_SECONDS))
    )
except ValueError:
    # A bad value (empty, float, "15m") must not crash module import — fall
    # back to the default, mirroring hook.py's PALACE_MCP_TIMEOUT handling.
    logger.warning(
        "MEMPALACE_KG_CLAIM_LEASE_SECONDS is not an integer; falling back to default %ds",
        DEFAULT_CLAIM_LEASE_SECONDS,
    )
    CLAIM_LEASE_SECONDS = DEFAULT_CLAIM_LEASE_SECONDS

# The ``error`` of a row completed after a model call that gave nothing to go by: its edges, if it has any, are of the
# drawer's earlier text. Completed, not left open: with the model down, open rows would be claimed again without end.
NO_ANSWER = "no usable model reply; earlier edges kept"

AGE_GRAPH_NAME = "mempalace_kg"
# Same dollar-quote tag KnowledgeGraphAGE uses for its synchronous writes.
# Kept in sync so adversarial-value checks in ``_cypher_literal`` apply
# uniformly across both paths.
_AGE_DQ_TAG = "mp_age_q"
_AGE_DQ_OPEN = f"${_AGE_DQ_TAG}$"
_AGE_DQ_CLOSE = f"${_AGE_DQ_TAG}$"


# Retry knobs for transient psycopg failures during ``add_triple``. The
# claim-lease (CLAIM_LEASE_SECONDS, default 900) only reclaims drawers
# from dead workers — it's a 15-minute floor on recovery latency. A
# connection blip (postgres OOM-restart, network glitch, statement
# timeout) on a live worker shouldn't pay that cost; within-worker retry
# closes the gap. See techempower-org/mempalace#298.
_ADD_TRIPLE_MAX_ATTEMPTS = int(os.environ.get("PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS", "3"))
_ADD_TRIPLE_RETRY_BACKOFFS_S = (2.0, 4.0, 6.0)


# ── Postgres helpers ──────────────────────────────────────────────────


def _load_psycopg2():
    """Return the psycopg driver. Name retained for monkeypatch compat.

    Driver is now psycopg3 (``import psycopg``); the public surface used
    here (``connect``, ``%s`` placeholders, ``errors``) is the same as
    psycopg2 from this module's point of view.
    """
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "kg_triple_worker requires the psycopg driver. "
            'Install with: pip install "mempalace[kg-extract]"'
        ) from exc
    return psycopg


@dataclass
class _ClaimedDrawer:
    drawer_id: str
    wing: Optional[str]
    room: Optional[str]
    # When the row was queued, as claimed. A re-mine queues it again with a new time, so this names the text the
    # claim is for.
    queued_at: Any = None
    # What its last claim ended with; a re-mine clears it.
    error: Optional[str] = None


_CLAIM_SQL = """
    UPDATE mempalace_kg_extraction_queue q
    SET started_at = NOW(), worker_id = %s
    FROM (
        SELECT drawer_id
        FROM mempalace_kg_extraction_queue
        WHERE completed_at IS NULL
          AND (started_at IS NULL OR started_at < NOW() - make_interval(secs => %s))
        ORDER BY queued_at
        LIMIT %s
        FOR UPDATE SKIP LOCKED
    ) sub
    WHERE q.drawer_id = sub.drawer_id
    RETURNING q.drawer_id, q.wing, q.room, q.queued_at, q.error
"""


async def _claim_batch_async(
    conn, worker_id: str, batch_size: int, lease_seconds: int = CLAIM_LEASE_SECONDS
) -> list[_ClaimedDrawer]:
    """Atomically claim up to ``batch_size`` queued drawers via async conn.

    Uses ``FOR UPDATE SKIP LOCKED`` so concurrent workers split the queue
    without blocking each other or claiming the same row twice. Rows whose
    claim is older than ``lease_seconds`` (orphaned by a dead worker) are
    re-claimable — see ``CLAIM_LEASE_SECONDS``.
    """
    async with conn.cursor() as cur:
        await cur.execute(_CLAIM_SQL, (worker_id, lease_seconds, batch_size))
        rows = await cur.fetchall()
    await conn.commit()
    return [_ClaimedDrawer(*r) for r in rows]


def _claim_batch(
    conn, worker_id: str, batch_size: int, lease_seconds: int = CLAIM_LEASE_SECONDS
) -> list[_ClaimedDrawer]:
    """Synchronous claim path. Kept for the test surface and any caller
    that holds a sync connection (e.g. ``get_status`` below)."""
    with conn.cursor() as cur:
        cur.execute(_CLAIM_SQL, (worker_id, lease_seconds, batch_size))
        rows = cur.fetchall()
    conn.commit()
    return [_ClaimedDrawer(*r) for r in rows]


async def _fetch_drawer_text_async(conn, drawer_id: str) -> Optional[str]:
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT document FROM mempalace_drawers WHERE id = %s LIMIT 1",
            (drawer_id,),
        )
        row = await cur.fetchone()
    return row[0] if row else None


async def _fetch_drawer_text_and_metadata_async(
    conn, drawer_id: str
) -> tuple[Optional[str], Optional[dict]]:
    """Return (document, metadata) for ``drawer_id`` or (None, None) if missing.

    Companion to ``_fetch_drawer_text_async`` used by the SPOC temporal
    pipeline (techempower-org/mempalace#161): the metadata blob carries the
    drawer's ``timestamp`` / ``filed_at`` from the upstream mining or
    conversation stage, which we map to ``valid_from`` on every extracted
    triple. A drawer without those keys still extracts cleanly — the worker
    just omits the auto-derived ``valid_from``.
    """
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT document, metadata FROM mempalace_drawers WHERE id = %s LIMIT 1",
            (drawer_id,),
        )
        row = await cur.fetchone()
    if not row:
        return None, None
    document = row[0]
    metadata = row[1]
    if isinstance(metadata, str):
        # psycopg occasionally returns jsonb as text depending on type cast;
        # tolerate both so downstream code can use a dict consistently.
        try:
            import json as _json

            metadata = _json.loads(metadata) if metadata else {}
        except (ValueError, TypeError):
            metadata = {}
    return document, metadata if isinstance(metadata, dict) else {}


def _fetch_drawer_text(conn, drawer_id: str) -> Optional[str]:
    """Return the ``document`` column for ``drawer_id``, or None if absent."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT document FROM mempalace_drawers WHERE id = %s LIMIT 1",
            (drawer_id,),
        )
        row = cur.fetchone()
    return row[0] if row else None


# Metadata keys, in priority order, that the worker maps to a triple's
# ``valid_from`` when the LLM extractor didn't supply one. ``timestamp``
# is the standard sweeper / convo_miner field; ``filed_at`` is the older
# diary stamp; ``session_created_at`` covers opencode adapters. First
# non-empty wins. Centralized so a future format change has one edit
# point. See techempower-org/mempalace#161 for the SPOC rollout.
_DRAWER_TIMESTAMP_KEYS = ("timestamp", "filed_at", "session_created_at")


def _derive_valid_from(metadata: Optional[dict]) -> Optional[str]:
    """Pull the drawer's authored time from metadata for SPOC valid_from.

    Returns the first non-empty string value found at one of
    ``_DRAWER_TIMESTAMP_KEYS``. Returns ``None`` when no candidate key is
    populated — in that case the triple is written with an open
    ``valid_from`` (NULL), which read paths already treat as "active
    since forever" (see ``KnowledgeGraphAGE.query_triples`` as_of
    semantics). Sanitization happens at the AGE layer
    (``sanitize_iso_temporal``); this helper only selects the candidate.
    """
    if not isinstance(metadata, dict):
        return None
    for key in _DRAWER_TIMESTAMP_KEYS:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


async def _mark_completed_async(
    conn, drawer_id: str, triple_count: int, queued_at: Any = None, error: Optional[str] = None
) -> bool:
    """Complete the row, with the ``error`` it ended with if any, and commit what the transaction holds. With
    ``queued_at``, only while the row is still queued as of then: False when a re-mine queued it again since, or
    another worker completed it. The transaction is rolled back then, the edge writes in it too."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE mempalace_kg_extraction_queue
            SET completed_at = NOW(),
                triples_extracted = %s,
                error = %s
            WHERE drawer_id = %s AND completed_at IS NULL
              AND queued_at = COALESCE(%s::timestamptz, queued_at)
            """,
            (triple_count, error, drawer_id, queued_at),
        )
        done = cur.rowcount > 0
    await (conn.commit() if done else conn.rollback())
    return done


def _mark_completed(conn, drawer_id: str, triple_count: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE mempalace_kg_extraction_queue
            SET completed_at = NOW(),
                triples_extracted = %s,
                error = NULL
            WHERE drawer_id = %s
            """,
            (triple_count, drawer_id),
        )
    conn.commit()


async def _mark_error_async(conn, drawer_id: str, message: str, queued_at: Any = None) -> None:
    """Record the error and leave the row to be claimed again; not a row that is complete, or (with ``queued_at``)
    that was queued again since."""
    short = (message or "")[:500]
    async with conn.cursor() as cur:
        await cur.execute(
            """
            UPDATE mempalace_kg_extraction_queue
            SET error = %s, started_at = NULL, queued_at = NOW()
            WHERE drawer_id = %s AND completed_at IS NULL
              AND queued_at = COALESCE(%s::timestamptz, queued_at)
            """,
            (short, drawer_id, queued_at),
        )
    await conn.commit()


def _mark_error(conn, drawer_id: str, message: str) -> None:
    """Record an error and unset started_at so the row becomes claimable again.

    Keep ``worker_id`` populated so callers can spot a row that keeps
    getting picked up by the same worker (and abandon it manually if a
    poison-pill drawer is jamming the queue).
    """
    short = (message or "")[:500]
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE mempalace_kg_extraction_queue
            SET error = %s, started_at = NULL, queued_at = NOW()
            WHERE drawer_id = %s
              AND COALESCE(triples_extracted, 0) = 0
            """,
            (short, drawer_id),
        )
    conn.commit()


def _seed_backfill_sql(limit: Optional[int]) -> tuple[str, tuple]:
    sql = """
        INSERT INTO mempalace_kg_extraction_queue (drawer_id, wing, room)
        SELECT id, wing, room
        FROM mempalace_drawers
        WHERE id NOT IN (
            SELECT drawer_id FROM mempalace_kg_extraction_queue
            WHERE completed_at IS NOT NULL
        )
    """
    params: tuple = ()
    if limit is not None:
        sql = sql + " LIMIT %s"
        params = (limit,)
    sql = sql + " ON CONFLICT (drawer_id) DO NOTHING"
    return sql, params


async def _seed_backfill_async(conn, limit: Optional[int] = None) -> int:
    sql, params = _seed_backfill_sql(limit)
    async with conn.cursor() as cur:
        await cur.execute(sql, params)
        seeded = cur.rowcount
    await conn.commit()
    return seeded


def _seed_backfill(conn, limit: Optional[int] = None) -> int:
    """Insert every drawer not yet in the queue.

    Re-enqueue is idempotent via ``ON CONFLICT DO NOTHING`` against the
    drawer_id primary key, so a backfill that runs twice doesn't double
    the queue depth.
    """
    sql, params = _seed_backfill_sql(limit)
    with conn.cursor() as cur:
        cur.execute(sql, params)
        seeded = cur.rowcount
    conn.commit()
    return seeded


_STATUS_SQL = """
    SELECT
        COUNT(*) FILTER (WHERE completed_at IS NULL AND started_at IS NULL) AS queue_depth,
        COUNT(*) FILTER (WHERE started_at IS NOT NULL AND completed_at IS NULL) AS in_progress,
        COUNT(*) FILTER (
            WHERE completed_at IS NOT NULL
              AND completed_at >= NOW() - INTERVAL '24 hours'
        ) AS completed_today,
        COUNT(*) FILTER (WHERE error IS NOT NULL) AS errors_total,
        COALESCE(
            SUM(triples_extracted) FILTER (
                WHERE completed_at >= NOW() - INTERVAL '5 minutes'
            ),
            0
        ) AS triples_5m,
        COUNT(*) FILTER (
            WHERE completed_at >= NOW() - INTERVAL '5 minutes'
        ) AS drawers_5m,
        COUNT(*) FILTER (
            WHERE completed_at IS NULL
              AND started_at IS NOT NULL
              AND started_at < NOW() - make_interval(secs => %s)
        ) AS stale_reclaimable
    FROM mempalace_kg_extraction_queue
"""


def _status_row_to_dict(row: tuple) -> dict:
    (
        queue_depth,
        in_progress,
        completed_today,
        errors_total,
        triples_5m,
        drawers_5m,
        stale_reclaimable,
    ) = row
    drawers_per_min = (drawers_5m or 0) / 5.0
    return {
        "queue_depth": int(queue_depth or 0),
        "in_progress": int(in_progress or 0),
        "completed_today": int(completed_today or 0),
        "errors_total": int(errors_total or 0),
        "triples_extracted_5m": int(triples_5m or 0),
        "drawers_per_min_5m": round(drawers_per_min, 2),
        # Orphaned-and-eligible: claimed but neither completed nor errored,
        # past the lease — the lease reclaim will pick these up. A nonzero
        # value surfaces worker deaths that the self-healing path is recovering.
        "stale_reclaimable": int(stale_reclaimable or 0),
    }


def _status_snapshot(conn) -> dict:
    """Return queue depth, in-progress, completed-today, and error counts."""
    with conn.cursor() as cur:
        cur.execute(_STATUS_SQL, (CLAIM_LEASE_SECONDS,))
        row = cur.fetchone()
    return _status_row_to_dict(row)


# ── Connection pool wrapper ───────────────────────────────────────────


class _SyncConnPool:
    """Async psycopg3 connection pool with an asynccontextmanager façade.

    Wraps ``psycopg_pool.AsyncConnectionPool``. The class name is kept
    from the psycopg2 era so test factories (``pool_factory=lambda dsn,
    mn, mx: ...``) keep their existing call shape. Internally each
    coroutine gets its own connection — there is no longer a global
    write lock.

    Pool sizing convention: ``min_size`` is steady-state idle capacity;
    ``max_size`` should match the LLM concurrency cap so the worker can
    keep N writes overlapping with N LLM calls.

    AGE per-connection setup (``LOAD 'age'`` + ``search_path``) runs on
    every fresh connection via the pool's ``configure`` callback. The
    overhead is paid once per connection lifetime, not per write.
    """

    def __init__(self, dsn: str, min_size: int = 2, max_size: int = 32):
        _load_psycopg2()
        from psycopg_pool import AsyncConnectionPool

        async def _configure(conn) -> None:
            # AGE requires LOAD + search_path on every new connection
            # before any cypher() call resolves. Run them in autocommit
            # so the SET sticks across transactions on this connection.
            await conn.set_autocommit(True)
            async with conn.cursor() as cur:
                await cur.execute("LOAD 'age'")
                await cur.execute('SET search_path = ag_catalog, "$user", public')
            await conn.set_autocommit(False)

        self._pool = AsyncConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            configure=_configure,
            open=False,
        )
        self._opened = False

    async def open(self) -> None:
        if not self._opened:
            await self._pool.open()
            await self._pool.wait()
            self._opened = True

    async def aclose(self) -> None:
        try:
            await self._pool.close()
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        """Synchronous close shim for test fakes / sync teardown paths."""
        try:
            asyncio.get_event_loop().run_until_complete(self.aclose())
        except RuntimeError:
            # No running loop available (we're being torn down already).
            pass

    @asynccontextmanager
    async def conn(self):
        await self.open()
        async with self._pool.connection() as conn:
            yield conn


# ── A drawer's extracted edges ───────────────────────────────────────
#
# Both write paths mark each edge they write with ``source`` and ``context``, both ``drawer:<id>``. That pair is what
# tells a drawer's extracted edges from everything else: ``kg_add`` stores the bare drawer id as ``source``, and
# refuses the pair.

_RELATION_TABLE = f'"{AGE_GRAPH_NAME}"."RELATION"'
_CONTEXT = """ag_catalog.agtype_access_operator(VARIADIC ARRAY[properties, '"context"'::ag_catalog.agtype])"""
_SOURCE = _CONTEXT.replace('"context"', '"source"')
CONTEXT_INDEX = "idx_relation_context"
CONTEXT_INDEX_SQL = (
    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {CONTEXT_INDEX} ON {_RELATION_TABLE} (({_CONTEXT}))"
)
_DROP_CONTEXT_INDEX_SQL = f'DROP INDEX CONCURRENTLY IF EXISTS "{AGE_GRAPH_NAME}"."{CONTEXT_INDEX}"'
# (the table is there, the index is valid; None: no index)
_CONTEXT_INDEX_STATE_SQL = (
    "SELECT to_regclass(%s) IS NOT NULL, (SELECT i.indisvalid FROM pg_index i "
    "JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = %s)"
)
CONTEXT_INDEX_LOCK = "mempalace.kg.idx_relation_context"
# How long the build waits for transactions older than itself. Writers do not queue behind it meanwhile.
_INDEX_LOCK_TIMEOUT = "60s"

# Plain SQL on AGE's label table, as KnowledgeGraphAGE._delete_drawer_mentions does: a Cypher MATCH on an edge property
# reads every edge of the graph.
_OF_DRAWER = f"WHERE {_CONTEXT} = %s::ag_catalog.agtype AND {_SOURCE} = %s::ag_catalog.agtype"
DELETE_DRAWER_EDGES_SQL = f"DELETE FROM {_RELATION_TABLE} {_OF_DRAWER}"


def drawer_edge_params(drawer_id: str) -> tuple:
    mark = json.dumps(f"drawer:{drawer_id}")
    return (mark, mark)


async def delete_drawer_edges(cur: Any, drawer_id: str) -> None:
    """Delete the RELATION edges extracted from this drawer's earlier text, in the caller's transaction. AGE makes
    the table with the first edge, so a new graph has none to delete from."""
    await cur.execute("SELECT to_regclass(%s) IS NOT NULL", (_RELATION_TABLE,))
    row = await cur.fetchone()
    if row and row[0] is True:
        await cur.execute(DELETE_DRAWER_EDGES_SQL, drawer_edge_params(drawer_id))


async def drawer_edges_mark(cur: Any, drawer_id: str) -> str:
    """A mark of the edges :func:`delete_drawer_edges` would delete now, "" for none. AGE never gives an edge id
    twice, so the mark is the same only while they are the same edges; closing one keeps its id."""
    await cur.execute("SELECT to_regclass(%s) IS NOT NULL", (_RELATION_TABLE,))
    row = await cur.fetchone()
    if not row or row[0] is not True:
        return ""
    await cur.execute(
        "SELECT COALESCE(md5(string_agg(id::text, ',' ORDER BY id::text)), '') "
        f"FROM {_RELATION_TABLE} {_OF_DRAWER}",
        drawer_edge_params(drawer_id),
    )
    return (await cur.fetchone())[0]


async def _context_index_state(cur: Any) -> tuple:
    await cur.execute(_CONTEXT_INDEX_STATE_SQL, (_RELATION_TABLE, AGE_GRAPH_NAME, CONTEXT_INDEX))
    return await cur.fetchone()


async def _build_context_index(cur: Any) -> bool:
    """Build the index on an autocommit connection of its own (CONCURRENTLY runs in no transaction). False when
    another process is building it: that index is invalid until it is done, and must not be taken for a leftover."""
    await cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (CONTEXT_INDEX_LOCK,))
    if (await cur.fetchone())[0] is not True:
        return False
    await cur.execute(f"SET lock_timeout = '{_INDEX_LOCK_TIMEOUT}'")
    await cur.execute("SET statement_timeout = 0")
    table, valid = await _context_index_state(cur)  # again, now that no one else changes it
    if not table:
        await cur.execute("SELECT ag_catalog.create_elabel(%s, 'RELATION')", (AGE_GRAPH_NAME,))
    if valid is False:  # what a build that was cut off leaves; IF NOT EXISTS would keep it
        await cur.execute(_DROP_CONTEXT_INDEX_SQL)
    await cur.execute(CONTEXT_INDEX_SQL)
    return True


async def ensure_context_index(pool: Any) -> bool:
    """Install the index :func:`delete_drawer_edges` finds its rows by; True when it is there. The deletes are right
    without it, but each then reads the whole RELATION table, so a failure is a warning and never stops the worker.

    Built CONCURRENTLY: a plain CREATE INDEX blocks every write of an edge until it is done, and queues them behind
    itself while it waits (#556). The start waits for the build, and at most ``_INDEX_LOCK_TIMEOUT`` for each older
    transaction; a build cut off there leaves an invalid index, which the next start drops and builds again."""
    why = "another process is building it"
    try:
        async with pool.conn() as conn:
            async with conn.cursor() as cur:
                _table, valid = await _context_index_state(cur)
            await conn.commit()
            if valid:
                return True
            try:
                await conn.set_autocommit(True)
                async with conn.cursor() as cur:
                    if await _build_context_index(cur):
                        return True
            finally:
                # the advisory lock and the timeouts go with the connection; the pool opens another
                await conn.close()
    except Exception as e:  # noqa: BLE001 — class name only: the gateway runner's logs carry no more
        why = type(e).__name__
    logger.warning(
        "index %s not installed (%s): each drawer's old edges are found by a full scan of RELATION",
        CONTEXT_INDEX,
        why,
    )
    return False


# ── KG write façade ──────────────────────────────────────────────────


def _add_triple_cypher(
    subject: str,
    predicate: str,
    object_: str,
    *,
    source: Optional[str],
    valid_from: Optional[str],
    confidence: float,
    raw_relation_type: Optional[str] = None,
    context: Optional[str] = None,
    extractor: Optional[str] = None,
) -> str:
    """Render the inlined Cypher source for a single ``add_triple`` write.

    Sanitization here is structural — values pass through ``_cypher_literal``
    which rejects any string carrying the AGE outer dollar-quote tag.
    Upstream callers (``extract_triples_or_none``) already strip nothing extra,
    so a hostile LLM output that happens to embed ``$mp_age_q$`` will
    fail loudly here rather than escape the SQL boundary.

    ``context`` is the SPOC anchor (techempower-org/mempalace#161) — set
    by the worker to ``drawer:{drawer_id}`` on every auto-extracted
    triple so consumers can trace a fact back to its witnessing drawer.

    ``extractor`` names the model and prompt that produced the edge. It is
    omitted when None (the local worker's default), so that path renders
    the same Cypher as before; the gateway runner sets it so its edges can
    be counted and removed as a set (``kg_gateway_runner --rollback-edges``).
    """
    # Build the property map keys dynamically — a Cypher property map
    # rejects bare ``NULL`` as a value (``SyntaxError: a name constant is
    # expected``), so omit any key whose value is None. The omitted property
    # reads back as NULL via ``r.source``/``r.valid_from``, which matches
    # the open-interval semantics the rest of the API already assumes.
    prop_pairs = [
        "relation_type: $rt",
        "confidence: $conf",
    ]
    params = {
        "subj": subject,
        "obj": object_,
        "rt": predicate,
        "conf": confidence,
    }
    if source is not None:
        prop_pairs.append("source: $src")
        params["src"] = source
    if valid_from is not None:
        prop_pairs.append("valid_from: $vf")
        params["vf"] = valid_from
    if raw_relation_type is not None:
        prop_pairs.append("raw_relation_type: $rrt")
        params["rrt"] = raw_relation_type
    if context is not None:
        prop_pairs.append("context: $ctx")
        params["ctx"] = context
    if extractor is not None:
        prop_pairs.append("extractor: $ext")
        params["ext"] = extractor

    cypher = f"""
        MERGE (s:Entity {{name: $subj}})
        MERGE (o:Entity {{name: $obj}})
        CREATE (s)-[r:RELATION {{
            {", ".join(prop_pairs)}
        }}]->(o)
    """
    return _inline_cypher_params(cypher, params)


@dataclass
class _KGHandle:
    """Async triple writer backed by the worker's connection pool.

    Each ``add_triple`` call grabs its own connection from the pool, so
    there is no shared cursor and therefore no need for an
    ``asyncio.Lock``. Up to ``pool.max_size`` writes are in flight
    concurrently — the binding constraint moves back to LLM throughput
    or postgres CPU, never the worker.
    """

    pool: Any
    # The gateway runner's logs carry drawer fingerprints and exception classes only; the local
    # worker keeps its detailed retry lines (default).
    log_safe: bool = False

    async def add_triple(
        self,
        subject: str,
        predicate: str,
        object_: str,
        *,
        source: str,
        valid_from: Optional[str] = None,
        confidence: float = DEFAULT_TRIPLE_CONFIDENCE,
        raw_relation_type: Optional[str] = None,
        context: Optional[str] = None,
        extractor: Optional[str] = None,
    ) -> None:
        sql = self.add_triple_sql(
            subject,
            predicate,
            object_,
            source=source,
            valid_from=valid_from,
            confidence=confidence,
            raw_relation_type=raw_relation_type,
            context=context,
            extractor=extractor,
        )
        await _execute_with_retry(self.pool, sql, drawer_hint=source, log_safe=self.log_safe)

    def add_triple_sql(
        self,
        subject: str,
        predicate: str,
        object_: str,
        *,
        source: str,
        valid_from: Optional[str] = None,
        confidence: float = DEFAULT_TRIPLE_CONFIDENCE,
        raw_relation_type: Optional[str] = None,
        context: Optional[str] = None,
        extractor: Optional[str] = None,
    ) -> str:
        """The one statement ``add_triple`` sends, validated and rendered, unsent: both workers
        send it inside a transaction of their own (a drawer's writes and its completion
        commit together). Raises ValueError on a value carrying the outer dollar-quote tag."""
        # Defense in depth: reject any value carrying the AGE outer
        # dollar-quote tag before the inlining step. ``_cypher_literal``
        # raises ValueError on hit; we let it bubble up so callers see
        # the offending triple.
        _cypher_literal(subject)
        _cypher_literal(object_)
        _cypher_literal(predicate)
        if source is not None:
            _cypher_literal(source)
        if valid_from is not None:
            _cypher_literal(valid_from)
        if raw_relation_type is not None:
            _cypher_literal(raw_relation_type)
        if context is not None:
            _cypher_literal(context)
        if extractor is not None:
            _cypher_literal(extractor)

        cypher_inlined = _add_triple_cypher(
            subject,
            predicate,
            object_,
            source=source,
            valid_from=valid_from,
            confidence=confidence,
            raw_relation_type=raw_relation_type,
            context=context,
            extractor=extractor,
        )
        # AGE expects cypher() first arg as a single-quoted string literal
        # ("name constant"). psycopg3 binds %s as a server-side $1 param
        # which AGE rejects. Render the graph name inline as a literal.
        # AGE_GRAPH_NAME is a module constant validated below.
        return (
            f"SELECT * FROM cypher('{AGE_GRAPH_NAME}', "
            f"{_AGE_DQ_OPEN}{cypher_inlined}{_AGE_DQ_CLOSE}) "
            f"AS (ok agtype)"
        )


async def _execute_with_retry(
    pool: Any,
    sql: str,
    *,
    drawer_hint: Optional[str] = None,
    log_safe: bool = False,
    max_attempts: int = _ADD_TRIPLE_MAX_ATTEMPTS,
    backoffs_s: tuple = _ADD_TRIPLE_RETRY_BACKOFFS_S,
) -> None:
    """Run ``sql`` in a transaction of its own (:func:`_in_transaction`)."""

    async def work(conn: Any) -> None:
        async with conn.cursor() as cur:
            await cur.execute(sql)
        await conn.commit()

    await _in_transaction(
        pool,
        work,
        drawer_hint=drawer_hint,
        log_safe=log_safe,
        max_attempts=max_attempts,
        backoffs_s=backoffs_s,
    )


def _is_transient(e: Exception) -> bool:
    """Whether ``e`` is one of the two driver errors a retry can fix. Without the driver (a pool of the caller's
    own, as in the tests) no such error exists, so its absence never hides ``e``."""
    try:
        psycopg = _load_psycopg2()
    except RuntimeError:
        return False
    return isinstance(e, (psycopg.OperationalError, psycopg.InterfaceError))


async def _in_transaction(
    pool: Any,
    work: Callable[[Any], Awaitable[Any]],
    *,
    drawer_hint: Optional[str],
    log_safe: bool,
    max_attempts: int,
    backoffs_s: tuple,
) -> Any:
    """``await work(conn)``, which ends its own transaction, with retry on transient psycopg errors.

    Catches :class:`psycopg.OperationalError` and :class:`psycopg.InterfaceError` —
    the two error families that fire when the server drops a connection
    mid-statement (network blip, postgres OOM-restart, statement_timeout). A
    fresh pool connection is requested on each retry; the pool's
    ``discarding closed connection`` warning is the expected sibling log
    line. Other exceptions propagate immediately (cypher syntax, value
    validation, ``psycopg.errors.DataError``, etc.) — those won't be
    fixed by retrying.

    Backoff is linear (2s, 4s, 6s by default — 12s upper bound) which is
    much faster than the 15-minute claim-lease the worker falls back to
    when a drawer is fully abandoned. See techempower-org/mempalace#298.

    ``drawer_hint`` is forwarded into the retry log line so operators can
    cross-reference which drawer's writes are bouncing. With ``log_safe`` the
    line carries a fingerprint of the hint and the exception class instead of
    the raw hint and the exception message.
    """
    if log_safe:
        import hashlib

        hint = (drawer_hint or "").split("drawer:", 1)[-1]
        drawer_log = "fp:" + hashlib.sha256(hint.encode()).hexdigest()[:12]
    else:
        drawer_log = drawer_hint
    last_exc: Optional[BaseException] = None
    for attempt in range(max_attempts):
        try:
            async with pool.conn() as conn:
                return await work(conn)
        except Exception as e:
            if not _is_transient(e):
                raise
            last_exc = e
            if attempt == max_attempts - 1:
                logger.warning(
                    "add_triple transient failure (final attempt %d/%d) drawer=%s: %s",
                    attempt + 1,
                    max_attempts,
                    drawer_log,
                    type(e).__name__ if log_safe else e,
                )
                raise
            sleep_s = backoffs_s[min(attempt, len(backoffs_s) - 1)]
            logger.warning(
                "add_triple transient failure (attempt %d/%d) drawer=%s, retrying in %.1fs: %s",
                attempt + 1,
                max_attempts,
                drawer_log,
                sleep_s,
                type(e).__name__ if log_safe else e,
            )
            await asyncio.sleep(sleep_s)
    # Unreachable — the loop either returns or raises.
    if last_exc is not None:  # pragma: no cover
        raise last_exc


async def _replace_edges(
    pool: Any, drawer: _ClaimedDrawer, writes: list[str], extracted: int
) -> bool:
    """One transaction: delete the edges extracted from the drawer's earlier text, send ``writes``, complete the
    row. Any failure undoes all of it, and so does a row that is no longer as claimed (False)."""

    async def work(conn: Any) -> bool:
        async with conn.cursor() as cur:
            await delete_drawer_edges(cur, drawer.drawer_id)
            for sql in writes:
                await cur.execute(sql)
        return await _mark_completed_async(conn, drawer.drawer_id, extracted, drawer.queued_at)

    return await _in_transaction(
        pool,
        work,
        drawer_hint=f"drawer:{drawer.drawer_id}",
        log_safe=False,
        max_attempts=_ADD_TRIPLE_MAX_ATTEMPTS,
        backoffs_s=_ADD_TRIPLE_RETRY_BACKOFFS_S,
    )


async def _write_failed(pool: Any, drawer: _ClaimedDrawer, e: Exception) -> None:
    """Leave the row to be claimed again, with the count of its write attempts in its error, or complete it with
    that error after the last. Its earlier edges stand."""
    m = re.match(r"write attempt (\d+) failed", drawer.error or "")
    attempt = int(m.group(1)) + 1 if m else 1
    error = f"write attempt {attempt} failed: {e}"[:500]
    async with pool.conn() as conn:
        if attempt < MAX_WRITE_ATTEMPTS:
            await _mark_error_async(conn, drawer.drawer_id, error, drawer.queued_at)
        else:
            await _mark_completed_async(conn, drawer.drawer_id, 0, drawer.queued_at, error=error)


def _open_age_kg(dsn: str):
    """Open a KnowledgeGraphAGE — separated for tests to monkey-patch.

    Retained for callers that still want the synchronous KG handle (the
    worker no longer uses it on the write hot path).
    """
    from .knowledge_graph_age import KnowledgeGraphAGE

    return KnowledgeGraphAGE(dsn)


# ── Worker loop ──────────────────────────────────────────────────────


@dataclass
class WorkerStats:
    """Lightweight in-process counters that wrap the queue table snapshot."""

    started_at: float = field(default_factory=time.time)
    drawers_processed: int = 0
    triples_written: int = 0
    errors: int = 0

    def snapshot(self) -> dict:
        elapsed = max(time.time() - self.started_at, 1e-6)
        return {
            "uptime_seconds": round(elapsed, 1),
            "drawers_processed": self.drawers_processed,
            "triples_written": self.triples_written,
            "errors": self.errors,
            "drawers_per_min_inprocess": round((self.drawers_processed / elapsed) * 60.0, 2),
        }


async def _extract_under_sem(
    http_client: Any,
    endpoint: str,
    model: str,
    text: str,
    sem: asyncio.Semaphore,
) -> Optional[list]:
    """LLM-only step. Holds an ``sem`` slot for the HTTP call duration.

    Pulled out of ``_process_one`` so the sem release happens before any
    triple writes start — DB writes shouldn't occupy an LLM slot.
    """
    async with sem:
        return await extract_triples_or_none(http_client, endpoint, model, text)


async def _process_one(
    pool: Any,
    http_client: Any,
    endpoint: str,
    model: str,
    kg: _KGHandle,
    drawer: _ClaimedDrawer,
    sem: asyncio.Semaphore,
    stats: WorkerStats,
) -> None:
    """Drive one drawer through fetch → LLM → triple writes → mark-completed.

    Sem narrowing: the semaphore is only held during the LLM call (see
    ``_extract_under_sem``). Triple writes and the completed-mark run
    outside the sem, so a slow DB write never starves a free LLM slot.

    The new edges replace the ones of the drawer's earlier text in the
    transaction that completes the row (:func:`_replace_edges`), so a drawer
    has the edges of one text, whole. A failed write leaves the old ones and
    the row open, to be claimed again (``MAX_WRITE_ATTEMPTS``). A failed model call (``None``) keeps
    them too: the row is completed with ``NO_ANSWER`` as its error, and the
    next re-mine extracts it again. A drawer queued again meanwhile is left
    to its new claim, unwritten.
    """
    try:
        async with pool.conn() as conn:
            text, drawer_metadata = await _fetch_drawer_text_and_metadata_async(
                conn, drawer.drawer_id
            )

        # SPOC temporal scoping (#161): if the LLM extractor doesn't supply
        # a valid_from on a triple, fall back to the drawer's authored
        # time. This anchors auto-extracted facts to when they were
        # witnessed even when the LLM doesn't infer a date from the prose.
        derived_valid_from = _derive_valid_from(drawer_metadata)
        drawer_context = f"drawer:{drawer.drawer_id}"

        extracted: Optional[list] = []
        if text:
            extracted = await _extract_under_sem(http_client, endpoint, model, text, sem)

        writes = []
        for t in extracted or []:
            # Canonical mapping seam (mempalace #278). Default-OFF: the
            # identity fallback / palace-daemon's disabled path return the raw
            # predicate as relation_type with no raw_relation_type, so this is
            # byte-equivalent to pre-#278 behavior unless
            # PALACE_KG_CANONICAL_MAPPING is enabled.
            mapped = map_for_write(t.predicate)
            if mapped.dropped:
                # Code token / junk per the canonical mapper. Skip without
                # erroring so stats reflect only triples that actually landed.
                continue
            try:
                # Defense in depth: MappedPredicate.relation_type is typed
                # Optional[str]; the daemon's mapper guarantees non-None when
                # dropped=False, but a buggy mapper / future change could
                # violate that and a bare NULL would crash the Cypher property
                # map. Fall back to the raw predicate so a write still lands.
                writes.append(
                    kg.add_triple_sql(
                        t.subject,
                        mapped.relation_type or t.predicate,
                        t.object,
                        source=drawer_context,
                        valid_from=t.valid_from or derived_valid_from,
                        raw_relation_type=mapped.raw_relation_type,
                        context=drawer_context,
                    )
                )
            except ValueError as e:  # the literal check: a retry cannot help
                logger.warning(
                    "triple refused for drawer=%s triple=(%s,%s,%s): %s",
                    drawer.drawer_id,
                    t.subject,
                    t.predicate,
                    t.object,
                    e,
                )

        if text is None or extracted is None:
            # no such drawer, or no answer: nothing is known that could replace its edges
            async with pool.conn() as conn:
                done = await _mark_completed_async(
                    conn,
                    drawer.drawer_id,
                    0,
                    drawer.queued_at,
                    error=NO_ANSWER if extracted is None else None,
                )
        else:
            try:
                done = await _replace_edges(pool, drawer, writes, len(extracted))
            except Exception as e:  # noqa: BLE001
                logger.warning("edges of drawer=%s not written: %s", drawer.drawer_id, e)
                stats.errors += 1
                await _write_failed(pool, drawer, e)
                return
        if not done:
            logger.info(
                "drawer=%s queued again, or completed elsewhere, meanwhile; nothing written",
                drawer.drawer_id,
            )
            return
        stats.drawers_processed += 1
        stats.triples_written += len(extracted or [])
    except Exception as e:  # noqa: BLE001
        logger.exception("worker failed on drawer=%s", drawer.drawer_id)
        stats.errors += 1
        try:
            async with pool.conn() as conn:
                await _mark_error_async(conn, drawer.drawer_id, str(e), drawer.queued_at)
        except Exception:  # noqa: BLE001
            logger.exception("failed to mark error for drawer=%s", drawer.drawer_id)


async def _open_http_client(timeout: float = 60.0):
    import httpx

    return httpx.AsyncClient(timeout=timeout)


async def run_worker(  # noqa: C901 — producer/consumer orchestration + factories + lifecycle; complexity is the cost of streaming refill
    dsn: str,
    llm_endpoint: str = DEFAULT_ENDPOINT,
    model: str = DEFAULT_MODEL,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    poll_interval: int = DEFAULT_POLL_INTERVAL,
    max_concurrency: int = DEFAULT_CONCURRENCY,
    db_pool_size: Optional[int] = None,
    worker_id: Optional[str] = None,
    backfill: bool = False,
    backfill_limit: Optional[int] = None,
    once: bool = False,
    pool_factory: Optional[Callable[[str, int, int], Any]] = None,
    kg_factory: Optional[Callable[[Any], _KGHandle]] = None,
    http_client_factory: Optional[Callable[[], Awaitable[Any]]] = None,
    stats: Optional[WorkerStats] = None,
    stop_event: Optional[asyncio.Event] = None,
) -> WorkerStats:
    """Drain the extraction queue until cancelled (or ``once=True``).

    Concurrency model: a producer task tops up an ``asyncio.Queue`` of
    claimed drawers from the postgres queue whenever it dips below a
    low-water mark, while ``max_concurrency`` long-lived consumer tasks
    pull from that internal queue and call ``_process_one``. Replaces
    the old claim-batch → gather → claim-batch barrier so the slowest
    drawer in a batch can no longer stall the next claim cycle.

    Args:
        dsn: Postgres DSN for both the queue and ``mempalace_drawers``.
        llm_endpoint: Base URL for the OpenAI-compatible inference server.
        model: Model alias.
        batch_size: How many rows to claim per refill cycle. Also drives
            the internal queue's high-water mark (= batch_size) and
            low-water refill threshold (= batch_size // 2).
        poll_interval: Seconds to sleep when the queue is empty.
        max_concurrency: Cap on in-flight LLM calls (matches
            ``llama-server --parallel N``). Equals the number of
            persistent consumer tasks.
        db_pool_size: psycopg pool ``max_size``. Defaults to
            ``max_concurrency + 8`` so every in-flight LLM call has a
            write conn plus slack for the producer's claim/refill ops.
            Caller invariant: ``db_pool_size >= max_concurrency``.
        worker_id: Identifier written to ``worker_id`` on each claim.
            Defaults to ``hostname:pid:short-uuid``.
        backfill: If true, bulk-enqueue every uncompleted drawer before
            entering the normal claim loop.
        backfill_limit: Cap the number of rows seeded in backfill mode.
        once: If true, drain the current claimable set then exit. The
            producer claims once (no refill loop) and consumers exit
            after the internal queue is empty.
        pool_factory / kg_factory / http_client_factory: Test seams.
        stats: Pre-existing WorkerStats to mutate; one is created if None.
        stop_event: Async event that causes the loop to exit cleanly
            when set.

    Returns the final ``WorkerStats``.
    """
    if _ADD_TRIPLE_MAX_ATTEMPTS < 1:  # no write would be sent, and nothing would say so
        raise ValueError("PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS must be at least 1")
    if worker_id is None:
        worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    if stats is None:
        stats = WorkerStats()
    if stop_event is None:
        stop_event = asyncio.Event()

    if db_pool_size is None:
        db_pool_size = max_concurrency + 8
    if db_pool_size < max_concurrency:
        raise ValueError(
            f"db_pool_size ({db_pool_size}) must be >= max_concurrency "
            f"({max_concurrency}) — every LLM call needs a write conn."
        )

    pool_factory = pool_factory or (lambda d, mn, mx: _SyncConnPool(d, min_size=mn, max_size=mx))
    kg_factory = kg_factory or _open_kg_handle
    http_client_factory = http_client_factory or _open_http_client

    pool_min = max(4, max_concurrency // 4)
    pool_min = min(pool_min, db_pool_size)
    pool = pool_factory(dsn, pool_min, db_pool_size)
    open_method = getattr(pool, "open", None)
    if callable(open_method):
        result = open_method()
        if asyncio.iscoroutine(result):
            await result
    kg = kg_factory(pool)
    await ensure_context_index(pool)

    http_client = await http_client_factory()

    sem = asyncio.Semaphore(max_concurrency)
    # Internal task queue — claimed but not-yet-processed drawers. Sized
    # to the claim batch so a producer wakeup tops it back up to full.
    work_queue: asyncio.Queue[Optional[_ClaimedDrawer]] = asyncio.Queue(maxsize=batch_size)
    low_water = max(1, batch_size // 2)

    try:
        if backfill:
            async with pool.conn() as conn:
                seeded = await _seed_backfill_async(conn, backfill_limit)
            logger.info("backfill seeded %d rows into the queue", seeded)

        producer_done = asyncio.Event()

        async def producer() -> None:
            """Top up ``work_queue`` whenever it dips below the low-water mark.

            On ``once=True``: claim a single batch (without refilling), let
            consumers drain it, then signal done so consumers can exit.
            """
            try:
                if once:
                    async with pool.conn() as conn:
                        claimed = await _claim_batch_async(conn, worker_id, batch_size)
                    for drawer in claimed:
                        await work_queue.put(drawer)
                    return

                while not stop_event.is_set():
                    if work_queue.qsize() >= low_water:
                        # Queue still has work — short sleep, then re-check.
                        try:
                            await asyncio.wait_for(stop_event.wait(), timeout=0.05)
                        except asyncio.TimeoutError:
                            pass
                        continue

                    async with pool.conn() as conn:
                        claimed = await _claim_batch_async(conn, worker_id, batch_size)

                    if not claimed:
                        try:
                            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval)
                        except asyncio.TimeoutError:
                            pass
                        continue

                    for drawer in claimed:
                        await work_queue.put(drawer)
            finally:
                producer_done.set()

        async def consumer() -> None:
            """Drain ``work_queue`` until producer is done and queue empty."""
            while True:
                if producer_done.is_set() and work_queue.empty():
                    return
                try:
                    drawer = await asyncio.wait_for(work_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    # Re-check exit condition.
                    continue
                try:
                    await _process_one(
                        pool,
                        http_client,
                        llm_endpoint,
                        model,
                        kg,
                        drawer,
                        sem,
                        stats,
                    )
                finally:
                    work_queue.task_done()

        producer_task = asyncio.create_task(producer())
        consumer_tasks = [asyncio.create_task(consumer()) for _ in range(max_concurrency)]
        try:
            await asyncio.gather(producer_task, *consumer_tasks)
        except Exception:
            stop_event.set()
            for t in (producer_task, *consumer_tasks):
                t.cancel()
            raise
    finally:
        try:
            close_method = getattr(http_client, "aclose", None)
            if close_method:
                await close_method()
        except Exception:  # noqa: BLE001
            pass
        try:
            aclose = getattr(pool, "aclose", None)
            if aclose:
                result = aclose()
                if asyncio.iscoroutine(result):
                    await result
            else:
                pool.close()
        except Exception:  # noqa: BLE001
            pass

    return stats


def _open_kg_handle(pool: Any) -> _KGHandle:
    """Default kg_factory — wrap the pool in the async ``_KGHandle``.

    Production callers just use the pool. Tests can pass their own
    factory to inject a fake that records writes in memory.
    """
    return _KGHandle(pool=pool)


# ── Standalone status helper ─────────────────────────────────────────


def get_status(dsn: str) -> dict:
    """One-shot status query used by the CLI's ``--status`` flag.

    Kept synchronous: callers run it from non-async contexts (CLI flag,
    monitoring scripts) where spinning up an async pool would be
    overkill. Uses a single short-lived psycopg3 connection.
    """
    psycopg2 = _load_psycopg2()
    conn = psycopg2.connect(dsn)
    try:
        return _status_snapshot(conn)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


# ── CLI ──────────────────────────────────────────────────────────────


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mempalace-kg-extract",
        description=(
            "Drain mempalace_kg_extraction_queue by calling an "
            "OpenAI-compatible LLM and writing typed triples to AGE."
        ),
    )
    parser.add_argument(
        "--dsn",
        default=os.environ.get("MEMPALACE_POSTGRES_DSN"),
        help="Postgres DSN (env: MEMPALACE_POSTGRES_DSN).",
    )
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("MEMPALACE_KG_LLM_ENDPOINT", DEFAULT_ENDPOINT),
        help="OpenAI-compatible base URL (env: MEMPALACE_KG_LLM_ENDPOINT).",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("MEMPALACE_KG_LLM_MODEL", DEFAULT_MODEL),
        help="Model alias (env: MEMPALACE_KG_LLM_MODEL).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help="Rows claimed per poll cycle (default %(default)s).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_CONCURRENCY,
        help="Max in-flight LLM calls — match llama-server --parallel N (default %(default)s).",
    )
    parser.add_argument(
        "--db-pool-size",
        type=int,
        default=int(os.environ.get("MEMPALACE_KG_DB_POOL_SIZE", "0")) or None,
        help=(
            "psycopg pool max_size (env: MEMPALACE_KG_DB_POOL_SIZE). "
            "Defaults to --workers + 8 so each LLM call also has a write conn."
        ),
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=DEFAULT_POLL_INTERVAL,
        help="Seconds to sleep when the queue is empty (default %(default)s).",
    )
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Seed the queue from mempalace_drawers before starting the loop.",
    )
    parser.add_argument(
        "--backfill-limit",
        type=int,
        default=None,
        help="Cap on rows seeded by --backfill (default: no cap).",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print queue status as JSON and exit.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single claim batch then exit (CI / manual smoke test).",
    )
    parser.add_argument(
        "--worker-id",
        default=None,
        help="Override the worker identifier written to the queue.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Python logging level (default INFO).",
    )
    return parser


def cli_main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if not args.dsn:
        print(
            "error: --dsn is required (or set MEMPALACE_POSTGRES_DSN)",
            file=sys.stderr,
        )
        return 2

    if args.status:
        import json

        print(json.dumps(get_status(args.dsn), indent=2))
        return 0

    try:
        asyncio.run(
            run_worker(
                dsn=args.dsn,
                llm_endpoint=args.endpoint,
                model=args.model,
                batch_size=args.batch_size,
                poll_interval=args.poll_interval,
                max_concurrency=args.workers,
                db_pool_size=args.db_pool_size,
                worker_id=args.worker_id,
                backfill=args.backfill,
                backfill_limit=args.backfill_limit,
                once=args.once,
            )
        )
    except KeyboardInterrupt:
        logger.info("interrupted; shutting down")
        return 130
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(cli_main())
