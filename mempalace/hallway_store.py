"""Hallway persistence — JSON file (default) or a postgres table (opt-in).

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
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any, Optional

logger = logging.getLogger("mempalace_hallways")

HALLWAY_TABLE = "mempalace_hallways"

# Columns promoted out of the record because something queries or orders by
# them. Everything else rides in ``extra`` so a record round-trips losslessly
# and a newer writer's fields are not truncated by an older reader.
_PROMOTED = (
    "id",
    "wing",
    "entity_a",
    "entity_b",
    "co_occurrence_count",
    "rooms",
    "label",
    "created_at",
    "created_by",
)
# Accumulated through use; kept together so the recompute path can read just
# these without reading whole records.
_DYNAMICS = ("strength", "stability", "last_activated", "access_count")

_CREATE_TABLE = f"""
CREATE TABLE IF NOT EXISTS {HALLWAY_TABLE} (
    id                  text PRIMARY KEY,
    wing                text NOT NULL,
    entity_a            text NOT NULL,
    entity_b            text NOT NULL,
    co_occurrence_count integer NOT NULL DEFAULT 0,
    rooms               jsonb   NOT NULL DEFAULT '[]'::jsonb,
    label               text,
    created_at          text,
    created_by          text,
    dynamics            jsonb   NOT NULL DEFAULT '{{}}'::jsonb,
    extra               jsonb   NOT NULL DEFAULT '{{}}'::jsonb
)
"""
# ``created_at``/``last_activated`` stay ``text`` rather than ``timestamptz``
# on purpose: the records carry ISO-8601 strings and round-tripping them
# through a timestamp type normalizes offsets and sub-second precision, i.e.
# it rewrites the user's data to say something slightly different. ISO-8601
# UTC sorts correctly lexicographically and nothing range-queries these, so
# text costs nothing and keeps the values verbatim.

_WING_INDEX = f"CREATE INDEX IF NOT EXISTS {HALLWAY_TABLE}_wing_idx ON {HALLWAY_TABLE} (wing)"
_WING_COUNT_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {HALLWAY_TABLE}_wing_count_idx "
    f"ON {HALLWAY_TABLE} (wing, co_occurrence_count DESC)"
)


# ─────────────────────────────────────────────────────────────────────────────
# Record <-> row
# ─────────────────────────────────────────────────────────────────────────────


def _scrub(value: Any) -> Any:
    """Strip the two byte classes postgres refuses, recursively (#411).

    Entity names, labels and room names are all transcript-derived, so they
    carry exactly the NUL bytes and lone surrogates that abort a write. On a
    ~797K-record import one bad byte would otherwise take down the whole
    migration, which is #411's failure mode with a much larger blast radius.
    Reuses the backend's scrubber so the two cannot drift.
    """
    from .backends.postgres import _scrub_json_value

    return _scrub_json_value(value)


def _undefined_table_error(message: str = "relation does not exist"):
    """Build the driver's UndefinedTable error, or a stand-in if unavailable."""
    try:
        from psycopg import errors as pg_errors

        return pg_errors.UndefinedTable(message)
    except Exception:  # pragma: no cover - driver missing in a chroma-only install
        return RuntimeError(message)


def _is_undefined_table(exc: BaseException) -> bool:
    """True when the hallway table has not been created yet."""
    try:
        from psycopg import errors as pg_errors

        if isinstance(exc, pg_errors.UndefinedTable):
            return True
    except Exception:  # pragma: no cover - driver missing
        pass
    return "does not exist" in str(exc)


def _record_to_row(record: dict) -> dict:
    """Split a hallway record into promoted columns + dynamics + extra."""
    record = _scrub(dict(record))
    row = {name: record.get(name) for name in _PROMOTED}
    row["co_occurrence_count"] = int(row.get("co_occurrence_count") or 0)
    row["rooms"] = list(row.get("rooms") or [])
    row["dynamics"] = {k: record[k] for k in _DYNAMICS if k in record}
    row["extra"] = {k: v for k, v in record.items() if k not in _PROMOTED and k not in _DYNAMICS}
    return row


def _row_to_record(row) -> dict:
    """Reassemble the original record. Inverse of :func:`_record_to_row`."""
    if isinstance(row, dict):
        data = dict(row)
    else:
        data = dict(zip((*_PROMOTED, "dynamics", "extra"), row))
    record = {name: data.get(name) for name in _PROMOTED}
    record["rooms"] = list(record.get("rooms") or [])
    for source in ("dynamics", "extra"):
        blob = data.get(source) or {}
        if isinstance(blob, str):
            blob = json.loads(blob)
        record.update(blob)
    return {k: v for k, v in record.items() if not (k == "label" and v is None)}


# ─────────────────────────────────────────────────────────────────────────────
# Stores
# ─────────────────────────────────────────────────────────────────────────────


class JsonHallwayStore:
    """The historical store: one JSON file, streamed record by record.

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
    """

    def __init__(self, config=None, io=None):
        self.config = config
        # The hallways module whose file helpers this store uses. hallways._hallway_store passes its own module, so
        # the store reads and writes exactly the file its caller resolves (and that a test patched). A lazy
        # ``from . import hallways`` could reach a second copy of that module (one removed from sys.modules and
        # imported again), whose helpers resolve the real default hallway file.
        self._io = io

    def _hallways(self):
        if self._io is not None:
            return self._io
        from . import hallways

        return hallways

    def ensure_schema(self) -> None:
        return None

    def _iter(self):
        return self._hallways()._iter_hallways(self.config)

    def _read(self, fold, empty):
        """Run ``fold`` over the stream. A missing or corrupt file reads as ``empty``.

        This keeps ``_load_hallways``'s contract, which treats a corrupt file
        as empty, for every read path.
        """
        try:
            return fold(self._iter())
        except (OSError, ValueError):
            logger.debug("hallways: streaming read failed, treating as empty", exc_info=True)
            return empty

    def _all(self) -> list[dict]:
        return self._read(list, [])

    def iter(self):
        """Stream every record. A truncated file ends the stream with a warning."""
        try:
            yield from self._iter()
        except (OSError, ValueError) as exc:
            logger.warning("hallways: stream ended early, file unreadable past this point: %s", exc)

    def _write(self, records, commit=None) -> bool:
        return self._hallways()._save_hallways(records, self.config, commit=commit)

    def list(self, wing: Optional[str] = None, limit=None, offset=None) -> list[dict]:
        def fold(stream):
            out: list[dict] = []
            skip = offset or 0
            for h in stream:
                if wing is not None and h.get("wing") != wing:
                    continue
                if skip:
                    skip -= 1
                    continue
                if limit is not None and len(out) >= limit:
                    break
                out.append(h)
            return out

        return self._read(fold, [])

    def count(self, wing: Optional[str] = None) -> int:
        return self._read(
            lambda stream: sum(1 for h in stream if wing is None or h.get("wing") == wing), 0
        )

    def dynamics_for_wing(self, wing: str) -> dict:
        def fold(stream):
            lookup: dict = {}
            for h in stream:
                if h.get("wing") != wing:
                    continue
                key = tuple(sorted([h.get("entity_a"), h.get("entity_b")]))
                lookup[key] = {k: h[k] for k in _DYNAMICS if k in h}
            return lookup

        return self._read(fold, {})

    def replace_wing(self, wing: str, records: list[dict]) -> None:
        # A truncated or malformed source raises here. The temp file is then
        # discarded and the existing file stays as it was. The old code read
        # a corrupt file as [] and overwrote it with this one wing, which
        # silently dropped every other wing's records.
        def merged():
            for h in self._iter():
                if h.get("wing") != wing:
                    yield h
            yield from records

        self._write(merged())

    def delete(self, hallway_id: str) -> bool:
        removed = [0]

        def filtered():
            for h in self._iter():
                if h.get("id") == hallway_id:
                    removed[0] += 1
                    continue
                yield h

        try:
            return self._write(filtered(), commit=lambda: removed[0] > 0)
        except ValueError:
            # A corrupt file: nothing to delete, as before (it read as []).
            logger.debug("hallways: delete could not read the file", exc_info=True)
            return False


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _is_unique_violation(exc: BaseException) -> bool:
    """A primary-key collision (sqlstate 23505), by the driver's own code."""
    return (getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)) == "23505"


class PostgresHallwayStore:
    """Hallways in a postgres table: wing-scoped reads, wing-scoped writes."""

    def __init__(self, dsn: str):
        self.dsn = dsn
        self._missing_table_warned = False

    # -- connection -------------------------------------------------------

    def _connect(self):
        from .backends.postgres import _load_psycopg2

        psycopg, _sql = _load_psycopg2()
        conn = psycopg.connect(self.dsn)
        conn.autocommit = True
        return conn

    def _run(self, statements, conn=None, fetch=None, atomic=False):
        """Execute ``(sql, params)`` pairs, optionally on a caller's connection."""
        owned = conn is None
        conn = conn or self._connect()
        # A caller-supplied connection owns its own transaction; silently
        # committing someone else's open work would be worse than not
        # grouping ours.
        atomic = atomic and owned
        try:
            if atomic:
                conn.autocommit = False
            cur = conn.cursor()
            result = None
            for sql, params in statements:
                cur.execute(sql, params)
            if fetch == "all":
                result = cur.fetchall()
            elif fetch == "one":
                result = cur.fetchone()
            if atomic:
                conn.commit()
            return result
        except Exception:
            if atomic:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001 - the socket may already be gone
                    logger.debug("hallways: rollback failed", exc_info=True)
            raise
        finally:
            if owned:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001 — closing a dead socket is not an error
                    logger.debug("hallways: closing connection failed", exc_info=True)

    # -- schema -----------------------------------------------------------

    def ensure_schema(self, conn=None) -> None:
        """Create the table and indexes if absent. Never drops, never rewrites."""
        self._run(
            [(_CREATE_TABLE, None), (_WING_INDEX, None), (_WING_COUNT_INDEX, None)],
            conn=conn,
        )

    def _read(self, statements, conn=None, fetch=None, empty=None):
        """Run a read, tolerating a table that the migration has not created.

        Before ``migrate_hallways`` runs there is no table. Raising an opaque
        UndefinedTable out of ``list_hallways`` would take down a mine over
        an ordering mistake; returning a bare empty result would be
        indistinguishable from "this wing has no hallways" and send whoever
        is debugging it somewhere else entirely. So: empty result, and say
        exactly which command is missing -- once per store, not per read.
        Mirrors the daemon's fast-intercept note (palace-daemon#255).
        """
        try:
            return self._run(statements, conn=conn, fetch=fetch)
        except Exception as exc:  # noqa: BLE001 - re-raised unless it is the known case
            if not _is_undefined_table(exc):
                raise
            if not self._missing_table_warned:
                self._missing_table_warned = True
                logger.warning(
                    "hallway_backend=postgres but the %s table does not exist; "
                    "returning no hallways. Run `python -m mempalace.migrate_hallways` "
                    "to import hallways.json, then keep hallway_backend=postgres.",
                    HALLWAY_TABLE,
                )
            return empty

    # -- reads ------------------------------------------------------------

    _SELECT_COLUMNS = ", ".join((*_PROMOTED, "dynamics", "extra"))

    def list(self, wing: Optional[str] = None, limit=None, offset=None, conn=None) -> list[dict]:
        sql = f"SELECT {self._SELECT_COLUMNS} FROM {HALLWAY_TABLE}"
        params: list = []
        if wing is not None:
            sql += " WHERE wing = %s"
            params.append(wing)
        sql += " ORDER BY co_occurrence_count DESC, id"
        if limit is not None:
            sql += " LIMIT %s"
            params.append(int(limit))
        if offset:
            sql += " OFFSET %s"
            params.append(int(offset))
        rows = self._read([(sql, params)], conn=conn, fetch="all", empty=[]) or []
        return [_row_to_record(r) for r in rows]

    def iter(self, batch_size: int = 2000):
        """Stream every record through a server-side cursor (#551, #553).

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
        """
        conn = self._connect()
        try:
            conn.autocommit = False  # a server-side cursor lives inside a transaction
            with conn.cursor(name="mempalace_hallways_iter") as cur:
                cur.itersize = batch_size
                try:
                    cur.execute(f"SELECT {self._SELECT_COLUMNS} FROM {HALLWAY_TABLE}")
                except Exception as exc:  # noqa: BLE001 - re-raised unless it is the known case
                    if not _is_undefined_table(exc):
                        raise
                    if not self._missing_table_warned:
                        self._missing_table_warned = True
                        logger.warning(
                            "hallway_backend=postgres but the %s table does not exist; "
                            "streaming no hallways. Run `python -m mempalace.migrate_hallways`.",
                            HALLWAY_TABLE,
                        )
                    return
                for row in cur:
                    yield _row_to_record(row)
        finally:
            try:
                conn.rollback()  # read-only; end the cursor's transaction
            except Exception:  # noqa: BLE001 - the socket may already be gone
                logger.debug("hallways: rollback after iter failed", exc_info=True)
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                logger.debug("hallways: closing connection failed", exc_info=True)

    def count(self, wing: Optional[str] = None, conn=None) -> int:
        sql = f"SELECT COUNT(*) FROM {HALLWAY_TABLE}"
        params: list = []
        if wing is not None:
            sql += " WHERE wing = %s"
            params.append(wing)
        row = self._read([(sql, params)], conn=conn, fetch="one")
        return int(row[0]) if row else 0

    def dynamics_for_wing(self, wing: str, conn=None) -> dict:
        """The four accumulated fields for one wing, keyed by sorted entity pair.

        Keyed the same way ``_hallway_id`` hashes — sorted — so a record
        stored with the pair in the other order still matches and keeps its
        accumulated weights instead of silently resetting them on recompute.
        """
        sql = f"SELECT entity_a, entity_b, dynamics FROM {HALLWAY_TABLE} WHERE wing = %s"
        rows = self._read([(sql, [wing])], conn=conn, fetch="all", empty=[]) or []
        lookup: dict = {}
        for entity_a, entity_b, dynamics in rows:
            if isinstance(dynamics, str):
                dynamics = json.loads(dynamics)
            key = tuple(sorted([entity_a, entity_b]))
            lookup[key] = {k: v for k, v in (dynamics or {}).items() if k in _DYNAMICS}
        return lookup

    # -- writes -----------------------------------------------------------

    _INSERT_INTO = (
        f"INSERT INTO {HALLWAY_TABLE} "
        "(id, wing, entity_a, entity_b, co_occurrence_count, rooms, label, "
        " created_at, created_by, dynamics, extra) "
        "VALUES "
    )
    _VALUES_ROW = "(%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb)"
    _ON_CONFLICT = (
        "ON CONFLICT (id) DO UPDATE SET "
        "wing = EXCLUDED.wing, entity_a = EXCLUDED.entity_a, "
        "entity_b = EXCLUDED.entity_b, "
        "co_occurrence_count = EXCLUDED.co_occurrence_count, "
        "rooms = EXCLUDED.rooms, label = EXCLUDED.label, "
        "created_at = EXCLUDED.created_at, created_by = EXCLUDED.created_by, "
        "dynamics = EXCLUDED.dynamics, extra = EXCLUDED.extra"
    )
    _INSERT = f"{_INSERT_INTO}{_VALUES_ROW} {_ON_CONFLICT}"
    # replace_wing's upsert ends with this: a conflicting id is updated only when the stored row
    # is of the same wing. An id stored in another wing writes nothing and is not RETURNed, so it
    # is never moved here.
    _SAME_WING = f" WHERE {HALLWAY_TABLE}.wing = EXCLUDED.wing"
    # postgres takes at most 65,535 parameters in one statement, whatever batch_size asks for.
    _MAX_PARAMS = 65535

    @staticmethod
    def _insert_params(record: dict) -> list:
        return PostgresHallwayStore._row_params(_record_to_row(record))

    @staticmethod
    def _row_params(row: dict) -> list:
        return [
            row["id"],
            row["wing"],
            row["entity_a"],
            row["entity_b"],
            row["co_occurrence_count"],
            json.dumps(row["rooms"], ensure_ascii=False),
            row["label"],
            row["created_at"],
            row["created_by"],
            json.dumps(row["dynamics"], ensure_ascii=False),
            json.dumps(row["extra"], ensure_ascii=False),
        ]

    def upsert_many(self, records, conn=None) -> int:
        statements = [(self._INSERT, self._insert_params(r)) for r in records]
        if not statements:
            return 0
        self._run(statements, conn=conn)
        return len(statements)

    # _SELECT_COLUMNS order. Every column but the id is compared; created_at compares equal because
    # replace_wing copies the stored value onto the new row first: a recompute stamps every record
    # with the time it ran, and a kept pair keeps the time it first appeared.
    _ROW_COLUMNS = (*_PROMOTED, "dynamics", "extra")
    _DIFF_COLUMNS = tuple(c for c in _ROW_COLUMNS if c != "id")
    _JSON_COLUMNS = ("rooms", "dynamics", "extra")
    _LOCK_WING = "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))"

    @classmethod
    def _same(cls, stored: dict, row: dict) -> bool:
        """True when a stored row already holds what ``row`` would write."""
        for column in cls._DIFF_COLUMNS:
            old, new = stored.get(column), row.get(column)
            if column in cls._JSON_COLUMNS:
                if isinstance(old, str):
                    try:
                        old = json.loads(old)
                    except ValueError:
                        return False  # not JSON: the row is rewritten, the recompute does not fail
                old = json.dumps(
                    old if old is not None else ({} if column != "rooms" else []),
                    sort_keys=True,
                    ensure_ascii=False,
                )
                # As stored: JSON turns every key into a string, and only then can they be sorted.
                new = json.loads(json.dumps(new, ensure_ascii=False))
                new = json.dumps(new, sort_keys=True, ensure_ascii=False)
            if old != new:
                return False
        return True

    def replace_wing(
        self, wing: str, records: list[dict], conn=None, batch_size: int = 2000
    ) -> dict:
        """Make one wing's rows equal ``records`` in ONE transaction, writing only what changed.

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

        Returns ``{"inserted", "updated", "deleted", "unchanged"}`` counts: what this call wrote,
        and the pairs it found equal. An unchanged row is not locked, so an ``upsert`` or
        ``delete`` that does not take the wing's lock can still change it before the commit.
        ``deleted`` counts the pairs the read found gone; one that another wing took before the
        DELETE stays in that wing and is still counted.
        """
        new_rows: dict = {}
        for record in records:
            row = _record_to_row(record)
            if row["wing"] != wing:
                raise ValueError(
                    f"replace_wing({wing!r}) got a record of wing {row['wing']!r}; "
                    "a recompute writes only its own wing"
                )
            new_rows[row["id"]] = (
                row  # a repeated id: the last one wins, as the old ON CONFLICT did
            )
        if conn is not None and getattr(conn, "autocommit", False):
            raise ValueError(
                "replace_wing on a caller's connection needs an open transaction (autocommit "
                "off): in autocommit each statement commits alone, so the wing lock would not "
                "hold and a failure part-way would leave the wing half-written"
            )
        owned = conn is None
        conn = conn or self._connect()
        try:
            if owned:
                conn.autocommit = (
                    False  # one transaction; also lets the read be a server-side cursor
                )
            # Plain INSERTs for the new pairs only on the store's own connection: a collision
            # aborts the transaction it runs in, and only this store's transaction is its own to
            # roll back and run again with the upsert.
            for plain in (True, False) if owned else (False,):
                try:
                    counts = self._replace_wing_once(conn, wing, new_rows, owned, batch_size, plain)
                except Exception as exc:
                    if not (plain and _is_unique_violation(exc)):
                        raise
                    conn.rollback()
                    continue
                if owned:
                    conn.commit()
                return counts
        except Exception:
            if owned:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001 - the socket may already be gone
                    logger.debug("hallways: rollback failed", exc_info=True)
            raise
        finally:
            if owned:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001 — closing a dead socket is not an error
                    logger.debug("hallways: closing connection failed", exc_info=True)

    def _replace_wing_once(self, conn, wing, new_rows, owned, batch_size, plain) -> dict:
        """One attempt at ``replace_wing`` inside the caller's open transaction: lock, diff, write.

        ``plain`` sends the pairs this wing does not hold as plain multi-row INSERTs (no
        primary-key lookup per row; a key another wing holds raises a unique violation).
        Otherwise every write is the same-wing upsert, and an id it does not RETURN is refused.
        """
        counts = {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0}
        changed, gone, seen = [], [], set()
        with conn.cursor() as cur:
            cur.execute(self._LOCK_WING, [f"{HALLWAY_TABLE}:{wing}"])
        reader = conn.cursor(name="mempalace_hallways_replace_wing") if owned else conn.cursor()
        with reader as cur:
            if owned:
                cur.itersize = batch_size
            cur.execute(
                f"SELECT {self._SELECT_COLUMNS} FROM {HALLWAY_TABLE} WHERE wing = %s", [wing]
            )
            for values in cur:
                # A caller's connection may hand back dicts (psycopg's dict_row); zipping
                # one would pair the columns with its keys, not its values.
                if isinstance(values, Mapping):
                    stored = {c: values[c] for c in self._ROW_COLUMNS}
                else:
                    stored = dict(zip(self._ROW_COLUMNS, values))
                row = new_rows.get(stored["id"])
                if row is None:
                    gone.append(stored["id"])
                    continue
                seen.add(stored["id"])
                row = dict(row, created_at=stored["created_at"])  # a copy: a rerun starts clean
                if self._same(stored, row):
                    counts["unchanged"] += 1
                else:
                    counts["updated"] += 1
                    changed.append(row)
        fresh = [row for hallway_id, row in new_rows.items() if hallway_id not in seen]
        counts["inserted"] = len(fresh)
        counts["deleted"] = len(gone)
        step = max(1, min(int(batch_size), self._MAX_PARAMS // len(self._ROW_COLUMNS)))
        upserts = changed if plain else changed + fresh
        with conn.cursor() as cur:
            for chunk in _chunks(gone, step):
                # Still in this wing: upsert_many and the migration take no wing lock and move a
                # row's wing on conflict, so an id read as gone here may be another wing's by now.
                cur.execute(
                    f"DELETE FROM {HALLWAY_TABLE} WHERE id = ANY(%s) AND wing = %s", [chunk, wing]
                )
            if plain:
                for chunk in _chunks(fresh, step):
                    cur.execute(self._values(chunk), self._chunk_params(chunk))
            for chunk in _chunks(upserts, step):
                sql = f"{self._values(chunk)} {self._ON_CONFLICT}{self._SAME_WING} RETURNING id"
                cur.execute(sql, self._chunk_params(chunk))
                written = {r["id"] if isinstance(r, Mapping) else r[0] for r in cur.fetchall()}
                for row in chunk:
                    if row["id"] not in written:
                        raise ValueError(
                            f"hallway id {row['id']!r} is stored in another wing; "
                            f"replace_wing({wing!r}) does not move it"
                        )
        return counts

    @classmethod
    def _values(cls, chunk) -> str:
        return cls._INSERT_INTO + ", ".join([cls._VALUES_ROW] * len(chunk))

    @classmethod
    def _chunk_params(cls, chunk) -> list:
        return [p for row in chunk for p in cls._row_params(row)]

    def delete(self, hallway_id: str, conn=None) -> bool:
        row = self._run(
            [
                (
                    f"DELETE FROM {HALLWAY_TABLE} WHERE id = %s RETURNING 1",
                    [hallway_id],
                )
            ],
            conn=conn,
            fetch="one",
        )
        return row is not None


# ─────────────────────────────────────────────────────────────────────────────
# Selection
# ─────────────────────────────────────────────────────────────────────────────


def get_hallway_store(config=None, io=None):
    """Return the configured hallway store. JSON unless postgres is opted into.

    A postgres selection with no DSN falls back to JSON with a warning rather
    than raising: a misconfigured flag must not take down a mine, and silently
    returning an empty store would look like "this wing has no hallways",
    which is worse than slow.
    """
    if config is None:
        from .config import MempalaceConfig

        config = MempalaceConfig()

    backend = (getattr(config, "hallway_backend", None) or "json").strip().lower()
    if backend != "postgres":
        return JsonHallwayStore(config, io=io)

    dsn = getattr(config, "postgres_dsn", None)
    if not dsn:
        logger.warning(
            "hallway_backend=postgres but no postgres DSN is configured "
            "(MEMPALACE_POSTGRES_DSN / postgres_dsn); falling back to the JSON "
            "hallway file at %s",
            getattr(config, "hallway_file", "<unknown>"),
        )
        return JsonHallwayStore(config, io=io)
    return PostgresHallwayStore(dsn)
