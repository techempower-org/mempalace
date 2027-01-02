"""Optional PostgreSQL-backed MemPalace storage backend.

The backend prefers ``pg_sorted_heap`` when available and falls back to
``pgvector``. Optional dependencies are imported lazily so the default Chroma
install remains zero-config.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Optional

from ..config import normalize_wing_name, strip_lone_surrogates
from .base import (
    BackendClosedError,
    BaseBackend,
    BaseCollection,
    GetResult,
    HealthStatus,
    PalaceNotFoundError,
    PalaceRef,
    QueryResult,
    UnsupportedFilterError,
    _IncludeSpec,
)

logger = logging.getLogger("mempalace.postgres")

# Where wing-less writes land. The drawers table's schema default for the
# wing column is ''::text, so before the _coerce_wing guard any writer that
# omitted the key filed drawers under an unreachable empty-string wing
# (54 smoke-test drawers leaked there on 2026-05-12, issue #381).
FALLBACK_WING = "general"

EMBEDDING_DIM = 384
EMBEDDING_MODEL = "chroma-default-all-MiniLM-L6-v2"
VECTOR_INDEX_MIN_ROWS = 5_000
VECTOR_INDEX_CHECK_INTERVAL_ROWS = 1_000

# Tables already warned about a missing source_file index, so a long mine
# names it once instead of on every prefetch (#567).
_WARNED_NO_SOURCE_FILE_INDEX: set = set()

# Metadata keys the backend looks rows up by with `metadata->>'<key>' = / IN (…)`, each served by a btree expression
# index. source_file: the per-file lookups (#567). parent_drawer_id / parent_entry_id: the search path's judged-parent
# lookup (searcher/query.py _PARENT_ID_KEYS), which asks for ids that are missing by construction, so without an
# index it walked the primary key over every row until the statement timeout (2026-11-21: 104 cancellations in 24 h,
# a 64.7 s search).
LOOKUP_INDEX_KEYS = ("source_file", "parent_drawer_id", "parent_entry_id", "source_key")
# Lookup keys whose index is ((metadata->>'<key>'), id) instead of the expression alone. get() orders every limited
# read by id (`= %s ORDER BY id LIMIT n`), and a source_file value can hold tens of thousands of rows; with the
# expression alone the planner priced a primary-key walk with a filter for the most common values, as if their
# matches were spread evenly through the ids. They sit together, so the walk read 9-90 % of a 1.5 M-row table into
# the statement timeout (2026-11-24). With id in the index the matches come out in id order and LIMIT n reads n
# entries. The parent keys are looked up by ids that are missing by construction, so they keep one column.
ORDERED_LOOKUP_KEYS = ("source_file",)

# The plan check EXPLAINs the judged-parent lookup as get() sends it: where={key: {"$in": ids}}, include=["metadatas"],
# limit = searcher/query.py _JUDGED_PARENT_ROW_LIMIT (a test keeps the two equal). The ids are never real ones.
_LOOKUP_PROBE_IDS = ("lookup-index-probe-1", "lookup-index-probe-2")
_LOOKUP_PROBE_LIMIT = 256
# The keys that lookup runs on (searcher/query.py _PARENT_ID_KEYS; a test keeps them equal). source_file's own
# lookups have other shapes (per-file, paged), so the judged-parent probe is not a fair test of its plan.
_JUDGED_PARENT_KEYS = ("parent_drawer_id", "parent_entry_id")

# A re-mine's upsert keeps a drawer's judged-class flag (#639): the stored judged keys are carried
# under the incoming metadata (incoming keys win), and a changed document under a judged drawer with
# no new verdict marks it for a re-judge. Same rule as mempalace.backends.judged.carry_judged; the
# key lists below are that module's CARRIED_KEYS (a test keeps them equal). ``cur_row`` is the
# INSERT's alias for the stored row.
_JUDGED_CARRY_SQL = (
    "(SELECT coalesce(jsonb_object_agg(j.key, j.value), '{}'::jsonb) FROM jsonb_each(cur_row.metadata) j "
    "WHERE j.key IN ('judged_class', 'judged_at', 'judges', 'judged_rejudge')) "
    "|| EXCLUDED.metadata "
    "|| CASE WHEN cur_row.metadata ? 'judged_class' "
    "AND cur_row.document IS DISTINCT FROM EXCLUDED.document "
    "AND (NOT EXCLUDED.metadata ? 'judged_at' OR EXCLUDED.metadata -> 'judged_at' = cur_row.metadata -> 'judged_at') "
    "THEN jsonb_build_object('judged_rejudge', coalesce(cur_row.metadata -> 'judged_at', '\"\"'::jsonb)) "
    "ELSE '{}'::jsonb END"
)
# Every index ensure_lookup_indexes builds gets this comment plus the run's build id. Only an INVALID index that
# carries it (or that this run's own CREATE made) is ever dropped: a definition alone doesn't prove who built it.
_LOOKUP_BUILD_MARK = "mempalace lookup-indexes build "


class LookupIndexesBusy(RuntimeError):
    """Another ensure_lookup_indexes run holds this table's advisory lock."""


def _plan_index_names(plan: Any) -> set[str]:
    """Every ``Index Name`` in an ``EXPLAIN (FORMAT JSON)`` plan: the indexes its scan nodes use. Read from the
    structured plan, so a name that needs quoting or contains another name can't be misread."""
    names: set[str] = set()
    stack = [plan]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            if isinstance(node.get("Index Name"), str):
                names.add(node["Index Name"])
            stack.extend(node.values())
    return names


# PostgreSQL truncates identifiers to NAMEDATALEN - 1 bytes. Two lookup names that only differ past that point would
# collide, so a name that doesn't fit keeps a prefix and gains a hash of the full name.
_MAX_IDENTIFIER_BYTES = 63


def lookup_index_name(table_name: str, key: str) -> str:
    """source_file's is ``<table>_source_file_id_idx`` (it carries id, ORDERED_LOOKUP_KEYS; the older single-column
    ``<table>_source_file_idx`` keeps its name and is left alone); the others are ``<table>_meta_<key>_idx``. A name
    longer than 63 bytes becomes ``<prefix>_<hash of the full name>_idx``, so long table names still get distinct
    names per key."""
    if key not in LOOKUP_INDEX_KEYS:
        raise ValueError(f"not a lookup index key: {key!r}")
    name = (
        f"{table_name}_source_file_id_idx"
        if key == "source_file"
        else f"{table_name}_meta_{key}_idx"
    )
    if len(name.encode()) <= _MAX_IDENTIFIER_BYTES:
        return name
    suffix = f"_{hashlib.sha1(name.encode()).hexdigest()[:10]}_idx"
    prefix = name.encode()[: _MAX_IDENTIFIER_BYTES - len(suffix)].decode("utf-8", "ignore")
    return prefix + suffix


def _lookup_index_columns(_sql, key: str):
    """The column list of ``key``'s lookup index: ``((metadata->>'<key>'), id)`` for ORDERED_LOOKUP_KEYS, else
    ``((metadata->>'<key>'))``."""
    expr = _sql.SQL("(metadata->>{})").format(_sql.Literal(key))
    if key in ORDERED_LOOKUP_KEYS:
        return _sql.SQL("({}, id)").format(expr)
    return _sql.SQL("({})").format(expr)


def _plain_key_column_sql(n: int) -> str:
    """SQL (over ``pg_index idx``) true when key column ``n`` (0-based) is plain: ascending with nulls last
    (indoption 0), its type's default btree operator class, and the collation it has outside the index. The
    per-column deparse (pg_get_indexdef(oid, n + 1, false)) prints none of these, so a column with
    ``text_pattern_ops``, ``COLLATE "C"`` or ``DESC`` would otherwise pass as the plain one: that index can't return
    a value's rows in `ORDER BY id` order, and must never be taken for the lookup index (xreview r1, #662).
    Column 0 is the ``metadata->>'<key>'`` expression (text, the database's default collation); column 1 is
    ``id`` (the column's own collation)."""
    collation = (
        "(SELECT c.oid FROM pg_collation c WHERE c.collname = 'default' "
        "AND c.collnamespace = 'pg_catalog'::regnamespace)"
        if n == 0
        else "(SELECT a.attcollation FROM pg_attribute a WHERE a.attrelid = idx.indrelid AND a.attname = 'id')"
    )
    return (
        f"(idx.indoption[{n}] = 0"
        f" AND EXISTS (SELECT 1 FROM pg_opclass oc WHERE oc.oid = idx.indclass[{n}] AND oc.opcdefault)"
        f" AND idx.indcollation[{n}] = {collation})"
    )


# Set once the first time a resolved embedder's width disagrees with the
# column's, so the mismatch is named on the batch that discovers it rather
# than on every batch after.
_dim_warned = False

# U+FFFD REPLACEMENT CHARACTER — the standard "this byte cannot be
# represented" marker, used for both unstorable classes so the
# substitution reads the same wherever it shows up in a drawer.
_UNSTORABLE_REPLACEMENT = "\ufffd"


def _load_psycopg2():
    """Return the psycopg driver module and its ``sql`` helper.

    Name retained for monkeypatch compatibility with the existing test
    surface; the driver underneath is psycopg3 (``import psycopg``) since
    the psycopg3 migration. Public API on the returned object — ``connect``,
    ``%s`` placeholders, ``errors.UndefinedTable``, ``sql.Identifier``,
    ``sql.SQL`` — is API-compatible with the psycopg2 usage in this
    package.
    """
    try:
        import psycopg
        from psycopg import sql
    except ImportError as exc:  # pragma: no cover - exercised without the extra installed.
        raise RuntimeError(
            "PostgreSQL backend requires optional dependencies. "
            'Install with: pip install "mempalace[postgres]"'
        ) from exc
    return psycopg, sql


def _embed(texts: list[str]) -> list[list[float]]:
    """Embed texts for PostgreSQL vector search, through the project resolver.

    This used to construct ``DefaultEmbeddingFunction()`` directly, on the
    stated rationale of matching the default backend's zero-API local model
    without a second ML dependency stack. Delegating satisfies that goal
    completely — with no embedding configuration set, the resolver still
    returns a local ONNX MiniLM embedder, adds no dependency, and does not
    change default behaviour — and it repairs three compounding defects:

    - ``MEMPALACE_EMBEDDING_MODEL`` was ignored on this backend's write *and*
      query paths, so a configured remote endpoint served 9 texts in 18.3
      hours of near-continuous mining while a local CPU embedder did the work;
    - the ORT ``intra_op_num_threads`` cap (#1068) lives inside the resolver,
      so this path spawned a ~47-thread pool it was never allowed to spawn;
    - in chromadb 1.5.9 ``DefaultEmbeddingFunction`` is not
      ``ONNXMiniLM_L6_V2`` — its whole ``__call__`` is
      ``return ONNXMiniLM_L6_V2()(input)``, and ``.model`` is a per-*instance*
      ``cached_property``. The old module-global therefore cached an object
      holding no model, and every call rebuilt the entire ONNX session
      (0.706s / 0.711s / 0.713s — flat, no warm-up ever, against
      1.257s / 0.532s / 0.539s for a genuinely reused instance).

    ``get_embedding_function()`` caches under a lock, so the module-global
    embedder is gone rather than moved. The numpy-to-float conversion is
    shared with ``embedding_wrapper`` instead of re-derived here: the postgres
    vector literal formats with ``%f`` and ``np.float32`` scalars would not
    survive it, and that subtlety should have exactly one home.
    """
    if not texts:
        return []
    from .embedding_wrapper import _embed_texts

    vectors = _embed_texts(texts)
    _warn_on_dimension_mismatch(vectors)
    return vectors


def _warn_on_dimension_mismatch(vectors: list[list[float]]) -> None:
    """Name a width mismatch once, in terms of the model that caused it.

    Routing through the resolver makes a new failure mode reachable: before,
    ``_embed`` could only ever produce ``EMBEDDING_DIM`` vectors; now an
    operator can configure a model of a different width against a
    ``vector(EMBEDDING_DIM)`` column. pgvector's own error names neither the
    model nor the configuration that selected it, so say both here. Postgres
    stays the authority on whether the write is legal — this only makes the
    cause legible, and does not invent a second place that can refuse a write.
    """
    global _dim_warned
    if _dim_warned or not vectors or not vectors[0]:
        return
    dim = len(vectors[0])
    if dim == EMBEDDING_DIM:
        return
    _dim_warned = True
    try:
        from ..embedding import current_model_name

        model = current_model_name()
    except Exception:  # noqa: BLE001 — a naming failure must not block the write
        model = "unknown"
    logger.warning(
        "postgres: configured embedding model %r produces %d-dimensional vectors, but the "
        "drawers table's embedding column is vector(%d) (sized for %s). Writes will be "
        "rejected by postgres until the model and the column agree — re-embed the palace "
        "or set MEMPALACE_EMBEDDING_MODEL back to a %d-dimensional model.",
        model,
        dim,
        EMBEDDING_DIM,
        EMBEDDING_MODEL,
        EMBEDDING_DIM,
    )


def _vec_literal(vector: list[float]) -> str:
    """Convert a vector to a PostgreSQL vector/svec literal."""
    return "[" + ",".join(f"{float(value):.8f}" for value in vector) + "]"


def _parse_vector_literal(value: Any) -> list[float]:
    """Parse pgvector/svec text output into a Python list."""
    if value is None:
        return []
    if isinstance(value, list):
        return [float(v) for v in value]
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    if not text:
        return []
    return [float(part) for part in text.split(",")]


def _metadata_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _coerce_wing(raw: Any) -> str:
    """Normalize a wing slug at the write choke point (issue #381).

    Every postgres write funnels through here, so this is where the two
    wing-hygiene classes get stopped at the door:

    - missing/empty/whitespace wing → ``FALLBACK_WING`` instead of the
      schema's ``''`` column default (which made drawers unreachable);
    - separator/case variants → the same ``normalize_wing_name`` rule that
      ``init`` applies, so ``Kiyo-XHCI-Fix`` and ``kiyo_xhci_fix`` can't
      fork into near-duplicate wings again.

    Reads stay literal: filters match stored values, which are normalized
    from here on and converged historically by scripts/wing_hygiene.py.
    """
    if raw is None:
        return FALLBACK_WING
    wing = _metadata_value(raw)
    if not wing.strip():
        return FALLBACK_WING
    return normalize_wing_name(wing) or FALLBACK_WING


def _scrub_text(value: str) -> str:
    """Replace both byte classes Postgres refuses, in one pass over a string.

    NUL first, lone surrogate second; each substitution is one character wide,
    so the result is the same length as the input and neither pass can create
    work for the other (U+FFFD is neither a NUL nor a surrogate).
    """
    return strip_lone_surrogates(value.replace("\x00", _UNSTORABLE_REPLACEMENT))


def _scrub_json_value(value: Any) -> Any:
    """Recursively scrub a JSON-shaped metadata value.

    ``json.dumps`` happily serializes both byte classes — a NUL becomes a
    ``\\u0000`` escape, a lone surrogate a ``\\udXXX`` escape — and the
    ``::jsonb`` cast then rejects the statement with "unsupported Unicode
    escape sequence". So the walk has to happen *before* serialization, and
    it has to reach nested containers and dict keys: the old top-level-only
    pass let a NUL one level down abort the batch exactly as an unscrubbed
    top-level one would.

    Scrubbing is not injective — two keys differing only by a NUL collapse to
    one, last wins. That does not arise in practice: metadata keys are fixed
    field names and only transcript-derived values ever actually change.
    """
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, dict):
        return {_scrub_json_value(key): _scrub_json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_json_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_json_value(item) for item in value)
    return value


def _scrub_unstorable(
    *,
    documents: Optional[list[str]] = None,
    ids: Optional[list[str]] = None,
    metadatas: Optional[list[Any]] = None,
) -> None:
    """Replace every unstorable byte in-place before the rows reach postgres.

    Postgres ``text`` and ``jsonb`` refuse two classes of input outright: a
    NUL (``psycopg.DataError``) and a lone UTF-16 surrogate (invalid UTF-8, so
    psycopg cannot even encode the parameter). Either one anywhere in a mined
    corpus aborts the whole batch, which is how a single stray byte in one
    transcript blocks an entire mine. ``backends/pgvector.py`` has stripped
    both since #1829/#1833; this backend had only the NUL half (#417), and
    only over documents and top-level metadata values.

    Verbatim storage of those bytes is physically impossible on this backend;
    the nearest-verbatim answer is U+FFFD (the Unicode replacement character —
    the standard "this byte cannot be represented" marker) plus an explicit
    ``nul_bytes_replaced`` / ``lone_surrogates_replaced`` count in the
    drawer's metadata, so the substitution is provenanced, never silent.
    Counts describe the *document*, which is the verbatim payload; metadata is
    scrubbed too but is bookkeeping, not the user's words.

    ids are scrubbed defensively — drawer ids are SHA-256 hashes in practice,
    so this is a no-op on the ``ON CONFLICT`` key — and read/delete paths
    scrub the same way, so an id stored through this scrub is still reachable
    by the id its caller holds.
    """
    if ids is not None:
        for i, doc_id in enumerate(ids):
            if isinstance(doc_id, str):
                ids[i] = _scrub_text(doc_id)

    if documents is not None:
        for i, doc in enumerate(documents):
            nuls = doc.count("\x00")
            without_nul = doc.replace("\x00", _UNSTORABLE_REPLACEMENT) if nuls else doc
            scrubbed = strip_lone_surrogates(without_nul)
            # Both substitutions are one character wide, so positions line up
            # and a zip-diff counts the surrogates without a second regex.
            surrogates = sum(1 for a, b in zip(without_nul, scrubbed) if a != b)
            if not nuls and not surrogates:
                continue
            documents[i] = scrubbed
            meta = metadatas[i] if metadatas is not None and i < len(metadatas) else None
            if not isinstance(meta, dict):
                continue
            if nuls:
                meta["nul_bytes_replaced"] = nuls
            if surrogates:
                meta["lone_surrogates_replaced"] = surrogates

    if metadatas is None:
        return
    for i, meta in enumerate(metadatas):
        if not isinstance(meta, dict):
            continue
        scrubbed_meta = _scrub_json_value(meta)
        if scrubbed_meta != meta:
            # Rewrite through the caller's dict rather than replacing the list
            # slot, so a caller holding a reference sees the same scrub the
            # database does.
            meta.clear()
            meta.update(scrubbed_meta)


# SQLSTATEs of a statement the server stopped on a live connection: query_canceled (a statement_timeout, a cancel)
# and lock_not_available (a lock_timeout). Their classes subclass OperationalError in psycopg 3 and psycopg2, the
# class a dead socket raises too, so they are told apart by SQLSTATE before the class test.
STATEMENT_CANCEL_SQLSTATES = frozenset({"57014", "55P03"})


def is_statement_cancel(exc: BaseException) -> bool:
    """True for a statement the server cancelled (statement or lock timeout): the connection is fine, though a
    transaction it was in must be rolled back before the next statement."""
    return getattr(exc, "sqlstate", None) in STATEMENT_CANCEL_SQLSTATES


def _is_connection_error(exc: BaseException) -> bool:
    """True when the socket is gone, false when the statement was merely bad.

    Only connection errors are worth retrying. A statement error means the
    caller's query was wrong or too slow and the connection is perfectly
    healthy; re-running it would mask a real fault, cost a second failure and
    churn a good connection for nothing.

    This classification does *not* establish that a retry is safe — see
    :class:`_RetryingCursor` for the invariant that does. A connection error
    does not imply the statement never ran.

    Classified the same way ``knowledge_graph_age`` does (#405) — by
    ``OperationalError``/``InterfaceError`` class, with a message fallback for
    the wrappers that do not inherit from either. ``AdminShutdown``, which is
    what a ``pg_terminate_backend`` or a smart shutdown actually raises,
    subclasses ``OperationalError``. So do ``QueryCanceled`` and ``LockNotAvailable``, which are statement errors:
    a statement or lock timeout stops the statement and leaves the connection healthy, and re-running a statement
    that just ran into the timeout on a fresh connection costs a second timeout. They are ruled out first.
    """
    if is_statement_cancel(exc):
        return False
    try:
        psycopg2, _sql = _load_psycopg2()
    except Exception:  # pragma: no cover - the driver is a hard dependency here
        psycopg2 = None
    if psycopg2 is not None:
        conn_errors = tuple(
            candidate
            for candidate in (
                getattr(psycopg2, name, None) for name in ("OperationalError", "InterfaceError")
            )
            if isinstance(candidate, type) and issubclass(candidate, BaseException)
        )
        if conn_errors and isinstance(exc, conn_errors):
            return True
    message = str(exc)
    return "connection is closed" in message or "server closed the connection" in message


class _RetryingCursor:
    """A cursor that reconnects once when the cached connection turns out dead.

    psycopg's ``.closed`` is a client-side flag updated only on I/O, so after
    a server-side disconnect (DB restart, ``pg_terminate_backend``, or the
    ``idle_session_timeout`` the production palace now sets) it stays ``False``
    and ``_get_conn()`` hands the dead connection straight back. Measured live
    2026-08-08::

        closed before:                              False
        closed immediately after server-side kill:  False | broken: False
        query after kill raised:                    AdminShutdown
        closed AFTER failed query:                  True  | broken: True

    So the connection is only *discovered* dead by the statement that fails on
    it, and every restart cost one raw 500 per cached-connection path —
    observed on ``count()`` → ``tool_status`` and on ``graph_stats``.

    **Retry safety — read this before routing anything new through**
    ``_cursor()``.

    A connection error does *not* mean the statement never ran. This
    connection is ``autocommit``, so each statement commits on its own, and
    the socket can die after the server committed and before the
    acknowledgement reaches the client. A retry in that window re-runs a
    statement that already took effect. Autocommit buys only that there is no
    half-applied multi-statement transaction to unwind; it says nothing about
    the ambiguous window. (``knowledge_graph_age`` needs a ``rollback``
    companion for the opposite reason: its connection is *not* autocommit, so
    a statement error leaves the transaction aborted.)

    So the retry is safe because of an invariant this class cannot enforce,
    not because of anything the driver guarantees: **every statement routed
    through this seam must be idempotent.** Today all of them are —

    - ``_insert_rows`` — ``INSERT ... ON CONFLICT DO UPDATE``/``DO NOTHING``;
    - ``update`` — ``SET metadata = metadata || %s::jsonb WHERE id = %s``, a
      fixed point under re-application;
    - ``delete`` — ``DELETE ... WHERE id IN (...)``, keyed;
    - ``rename_wing`` — each batch is ``WHERE wing = <from> LIMIT n``, so a
      re-run simply matches the rows still to move. A lost acknowledgement
      under-counts the returned ``renamed`` total; it does not leave the
      rename unfinished, because the loop keeps going while rows remain;
    - ``count``, ``_estimated_count``, ``_table_exists``, ``get``,
      ``_query_one`` — read-only;
    - ``_detect_extensions`` — ``CREATE EXTENSION IF NOT EXISTS``.

    The one exception is the DDL in ``_create_table``: those are bare
    ``CREATE TABLE``/``CREATE INDEX``, guarded by a preceding
    ``_table_exists()`` rather than by ``IF NOT EXISTS``. A disconnect in the
    ambiguous window during *first* creation therefore fails loudly on the
    retry with "relation already exists" instead of silently doing the wrong
    thing — acceptable, and the next call succeeds because the guard now sees
    the table.

    Adding a non-idempotent statement here (a bare ``INSERT``, a
    ``SET x = x + 1``, anything whose second application differs from its
    first) would make this seam unsafe. Give it a fresh connection instead.

    Reconnecting through ``_get_conn()`` rather than by hand also re-applies
    the session GUCs — losing ``hnsw.iterative_scan`` (#446) on a silently
    replaced connection would turn wing-scoped search back into zero rows.
    """

    def __init__(self, collection: "PostgresCollection"):
        self._collection = collection
        self._cur = collection._get_conn().cursor()

    def execute(self, query, params=None):
        try:
            return self._run(query, params)
        except Exception as exc:  # noqa: BLE001 — classified, then re-raised or retried
            if not _is_connection_error(exc):
                raise
            logger.info(
                "postgres: cached connection was dead (%s); reconnecting once",
                str(exc).splitlines()[0][:120],
            )
            self._collection._drop_conn()
            self._cur = self._collection._get_conn().cursor()
            return self._run(query, params)

    def _run(self, query, params):
        if params is None:
            return self._cur.execute(query)
        return self._cur.execute(query, params)

    def __getattr__(self, name):
        # Guard the two real attributes so a lookup during __init__ cannot
        # recurse into this delegate.
        if name in ("_collection", "_cur"):
            raise AttributeError(name)
        return getattr(self._cur, name)


def _validate_write_lengths(
    *,
    documents: list[str],
    ids: list[str],
    metadatas: Optional[list[dict[str, Any]]],
    embeddings: Optional[list[list[float]]],
) -> None:
    if len(documents) != len(ids):
        raise ValueError("documents and ids must have the same length")
    if metadatas is not None and len(metadatas) != len(documents):
        raise ValueError("metadatas and documents must have the same length")
    if embeddings is not None and len(embeddings) != len(documents):
        raise ValueError("embeddings and documents must have the same length")


class PostgresCollection(BaseCollection):
    """PostgreSQL collection adapter implementing the RFC 001 collection contract."""

    # The upsert statement carries the stored judged keys (_JUDGED_CARRY_SQL), so update()'s
    # read-merge-upsert sends none it did not get from its caller (#639).
    _upsert_carries_judged = True

    def __init__(self, dsn: str, table_name: str = "mempalace_drawers"):
        self.dsn = dsn
        self.table_name = table_name
        self._conn = None
        self._vec_type: Optional[str] = None
        self._table_am: Optional[str] = None
        self._index_am: Optional[str] = None
        self._setup_done = False
        self._vector_index_ready = False
        self._source_file_indexed = False
        self._rows_since_index_check = VECTOR_INDEX_CHECK_INTERVAL_ROWS
        self._local_row_estimate = 0

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def add(
        self,
        *,
        documents: list[str],
        ids: list[str],
        metadatas: Optional[list[dict[str, Any]]] = None,
        embeddings: Optional[list[list[float]]] = None,
    ) -> None:
        embeddings = self._prepare_write_inputs(
            documents=documents,
            ids=ids,
            metadatas=metadatas,
            embeddings=embeddings,
        )
        self._insert_rows(
            documents=documents,
            ids=ids,
            metadatas=metadatas,
            embeddings=embeddings,
            update_on_conflict=False,
        )

    def upsert(
        self,
        *,
        documents: list[str],
        ids: list[str],
        metadatas: Optional[list[dict[str, Any]]] = None,
        embeddings: Optional[list[list[float]]] = None,
    ) -> None:
        embeddings = self._prepare_write_inputs(
            documents=documents,
            ids=ids,
            metadatas=metadatas,
            embeddings=embeddings,
        )
        self._insert_rows(
            documents=documents,
            ids=ids,
            metadatas=metadatas,
            embeddings=embeddings,
            update_on_conflict=True,
        )

    def _prepare_write_inputs(
        self,
        *,
        documents: list[str],
        ids: list[str],
        metadatas: Optional[list[dict[str, Any]]],
        embeddings: Optional[list[list[float]]],
    ) -> list[list[float]]:
        _validate_write_lengths(
            documents=documents,
            ids=ids,
            metadatas=metadatas,
            embeddings=embeddings,
        )
        _scrub_unstorable(documents=documents, ids=ids, metadatas=metadatas)
        self._ensure_setup(create=True)
        if embeddings is None:
            embeddings = _embed(documents)
        if len(embeddings) != len(documents):
            raise ValueError("embeddings and documents must have the same length")
        return embeddings

    # Rows per INSERT statement. Each row updates the HNSW and GIN indexes, so a 1000-row statement on a loaded
    # palace (an autovacuum in its index phase) ran past the 30 s statement timeout and failed the whole mine
    # (2026-11-17). Larger writes go in slices, each a full _insert_rows call of its own: its own statement (the
    # connection is autocommit, so each commits on its own), and its own KG write-through call, so a write that
    # dies part way has delivered the hook for every slice it committed.
    INSERT_STATEMENT_ROWS = 100

    def _insert_rows(
        self,
        *,
        documents: list[str],
        ids: list[str],
        metadatas: Optional[list[dict[str, Any]]],
        embeddings: list[list[float]],
        update_on_conflict: bool,
    ) -> None:
        step = max(1, int(self.INSERT_STATEMENT_ROWS))
        if len(ids) > step:
            # Duplicate ids are resolved over the WHOLE input first, as the single statement did (DO NOTHING keeps
            # the first occurrence, DO UPDATE the last), so the result never depends on where a slice ends.
            pick: dict[str, int] = {}
            for index, doc_id in enumerate(ids):
                if doc_id not in pick or update_on_conflict:
                    pick[doc_id] = index
            keep = sorted(pick.values())
            for lo in range(0, len(keep), step):
                part = keep[lo : lo + step]
                self._insert_rows(
                    documents=[documents[i] for i in part],
                    ids=[ids[i] for i in part],
                    metadatas=[metadatas[i] for i in part] if metadatas else metadatas,
                    embeddings=[embeddings[i] for i in part],
                    update_on_conflict=update_on_conflict,
                )
            return
        if update_on_conflict:
            conflict_clause = self._sql.SQL(
                "ON CONFLICT (id) DO UPDATE SET "
                "wing = EXCLUDED.wing, "
                "room = EXCLUDED.room, "
                "document = EXCLUDED.document, "
                "embedding = EXCLUDED.embedding, "
                "metadata = " + _JUDGED_CARRY_SQL
            )
        else:
            conflict_clause = self._sql.SQL("ON CONFLICT (id) DO NOTHING")

        rows_by_id: dict[str, tuple[str, str, str, str, str, str]] = {}
        ordered_ids: list[str] = []
        # Track the *post-pop* metadata dict (wing/room already removed) so
        # the KG write-through hook block below can use it without
        # re-parsing ``json.dumps(metadata)`` back into a dict. Gemini PR
        # #101 review flagged the re-parse as redundant; we use a parallel
        # in-memory map rather than the *raw* ``metadatas`` argument because
        # the raw form still has wing/room and the hook contract expects
        # them already-popped.
        metadata_by_id: dict[str, dict[str, Any]] = {}
        for index, (doc_id, document) in enumerate(zip(ids, documents)):
            metadata = dict(metadatas[index]) if metadatas else {}
            wing = _coerce_wing(metadata.pop("wing", ""))
            room = _metadata_value(metadata.pop("room", ""))
            embedding = _vec_literal(embeddings[index])
            if doc_id not in rows_by_id:
                ordered_ids.append(doc_id)
                rows_by_id[doc_id] = (
                    wing,
                    room,
                    doc_id,
                    document,
                    embedding,
                    json.dumps(metadata),
                )
                metadata_by_id[doc_id] = metadata
            elif update_on_conflict:
                rows_by_id[doc_id] = (
                    wing,
                    room,
                    doc_id,
                    document,
                    embedding,
                    json.dumps(metadata),
                )
                metadata_by_id[doc_id] = metadata

        rows = [rows_by_id[doc_id] for doc_id in ordered_ids]
        if not rows:
            return
        self._local_row_estimate += len(rows)

        wings = [row[0] for row in rows]
        rooms = [row[1] for row in rows]
        doc_ids = [row[2] for row in rows]
        row_documents = [row[3] for row in rows]
        row_embeddings = [row[4] for row in rows]
        row_metadatas = [row[5] for row in rows]

        cur = self._cursor()
        if self._table_am == "sorted_heap":
            cur.execute(
                self._sql.SQL(
                    "INSERT INTO {} AS cur_row (wing, room, id, document, embedding, metadata) "
                    "SELECT wing, room, id, document, embedding_text::{}, metadata_text::jsonb "
                    "FROM unnest("
                    "%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[]"
                    ") AS rows(wing, room, id, document, embedding_text, metadata_text) "
                    "{}"
                ).format(self._table_id, self._vec_type_sql, conflict_clause),
                (wings, rooms, doc_ids, row_documents, row_embeddings, row_metadatas),
            )
        else:
            cur.execute(
                self._sql.SQL(
                    "INSERT INTO {} AS cur_row (id, wing, room, document, embedding, metadata) "
                    "SELECT id, wing, room, document, embedding_text::{}, metadata_text::jsonb "
                    "FROM unnest("
                    "%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[]"
                    ") AS rows(id, wing, room, document, embedding_text, metadata_text) "
                    "{}"
                ).format(self._table_id, self._vec_type_sql, conflict_clause),
                (doc_ids, wings, rooms, row_documents, row_embeddings, row_metadatas),
            )

        self._maybe_create_vector_index(inserted_rows=len(rows))

        # ── KG write-through (AGE-integration inline enrichment) ──
        # If the postgres backend was configured with a KG hook (set via
        # ``set_kg_writethrough(hook)``), call it for each row we just
        # wrote so entities/relations land in the KG alongside the
        # drawer. Hook signature: ``hook(drawer_id, document, metadata)``.
        # Failures inside the hook are caught + logged but never raise —
        # KG enrichment is opportunistic, not mandatory.
        # A batch hook, when registered, wins: it gets every drawer in one
        # call so it can amortize the commit. The per-drawer hook's contract
        # structurally prevented that — with no way to know a batch existed,
        # every mention committed on its own, up to 100,000 fsync round
        # trips per 1000-drawer batch (palace-daemon#265). Only one of the
        # two ever runs, or the graph would be written twice.
        batch_hook = getattr(self, "_kg_writethrough_batch", None)
        hook = getattr(self, "_kg_writethrough", None)

        # Use the in-memory post-pop metadata dicts rather than re-parsing
        # ``row[5]`` (the JSON-serialized form). Same contract — wing/room
        # already popped — but no round-trip through json.loads.
        # (Gemini PR #101 review.)
        if batch_hook is not None:
            drawers = [
                {
                    "drawer_id": row[2],
                    "document": row[3],
                    "metadata": metadata_by_id.get(row[2], {}),
                }
                for row in rows
            ]
            try:
                batch_hook(drawers)
            except Exception as e:  # noqa: BLE001 — opportunistic enrichment
                logger.warning(
                    "KG batch write-through hook failed for %d drawer(s): %s",
                    len(drawers),
                    e,
                )
        elif hook is not None:
            for row in rows:
                doc_id, document = row[2], row[3]
                metadata = metadata_by_id.get(doc_id, {})
                try:
                    hook(drawer_id=doc_id, document=document, metadata=metadata)
                except Exception as e:  # noqa: BLE001 — opportunistic enrichment
                    logger.warning(
                        "KG write-through hook failed for drawer %s: %s",
                        doc_id,
                        e,
                    )

    def set_kg_writethrough_batch(self, hook) -> None:
        """Register a callable invoked ONCE per ``_insert_rows`` batch.

        Hook signature: ``hook(drawers: list[dict])``, each dict carrying
        ``drawer_id`` / ``document`` / ``metadata`` — the same values the
        per-drawer hook receives, handed over together.

        Takes precedence over :meth:`set_kg_writethrough`; only one of the
        two ever runs, so registering both does not write the graph twice.
        Set to ``None`` to fall back to the per-drawer hook.

        This exists because the per-drawer contract made batching
        impossible: the hook could not know a batch existed, so every
        mention committed on its own (palace-daemon#265). Exceptions are
        caught and logged exactly as the per-drawer hook's are — the drawer
        rows have already committed by the time the hook runs, and KG
        enrichment is opportunistic, not mandatory.
        """
        self._kg_writethrough_batch = hook

    def set_kg_writethrough(self, hook) -> None:
        """Register a callable invoked after each successful drawer write.

        Hook signature: ``hook(drawer_id: str, document: str, metadata: dict)``.
        Called once per drawer in ``_insert_rows`` after the row commits.
        Exceptions inside the hook are caught + logged; they never propagate.

        Set to ``None`` to disable. The default (no hook registered) is
        zero overhead — vector-only write path matches the pre-Phase-2
        behavior byte-identically.

        Typical use: configure an entity-extracting hook that populates
        the AGE KG. See ``mempalace.kg_writethrough.make_age_writethrough``
        for the canonical implementation.
        """
        self._kg_writethrough = hook

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def query(
        self,
        *,
        query_texts: Optional[list[str]] = None,
        query_embeddings: Optional[list[list[float]]] = None,
        n_results: int = 10,
        where: Optional[dict] = None,
        where_document: Optional[dict] = None,
        include: Optional[list[str]] = None,
    ) -> QueryResult:
        if where_document is not None:
            raise UnsupportedFilterError("PostgreSQL backend does not support where_document")
        if (query_texts is None) == (query_embeddings is None):
            raise ValueError("query requires exactly one of query_texts or query_embeddings")
        chosen = query_texts if query_texts is not None else query_embeddings
        if not chosen:
            raise ValueError("query input must be a non-empty list")
        if n_results <= 0:
            raise ValueError("n_results must be positive")

        vectors = query_embeddings if query_embeddings is not None else _embed(query_texts or [])
        spec = _IncludeSpec.resolve(include, default_distances=True)
        self._ensure_setup(create=True)

        all_ids: list[list[str]] = []
        all_documents: list[list[str]] = []
        all_metadatas: list[list[dict]] = []
        all_distances: list[list[float]] = []
        all_embeddings: Optional[list[list[list[float]]]] = [] if spec.embeddings else None

        for query_embedding in vectors:
            ids, documents, metadatas, distances, embeddings = self._query_one(
                query_embedding=query_embedding,
                n_results=n_results,
                where=where,
                include_embeddings=spec.embeddings,
            )
            all_ids.append(ids)
            all_documents.append(documents if spec.documents else [])
            all_metadatas.append(metadatas if spec.metadatas else [])
            all_distances.append(distances if spec.distances else [])
            if all_embeddings is not None:
                all_embeddings.append(embeddings)

        return QueryResult(
            ids=all_ids,
            documents=all_documents,
            metadatas=all_metadatas,
            distances=all_distances,
            embeddings=all_embeddings,
        )

    def _query_one(
        self,
        *,
        query_embedding: list[float],
        n_results: int,
        where: Optional[dict],
        include_embeddings: bool,
    ) -> tuple[list[str], list[str], list[dict], list[float], list[list[float]]]:
        where_sql, where_params = self._where_to_sql(where)
        where_clause = (
            self._sql.SQL("WHERE {}").format(where_sql) if where_sql else self._sql.SQL("")
        )
        embedding_select = (
            self._sql.SQL(", embedding::text") if include_embeddings else self._sql.SQL("")
        )
        embedding = _vec_literal(query_embedding)

        cur = self._cursor()
        cur.execute(
            self._sql.SQL(
                "SELECT id, document, wing, room, metadata, "
                "embedding <=> %s::{} AS distance{} "
                "FROM {} {} "
                "ORDER BY embedding <=> %s::{} "
                "LIMIT %s"
            ).format(
                self._vec_type_sql,
                embedding_select,
                self._table_id,
                where_clause,
                self._vec_type_sql,
            ),
            [embedding, *where_params, embedding, int(n_results)],
        )
        rows = cur.fetchall()

        result_ids: list[str] = []
        result_documents: list[str] = []
        result_metadatas: list[dict] = []
        result_distances: list[float] = []
        result_embeddings: list[list[float]] = []
        for row in rows:
            doc_id, document, wing, room, metadata, distance, *rest = row
            result_ids.append(doc_id)
            result_documents.append(document)
            result_metadatas.append(self._metadata_dict(wing, room, metadata))
            result_distances.append(float(distance))
            if include_embeddings:
                result_embeddings.append(_parse_vector_literal(rest[0] if rest else None))

        return (
            result_ids,
            result_documents,
            result_metadatas,
            result_distances,
            result_embeddings,
        )

    # Keyset memo for paged get(): (filter, next offset) -> last id returned.
    # Bounded, and entries expire, so a continuation never outlives the walk
    # that wrote it by more than _PAGE_MEMO_TTL_S.
    _PAGE_MEMO_MAX = 256
    _PAGE_MEMO_TTL_S = 120.0

    def _page_memo(self):
        memo = getattr(self, "_page_memo_store", None)
        if memo is None:
            memo = self._page_memo_store = (threading.Lock(), OrderedDict())
        return memo

    @staticmethod
    def _page_key(where: Optional[dict]) -> str:
        return json.dumps(where or {}, sort_keys=True, default=str)

    def _page_resume(self, key: str, offset: int) -> Optional[str]:
        lock, entries = self._page_memo()
        with lock:
            hit = entries.get((key, offset))
            if hit is None:
                return None
            last_id, at = hit
            if time.monotonic() - at > self._PAGE_MEMO_TTL_S:
                del entries[(key, offset)]
                return None
            return last_id

    def _page_remember(self, key: str, next_offset: int, last_id: str) -> None:
        lock, entries = self._page_memo()
        with lock:
            entries[(key, next_offset)] = (last_id, time.monotonic())
            entries.move_to_end((key, next_offset))
            while len(entries) > self._PAGE_MEMO_MAX:
                entries.popitem(last=False)

    def get(
        self,
        *,
        ids: Optional[list[str]] = None,
        where: Optional[dict] = None,
        where_document: Optional[dict] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
        include: Optional[list[str]] = None,
    ) -> GetResult:
        if where_document is not None:
            raise UnsupportedFilterError("PostgreSQL backend does not support where_document")
        if ids is not None and not ids:
            raise ValueError("Expected ids to be a non-empty list in get")
        # Stored ids went through the write scrub, so the lookup key has to as
        # well or a scrubbed drawer becomes unreachable by the id its caller
        # holds -- and a raw NUL in a bound text parameter is a DataError.
        _scrub_unstorable(ids=ids)
        self._ensure_setup(create=True)

        spec = _IncludeSpec.resolve(include, default_distances=False)

        # Keyset continuation: a page that starts where the previous page of
        # the same filter ended reads ``id > <last id>`` instead of OFFSET.
        # OFFSET re-walks every earlier row, so a full walk was O(n^2) in
        # pages: on familiar (1.18M drawers, 2026-10-20) the miner's
        # prefetch, hallways and the graph fallback each re-read the primary
        # key from the start on every page. The row after the first `offset`
        # rows in id order is the first row with id > the last of them, so
        # the page is the same; under concurrent writes it is the better
        # answer (no row skipped or repeated because an earlier one changed).
        page_key = None
        resume_after = None
        if ids is None and limit:
            page_key = self._page_key(where)
            if offset:
                resume_after = self._page_resume(page_key, int(offset))

        statement, params = self._get_statement(
            ids=ids, where=where, limit=limit, offset=offset, spec=spec, resume_after=resume_after
        )
        cur = self._cursor()
        cur.execute(statement, params)
        rows = cur.fetchall()
        if page_key is not None and rows:
            self._page_remember(page_key, int(offset or 0) + len(rows), rows[-1][0])

        result_ids = [row[0] for row in rows]
        documents = [row[1] for row in rows] if spec.documents else []
        metadatas = (
            [self._metadata_dict(row[2], row[3], row[4]) for row in rows] if spec.metadatas else []
        )
        embeddings = [_parse_vector_literal(row[5]) for row in rows] if spec.embeddings else None
        return GetResult(
            ids=result_ids, documents=documents, metadatas=metadatas, embeddings=embeddings
        )

    def _get_statement(self, *, ids, where, limit, offset, spec, resume_after):
        """The SELECT that get() sends, and its parameters. ensure_lookup_indexes EXPLAINs this same statement, so
        its plan check judges the plan the real lookup gets."""
        clauses = []
        params: list[Any] = []
        if ids is not None:
            placeholders = self._sql.SQL(", ").join(self._sql.Placeholder() for _ in ids)
            clauses.append(self._sql.SQL("id IN ({})").format(placeholders))
            params.extend(ids)
        if where:
            where_sql, where_params = self._where_to_sql(where)
            if where_sql:
                # Parenthesised: a top-level $or compiles to "(a) OR (b)", and
                # ANDed with another clause unwrapped it would bind as
                # "(a) OR ((b) AND ...)".
                clauses.append(self._sql.SQL("({})").format(where_sql))
                params.extend(where_params)

        if resume_after is not None:
            clauses.append(self._sql.SQL("id > %s"))
            params.append(resume_after)

        where_clause = (
            self._sql.SQL("WHERE {}").format(self._sql.SQL(" AND ").join(clauses))
            if clauses
            else self._sql.SQL("")
        )
        # A paged read needs a total order (#553). Without ORDER BY, postgres
        # returns rows in whatever order the scan produces, and with
        # synchronize_seqscans (the default) or concurrent writes, successive
        # pages start from different scan positions. Measured on the palace
        # host: an offset walk over mempalace_drawers missed 27-31% of a wing
        # and duplicated about half, differently on every pass. Every
        # get(limit=, offset=) loop was affected: hallways, export,
        # repair, migrate, closets. id is the primary key, so this is an
        # index-ordered read. An unpaged get() keeps its unordered, cheaper plan.
        order_clause = self._sql.SQL("ORDER BY id") if (limit or offset) else self._sql.SQL("")
        limit_clause = self._sql.SQL("LIMIT %s") if limit else self._sql.SQL("")
        use_offset = bool(offset) and resume_after is None
        offset_clause = self._sql.SQL("OFFSET %s") if use_offset else self._sql.SQL("")
        if limit:
            params.append(int(limit))
        if use_offset:
            params.append(int(offset))
        embedding_select = (
            self._sql.SQL(", embedding::text") if spec.embeddings else self._sql.SQL("")
        )
        # A metadata-only read doesn't fetch the document: detoasting it is
        # most of the bytes a page reads. The NULL keeps row[1] in place.
        document_select = (
            self._sql.SQL("document") if spec.documents else self._sql.SQL("NULL::text")
        )
        statement = self._sql.SQL(
            "SELECT id, {}, wing, room, metadata{} FROM {} {} {} {} {}"
        ).format(
            document_select,
            embedding_select,
            self._table_id,
            where_clause,
            order_clause,
            limit_clause,
            offset_clause,
        )
        return statement, params

    def delete(
        self,
        *,
        ids: Optional[list[str]] = None,
        where: Optional[dict] = None,
    ) -> None:
        if ids is not None and not ids:
            raise ValueError("Expected ids to be a non-empty list in delete")
        if not ids and not where:
            return
        _scrub_unstorable(ids=ids)
        self._ensure_setup(create=True)

        clauses = []
        params: list[Any] = []
        if ids:
            placeholders = self._sql.SQL(", ").join(self._sql.Placeholder() for _ in ids)
            clauses.append(self._sql.SQL("id IN ({})").format(placeholders))
            params.extend(ids)
        if where:
            where_sql, where_params = self._where_to_sql(where)
            if where_sql:
                # Parenthesised: a top-level $or compiles to "(a) OR (b)", and
                # ANDed with another clause unwrapped it would bind as
                # "(a) OR ((b) AND ...)".
                clauses.append(self._sql.SQL("({})").format(where_sql))
                params.extend(where_params)

        if not clauses:
            return
        cur = self._cursor()
        # The delete-through hook gets the ids that went. An id-only delete passes
        # its ids as given: a row already gone can still have a graph node. With a
        # condition the DELETE itself says which rows it took, so a row the
        # condition spared keeps its node.
        cur.execute(
            self._sql.SQL("DELETE FROM {} WHERE {}{}").format(
                self._table_id,
                self._sql.SQL(" AND ").join(clauses),
                self._sql.SQL(" RETURNING id" if where else ""),
            ),
            params,
        )
        deleted_ids = [row[0] for row in cur.fetchall()] if where else list(ids)
        self._notify_deleted(deleted_ids)

    def delete_where_keys_absent(self, ids: list, keys) -> None:
        """Delete each of ``ids`` whose metadata holds none of ``keys``, in one DELETE.

        The keys are tested in the DELETE itself, so a key committed after the caller read the rows still
        spares its row: under READ COMMITTED a row updated concurrently is re-checked against the condition
        before it is deleted. The delete-through hook gets the ids the DELETE returned. ``wing`` and ``room``
        live in columns, not in the metadata, so a request naming them is refused rather than judged wrongly.
        """
        keys = [str(k) for k in keys]
        in_columns = sorted({"wing", "room"}.intersection(keys))
        if in_columns:
            raise ValueError(
                f"delete_where_keys_absent: {', '.join(in_columns)} live in columns, not in the metadata; "
                "only metadata keys can be tested"
            )
        if not ids:
            return
        if not keys:
            self.delete(ids=list(ids))
            return
        _scrub_unstorable(ids=ids)
        self._ensure_setup(create=True)
        placeholders = self._sql.SQL(", ").join(self._sql.Placeholder() for _ in ids)
        cur = self._cursor()
        cur.execute(
            self._sql.SQL(
                "DELETE FROM {} WHERE id IN ({}) AND NOT (metadata ?| {}::text[]) RETURNING id"
            ).format(self._table_id, placeholders, self._sql.Placeholder()),
            [*ids, keys],
        )
        self._notify_deleted([row[0] for row in cur.fetchall()])

    def _notify_deleted(self, deleted_ids: list) -> None:
        # ── KG delete-through (AGE-integration drift prevention) ──
        # Symmetric to the write-through path: if a delete hook is
        # registered, notify it of the removed ids so AGE can drop the
        # corresponding Drawer nodes. Hook failures are caught + logged.
        hook = getattr(self, "_kg_deletethrough", None)
        if hook is not None and deleted_ids:
            try:
                hook(drawer_ids=deleted_ids)
            except Exception as e:  # noqa: BLE001 — opportunistic sync
                logger.warning(
                    "KG delete-through hook failed for %d ids: %s",
                    len(deleted_ids),
                    e,
                )

    def set_kg_deletethrough(self, hook) -> None:
        """Register a callable invoked after each successful drawer delete.

        Hook signature: ``hook(drawer_ids: list[str])``. Called once per
        ``delete`` call with the list of ids actually removed (resolved
        before the DELETE so ``where``-based deletes also propagate).
        Exceptions inside the hook are caught + logged.

        Set to ``None`` to disable. Pair with ``set_kg_writethrough`` —
        running one without the other drifts the graph out of sync with
        the relational table.
        """
        self._kg_deletethrough = hook

    def update(
        self,
        *,
        ids: list[str],
        documents: Optional[list[str]] = None,
        metadatas: Optional[list[dict]] = None,
        embeddings: Optional[list[list[float]]] = None,
    ) -> None:
        if documents is None and metadatas is None and embeddings is None:
            raise ValueError("update requires at least one of documents, metadatas, embeddings")
        if documents is not None or embeddings is not None:
            super().update(
                ids=ids,
                documents=documents,
                metadatas=metadatas,
                embeddings=embeddings,
            )
            return

        n = len(ids)
        if metadatas is not None and len(metadatas) != n:
            raise ValueError(f"metadatas length {len(metadatas)} does not match ids length {n}")
        _scrub_unstorable(ids=ids, metadatas=metadatas)
        self._ensure_setup(create=True)

        cur = self._cursor()
        for i, doc_id in enumerate(ids):
            meta = dict(metadatas[i]) if metadatas else {}
            raw_wing = meta.pop("wing", None)
            raw_room = meta.pop("room", None)
            set_parts = []
            params: list[Any] = []
            if raw_wing is not None:
                set_parts.append(self._sql.SQL("wing = %s"))
                params.append(_coerce_wing(raw_wing))
            if raw_room is not None:
                set_parts.append(self._sql.SQL("room = %s"))
                params.append(_metadata_value(raw_room))
            set_parts.append(self._sql.SQL("metadata = metadata || %s::jsonb"))
            params.append(json.dumps(meta))
            params.append(doc_id)
            cur.execute(
                self._sql.SQL("UPDATE {} SET {} WHERE id = %s").format(
                    self._table_id,
                    self._sql.SQL(", ").join(set_parts),
                ),
                params,
            )

    def rename_wing(self, *, from_wing: str, to_wing: str, batch_size: int = 500) -> dict:
        # from_wing stays literal so operators can rename AWAY from a
        # malformed wing (incl. the empty string); the destination gets the
        # same guard as writes so a rename can't mint a new malformed wing.
        to_wing = _coerce_wing(to_wing)
        self._ensure_setup(create=True)
        cur = self._cursor()
        renamed = 0
        # Batch the UPDATE to stay within statement_timeout. Each batch
        # auto-commits independently (connection has autocommit=True).
        while True:
            cur.execute(
                self._sql.SQL(
                    "UPDATE {} SET wing = %s"
                    " WHERE id IN ("
                    "   SELECT id FROM {} WHERE wing = %s LIMIT %s"
                    " )"
                ).format(self._table_id, self._table_id),
                [to_wing, from_wing, batch_size],
            )
            if cur.rowcount == 0:
                break
            renamed += cur.rowcount
        return {"renamed": renamed, "errors": 0}

    def count(self) -> int:
        self._ensure_setup(create=True)
        cur = self._cursor()
        # Public collection API: keep this exact. Use estimated_count() for
        # status/heuristic paths where stale PostgreSQL catalog stats are acceptable.
        cur.execute(self._sql.SQL("SELECT COUNT(*) FROM {}").format(self._table_id))
        return cur.fetchone()[0]

    def count_where(self, where: Optional[dict] = None) -> Optional[int]:
        """Exact count of rows matching ``where``, in one statement.

        Uses ``_where_to_sql``, the same translation ``get()`` uses, so this
        equals the length of a full paged ``get(where=where)``. ``wing`` and
        ``room`` filters are served by their btree indexes.
        """
        if not where:
            return self.count()
        self._ensure_setup(create=True)
        where_sql, where_params = self._where_to_sql(where)
        if not where_sql:
            return self.count()
        cur = self._cursor()
        cur.execute(
            self._sql.SQL("SELECT COUNT(*) FROM {} WHERE {}").format(self._table_id, where_sql),
            where_params,
        )
        return cur.fetchone()[0]

    def estimated_count(self) -> int:
        self._ensure_setup(create=True)
        return self._estimated_count()

    # ------------------------------------------------------------------
    # Source manifest (#575)
    # ------------------------------------------------------------------
    # One row per (source_file, extract_mode): the mtime, chunk count and schema version of
    # the last pass that filed every chunk of that source. The convo miner writes it last,
    # after all of a pass's upserts, so a crashed pass leaves the previous row and the file
    # is re-mined (the #2183 guarantee). With it, a re-mine no longer re-stamps every
    # unchanged chunk: on familiar (2026-10-21) those metadata UPDATEs were non-HOT and
    # wrote all eight drawer indexes, HNSW included, 33k rows per pass of one transcript.

    supports_source_manifest = True

    @property
    def _manifest_id(self):
        return self._sql.Identifier(f"{self.table_name}_source_manifest")

    def _ensure_manifest(self) -> None:
        if getattr(self, "_manifest_ready", False):
            return
        self._ensure_setup(create=True)
        self._cursor().execute(
            self._sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} ("
                " source_file text NOT NULL,"
                " extract_mode text NOT NULL,"
                " source_mtime double precision,"
                " chunk_total integer NOT NULL,"
                " normalize_version integer NOT NULL,"
                " updated_at timestamptz NOT NULL DEFAULT now(),"
                " PRIMARY KEY (source_file, extract_mode))"
            ).format(self._manifest_id)
        )
        # The exchange chunker's version (upstream #2591): a row written by an older chunker is stale in the exchange
        # scope, so its file re-mines once. Nullable and added in place, so rows from before it read as version 1.
        self._cursor().execute(
            self._sql.SQL(
                "ALTER TABLE {} ADD COLUMN IF NOT EXISTS convo_chunker_version integer"
            ).format(self._manifest_id)
        )
        self._manifest_ready = True

    def manifest_get(self, extract_mode: str, source_files: Optional[list] = None) -> dict:
        """``{source_file: {"source_mtime", "chunk_total", "normalize_version", "convo_chunker_version"}}``."""
        self._ensure_manifest()
        params: list[Any] = [extract_mode]
        sql = self._sql.SQL(
            "SELECT source_file, source_mtime, chunk_total, normalize_version, convo_chunker_version FROM {}"
            " WHERE extract_mode = %s"
        ).format(self._manifest_id)
        if source_files is not None:
            files = [f for f in source_files if isinstance(f, str)]
            if not files:
                return {}
            sql = sql + self._sql.SQL(" AND source_file = ANY(%s)")
            params.append(files)
        cur = self._cursor()
        cur.execute(sql, params)
        return {
            row[0]: {
                "source_mtime": row[1],
                "chunk_total": row[2],
                "normalize_version": row[3],
                "convo_chunker_version": row[4],
            }
            for row in cur.fetchall()
        }

    def manifest_put(
        self,
        source_file: str,
        extract_mode: str,
        source_mtime: Optional[float],
        chunk_total: int,
        normalize_version: int,
        convo_chunker_version: Optional[int] = None,
    ) -> None:
        self._ensure_manifest()
        from ..redact import stored_identity

        if stored_identity("source_file", source_file) != source_file:
            # The write boundary rewrites this path in a drawer's metadata, and this side table takes no write
            # through it: record no row, and clear one an earlier write left. Stored under the rewritten form
            # instead, two paths that rewrite alike would share one row and one could be taken as mined. With
            # no row the next mine checks the file's drawers, as a mine without a manifest does.
            self._cursor().execute(
                self._sql.SQL("DELETE FROM {} WHERE source_file = %s AND extract_mode = %s").format(
                    self._manifest_id
                ),
                [source_file, extract_mode],
            )
            return
        self._cursor().execute(
            self._sql.SQL(
                "INSERT INTO {} (source_file, extract_mode, source_mtime, chunk_total,"
                " normalize_version, convo_chunker_version, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, now())"
                " ON CONFLICT (source_file, extract_mode) DO UPDATE SET"
                " source_mtime = EXCLUDED.source_mtime, chunk_total = EXCLUDED.chunk_total,"
                " normalize_version = EXCLUDED.normalize_version,"
                " convo_chunker_version = EXCLUDED.convo_chunker_version, updated_at = now()"
            ).format(self._manifest_id),
            [
                source_file,
                extract_mode,
                source_mtime,
                int(chunk_total),
                int(normalize_version),
                None if convo_chunker_version is None else int(convo_chunker_version),
            ],
        )

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------
    # Connection / DDL helpers
    # ------------------------------------------------------------------

    @property
    def _sql(self):
        _psycopg2, sql = _load_psycopg2()
        return sql

    @property
    def _table_id(self):
        return self._sql.Identifier(self.table_name)

    @property
    def _vec_type_sql(self):
        if not self._vec_type:
            raise RuntimeError("PostgreSQL vector type was not detected")
        return self._sql.SQL(self._vec_type)

    def _get_conn(self):
        psycopg2, _sql = _load_psycopg2()
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self.dsn)
            self._conn.autocommit = True
            self._apply_session_settings(self._conn)
        return self._conn

    def _drop_conn(self) -> None:
        """Release a connection we have established is dead.

        Abandoning it instead of closing it is how two forever-cached idle
        connections pinned a smart shutdown open for 37.5 hours on
        2026-08-07; the close is best-effort because the socket is already
        gone by definition.
        """
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - the socket is already gone
            logger.debug("postgres: closing a dead connection failed", exc_info=True)

    def _cursor(self) -> _RetryingCursor:
        """Every statement on the cached connection goes through here.

        One seam rather than a guard at each call site: the failure is a
        property of the cached connection, not of any particular query, so
        anything that reaches the database through ``_conn`` needs it.
        """
        return _RetryingCursor(self)

    def _apply_session_settings(self, conn) -> None:
        """Per-connection GUCs the kNN path depends on.

        ``hnsw.iterative_scan`` (pgvector >= 0.8): a filtered kNN
        (``WHERE wing = %s ORDER BY embedding <=> q LIMIT k``) is planned as
        an HNSW index scan *then* a filter. The index hands back its
        ``ef_search`` nearest rows palace-wide and the filter discards the
        ones outside the wing — so a wing that isn't in the global top-N
        gets ZERO rows, no matter how good its best match is. Measured
        2026-09-03 on a 757K-drawer palace: a 13K-drawer wing returned 0 for a
        well-formed prose query (``Rows Removed by Filter: 47``) while the
        same query unscoped returned 20 and an exact scan returned 5.
        ``relaxed_order`` makes the index keep scanning until LIMIT rows
        survive the filter. Session-scoped, so it must be set on every new
        connection (autocommit means no ``SET LOCAL``). Tolerated on older
        pgvector (unknown GUC) — logged once, never fatal.
        MEMPALACE_PG_HNSW_ITERATIVE_SCAN=off disables; any other value is
        passed through (``relaxed_order`` | ``strict_order``).
        """
        mode = os.environ.get("MEMPALACE_PG_HNSW_ITERATIVE_SCAN", "relaxed_order").strip()
        if not mode or mode.lower() == "off":
            return
        if mode not in ("relaxed_order", "strict_order"):
            logger.warning(
                "MEMPALACE_PG_HNSW_ITERATIVE_SCAN=%r not in (relaxed_order, strict_order); "
                "using relaxed_order",
                mode,
            )
            mode = "relaxed_order"
        try:
            cur = conn.cursor()
            cur.execute("SET hnsw.iterative_scan = " + mode)
        except Exception as exc:  # noqa: BLE001 — pgvector < 0.8 has no such GUC
            if not getattr(self, "_iterative_scan_warned", False):
                logger.info(
                    "postgres: hnsw.iterative_scan unavailable (%s); filtered kNN may "
                    "under-return on wing-scoped queries — upgrade pgvector to >= 0.8",
                    str(exc).splitlines()[0][:120],
                )
                self._iterative_scan_warned = True

    def _detect_extensions(self, *, create: bool = False) -> None:
        if self._vec_type:
            return

        cur = self._cursor()
        cur.execute(
            "SELECT extname FROM pg_extension WHERE extname IN ('pg_sorted_heap', 'vector')"
        )
        installed = {row[0] for row in cur.fetchall()}

        if "pg_sorted_heap" in installed:
            self._vec_type = "svec"
            self._table_am = "sorted_heap"
            self._index_am = "sorted_hnsw"
        elif "vector" in installed:
            self._vec_type = "vector"
            self._table_am = "heap"
            self._index_am = "hnsw"
        elif create:
            for extension, vec_type, table_am, index_am in (
                ("pg_sorted_heap", "svec", "sorted_heap", "sorted_hnsw"),
                ("vector", "vector", "heap", "hnsw"),
            ):
                try:
                    cur.execute(
                        self._sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(
                            self._sql.Identifier(extension)
                        )
                    )
                    self._vec_type = vec_type
                    self._table_am = table_am
                    self._index_am = index_am
                    break
                except Exception:
                    logger.debug(
                        "Could not create PostgreSQL extension %s", extension, exc_info=True
                    )
                    continue

        if not self._vec_type:
            raise RuntimeError(
                "PostgreSQL backend requires pgvector or pg_sorted_heap. "
                "Install one of them with CREATE EXTENSION before opening read-only collections."
            )

    def _open(self, *, create: bool) -> None:
        self._detect_extensions(create=create)
        if create:
            self._ensure_setup(create=True)
            return
        if not self._table_exists():
            raise PalaceNotFoundError(f"PostgreSQL collection does not exist: {self.table_name}")
        self._setup_done = True

    def _table_exists(self) -> bool:
        cur = self._cursor()
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            (self.table_name,),
        )
        return cur.fetchone() is not None

    def has_source_file_index(self) -> bool:
        """True when a valid, non-partial btree leads with ``metadata->>'source_file'``.

        That index is what makes a per-file lookup one indexed query at any list
        size (#567). It is built by ``_create_table`` for a new palace, but an
        older palace only has it if an operator built it, so ask ``pg_index``
        rather than assume it from the backend type. Only True is cached: a
        palace whose index is built later is found on the next check.
        """
        if self._source_file_indexed:
            return True
        try:
            cur = self._cursor()
            cur.execute(
                """
                SELECT 1
                FROM pg_index idx
                JOIN pg_class t ON t.oid = idx.indrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                JOIN pg_class ix ON ix.oid = idx.indexrelid
                JOIN pg_am am ON am.oid = ix.relam
                WHERE n.nspname = current_schema()
                  AND t.relname = %s
                  AND am.amname = 'btree'
                  AND idx.indisvalid
                  AND idx.indpred IS NULL
                  -- key 1 only; the deparse wraps an expression in parentheses
                  -- ("((metadata ->> 'source_file'::text))"), so trim them at the
                  -- ends alone: a key literal such as 'source_(file)' must not match
                  AND btrim(pg_get_indexdef(idx.indexrelid, 1, false), '()')
                      = 'metadata ->> ''source_file''::text'
                LIMIT 1
                """,
                (self.table_name,),
            )
            found = cur.fetchone() is not None
        except Exception:
            logger.debug("source_file index check failed on %s", self.table_name, exc_info=True)
            return False
        if found:
            self._source_file_indexed = True
        elif self.table_name not in _WARNED_NO_SOURCE_FILE_INDEX:
            _WARNED_NO_SOURCE_FILE_INDEX.add(self.table_name)
            logger.warning(
                "%s has no index on metadata->>'source_file': every per-file lookup scans "
                "the table. Build it once with `mempalace lookup-indexes`, or: CREATE INDEX CONCURRENTLY "
                "%s_source_file_id_idx ON %s ((metadata->>'source_file'), id); ANALYZE;",
                self.table_name,
                self.table_name,
                self.table_name,
            )
        return found

    def _resolve_lookup_table(self, cur) -> tuple[int, str]:
        """(oid, schema) of the table this collection's own statements reach. They name it unqualified, so it is
        found through search_path, and every catalog check, DDL and page count here uses this same table rather
        than one assumed to be in current_schema()."""
        cur.execute(
            "SELECT c.oid, n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.oid = to_regclass(%s)",
            (self._table_id.as_string(cur.connection),),
        )
        row = cur.fetchone()
        if row is None:
            raise PalaceNotFoundError(f"PostgreSQL collection does not exist: {self.table_name}")
        return int(row[0]), row[1]

    def _lookup_index_state(
        self, cur, table_oid: int, key: str
    ) -> tuple[Optional[bool], list[str]]:
        """Discovery for one lookup key. (True, names): these valid, non-partial btrees lead with
        ``metadata->>'<key>'`` (for ORDERED_LOOKUP_KEYS, with ``id`` as the second key column), whatever they are
        called. (False, []): no valid one, but an INVALID non-unique one of that shape sits under the lookup name (a
        failed CONCURRENTLY build). (None, []): neither, which includes a source_file index on the expression alone
        (it can't serve `ORDER BY id LIMIT n` without the walk). The plan check accepts exactly the names returned
        here, so discovery and the plan check use one rule."""
        lookup_name = lookup_index_name(self.table_name, key)
        cur.execute(
            """
            SELECT ix.relname, idx.indisvalid, idx.indisunique
            FROM pg_index idx
            JOIN pg_class ix ON ix.oid = idx.indexrelid
            JOIN pg_am am ON am.oid = ix.relam
            WHERE idx.indrelid = %s
              AND am.amname = 'btree'
              AND idx.indpred IS NULL
              AND btrim(pg_get_indexdef(idx.indexrelid, 1, false), '()')
                  = 'metadata ->> ' || quote_literal(%s) || '::text'
              AND (NOT %s OR (idx.indnkeyatts >= 2 AND pg_get_indexdef(idx.indexrelid, 2, false) = 'id'
                              AND """
            + _plain_key_column_sql(0)
            + " AND "
            + _plain_key_column_sql(1)
            + """))
            ORDER BY ix.relname = %s DESC, ix.relname
            """,
            (table_oid, key, key in ORDERED_LOOKUP_KEYS, lookup_name),
        )
        rows = cur.fetchall()
        valid = [name for name, ok, _unique in rows if ok]
        if valid:
            return True, valid
        if any(name == lookup_name and not unique for name, _ok, unique in rows):
            return False, []
        return None, []

    def _named_lookup_index(
        self, cur, table_oid: int, name: str, key: str
    ) -> Optional[tuple[bool, bool, bool]]:
        """(valid, is_lookup, marked) for the index called ``name`` on this table, or None when there is none.
        is_lookup: it is exactly a lookup index for ``key`` (a non-unique, non-partial btree on ``metadata->>'<key>'``
        alone, or on ``(metadata->>'<key>', id)`` for ORDERED_LOOKUP_KEYS, with no INCLUDE columns, and every key
        column plain: ascending, default operator class, its own collation; _plain_key_column_sql). marked: its
        comment carries this tool's build mark (_LOOKUP_BUILD_MARK), which only ensure_lookup_indexes writes. A
        definition alone never proves the tool built an index: a person can build the same shape by hand."""
        ordered = key in ORDERED_LOOKUP_KEYS
        cur.execute(
            """
            SELECT idx.indisvalid,
                   am.amname = 'btree' AND idx.indpred IS NULL AND NOT idx.indisunique
                   AND idx.indnatts = %s AND idx.indnkeyatts = %s
                   AND btrim(pg_get_indexdef(idx.indexrelid, 1, false), '()')
                       = 'metadata ->> ' || quote_literal(%s) || '::text'
                   AND """
            + _plain_key_column_sql(0)
            + """
                   AND (NOT %s OR (pg_get_indexdef(idx.indexrelid, 2, false) = 'id' AND """
            + _plain_key_column_sql(1)
            + """)),
                   coalesce(obj_description(idx.indexrelid, 'pg_class'), '') LIKE %s
            FROM pg_index idx
            JOIN pg_class ix ON ix.oid = idx.indexrelid
            JOIN pg_am am ON am.oid = ix.relam
            WHERE idx.indrelid = %s AND ix.relname = %s
            """,
            (
                2 if ordered else 1,
                2 if ordered else 1,
                key,
                ordered,
                _LOOKUP_BUILD_MARK + "%",
                table_oid,
                name,
            ),
        )
        row = cur.fetchone()
        return None if row is None else (bool(row[0]), bool(row[1]), bool(row[2]))

    def _build_lookup_index(
        self,
        cur,
        _sql,
        table_oid: int,
        schema: str,
        key: str,
        state: Optional[bool],
        build_id: str,
    ) -> dict:
        """Build one missing lookup index with CREATE INDEX CONCURRENTLY and mark it as this tool's (COMMENT ON
        INDEX, _LOOKUP_BUILD_MARK + build id). A failure is reported, never raised: the row gets state "failed" and
        the error.

        An INVALID index is dropped only when it is provably this tool's: it carries the build mark (a leftover of
        an earlier run), or this run's own CREATE made it (nothing held the name before). A failed build whose
        leftover can't be dropped is marked, so the next run can drop it. Any other index under the lookup name,
        including a hand-built one of the same shape, is reported (``leftover``) and left intact."""
        name = lookup_index_name(self.table_name, key)
        index_id = _sql.Identifier(schema, name)
        drop = _sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS {}").format(index_id)
        mark = _sql.SQL("COMMENT ON INDEX {} IS {}").format(
            index_id, _sql.Literal(_LOOKUP_BUILD_MARK + build_id)
        )
        before = self._named_lookup_index(cur, table_oid, name, key)

        def not_ours(named) -> str:
            if not named[1]:
                return f"name conflict: {name} is another index; left intact"
            return (
                f"{name} is an INVALID index this tool did not build (no build mark); left intact"
            )

        if state is False and not (before is not None and before[1] and before[2]):
            reason = not_ours(before)
            return {
                "key": key,
                "index": name,
                "state": "failed",
                "error": reason,
                "leftover": reason,
            }
        try:
            if state is False:
                cur.execute(drop)  # our own marked leftover
                before = None
            cur.execute(
                _sql.SQL("CREATE INDEX CONCURRENTLY IF NOT EXISTS {} ON {} {}").format(
                    _sql.Identifier(name),
                    _sql.Identifier(schema, self.table_name),
                    _lookup_index_columns(_sql, key),
                )
            )
            now, valid = self._lookup_index_state(cur, table_oid, key)
            if now is not True:
                raise RuntimeError(
                    f"{name} is not a valid lookup index after CREATE INDEX CONCURRENTLY"
                )
        except Exception as exc:
            row = {
                "key": key,
                "index": name,
                "state": "failed",
                "error": f"{type(exc).__name__}: {exc}".strip(),
            }
            try:
                named = self._named_lookup_index(cur, table_oid, name, key)
                ours = named is not None and named[1] and (named[2] or before is None)
                if named is not None and not ours:
                    row["leftover"] = not_ours(named)
                elif named is not None and not named[0]:
                    try:
                        cur.execute(drop)
                        row["leftover"] = "dropped"
                    except Exception as drop_exc:
                        try:
                            cur.execute(mark)  # so the next run knows this leftover is the tool's
                            marked = "marked for the next run"
                        except Exception:
                            marked = "and could not be marked"
                        row["leftover"] = (
                            f"still there ({marked}), drop failed: {type(drop_exc).__name__}: {drop_exc}"
                        ).strip()
            except Exception as check_exc:
                row["leftover"] = f"not checked: {type(check_exc).__name__}: {check_exc}".strip()
            logger.error(
                "lookup index %s failed: %s (leftover: %s)",
                name,
                row["error"],
                row.get("leftover", "none"),
            )
            return row
        row = {
            "key": key,
            "index": name if name in valid else valid[0],
            "state": "built",
            "valid_indexes": valid,
        }
        if name in valid:
            try:
                cur.execute(mark)
                row["marked"] = True
            except Exception:
                logger.warning("lookup index %s built but not marked", name, exc_info=True)
                row["marked"] = False
        return row

    def ensure_lookup_indexes(
        self, *, dry_run: bool = False, plan_check_min_pages: int = 1000
    ) -> list[dict]:
        """Build every missing lookup index (LOOKUP_INDEX_KEYS) on an existing palace, online.

        All on a side connection with ``statement_timeout`` lifted for that session only (the role's own timeout
        would cancel the build), holding a per-table advisory lock for the whole run, so two runs never drop or build
        under each other; every state read of a run that changes anything happens under it (a dry run reads without
        it). Raises LookupIndexesBusy when another run holds it. The lock protects lookup-indexes runs from each
        other, not from an index someone builds by hand at the same moment. The table is the one the collection's
        own statements reach through search_path, resolved once to its oid.

        For each key without a valid index: drop an INVALID leftover under the lookup name only if it carries this
        tool's build mark, ``CREATE INDEX CONCURRENTLY``, confirm it is valid, and mark it (COMMENT ON INDEX,
        _LOOKUP_BUILD_MARK + this run's build id). An unmarked INVALID index, even of the same shape, is a person's:
        reported, never dropped. A failed build is reported (state "failed", ``error``, ``leftover``), not raised. Then ``ANALYZE`` the table, on every run that is not a dry run: an expression index
        has no statistics until then, and the planner keeps its default guess and the old plan (2026-11-21: both
        judged-parent indexes went unused until ANALYZE), so a palace whose indexes exist without statistics is
        repaired by a rerun. Then ``EXPLAIN (FORMAT JSON)`` (nothing executes) of the statement get() sends for the
        judged-parent lookup (on parent_drawer_id and parent_entry_id; source_file's lookups have other shapes, so its
        plan is not judged with this one) records whether its plan uses one of the key's valid indexes, twice: the
        per-value plan (plan_uses_index) and the generic plan a prepared statement can be given
        (generic_plan_uses_index). The key is inlined in that statement (_field_filter_to_sql), which is what lets the
        generic plan use the index.

        Returns one dict per key: key, index, state (present | built | failed | missing in a dry run), and, only
        where they apply:
        - valid_indexes: on present and built rows;
        - error and leftover: on failed rows (leftover only when a leftover or a name conflict was found);
        - plan_uses_index: on present and built rows of a run that is not a dry run. None with a plan_note when the
          plan is not judged: "no judged-parent lookup on this key" (source_file), or "small table" below
          ``plan_check_min_pages``, where a scan is cheaper than any index;
        - generic_plan_uses_index: only where plan_uses_index is True or False.
        Read the optional ones with ``row.get()``.
        """
        psycopg2, _sql = _load_psycopg2()
        conn = psycopg2.connect(self.dsn)
        conn.autocommit = True  # CREATE INDEX CONCURRENTLY cannot run inside a transaction
        report = []
        try:
            # The plan check below plans what get() sends; plan it under the same session settings get() has.
            self._apply_session_settings(conn)
            with conn.cursor() as cur:
                cur.execute("SET statement_timeout = 0")
                cur.execute("SET lock_timeout = '60s'")
                if not dry_run:
                    # Session-level: held across the autocommit statements, released when the connection closes.
                    cur.execute(
                        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                        (f"mempalace.lookup_indexes:{self.table_name}",),
                    )
                    if not cur.fetchone()[0]:
                        raise LookupIndexesBusy(
                            f"another lookup-indexes run holds the lock on {self.table_name}; try again when it ends"
                        )
                table_oid, schema = self._resolve_lookup_table(cur)
                build_id = f"{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
                for key in LOOKUP_INDEX_KEYS:
                    state, valid = self._lookup_index_state(cur, table_oid, key)
                    if state is True:
                        report.append(
                            {
                                "key": key,
                                "index": valid[0],
                                "state": "present",
                                "valid_indexes": valid,
                            }
                        )
                    elif dry_run:
                        name = lookup_index_name(self.table_name, key)
                        report.append({"key": key, "index": name, "state": "missing"})
                    else:
                        report.append(
                            self._build_lookup_index(
                                cur, _sql, table_oid, schema, key, state, build_id
                            )
                        )
                if not dry_run:
                    cur.execute(
                        _sql.SQL("ANALYZE {}").format(_sql.Identifier(schema, self.table_name))
                    )
                    cur.execute("SELECT relpages FROM pg_class WHERE oid = %s", (table_oid,))
                    pages = cur.fetchone()[0] or 0
                    probe_spec = _IncludeSpec.resolve(["metadatas"], default_distances=False)
                    for row in report:
                        if row["state"] not in ("present", "built"):
                            continue
                        if row["key"] not in _JUDGED_PARENT_KEYS:
                            row["plan_uses_index"] = None
                            row["plan_note"] = "no judged-parent lookup on this key"
                            continue
                        if pages < plan_check_min_pages:
                            row["plan_uses_index"] = None
                            row["plan_note"] = "small table"
                            continue
                        statement, params = self._get_statement(
                            ids=None,
                            where={row["key"]: {"$in": list(_LOOKUP_PROBE_IDS)}},
                            limit=_LOOKUP_PROBE_LIMIT,
                            offset=None,
                            spec=probe_spec,
                            resume_after=None,
                        )
                        cur.execute(_sql.SQL("EXPLAIN (FORMAT JSON) {}").format(statement), params)
                        plan = cur.fetchone()[0]
                        generic = self._explain_generic(cur, _sql, statement, params)
                        row["plan_uses_index"] = bool(
                            _plan_index_names(plan) & set(row["valid_indexes"])
                        )
                        row["generic_plan_uses_index"] = bool(
                            _plan_index_names(generic) & set(row["valid_indexes"])
                        )
        finally:
            conn.close()
        if any(r["key"] == "source_file" and r["state"] in ("present", "built") for r in report):
            self._source_file_indexed = True
        return report

    def _explain_generic(self, cur, _sql, statement, params) -> Any:
        """``EXPLAIN (FORMAT JSON)`` of the generic plan of ``statement``: the plan a prepared statement gets when
        postgres stops planning per call. psycopg prepares a statement after a few runs on one connection, and
        postgres may then reuse one plan for every value, so a lookup must be served by its index under that plan
        too, not only under the per-value plan a plain EXPLAIN shows. Prepared here with numbered parameters under
        ``plan_cache_mode = force_generic_plan``, explained with the probe's values, then deallocated."""
        text = statement.as_string(cur.connection)
        if text.count("%") != len(
            params
        ):  # each placeholder is one "%s"; any other "%" would be misnumbered
            raise ValueError(
                "the lookup statement has a literal '%'; its placeholders can't be numbered"
            )
        numbers = iter(range(1, len(params) + 1))
        text = re.sub(r"%s", lambda _m: f"${next(numbers)}", text)
        cur.execute("SET plan_cache_mode = force_generic_plan")
        try:
            cur.execute("PREPARE mempalace_lookup_probe AS " + text)
            try:
                cur.execute(
                    _sql.SQL("EXPLAIN (FORMAT JSON) EXECUTE mempalace_lookup_probe({})").format(
                        _sql.SQL(", ").join(_sql.Literal(p) for p in params)
                    )
                )
                return cur.fetchone()[0]
            finally:
                cur.execute("DEALLOCATE mempalace_lookup_probe")
        finally:
            cur.execute("RESET plan_cache_mode")

    def _ensure_setup(self, *, create: bool = True) -> None:
        if self._setup_done:
            return

        self._detect_extensions(create=create)
        if not create and not self._table_exists():
            raise PalaceNotFoundError(f"PostgreSQL collection does not exist: {self.table_name}")

        if create:
            cur = self._cursor()
            self._create_table(cur)
        self._setup_done = True

    def _create_table(self, cur) -> None:
        if self._table_exists():
            return

        vec_type = self._sql.SQL("{}({})").format(
            self._vec_type_sql, self._sql.SQL(str(EMBEDDING_DIM))
        )
        if self._table_am == "sorted_heap":
            cur.execute(
                self._sql.SQL(
                    "CREATE TABLE {} ("
                    "wing text COLLATE \"C\" NOT NULL DEFAULT '', "
                    "room text COLLATE \"C\" NOT NULL DEFAULT '', "
                    "id text NOT NULL, "
                    "document text NOT NULL, "
                    "embedding {}, "
                    "metadata jsonb DEFAULT '{{}}', "
                    "PRIMARY KEY (wing, room, id)"
                    ") USING sorted_heap"
                ).format(self._table_id, vec_type)
            )
            cur.execute(
                self._sql.SQL("CREATE UNIQUE INDEX {} ON {} USING btree (id)").format(
                    self._sql.Identifier(f"{self.table_name}_id_idx"), self._table_id
                )
            )
        else:
            # doc_tsv is a generated tsvector column for BM25 search via
            # plainto_tsquery/websearch_to_tsquery. Truncated to 100KB to
            # stay under postgres's 1MB tsvector cap (some drawers are
            # very large; the head 100KB is plenty for keyword surface).
            cur.execute(
                self._sql.SQL(
                    "CREATE TABLE {} ("
                    "id text PRIMARY KEY, "
                    "wing text NOT NULL DEFAULT '', "
                    "room text NOT NULL DEFAULT '', "
                    "document text NOT NULL, "
                    "embedding {}, "
                    "metadata jsonb DEFAULT '{{}}', "
                    "doc_tsv tsvector GENERATED ALWAYS AS ("
                    "    to_tsvector('english', substring(coalesce(document, '') for 100000))"
                    ") STORED"
                    ")"
                ).format(self._table_id, vec_type)
            )
            for column in ("wing", "room"):
                cur.execute(
                    self._sql.SQL("CREATE INDEX {} ON {} ({})").format(
                        self._sql.Identifier(f"{self.table_name}_{column}_idx"),
                        self._table_id,
                        self._sql.Identifier(column),
                    )
                )
            # GIN on doc_tsv — BM25 keyword search path. Index build is
            # incremental on the empty table; later writes auto-update it.
            cur.execute(
                self._sql.SQL("CREATE INDEX {} ON {} USING gin (doc_tsv)").format(
                    self._sql.Identifier(f"{self.table_name}_doc_tsv_idx"),
                    self._table_id,
                )
            )
            # GIN trigram on document — ILIKE substring fallback for
            # underscore-bearing identifiers (ts_rank_cd,
            # websearch_to_tsquery, etc.) that postgres's tsvector parser
            # splits into separate tokens. Requires the pg_trgm extension
            # — migrate-to-postgres' phase_1_schema installs it; an
            # in-process backend init in a fresh DB without pg_trgm will
            # skip this index gracefully via the try/except.
            try:
                cur.execute(
                    self._sql.SQL("CREATE INDEX {} ON {} USING gin (document gin_trgm_ops)").format(
                        self._sql.Identifier(f"{self.table_name}_doc_trgm_idx"),
                        self._table_id,
                    )
                )
            except Exception:
                logger.warning(
                    "pg_trgm extension not available; skipping trigram index "
                    "on %s.document — ILIKE substring search will be slow. "
                    "Install with: CREATE EXTENSION pg_trgm;",
                    self.table_name,
                )

        # Every per-file lookup (the mine's scoped prefetch, file_already_mined, the purge
        # before a re-file) compiles to `metadata->>'source_file' = %s`. The metadata GIN
        # serves `@>`, not `->>`, so without this each one is a sequential scan: ~24 s on a
        # 1.16M-drawer palace (#567). An existing palace builds it once, CONCURRENTLY.
        # The same for the other lookup keys (LOOKUP_INDEX_KEYS). An existing palace builds the missing ones with
        # ensure_lookup_indexes() (`mempalace lookup-indexes`), CONCURRENTLY and followed by ANALYZE.
        # source_file's carries id (ORDERED_LOOKUP_KEYS), so its limited reads come out of the index in id order.
        for key in LOOKUP_INDEX_KEYS:
            cur.execute(
                self._sql.SQL("CREATE INDEX {} ON {} {}").format(
                    self._sql.Identifier(lookup_index_name(self.table_name, key)),
                    self._table_id,
                    _lookup_index_columns(self._sql, key),
                )
            )

        logger.info(
            "Created PostgreSQL collection %s (%s, %s)",
            self.table_name,
            self._table_am,
            self._vec_type,
        )

    def _maybe_create_vector_index(self, *, inserted_rows: int = 0) -> None:
        if self._vector_index_ready:
            return
        self._rows_since_index_check += inserted_rows
        if self._rows_since_index_check < VECTOR_INDEX_CHECK_INTERVAL_ROWS:
            return
        self._rows_since_index_check = 0

        index_name = f"{self.table_name}_vec_idx"

        # Open a side connection for the index-management transaction.
        # pg_advisory_xact_lock auto-releases at commit and requires a
        # real transaction; the main backend connection is autocommit=
        # True, and psycopg forbids toggling autocommit mid-flight (we
        # hit this earlier in phase_1_schema). A short-lived side
        # connection sidesteps both constraints.
        #
        # The advisory lock serializes check+create across every
        # connection on this database, preventing the lookup-vs-create
        # race that wedges Postgres when concurrent writers cross the
        # threshold simultaneously and each issue their own CREATE
        # INDEX (each takes ACCESS EXCLUSIVE; they stack and block all
        # other writes for the duration of the build).
        #
        # `IF NOT EXISTS` is belt-and-suspenders against any path that
        # slips past the advisory (e.g. an out-of-band loader that
        # already created an HNSW under this exact name).
        psycopg2, _sql = _load_psycopg2()
        ix_conn = psycopg2.connect(self.dsn)
        try:
            with ix_conn:
                with ix_conn.cursor() as cur:
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(%s))",
                        (f"vec_idx:{self.table_name}",),
                    )
                    # Structure-based existence check (#73 priority 1).
                    # Earlier versions queried by literal index name —
                    # which missed out-of-band indexes created by
                    # migration tooling or operators under different
                    # names. The race got us once already: the
                    # canonical name `{table}_vec_idx` didn't match
                    # the migration's `{table}_embedding_hnsw`, so
                    # every threshold crossing fell through to CREATE
                    # INDEX and stacked duplicate full HNSW builds
                    # holding ACCESS EXCLUSIVE for 30+ min.
                    #
                    # The new check asks pg_index: "is there *any*
                    # valid `{index_am}` index covering the embedding
                    # column on this table?". Catches any name and
                    # filters out half-built / invalid indexes.
                    #
                    # The legacy name lookup remains as belt-and-
                    # suspenders below — covers edge cases where the
                    # structural check might be ambiguous (e.g. a
                    # partial-build that recorded indisvalid=true
                    # against the wrong amname after a backend
                    # upgrade).
                    cur.execute(
                        """
                        SELECT 1
                        FROM pg_class ix
                        JOIN pg_index idx ON idx.indexrelid = ix.oid
                        JOIN pg_class t ON t.oid = idx.indrelid
                        JOIN pg_namespace n ON n.oid = t.relnamespace
                        JOIN pg_am am ON am.oid = ix.relam
                        JOIN pg_attribute a
                            ON a.attrelid = t.oid AND a.attnum = ANY(idx.indkey)
                        WHERE n.nspname = current_schema()
                          AND t.relname = %s
                          AND a.attname = 'embedding'
                          AND am.amname = %s
                          AND idx.indisvalid
                        LIMIT 1
                        """,
                        (self.table_name, self._index_am),
                    )
                    if cur.fetchone():
                        self._vector_index_ready = True
                        return
                    # Legacy name lookup retained as belt-and-suspenders.
                    cur.execute(
                        "SELECT 1 FROM pg_indexes WHERE indexname = %s",
                        (index_name,),
                    )
                    if cur.fetchone():
                        self._vector_index_ready = True
                        return

                    if self._estimated_count() < VECTOR_INDEX_MIN_ROWS:
                        return

                    ops = "svec_cosine_ops" if self._vec_type == "svec" else "vector_cosine_ops"
                    cur.execute(
                        self._sql.SQL(
                            "CREATE INDEX IF NOT EXISTS {} ON {} USING {} (embedding {})"
                        ).format(
                            self._sql.Identifier(index_name),
                            self._table_id,
                            self._sql.SQL(self._index_am),
                            self._sql.SQL(ops),
                        )
                    )
                    self._vector_index_ready = True
        finally:
            ix_conn.close()

    def _estimated_count(self) -> int:
        cur = self._cursor()
        cur.execute(
            """
            SELECT GREATEST(
                COALESCE(c.reltuples, 0),
                COALESCE(s.n_live_tup, 0)
            )::bigint
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_stat_all_tables s ON s.relid = c.oid
            WHERE n.nspname = 'public' AND c.relname = %s
            """,
            (self.table_name,),
        )
        row = cur.fetchone()
        if not row:
            return self._local_row_estimate
        return max(int(row[0]), self._local_row_estimate)

    def _where_to_sql(self, where: Optional[dict[str, Any]]):
        if not where:
            return None, []
        if not isinstance(where, dict):
            raise ValueError("PostgreSQL where filter must be a dictionary")

        if len(where) == 1 and next(iter(where)) in ("$and", "$or"):
            operator = next(iter(where))
            conditions = where[operator]
            if not isinstance(conditions, list) or not conditions:
                raise ValueError(f"PostgreSQL where operator {operator} requires a non-empty list")
            parts = []
            params = []
            for condition in conditions:
                clause, clause_params = self._where_to_sql(condition)
                if clause is None:
                    raise ValueError(
                        f"PostgreSQL where operator {operator} contains an empty filter"
                    )
                parts.append(self._sql.SQL("({})").format(clause))
                params.extend(clause_params)
            joiner = self._sql.SQL(" AND " if operator == "$and" else " OR ")
            return joiner.join(parts), params

        clauses = []
        params = []
        for key, value in where.items():
            if key.startswith("$"):
                raise UnsupportedFilterError(f"unsupported PostgreSQL where operator: {key}")
            clause, clause_params = self._field_filter_to_sql(key, value)
            clauses.append(clause)
            params.extend(clause_params)
        if not clauses:
            return None, []
        return self._sql.SQL(" AND ").join(clauses), params

    def _field_filter_to_sql(self, key: str, value: Any):
        # JSONB list-membership operators apply to fields that hold an
        # array (e.g. ``tags``). Detected before the scalar lhs is built
        # because ``metadata->>%s`` would coerce the array to text.
        if isinstance(value, dict) and len(value) == 1:
            inner_op, inner_operand = next(iter(value.items()))
            if inner_op in ("$contains_all", "$contains_any"):
                return self._jsonb_array_filter_to_sql(key, inner_op, inner_operand)

        if key in ("wing", "room"):
            lhs = self._sql.SQL("{}").format(self._sql.Identifier(key))
            lhs_params = []
        elif key in LOOKUP_INDEX_KEYS:
            # Inlined, never bound: an expression index on metadata->>'<key>' matches only a statement that names
            # the same key literally. psycopg binds parameters server-side and prepares a statement after a few
            # runs on a connection; if postgres then picks the generic plan, a bound key is an unknown $1 and the
            # index can't serve it. The keys are a fixed allowlist, so one statement per key costs nothing.
            lhs = self._sql.SQL("metadata->>{}").format(self._sql.Literal(key))
            lhs_params = []
        else:
            lhs = self._sql.SQL("metadata->>%s")
            lhs_params = [key]

        if not isinstance(value, dict):
            return self._sql.SQL("{} = %s").format(lhs), [*lhs_params, _metadata_value(value)]

        if len(value) != 1:
            raise ValueError(f"PostgreSQL where field {key!r} must contain exactly one operator")

        operator, operand = next(iter(value.items()))
        if operator == "$eq":
            return self._sql.SQL("{} = %s").format(lhs), [*lhs_params, _metadata_value(operand)]
        if operator == "$ne":
            return self._sql.SQL("{} <> %s").format(lhs), [*lhs_params, _metadata_value(operand)]
        if operator in ("$in", "$nin"):
            if not isinstance(operand, list) or not operand:
                raise ValueError(f"PostgreSQL where operator {operator} requires a non-empty list")
            placeholders = self._sql.SQL(", ").join(self._sql.Placeholder() for _ in operand)
            sql_operator = self._sql.SQL("IN" if operator == "$in" else "NOT IN")
            return (
                self._sql.SQL("{} {} ({})").format(lhs, sql_operator, placeholders),
                [*lhs_params, *(_metadata_value(item) for item in operand)],
            )
        raise UnsupportedFilterError(f"unsupported PostgreSQL where field operator: {operator}")

    def _jsonb_array_filter_to_sql(self, key: str, operator: str, operand: Any):
        """Compile ``$contains_all`` / ``$contains_any`` against a JSONB array field.

        ``$contains_all`` → JSONB ``@>`` containment (every element required).
        ``$contains_any`` → ``?|`` text-array overlap (any element matches).
        """
        if not isinstance(operand, list) or not operand:
            raise ValueError(f"PostgreSQL where operator {operator} requires a non-empty list")
        if not all(isinstance(item, str) for item in operand):
            raise ValueError(f"PostgreSQL where operator {operator} requires string elements")
        # ``metadata->'tags'`` keeps the JSONB type so ``@>``/``?|`` work.
        field_expr = self._sql.SQL("metadata->%s")
        if operator == "$contains_all":
            return (
                self._sql.SQL("{} @> %s::jsonb").format(field_expr),
                [key, json.dumps(operand)],
            )
        # $contains_any
        return (
            self._sql.SQL("{} ?| %s").format(field_expr),
            [key, operand],
        )

    @staticmethod
    def _metadata_dict(wing: str, room: str, metadata: Any) -> dict[str, Any]:
        result = dict(metadata) if isinstance(metadata, dict) else {}
        result["wing"] = wing
        result["room"] = room
        return result


class PostgresBackend(BaseBackend):
    """Factory for optional PostgreSQL collections."""

    name = "postgres"
    capabilities = frozenset(
        {
            "supports_embeddings_in",
            "supports_embeddings_passthrough",
            "supports_embeddings_out",
            "supports_metadata_filters",
            "server_mode",
        }
    )

    def __init__(self, dsn: Optional[str] = None):
        self.dsn = dsn or _dsn_from_env()
        self._collections: dict[tuple[str, str, str], PostgresCollection] = {}
        self._closed = False

    def get_collection(
        self,
        *,
        palace: PalaceRef,
        collection_name: str,
        create: bool = False,
        options: Optional[dict] = None,
    ) -> PostgresCollection:
        if self._closed:
            raise BackendClosedError("PostgresBackend has been closed")

        options = options or {}
        dsn = options.get("dsn") or self.dsn or _dsn_from_env()
        if not dsn:
            raise RuntimeError(
                "PostgreSQL backend selected but no DSN is configured. "
                "Set MEMPALACE_POSTGRES_DSN or MEMPALACE_PG_DSN."
            )
        table_name = options.get("table_name") or collection_name
        cache_key = (str(dsn), palace.id, table_name)

        collection = self._collections.get(cache_key)
        if collection is None:
            collection = PostgresCollection(str(dsn), table_name=table_name)
            collection._open(create=create)
            self._collections[cache_key] = collection
        elif create:
            collection._ensure_setup(create=True)
        return collection

    def close_palace(self, palace: PalaceRef) -> None:
        for key, collection in list(self._collections.items()):
            if key[1] == palace.id:
                collection.close()
                self._collections.pop(key, None)

    def close(self) -> None:
        for collection in self._collections.values():
            collection.close()
        self._collections.clear()
        self._closed = True

    def health(self, palace: Optional[PalaceRef] = None) -> HealthStatus:
        del palace
        if self._closed:
            return HealthStatus.unhealthy("backend closed")
        dsn = self.dsn or _dsn_from_env()
        if not dsn:
            return HealthStatus.unhealthy("missing PostgreSQL DSN")
        try:
            psycopg2, _sql = _load_psycopg2()
            conn = psycopg2.connect(dsn)
            try:
                cur = conn.cursor()
                cur.execute("SELECT 1")
            finally:
                conn.close()
        except Exception as exc:
            return HealthStatus.unhealthy(str(exc))
        return HealthStatus.healthy("PostgreSQL reachable")

    @classmethod
    def detect(cls, path: str) -> bool:
        del path
        return False


def _dsn_from_env() -> Optional[str]:
    return os.environ.get("MEMPALACE_POSTGRES_DSN") or os.environ.get("MEMPALACE_PG_DSN")
