"""KG write-through hooks for PostgresCollection drawer writes.

Inline KG enrichment: every drawer write extracts entities and adds
them to the AGE knowledge graph so retrieval can fuse vector + graph
signals without an offline backfill pass.

Hook contract (matches PostgresCollection.set_kg_writethrough):

    hook(drawer_id: str, document: str, metadata: dict) -> None

Hooks are called from inside ``_insert_rows`` *after* the drawer row
commits. They run synchronously on the writer's connection thread —
keep them fast or they slow down the write path. Exceptions are caught
upstream so a misbehaving extractor can't break ingest.

This module ships two hook factories:

- ``make_age_writethrough(kg, extractor)`` — extracts entities from each
  drawer and adds (drawer_filename → MENTIONS → entity_name) triples to
  the AGE KG via ``KnowledgeGraphAGE.add_triple``.
- ``make_null_writethrough()`` — no-op for tests / disabling.

The extractor is pluggable: pass any callable matching
``(text: str) -> list[Entity]`` where Entity has at least a ``.name``
attribute. The default is a regex-based extractor importable from the
SME repo (see sme/extractors/regex.py); production deployments can swap
in spaCy or LLM-backed extractors without touching the write-through
plumbing.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional, Protocol

logger = logging.getLogger("mempalace.kg_writethrough")


class _ExtractedEntity(Protocol):
    """Minimum surface a write-through extractor must produce per entity."""

    name: str


# Type alias for the extractor callable.
Extractor = Callable[[str], list[_ExtractedEntity]]


def _write_drawer_mentions(
    kg: Any, drawer_id: str, entities: list, *, confidence: float, commit: bool
) -> bool:
    """Write one drawer's MENTIONS edges; returns whether anything was sent to the KG.

    Prefers ``kg.replace_mentions``: the drawer's old edges go first, then all its edges in one UNWIND statement, so a
    re-filed drawer ends up with exactly its current entities instead of a second set beside the first (an incremental
    re-mine upserts a changed drawer under its old id, with no delete-through). An empty ``entities`` still clears the
    old edges: they described content that is gone.

    A KG without ``replace_mentions`` gets the old per-mention ``add_mention`` loop, failures isolated per mention.
    """
    if hasattr(kg, "replace_mentions"):
        kg.replace_mentions(
            drawer_id,
            [
                (ent.name, getattr(ent, "type", "unknown"), getattr(ent, "count", 1))
                for ent in entities
            ],
            confidence=confidence,
            commit=commit,
        )
        return True
    wrote = False
    for ent in entities:
        try:
            kg.add_mention(
                drawer_id=drawer_id,
                entity_name=ent.name,
                entity_type=getattr(ent, "type", "unknown"),
                count=getattr(ent, "count", 1),
                confidence=confidence,
                commit=commit,
            )
            wrote = True
        except Exception as e:  # noqa: BLE001
            logger.debug("add_mention failed for (%s, %s): %s", drawer_id, ent.name, e)
    return wrote


def make_age_writethrough(
    kg: Any,
    extractor: Extractor,
    *,
    relation_type: str = "mentions",
    confidence: float = 0.5,
    max_entities_per_drawer: int = 100,
):
    """Build a write-through hook that populates AGE from drawer writes.

    For each drawer, the hook:

    1. Runs ``extractor(document)`` to get a list of entities.
    2. For each entity (capped at ``max_entities_per_drawer``), calls
       ``kg.add_triple(subject=drawer_id, relation_type=relation_type,
       object_=entity.name, confidence=confidence)``.

    The triples land as ``(drawer_id) -[mentions]-> (entity_name)`` in
    AGE. ``drawer_id`` is typically the source filename (matches the
    ``expected_sources`` shape used in retrieval benchmarks), making the
    graph queryable as "which drawers mention X" via:

        MATCH (d:Entity)-[r:RELATION]->(e:Entity)
        WHERE e.name = $entity AND r.relation_type = 'mentions'
        RETURN d.name

    Capping at ``max_entities_per_drawer`` bounds the per-write cost;
    each add_triple is ~2-5ms on AGE (MERGE + CREATE round-trip), so a
    drawer with 100 entities adds ~250-500ms to its write. Tunable based
    on extractor verbosity vs latency budget.

    Args:
        kg: A ``KnowledgeGraphAGE`` (or any compatible KG with the same
            ``add_triple`` signature).
        extractor: Callable returning entities from text.
        relation_type: The Cypher edge label (default "mentions" matches
            the read-side fusion convention).
        confidence: Per-extraction confidence — 0.5 default reflects
            that regex extraction is high-recall but lower precision
            than e.g. LLM extraction.
        max_entities_per_drawer: Cap on entities per drawer write.

    Returns:
        A hook callable suitable for ``PostgresCollection.set_kg_writethrough``.
    """

    def hook(*, drawer_id: str, document: str, metadata: dict) -> None:
        if not document:
            return
        try:
            entities = extractor(document)
        except Exception as e:  # noqa: BLE001
            logger.warning("extractor failed for drawer %s: %s", drawer_id, e)
            return
        # Cap to bound per-drawer write cost. MENTIONS is (Drawer)-[:MENTIONS]->(Entity) rather than add_triple's
        # Entity-RELATION-Entity, so the drawer keeps its :Drawer label and the palace-structure layer
        # (Wing→Room→Drawer) connects cleanly to the entity layer.
        try:
            _write_drawer_mentions(
                kg,
                drawer_id,
                list(entities or [])[:max_entities_per_drawer],
                confidence=confidence,
                commit=True,
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("mention write failed for drawer %s: %s", drawer_id, e)

    return hook


def make_age_batch_writethrough(
    kg: Any,
    extractor: Extractor,
    *,
    relation_type: str = "mentions",
    confidence: float = 0.5,
    max_entities_per_drawer: int = 100,
    max_transaction_seconds: float = 5.0,
    clock: Callable[[], float] = time.monotonic,
):
    """Like :func:`make_age_writethrough`, but one commit for the whole batch.

    Hook signature: ``hook(drawers: list[dict])`` where each dict carries
    ``drawer_id`` / ``document`` / ``metadata`` — the same three values the
    per-drawer hook takes, handed over together so the commit can be
    amortized.

    Why this exists (palace-daemon#265, design on #251). The MERGEs were
    never the dominant cost; the *commits* were. ``add_mention`` and
    ``_run_cypher`` default to ``commit=True``, so a 1000-drawer batch with
    up to 100 entities each issued up to 100,000 individual transaction
    commits — each an fsync round-trip, on the connection holding the palace
    write lock. Measured on the palace host: 4,832 drawers in 69 minutes
    (~1.2 drawers/s), with ``pg_stat_activity`` showing one
    ``MERGE (d:Drawer …`` per drawer; and after the tunnel recompute was
    removed (#264) a single changed file still spent 4+ minutes here after
    its 690 drawers were already filed.

    The machinery was already there and unused: ``kg.commit()`` exists
    precisely for bulk callers, and ``backfill_age`` has used
    ``commit=False`` + one commit per batch since it shipped. The blocker
    was the per-drawer hook contract, not the KG layer.

    Failure handling matches the per-drawer hook's posture, because
    enrichment is opportunistic and the drawer rows have already committed
    by the time any of this runs:

    - a failing extractor skips its drawer, not the batch;
    - a failing ``commit()`` is logged, never raised;
    - a failing ``add_mention`` does NOT cost only itself. Be precise here,
      because an earlier version of this docstring claimed it did:
      ``_run_cypher`` routes through ``_with_conn_retry``, which calls
      ``_rollback_quietly()`` on a statement-level DB error. Under
      ``commit=False`` that ``conn.rollback()`` **discards every mention
      pending in this batch**. The loop continues, so mentions extracted
      after the failure still land at the final commit, but the ones before
      it are gone.

    That is a real narrowing versus the per-drawer hook, where a failure
    cost exactly one mention. It is accepted for now because the *drawers*
    are untouched — they committed before this hook ran — and the lost
    edges are recoverable with ``backfill_age``, which exists for precisely
    this state. Restoring per-mention isolation needs a SAVEPOINT around
    each mention, which was measured on a scratch AGE palace at **3.0x**
    the cost of the bare statements (1000 MERGEs: 0.50 s plain, 1.51 s
    with SAVEPOINT + RELEASE each) -- enough to cut this change's 4.2x win
    down to roughly 1.4x. Not worth it to buy back a rare, non-fatal,
    backfill-recoverable loss, so it is filed as stage A2 on
    techempower-org/palace-daemon#265 rather than built here. A savepoint
    per *drawer* instead of per mention is the more promising point on
    that curve: ~10x fewer savepoints at this corpus's entity density, and
    it bounds a loss to one drawer's edges rather than the batch's.

    With ``replace_mentions`` (the AGE KG), each drawer costs two statements
    (delete its old edges, then one UNWIND for all its current ones), and a
    re-filed drawer ends with exactly its current edges: rerunning a drawer is
    idempotent. A KG without it falls back to ``add_mention``, whose edges are
    ``CREATE``-always, so there a partially-applied batch is a state the system
    tolerates, and nothing retries: a retry would duplicate what it wrote.

    "One commit per batch" is bounded by time, not only by the batch (#556).
    One KG transaction once stayed open 3-4 minutes (familiar, 2026-09-28);
    its RowExclusiveLock on the label tables queued the ``CREATE UNIQUE
    INDEX`` of a new KG connection and made the daemon's ``kg_stats`` time
    out. Insert slices of at most 100 drawers (#644) shortened that, but the
    bound was still drawers times per-drawer cost, which a loaded host
    stretches. The hook now commits as soon as the open transaction is
    ``max_transaction_seconds`` old: a fast batch still costs one commit (the
    #265 win), a slow one a commit every few seconds, and a rollback loses at
    most that window's edges rather than the batch's.
    """

    def _commit() -> None:
        try:
            kg.commit()
        except Exception as e:  # noqa: BLE001 - the drawers are already committed
            logger.warning("KG batch commit failed (%s edges may be lost): %s", "some", e)

    def hook(drawers) -> None:
        pending = False
        started = 0.0
        # In id order: the transaction keeps a lock per id while the graph has no unique index
        # (KnowledgeGraphAGE._lock_drawer_id), and two batches in opposite orders would deadlock.
        for drawer in sorted(drawers, key=lambda d: str(d.get("drawer_id"))):
            drawer_id = drawer.get("drawer_id")
            document = drawer.get("document")
            if not document:
                continue
            try:
                entities = extractor(document)
            except Exception as e:  # noqa: BLE001
                logger.warning("extractor failed for drawer %s: %s", drawer_id, e)
                continue
            if not pending:
                started = clock()
            try:
                if _write_drawer_mentions(
                    kg,
                    drawer_id,
                    list(entities or [])[:max_entities_per_drawer],
                    confidence=confidence,
                    commit=False,
                ):
                    pending = True
            except Exception as e:  # noqa: BLE001
                logger.debug("mention write failed for drawer %s: %s", drawer_id, e)
            if pending and clock() - started >= max_transaction_seconds:
                _commit()
                pending = False
        if pending:
            _commit()

    return hook


def make_null_writethrough():
    """A no-op hook. Useful for disabling KG writes in tests or rollouts
    without removing the ``set_kg_writethrough`` call from the writer
    setup path."""

    def hook(*, drawer_id: str, document: str, metadata: dict) -> None:
        return

    return hook


def make_age_deletethrough(kg: Any):
    """Build a delete-through hook that removes Drawer nodes from AGE.

    Symmetric to ``make_age_writethrough`` for the delete path: when a
    drawer row is removed from ``mempalace_drawers``, this hook removes
    the matching ``(:Drawer {id: ...})`` node and its incident edges
    from the AGE graph. Without it, deleted drawers leave orphan Drawer
    nodes that drift the graph out of sync with the relational table.

    Hook signature: ``hook(drawer_ids: list[str]) -> None``. Called once
    per ``PostgresCollection.delete`` invocation with the resolved id
    list. Exceptions are caught upstream — KG sync is opportunistic,
    not mandatory.
    """

    def hook(*, drawer_ids) -> None:
        if not drawer_ids:
            return
        try:
            kg.delete_drawers(list(drawer_ids))
        except Exception as e:  # noqa: BLE001
            logger.warning("delete_drawers failed for %d ids: %s", len(drawer_ids), e)

    return hook


def make_null_deletethrough():
    """No-op delete hook. Mirror of ``make_null_writethrough`` for the
    delete path; lets test setups disable AGE sync without removing the
    ``set_kg_deletethrough`` call."""

    def hook(*, drawer_ids) -> None:
        return

    return hook


EXTRACTION_QUEUE_TABLE = "mempalace_kg_extraction_queue"


def _ensure_extraction_queue_table(conn) -> None:
    """Idempotent — creates the extraction queue table + pending index.

    Mirrors the canonical DDL in
    ``docs/operators/2026-05-25-kg-extraction-queue.sql``. Called lazily
    on first use from the enqueue writethrough so a fresh palace doesn't
    need an out-of-band migration step.
    """
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {EXTRACTION_QUEUE_TABLE} (
                drawer_id         TEXT PRIMARY KEY,
                wing              TEXT,
                room              TEXT,
                queued_at         TIMESTAMPTZ DEFAULT NOW(),
                started_at        TIMESTAMPTZ,
                completed_at      TIMESTAMPTZ,
                error             TEXT,
                worker_id         TEXT,
                triples_extracted INT
            )
            """
        )
        cur.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_kg_extraction_pending
              ON {EXTRACTION_QUEUE_TABLE} (queued_at)
              WHERE completed_at IS NULL AND started_at IS NULL
            """
        )
        conn.commit()


def make_extraction_enqueue_writethrough(dsn: str):
    """Returns a writethrough callable that enqueues drawers for LLM triple extraction.

    Idempotent: re-mines of the same drawer reset the queue row so it
    gets re-processed (drawer content may have changed; the old triples
    were extracted from the prior text). ON CONFLICT (drawer_id) DO
    UPDATE clears started_at / completed_at / error / worker_id and
    bumps queued_at to NOW().

    Connection strategy mirrors the rest of the codebase — uses
    ``_load_psycopg2`` (psycopg3 driver under that legacy name) and opens a fresh connection per
    drawer write. The drawer write path is already inside a transaction
    on its own connection, so doing the enqueue on a separate connection
    keeps the schemas independent and avoids dirty-read coupling.

    Args:
        dsn: Postgres DSN — must point at the same database as the
            drawer collection (queue table lives in the public schema
            alongside ``mempalace_drawers``).

    Returns:
        A hook callable matching the ``PostgresCollection.set_kg_writethrough``
        contract.
    """
    from .backends.postgres import _load_psycopg2

    table_ensured = {"done": False}

    def hook(*, drawer_id: str, document: str, metadata: dict) -> None:
        if not drawer_id:
            return
        psycopg2, _sql = _load_psycopg2()
        wing = (metadata or {}).get("wing")
        room = (metadata or {}).get("room")
        try:
            conn = psycopg2.connect(dsn)
        except Exception as e:  # noqa: BLE001
            logger.warning("extraction-queue: connect failed for drawer %s: %s", drawer_id, e)
            return
        try:
            if not table_ensured["done"]:
                _ensure_extraction_queue_table(conn)
                table_ensured["done"] = True
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {EXTRACTION_QUEUE_TABLE}
                        (drawer_id, wing, room, queued_at)
                    VALUES (%s, %s, %s, NOW())
                    ON CONFLICT (drawer_id) DO UPDATE SET
                        wing         = EXCLUDED.wing,
                        room         = EXCLUDED.room,
                        queued_at    = NOW(),
                        started_at   = NULL,
                        completed_at = NULL,
                        error        = NULL,
                        worker_id    = NULL
                    """,
                    (drawer_id, wing, room),
                )
            conn.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning("extraction-queue: enqueue failed for drawer %s: %s", drawer_id, e)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    return hook


def _batchify(per_drawer_hook):
    """Adapt a per-drawer hook to the batch contract by looping.

    Used for stages that have no batched form yet — today that is the
    extraction-queue stage, whose own batching is stage B of
    palace-daemon#265. Batching MENTIONS must not silently drop the queue
    when both are enabled, so it composes rather than being skipped.

    One drawer failing must not cost the rest of the batch, matching the
    per-drawer path's posture.
    """

    def hook(drawers) -> None:
        for drawer in drawers:
            try:
                per_drawer_hook(
                    drawer_id=drawer.get("drawer_id"),
                    document=drawer.get("document"),
                    metadata=drawer.get("metadata") or {},
                )
            except Exception as e:  # noqa: BLE001 - opportunistic enrichment
                logger.warning(
                    "batched writethrough stage failed for drawer %s: %s",
                    drawer.get("drawer_id"),
                    e,
                )

    return hook


def _chain_batch_writethroughs(hooks: list):
    """Compose batch hooks. Mirror of :func:`_chain_writethroughs`."""
    hooks = [h for h in hooks if h is not None]
    if not hooks:
        return None
    if len(hooks) == 1:
        return hooks[0]

    def chained(drawers) -> None:
        for index, stage in enumerate(hooks):
            try:
                stage(drawers)
            except Exception as e:  # noqa: BLE001 - a bad stage must not stop the others
                logger.warning("chained batch writethrough stage %s failed: %s", index, e)

    return chained


def _chain_writethroughs(hooks: list):
    """Compose multiple writethrough hooks into a single callable.

    Each hook runs in order. A hook raising is caught + logged so a
    failure in one stage doesn't starve the others — matches the
    "opportunistic enrichment" contract that PostgresCollection already
    enforces around the single hook slot.
    """
    if not hooks:
        return None
    if len(hooks) == 1:
        return hooks[0]

    def chained(*, drawer_id: str, document: str, metadata: dict) -> None:
        for h in hooks:
            try:
                h(drawer_id=drawer_id, document=document, metadata=metadata)
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "chained writethrough stage %s failed for drawer %s: %s",
                    getattr(h, "__name__", repr(h)),
                    drawer_id,
                    e,
                )

    return chained


def make_writethrough_from_env(kg: Optional[Any] = None, dsn: Optional[str] = None):
    """Build a hook based on environment variables.

    Env vars:
      MEMPALACE_KG_WRITETHROUGH=0|1         — master switch for MENTIONS (default off)
      MEMPALACE_KG_EXTRACTOR=regex|spacy|llm|null  — choose extractor (default regex)
      MEMPALACE_KG_EXTRACTION_QUEUE=0|1     — also enqueue drawers for async
                                              LLM triple extraction (default off,
                                              composes with MENTIONS, never replaces)

    Returns ``None`` if no writethrough stage is enabled. Returns a
    single hook otherwise — if both MENTIONS and queue are enabled, the
    hook calls them in order (MENTIONS first since it's the fast path).

    ``kg`` is required when the master switch is on. ``dsn`` is required
    when ``MEMPALACE_KG_EXTRACTION_QUEUE`` is on (queue lives in
    postgres, separate from AGE).

    Regex extractor needs an SME-repo import — kept optional so the
    mempalace package doesn't hard-require SME. If unavailable, falls
    back to a built-in tiny regex extractor (lower recall than the SME
    one but no cross-package dependency).
    """
    import os

    stages = []

    mentions_on_raw = os.environ.get("MEMPALACE_KG_WRITETHROUGH")
    mentions_on = mentions_on_raw in ("1", "true", "yes")
    if mentions_on:
        if kg is None:
            raise ValueError("kg must be provided when MEMPALACE_KG_WRITETHROUGH is enabled")
        extractor_name = os.environ.get("MEMPALACE_KG_EXTRACTOR", "regex")
        if extractor_name == "regex":
            try:
                from sme.extractors.regex import extract as sme_extract  # type: ignore

                extractor = sme_extract
            except ImportError:
                extractor = _builtin_regex_extractor
            stages.append(make_age_writethrough(kg, extractor))
            logger.info(
                "kg_writethrough: MENTIONS stage attached "
                "(MEMPALACE_KG_WRITETHROUGH=%s, MEMPALACE_KG_EXTRACTOR=%s)",
                mentions_on_raw,
                extractor_name,
            )
        elif extractor_name == "null":
            stages.append(make_null_writethrough())
            logger.info(
                "kg_writethrough: MENTIONS stage attached "
                "(MEMPALACE_KG_WRITETHROUGH=%s, MEMPALACE_KG_EXTRACTOR=null)",
                mentions_on_raw,
            )
        else:
            raise ValueError(
                f"unknown MEMPALACE_KG_EXTRACTOR={extractor_name!r}; "
                "supported: regex, null (spacy/llm pending)"
            )

    queue_on_raw = os.environ.get("MEMPALACE_KG_EXTRACTION_QUEUE")
    queue_on = queue_on_raw in ("1", "true", "yes")
    if queue_on:
        queue_dsn = dsn or os.environ.get("MEMPALACE_POSTGRES_DSN")
        if not queue_dsn:
            raise ValueError(
                "MEMPALACE_KG_EXTRACTION_QUEUE requires a dsn — pass one or set "
                "MEMPALACE_POSTGRES_DSN"
            )
        stages.append(make_extraction_enqueue_writethrough(queue_dsn))
        logger.info(
            "kg_writethrough: extraction-queue stage attached (MEMPALACE_KG_EXTRACTION_QUEUE=%s)",
            queue_on_raw,
        )

    return _chain_writethroughs(stages)


def make_batch_writethrough_from_env(kg: Optional[Any] = None, dsn: Optional[str] = None):
    """Batch-contract twin of :func:`make_writethrough_from_env`.

    Same environment variables, same stages, same order — the only
    difference is that the MENTIONS stage is built with
    :func:`make_age_batch_writethrough`, so its MERGEs run with
    ``commit=False`` and the whole batch commits once
    (palace-daemon#265). Stages with no batched form are wrapped by
    :func:`_batchify` rather than dropped.

    Returns ``None`` when no stage is enabled, exactly as the per-drawer
    builder does, so the caller's "is write-through on?" check is
    unchanged.

    The env parsing deliberately lives in one place: this delegates to the
    per-drawer builder for stage *selection* and swaps the MENTIONS
    implementation, so the two cannot drift on which switches mean what.
    """
    import os

    stages = []

    mentions_on = os.environ.get("MEMPALACE_KG_WRITETHROUGH") in ("1", "true", "yes")
    if mentions_on:
        if kg is None:
            raise ValueError("kg must be provided when MEMPALACE_KG_WRITETHROUGH is enabled")
        extractor_name = os.environ.get("MEMPALACE_KG_EXTRACTOR", "regex")
        if extractor_name == "regex":
            try:
                from sme.extractors.regex import extract as sme_extract  # type: ignore

                extractor = sme_extract
            except ImportError:
                extractor = _builtin_regex_extractor
            stages.append(make_age_batch_writethrough(kg, extractor))
            logger.info("kg_writethrough: batched MENTIONS stage attached (one commit per batch)")
        elif extractor_name == "null":
            stages.append(_batchify(make_null_writethrough()))
        else:
            raise ValueError(
                f"unknown MEMPALACE_KG_EXTRACTOR={extractor_name!r}; "
                "supported: regex, null (spacy/llm pending)"
            )

    if os.environ.get("MEMPALACE_KG_EXTRACTION_QUEUE") in ("1", "true", "yes"):
        queue_dsn = dsn or os.environ.get("MEMPALACE_POSTGRES_DSN")
        if not queue_dsn:
            raise ValueError(
                "MEMPALACE_KG_EXTRACTION_QUEUE requires a dsn — pass one or set "
                "MEMPALACE_POSTGRES_DSN"
            )
        # No batched form yet; stage B of palace-daemon#265.
        stages.append(_batchify(make_extraction_enqueue_writethrough(queue_dsn)))
        logger.info("kg_writethrough: extraction-queue stage attached (per-drawer, batched loop)")

    return _chain_batch_writethroughs(stages)


def deletethrough_enabled() -> bool:
    """``MEMPALACE_KG_DELETETHROUGH``, default ON (#558).

    Independent of ``MEMPALACE_KG_WRITETHROUGH``: write-through is a cost
    knob (it can be paused for a re-mine drain), but a graph that already
    holds Drawer vertices must lose them when their rows are deleted, or it
    fills with orphans. Set ``0`` to opt out explicitly.
    """
    import os

    return os.environ.get("MEMPALACE_KG_DELETETHROUGH", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


# SQLSTATEs that mean "AGE is not installed here" (a confirmed absence), not a
# failure: invalid_schema_name (no ag_catalog), undefined_table.
_NO_AGE_SQLSTATES = frozenset({"3F000", "42P01"})


def age_graph_exists(dsn: str, graph: str = "mempalace_kg") -> Optional[bool]:
    """Does the AGE graph exist with a Drawer vertex label? Never creates anything.

    True: AGE's own catalog lists the graph and its ``Drawer`` vertex label.
    False: confirmed absent -- the catalog answered and has no such graph or
    label, or AGE is not installed (no ``ag_catalog``). None: could not tell
    (no server, timeout, permissions); the caller must not cache that.
    Bounded: 5 s to connect, 5 s per statement.
    """
    try:
        from .knowledge_graph_age import _load_psycopg2

        conn = _load_psycopg2().connect(dsn, connect_timeout=5, options="-c statement_timeout=5000")
    except Exception:  # noqa: BLE001
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM ag_catalog.ag_graph g"
                " JOIN ag_catalog.ag_label l ON l.graph = g.graphid"
                " WHERE g.name = %s AND l.name = 'Drawer' AND l.kind = 'v'",
                (graph,),
            )
            return cur.fetchone() is not None
    except Exception as e:  # noqa: BLE001
        # psycopg 3 (the driver _load_psycopg2 returns) names it .sqlstate;
        # psycopg2 named it .pgcode. Accept either.
        code = getattr(e, "sqlstate", None) or getattr(e, "pgcode", None)
        return False if code in _NO_AGE_SQLSTATES else None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def make_deletethrough_from_env(kg: Optional[Any] = None):
    """Build the delete hook when ``MEMPALACE_KG_DELETETHROUGH`` is on
    (the default). Returns ``None`` when it is off.

    Until #558 this was gated on ``MEMPALACE_KG_WRITETHROUGH``, so pausing
    write-through also silently stopped deletes reaching AGE and every
    backfilled Drawer vertex was orphaned by its row's delete.
    """
    if not deletethrough_enabled():
        return None
    if kg is None:
        raise ValueError("kg must be provided when MEMPALACE_KG_DELETETHROUGH is enabled")
    return make_age_deletethrough(kg)


def _builtin_regex_extractor(text: str) -> list:
    """Fallback extractor when SME isn't importable.

    Catches capitalized words (proper nouns), hyphenated tech identifiers,
    and version strings. Lower recall than the SME two-pass extractor;
    sufficient as a default.
    """
    import re
    from collections import Counter
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class _E:
        name: str
        type: str
        count: int

    counts: Counter[str] = Counter()
    types: dict[str, str] = {}
    # Capitalized single words, length 3+
    for w in re.findall(r"\b[A-Z][a-zA-Z]{2,}\b", text):
        counts[w] += 1
        types.setdefault(w, "PROPER_NOUN")
    # Hyphenated lowercase identifiers
    for w in re.findall(r"\b[a-z][a-z0-9]*(?:[-_][a-z0-9]+){1,4}\b", text):
        counts[w] += 1
        types.setdefault(w, "TECH_IDENT")
    # Version strings
    for w in re.findall(r"\bv?\d+(?:\.\d+){1,3}\b", text):
        counts[w] += 1
        types.setdefault(w, "TECH_IDENT")
    return [_E(name=k.lower(), type=types[k], count=v) for k, v in counts.most_common()]
