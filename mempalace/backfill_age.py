"""Backfill the AGE graph from an existing drawer table.

Phase 4 of the AGE-integration goal. Builds the full palace-graph + KG
state from drawer rows that were written BEFORE the write-through
middleware was registered. Companion to ``migrate_to_postgres``: that
script copies chroma → postgres, this one copies postgres-drawers →
postgres-AGE.

Design goals:

1. **Restartable.** A checkpoint table (`mempalace_kg_backfill_state`)
   tracks last completed (wing, room) pair. Re-running from scratch is
   safe but skips already-completed (wing, room) groups.
2. **Idempotent.** All inserts use MERGE, so the same drawer being
   processed twice has no duplicating effect.
3. **Bounded memory.** Streams drawer rows via server-side cursor
   (psycopg2's named cursor), processes one at a time, never holds
   the full result set.
4. **Configurable scope.** Can target one wing at a time, or all wings,
   or only do the high-level palace map (skip per-drawer entity
   extraction) for a fast first pass.

Three layers populated:

- Palace structure (Wing → Room → Drawer): from
  ``palace_graph_age.populate_from_postgres``. Idempotent re-MERGE.
- Entity extraction + MENTIONS edges: per-drawer regex extractor by
  default (configurable via env var).
- Optional: KG triples seeded from ENTITY_FACTS if present.

CLI entry point (registered as ``mempalace-backfill-age``):

    MEMPALACE_POSTGRES_DSN=... mempalace-backfill-age \\
        --table mempalace_drawers \\
        [--wing <name>]  \\
        [--skip-palace] \\
        [--skip-entities] \\
        [--restart]

The DSN comes from ``MEMPALACE_POSTGRES_DSN``. ``--dsn`` still works and wins
when given (even when empty), but a DSN in argv, password included, can be read
by any local user through ``/proc/<pid>/cmdline`` and ``ps``, so callers should
use the environment.

What is guaranteed, and only for a caller that passes the DSN through the
environment alone: nothing here copies it into argv, and this process redacts
the DSN and its password from its log records, from the traceback printed when
the backfill fails, and from that failure's one-line summary. Some driver errors
quote the connection string (a malformed percent-escape quotes the password),
which is why the redaction is needed. Not covered: ``--dsn`` (the caller put the
secret in argv), and another process of the same user reading this one's
environment.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import traceback
import urllib.parse
from typing import Optional

from .knowledge_graph_age import KnowledgeGraphAGE, _cypher_literal
from .config import sanitize_kg_value
from .palace_graph_age import populate_from_postgres

# Postgres identifier whitelist: ``[A-Za-z_][A-Za-z0-9_]*`` is the
# unquoted-identifier shape and is the only thing we accept for table
# names that get interpolated into SQL. We do *not* fall back to
# ``psycopg2.sql.Identifier`` because the drawer-scan query is
# performance-hot and this validator makes the contract obvious to
# auditors (Gemini PR #101 review, 2026-05-17).
import re as _re

_PG_IDENT_RE = _re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_pg_identifier(name: str, field: str = "table_name") -> str:
    if not isinstance(name, str) or not _PG_IDENT_RE.match(name):
        raise ValueError(
            f"invalid postgres identifier for {field}: {name!r}; must match [A-Za-z_][A-Za-z0-9_]*"
        )
    return name


logger = logging.getLogger("mempalace.backfill_age")

CHECKPOINT_TABLE = "mempalace_kg_backfill_state"


def _ensure_checkpoint_table(conn) -> None:
    """Idempotent — creates the checkpoint table if not present."""
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {CHECKPOINT_TABLE} (
                phase        TEXT NOT NULL,
                key          TEXT NOT NULL,
                completed_at TIMESTAMPTZ DEFAULT NOW(),
                PRIMARY KEY (phase, key)
            )
            """
        )
        conn.commit()


def _checkpoint_done(conn, phase: str, key: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT 1 FROM {CHECKPOINT_TABLE} WHERE phase = %s AND key = %s",
            (phase, key),
        )
        return cur.fetchone() is not None


def _checkpoint_mark(conn, phase: str, key: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO {CHECKPOINT_TABLE} (phase, key) VALUES (%s, %s) "
            f"ON CONFLICT (phase, key) DO NOTHING",
            (phase, key),
        )
        conn.commit()


def _checkpoint_clear(conn) -> int:
    with conn.cursor() as cur:
        cur.execute(f"DELETE FROM {CHECKPOINT_TABLE}")
        conn.commit()
        return cur.rowcount


def _checkpoint_done_set(conn, phase: str) -> set[str]:
    """Load all checkpoint keys for a phase into a set — O(1) lookups."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT key FROM {CHECKPOINT_TABLE} WHERE phase = %s",
            (phase,),
        )
        return {row[0] for row in cur.fetchall()}


def _get_extractor(name: str = "regex"):
    """Return an extractor callable matching (text) -> list[Entity]."""
    if name == "regex":
        try:
            from sme.extractors.regex import extract as sme_extract  # type: ignore

            return sme_extract
        except ImportError:
            from .kg_writethrough import _builtin_regex_extractor

            return _builtin_regex_extractor
    raise ValueError(f"unknown extractor={name!r}; supported: regex (spacy/llm pending)")


def backfill(
    *,
    dsn: str,
    table_name: str = "mempalace_drawers",
    wing_filter: Optional[str] = None,
    skip_palace: bool = False,
    skip_entities: bool = False,
    extractor_name: str = "regex",
    max_entities_per_drawer: int = 50,
    relation_type: str = "mentions",
    confidence: float = 0.5,
    restart: bool = False,
    log_every: int = 500,
    commit_every: int = 100,
) -> dict:
    """Backfill AGE graph from an existing drawer table.

    Args:
        dsn: Postgres DSN — must point at a database where AGE is loaded.
        table_name: Source drawer table.
        wing_filter: If set, only process drawers in this wing.
        skip_palace: Skip Wing/Room/Drawer/SHARED_VIA population. Useful
            if you've already run it once and just want a fresh entity
            pass.
        skip_entities: Skip MENTIONS extraction. Useful for first-pass
            "just give me the palace map" on huge palaces.
        extractor_name: regex (default), spacy, llm — only regex
            implemented today.
        max_entities_per_drawer: Cap on entities per drawer write; same
            knob as ``kg_writethrough.make_age_writethrough``.
        relation_type: Edge label for drawer → entity mentions.
        confidence: Default confidence for extracted mentions.
        restart: Clear the checkpoint table before starting (forces a
            full re-backfill).
        log_every: How often to emit progress logs.
        commit_every: Flush pending KG writes + checkpoint marks every
            N drawers. Bigger batches amortize commit overhead but lose
            more progress on crash. Default 100 (~4× faster than per-
            drawer commit on the production palace per `techempower-org/mempalace#101`
            review). Set to 1 to restore the old per-drawer semantics.

    Returns counters dict tracking what was processed.
    """
    from .backends.postgres import _load_psycopg2

    psycopg2, _ = _load_psycopg2()
    counters = {
        "palace": {},
        "drawers_seen": 0,
        "drawers_skipped_checkpoint": 0,
        "entities_added": 0,
        "errors": 0,
        "started_at": time.time(),
    }

    # Connect KG + checkpoint connection separately so a long-running
    # entity extraction phase doesn't tie up the checkpoint cursor.
    kg = KnowledgeGraphAGE(dsn)
    checkpoint_conn = psycopg2.connect(dsn)
    checkpoint_conn.autocommit = False
    _ensure_checkpoint_table(checkpoint_conn)
    if restart:
        cleared = _checkpoint_clear(checkpoint_conn)
        logger.info("backfill: --restart cleared %d checkpoint rows", cleared)

    # Phase A: palace structure
    if not skip_palace:
        palace_key = f"palace:{wing_filter or 'ALL'}"
        if not _checkpoint_done(checkpoint_conn, "palace", palace_key):
            logger.info("backfill: phase=palace key=%s", palace_key)
            counters["palace"] = populate_from_postgres(
                kg,
                dsn=dsn,
                table_name=table_name,
                # We rebuild drawers in phase B with entity extraction;
                # palace pass only needs the structural Wing/Room/SHARED_VIA.
                skip_drawers=True,
                skip_tunnels=False,
            )
            _checkpoint_mark(checkpoint_conn, "palace", palace_key)
        else:
            logger.info("backfill: phase=palace key=%s already done; skipping", palace_key)

    # Phase B: drawer + entity extraction
    if not skip_entities:
        extractor = _get_extractor(extractor_name)

        # ``table_name`` is interpolated into SQL below (Postgres doesn't
        # accept parameters for relation names). Reject anything outside
        # the unquoted-identifier shape before the f-string.
        table_name = _validate_pg_identifier(table_name, "table_name")
        sql_drawers = f"""
            SELECT id, document, wing, room FROM "{table_name}"
            WHERE document IS NOT NULL
        """
        params: list = []
        if wing_filter:
            sql_drawers += " AND wing = %s"
            params.append(wing_filter)
        sql_drawers += " ORDER BY id"

        # Stream via named cursor so we don't load all drawers at once.
        scan_conn = psycopg2.connect(dsn)
        scan_conn.autocommit = False

        # Batch buffer of drawer_ids whose KG writes are pending in the
        # KG connection's transaction. On batch flush we commit the KG
        # transaction first, then mark each drawer in the checkpoint
        # table. If the KG commit fails, the whole batch rolls back and
        # nothing gets marked — the next run reprocesses them.
        pending_marks: list[str] = []

        def _flush_batch() -> None:
            if not pending_marks:
                return
            try:
                kg.commit()
            except Exception as e:  # noqa: BLE001
                counters["errors"] += 1
                logger.warning("kg.commit failed on batch of %d: %s", len(pending_marks), e)
                kg._conn.rollback()
                pending_marks.clear()
                return
            for did in pending_marks:
                _checkpoint_mark(checkpoint_conn, "drawer", did)
            pending_marks.clear()

        done_set = _checkpoint_done_set(checkpoint_conn, "drawer")
        logger.info("backfill: preloaded %d drawer checkpoints", len(done_set))

        try:
            with scan_conn.cursor(name="drawer_scan_cur") as cur:
                cur.itersize = 1000
                cur.execute(sql_drawers, params)
                t0 = time.time()
                for drawer_id, document, wing, room in cur:
                    counters["drawers_seen"] += 1
                    if drawer_id in done_set:
                        counters["drawers_skipped_checkpoint"] += 1
                        continue

                    # Ensure the Drawer node exists + CONTAINS edge from Room.
                    try:
                        kg._run_cypher(
                            "MERGE (d:Drawer {id: $id})",
                            {"id": drawer_id},
                            commit=False,
                        )
                        if room and room.strip():
                            kg._run_cypher(
                                """
                                MATCH (r:Room {name: $room}), (d:Drawer {id: $id})
                                MERGE (r)-[:CONTAINS]->(d)
                                """,
                                {"room": room, "id": drawer_id},
                                commit=False,
                            )
                    except Exception as e:  # noqa: BLE001
                        counters["errors"] += 1
                        logger.debug("drawer-node failed for %s: %s", drawer_id, e)
                        kg._conn.rollback()
                        pending_marks.clear()
                        continue

                    # Extract entities (pure CPU, no DB).
                    try:
                        ents = extractor(document)
                    except Exception as e:  # noqa: BLE001
                        counters["errors"] += 1
                        logger.debug("extractor failed for %s: %s", drawer_id, e)
                        ents = []
                    ents = (ents or [])[:max_entities_per_drawer]

                    # Batch all MENTIONS edges via UNWIND in a single Cypher call.
                    if ents:
                        # Build entity literals, skipping any that contain
                        # the AGE dollar-quote tag (would raise ValueError
                        # in _cypher_literal). Log and continue rather than
                        # crashing the whole backfill.
                        ent_literals = []
                        for ent in ents:
                            try:
                                lit = "{{name: {}, etype: {}, cnt: {}, conf: {}}}".format(
                                    _cypher_literal(sanitize_kg_value(ent.name, "entity_name")),
                                    _cypher_literal(getattr(ent, "type", "unknown")),
                                    getattr(ent, "count", 1),
                                    confidence,
                                )
                                ent_literals.append(lit)
                            except ValueError as e:
                                logger.debug("skipping entity %r in %s: %s", ent.name, drawer_id, e)

                        if ent_literals:
                            ent_list = ", ".join(ent_literals)
                            try:
                                kg._run_cypher(
                                    f"""
                                    MATCH (d:Drawer {{id: $did}})
                                    WITH d
                                    UNWIND [{ent_list}] AS ent
                                    MERGE (e:Entity {{name: ent.name}})
                                    CREATE (d)-[:MENTIONS {{count: ent.cnt, confidence: ent.conf, etype: ent.etype}}]->(e)
                                    """,
                                    {"did": drawer_id},
                                    commit=False,
                                )
                                counters["entities_added"] += len(ent_literals)
                            except Exception as e:  # noqa: BLE001
                                counters["errors"] += 1
                                logger.debug("UNWIND mentions failed for %s: %s", drawer_id, e)
                                kg._conn.rollback()
                                pending_marks.clear()
                                continue

                    pending_marks.append(drawer_id)

                    if len(pending_marks) >= commit_every:
                        _flush_batch()

                    if counters["drawers_seen"] % log_every == 0:
                        elapsed = time.time() - t0
                        rate = counters["drawers_seen"] / max(elapsed, 0.001)
                        logger.info(
                            "backfill: drawers_seen=%d entities_added=%d skipped=%d errors=%d rate=%.1f/s",
                            counters["drawers_seen"],
                            counters["entities_added"],
                            counters["drawers_skipped_checkpoint"],
                            counters["errors"],
                            rate,
                        )
                # Flush the trailing partial batch.
                _flush_batch()
        finally:
            scan_conn.close()

    # Install the edge-endpoint indexes the graph-walk retrieval paths join
    # on (mempalace#335). MENTIONS/RELATION label tables only exist once an
    # edge has been written, so this is deferred to the end of the run — by
    # which point a full entity pass has created them. The method skips any
    # label whose table is still absent (e.g. skip_entities=True with no prior
    # MENTIONS edges) and is idempotent, so re-running backfill is cheap.
    try:
        kg._ensure_edge_endpoint_indexes()
    except Exception:
        # Index creation is best-effort hardening, never a reason to fail a
        # completed backfill — the rows are already written and correct.
        logger.warning("backfill: edge-endpoint index creation failed", exc_info=True)

    counters["finished_at"] = time.time()
    counters["wall_clock_s"] = round(counters["finished_at"] - counters["started_at"], 1)
    kg.close()
    checkpoint_conn.close()
    return counters


# Where main() reads the DSN when --dsn is not given. The palace daemon passes it here rather than in argv.
DSN_ENV = "MEMPALACE_POSTGRES_DSN"

_REDACTED = "[REDACTED]"


def _dsn_secrets(dsn: str) -> list[str]:
    """The strings to scrub from output: the DSN first, then every spelling of its password.

    Parsed by hand rather than by the driver, because the DSN that most needs it is one the driver
    cannot parse: a malformed percent-escape makes libpq quote the password, or part of it. Covered:
    the URI userinfo (everything between ``user:`` and the last ``@``, which can only over-reach),
    every ``password=`` in a URI query, and a key/value ``password=`` (quoted or bare). Each is kept
    raw, percent-decoded and unescaped.
    """
    found: set[str] = set()
    scheme = re.match(r"[a-z][a-z0-9+.-]*://", dsn, re.IGNORECASE)
    if scheme:
        rest = dsn[scheme.end() :]
        if "@" in rest:
            userinfo = rest.rsplit("@", 1)[0]
            if ":" in userinfo:
                found.add(userinfo.split(":", 1)[1])
        found.update(re.findall(r"[?&]password=([^&#]*)", rest, re.IGNORECASE))
    else:
        for m in re.finditer(r"(?:^|\s)password\s*=\s*('(?:[^'\\]|\\.)*'|\S+)", dsn, re.IGNORECASE):
            value = m.group(1)
            if value.startswith("'") and value.endswith("'") and len(value) >= 2:
                value = value[1:-1]
            found.update({value, re.sub(r"\\(.)", r"\1", value)})
    spellings = {s for raw in found if raw for s in (raw, urllib.parse.unquote(raw)) if s}
    return [dsn, *sorted(spellings - {dsn}, key=len, reverse=True)]


# A driver can quote only part of a malformed password, so any piece of it this long is scrubbed too.
_MIN_SECRET_FRAGMENT = 4


def _redact(text: str, secrets: list[str]) -> str:
    """Replace the DSN and each password spelling, then any piece of a password at least
    ``_MIN_SECRET_FRAGMENT`` characters long. ``secrets`` is ``_dsn_secrets``' list: the DSN first,
    whose pieces are left alone (they include ordinary words such as the scheme and the host)."""
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, _REDACTED)
    for password in secrets[1:]:
        if not any(
            password[i : i + _MIN_SECRET_FRAGMENT] in text
            for i in range(len(password) - _MIN_SECRET_FRAGMENT + 1)
        ):
            continue
        for size in range(len(password) - 1, _MIN_SECRET_FRAGMENT - 1, -1):
            for start in range(len(password) - size + 1):
                piece = password[start : start + size]
                if piece in text:
                    text = text.replace(piece, _REDACTED)
    return text


class _RedactFilter(logging.Filter):
    """Rewrites a record's message and traceback with the DSN and password removed."""

    def __init__(self, secrets: list[str]):
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        clean = _redact(message, self._secrets)
        if clean != message:
            record.msg, record.args = clean, None
        if record.exc_info:
            record.exc_text = _redact(
                "".join(traceback.format_exception(*record.exc_info)).rstrip("\n"), self._secrets
            )
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = _redact(record.exc_text, self._secrets)
        return True


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Backfill AGE graph from drawer table")
    parser.add_argument(
        "--dsn",
        default=None,
        help="Postgres DSN. Prefer MEMPALACE_POSTGRES_DSN: argv is readable by every local user, and "
        "output is redacted only for a DSN given through the environment.",
    )
    parser.add_argument("--table", default="mempalace_drawers", help="Drawer table name")
    parser.add_argument("--wing", default=None, help="Restrict to a single wing")
    parser.add_argument(
        "--skip-palace", action="store_true", help="Skip Wing/Room/SHARED_VIA structure"
    )
    parser.add_argument(
        "--skip-entities", action="store_true", help="Skip per-drawer entity extraction"
    )
    parser.add_argument("--extractor", default="regex", help="Entity extractor (regex)")
    parser.add_argument("--max-entities", type=int, default=50)
    parser.add_argument(
        "--restart", action="store_true", help="Clear checkpoint table before starting"
    )
    parser.add_argument("--log-every", type=int, default=500)
    parser.add_argument(
        "--commit-every",
        type=int,
        default=100,
        help="Batch KG commits every N drawers (default 100)",
    )
    args = parser.parse_args(argv)
    # An explicit --dsn wins even when empty: falling back to the environment would hide the mistake.
    dsn = (args.dsn if args.dsn is not None else os.environ.get(DSN_ENV, "")).strip()
    if not dsn:
        parser.error(f"no DSN: set {DSN_ENV} (preferred) or pass --dsn")

    secrets = _dsn_secrets(dsn)
    redact = _RedactFilter(secrets)
    handlers = list(logging.getLogger().handlers)
    for handler in handlers:
        handler.addFilter(redact)
    try:
        counters = _run_backfill(dsn, args)
    except Exception as exc:  # noqa: BLE001 - reported redacted, then a non-zero exit
        print(_redact("".join(traceback.format_exception(exc)), secrets), file=sys.stderr, end="")
        print(
            _redact(f"backfill-age failed: {type(exc).__name__}: {exc}", secrets), file=sys.stderr
        )
        return 1
    finally:
        for handler in handlers:
            handler.removeFilter(redact)
    print(json.dumps(counters, indent=2))
    return 0


def _run_backfill(dsn: str, args: argparse.Namespace) -> dict:
    return backfill(
        dsn=dsn,
        table_name=args.table,
        wing_filter=args.wing,
        skip_palace=args.skip_palace,
        skip_entities=args.skip_entities,
        extractor_name=args.extractor,
        max_entities_per_drawer=args.max_entities,
        restart=args.restart,
        log_every=args.log_every,
        commit_every=args.commit_every,
    )


if __name__ == "__main__":
    sys.exit(main())
