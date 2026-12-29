"""Incremental hallways on postgres: a delta table, a pair ledger, a drain.

Design: ``docs/designs/incremental-hallways.md``.

The full recompute (``hallways.compute_hallways_for_wing``) reads every
drawer of a wing on every mine. Here a statement trigger per event on the
drawer table records each change of a drawer that holds ``entities`` into
``<drawer table>_hallway_delta``, in the writer's own transaction. A drain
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
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

from . import hallways as _h
from .dynamics import initialize_dynamics_fields
from .hallway_store import HALLWAY_TABLE, PostgresHallwayStore

logger = logging.getLogger("mempalace_hallways")

PAIRS_TABLE = "mempalace_hallway_pairs"
SPELLINGS_TABLE = "mempalace_hallway_spellings"
WINGS_TABLE = "mempalace_hallway_ledger_wings"
DELTA_SUFFIX = "_hallway_delta"
_TRIGGER_EVENTS = ("insert", "update", "delete")
_BATCH_ROWS = 500
_HALLWAY_COLUMNS = (
    "(id, wing, entity_a, entity_b, co_occurrence_count, rooms, label, "
    "created_at, created_by, dynamics, extra)"
)
_HALLWAY_ROW = "(%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s::jsonb)"

_LEDGER_DDL = (
    f"""CREATE TABLE IF NOT EXISTS {PAIRS_TABLE} (
        wing      text NOT NULL,
        entity_a  text NOT NULL,
        entity_b  text NOT NULL,
        count     integer NOT NULL,
        rooms     jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        PRIMARY KEY (wing, entity_a, entity_b)
    )""",
    f"""CREATE TABLE IF NOT EXISTS {SPELLINGS_TABLE} (
        wing      text NOT NULL,
        spelling  text NOT NULL,
        base_key  text NOT NULL,
        drawers   integer NOT NULL,
        PRIMARY KEY (wing, spelling)
    )""",
    f"CREATE INDEX IF NOT EXISTS {SPELLINGS_TABLE}_key_idx ON {SPELLINGS_TABLE} (wing, base_key)",
    f"""CREATE TABLE IF NOT EXISTS {WINGS_TABLE} (
        wing              text PRIMARY KEY,
        drawer_table      text NOT NULL,
        min_count         integer NOT NULL,
        seeded_at         text NOT NULL,
        last_verified_at  text,
        last_drift        jsonb
    )""",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sql():
    from .backends.postgres import _load_psycopg2

    return _load_psycopg2()


def _names(drawer_table: str) -> dict:
    """Identifiers for one drawer table's delta table, function and triggers."""
    delta = f"{drawer_table}{DELTA_SUFFIX}"
    return {
        "delta": delta,
        "function": f"{delta}_fn",
        "triggers": [f"{delta}_{event}" for event in _TRIGGER_EVENTS],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Install / uninstall
# ─────────────────────────────────────────────────────────────────────────────

# The tracked state of a drawer: what the full recompute reads.
_TRACKED = "{r}.wing, {r}.room, {r}.metadata->'entities', {r}.metadata->'is_sentinel'"


def _function_body(delta_ident: str) -> str:
    old, new = _TRACKED.format(r="o"), _TRACKED.format(r="n")
    minus = (
        f"INSERT INTO {delta_ident} (op, wing, room, drawer_id, entities, is_sentinel) "
        "SELECT '-', o.wing, o.room, o.id, o.metadata->'entities', o.metadata->'is_sentinel' "
        "FROM old_rows o {join} WHERE o.metadata ? 'entities' {changed} ORDER BY o.id;"
    )
    plus = (
        f"INSERT INTO {delta_ident} (op, wing, room, drawer_id, entities, is_sentinel) "
        "SELECT '+', n.wing, n.room, n.id, n.metadata->'entities', n.metadata->'is_sentinel' "
        "FROM new_rows n {join} WHERE n.metadata ? 'entities' {changed} ORDER BY n.id;"
    )
    changed = f"AND (x.id IS NULL OR ({old}) IS DISTINCT FROM ({new}))"
    return (
        "BEGIN\n"
        "  IF TG_OP = 'INSERT' THEN\n"
        f"    {plus.format(join='', changed='')}\n"
        "  ELSIF TG_OP = 'DELETE' THEN\n"
        f"    {minus.format(join='', changed='')}\n"
        "  ELSE\n"
        # An UPDATE records a drawer only when a tracked field changed: '-'
        # for the old state, then '+' for the new, so seq order is old→new.
        f"    {minus.format(join='LEFT JOIN new_rows n ON n.id = o.id', changed=changed.replace('x.', 'n.'))}\n"
        f"    {plus.format(join='LEFT JOIN old_rows o ON o.id = n.id', changed=changed.replace('x.', 'o.'))}\n"
        "  END IF;\n"
        "  RETURN NULL;\n"
        "END"
    )


def install(conn, drawer_table: str) -> None:
    """Create the ledger tables, the delta table and the three triggers. Idempotent.

    Never drops anything. ``CREATE OR REPLACE TRIGGER`` (postgres 14+) makes
    a re-install pick up a changed function without a gap in capture.
    """
    psycopg, sql = _sql()
    n = _names(drawer_table)
    delta = sql.Identifier(n["delta"])
    with conn.transaction():
        PostgresHallwayStore(dsn="").ensure_schema(conn=conn)
        for ddl in _LEDGER_DDL:
            conn.execute(ddl)
        conn.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} ("
                "seq bigserial PRIMARY KEY, op char(1) NOT NULL, wing text NOT NULL, "
                "room text, drawer_id text NOT NULL, entities jsonb, is_sentinel jsonb)"
            ).format(delta)
        )
        conn.execute(
            sql.SQL("CREATE INDEX IF NOT EXISTS {} ON {} (wing, seq)").format(
                sql.Identifier(f"{n['delta']}_wing_idx"), delta
            )
        )
        body = _function_body(delta.as_string(conn))
        conn.execute(
            sql.SQL(
                "CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS {}"
            ).format(sql.Identifier(n["function"]), sql.Literal(body))
        )
        refs = {
            "insert": "NEW TABLE AS new_rows",
            "update": "OLD TABLE AS old_rows NEW TABLE AS new_rows",
            "delete": "OLD TABLE AS old_rows",
        }
        for event, trigger in zip(_TRIGGER_EVENTS, n["triggers"]):
            conn.execute(
                sql.SQL(
                    "CREATE OR REPLACE TRIGGER {} AFTER " + event.upper() + " ON {} "
                    "REFERENCING " + refs[event] + " FOR EACH STATEMENT EXECUTE FUNCTION {}()"
                ).format(
                    sql.Identifier(trigger),
                    sql.Identifier(drawer_table),
                    sql.Identifier(n["function"]),
                )
            )


def uninstall(conn, drawer_table: str) -> None:
    """Drop the triggers and their function; forget which wings were seeded.

    Writes made while the triggers are gone are not captured, so a later
    install must seed every wing again: the wing stamps go too. The ledger
    and delta tables stay, for whoever drops them deliberately.
    """
    _, sql = _sql()
    n = _names(drawer_table)
    with conn.transaction():
        for trigger in n["triggers"]:
            conn.execute(
                sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(
                    sql.Identifier(trigger), sql.Identifier(drawer_table)
                )
            )
        conn.execute(sql.SQL("DROP FUNCTION IF EXISTS {}()").format(sql.Identifier(n["function"])))
        if _table_exists(conn, WINGS_TABLE):
            conn.execute(f"DELETE FROM {WINGS_TABLE} WHERE drawer_table = %s", [drawer_table])


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", [name]).fetchone()[0]


def is_installed(conn, drawer_table: str) -> bool:
    """All three triggers are on the drawer table and the ledger tables exist."""
    n = _names(drawer_table)
    row = conn.execute(
        "SELECT count(*) FROM pg_trigger WHERE tgrelid = to_regclass(%s) AND tgname = ANY(%s)",
        [drawer_table, n["triggers"]],
    ).fetchone()
    return int(row[0]) == len(n["triggers"]) and _table_exists(conn, WINGS_TABLE)


# ─────────────────────────────────────────────────────────────────────────────
# Shared pieces
# ─────────────────────────────────────────────────────────────────────────────


def _lock_key(wing: str) -> str:
    # The key PostgresHallwayStore.replace_wing locks per transaction: held here as a session lock
    # before any snapshot is taken, so a full recompute of the wing and the ledger never overlap.
    return f"{HALLWAY_TABLE}:{wing}"


@contextlib.contextmanager
def _transaction(conn):
    """One transaction with autocommit off for its length; committed, or rolled back on any error.

    ``replace_wing`` on a caller's connection refuses one in autocommit, even inside psycopg's
    ``conn.transaction()`` block, so the rebuild runs with autocommit off and restores it after.
    """
    was = conn.autocommit
    conn.autocommit = False
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.autocommit = was


class _WingLock:
    """A session advisory lock on one wing, held across the transaction.

    Taken before the transaction starts, so a REPEATABLE READ snapshot is
    always taken after the previous holder committed.
    """

    def __init__(self, conn, wing: str):
        self.conn, self.wing = conn, wing

    def __enter__(self):
        self.conn.execute(
            "SELECT pg_advisory_lock(hashtextextended(%s, 0))", [_lock_key(self.wing)]
        )
        return self

    def __exit__(self, *exc):
        self.conn.execute(
            "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", [_lock_key(self.wing)]
        )
        return False


def _state(entities, is_sentinel, room) -> dict:
    """A drawer state as the full recompute's metadata dict."""
    return {"entities": entities, "is_sentinel": is_sentinel, "room": room}


def _contributions(states, file_keys):
    """Pair counts and per-room counts the given drawer states add."""
    counts: dict = defaultdict(int)
    rooms: dict = defaultdict(lambda: defaultdict(int))
    for meta in states:
        room = _h._drawer_room(meta)
        for pair in _h._drawer_pairs(_h._drawer_spellings(meta), file_keys):
            counts[pair] += 1
            if room:
                rooms[pair][room] += 1
    return counts, rooms


def _materialized(wing, pair, count, rooms_counts, created_at) -> dict:
    rooms = sorted(r for r, n in rooms_counts.items() if n > 0)
    return _h._hallway_record(wing, pair[0], pair[1], count, rooms, created_at)


# Insert a hallway row with fresh dynamics, or refresh an existing row's
# count, rooms and label while keeping its dynamics and created_at.
_HALLWAY_UPSERT_KEEP = (
    f"INSERT INTO {HALLWAY_TABLE} {_HALLWAY_COLUMNS} VALUES {{rows}} "
    "ON CONFLICT (id) DO UPDATE SET wing = EXCLUDED.wing, entity_a = EXCLUDED.entity_a, "
    "entity_b = EXCLUDED.entity_b, co_occurrence_count = EXCLUDED.co_occurrence_count, "
    "rooms = EXCLUDED.rooms, label = EXCLUDED.label"
)


def _batched(conn, template: str, row_sql: str, rows: list) -> None:
    for start in range(0, len(rows), _BATCH_ROWS):
        chunk = rows[start : start + _BATCH_ROWS]
        conn.execute(
            template.format(rows=", ".join([row_sql] * len(chunk))),
            [value for row in chunk for value in row],
        )


def _write_pairs(conn, wing, pairs: dict) -> None:
    """Upsert ledger pair rows: ``{(a, b): (count, {room: n})}``; count 0 deletes."""
    gone = [(wing, a, b) for (a, b), (count, _) in pairs.items() if count == 0]
    kept = [
        (wing, a, b, count, json.dumps({r: n for r, n in rooms.items() if n > 0}))
        for (a, b), (count, rooms) in pairs.items()
        if count > 0
    ]
    if gone:
        conn.execute(
            f"DELETE FROM {PAIRS_TABLE} WHERE (wing, entity_a, entity_b) IN "
            "(SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))",
            [list(col) for col in zip(*gone)],
        )
    _batched(
        conn,
        f"INSERT INTO {PAIRS_TABLE} (wing, entity_a, entity_b, count, rooms) VALUES {{rows}} "
        "ON CONFLICT (wing, entity_a, entity_b) DO UPDATE SET count = EXCLUDED.count, "
        "rooms = EXCLUDED.rooms",
        "(%s, %s, %s, %s, %s::jsonb)",
        kept,
    )


def _write_spellings(conn, wing, spellings: dict) -> None:
    """Upsert spelling refcounts: ``{spelling: drawers}``; 0 deletes."""
    gone = [s for s, n in spellings.items() if n == 0]
    kept = [(wing, s, _h.entity_spelling_key(s), n) for s, n in spellings.items() if n > 0]
    if gone:
        conn.execute(
            f"DELETE FROM {SPELLINGS_TABLE} WHERE wing = %s AND spelling = ANY(%s)", [wing, gone]
        )
    _batched(
        conn,
        f"INSERT INTO {SPELLINGS_TABLE} (wing, spelling, base_key, drawers) VALUES {{rows}} "
        "ON CONFLICT (wing, spelling) DO UPDATE SET drawers = EXCLUDED.drawers",
        "(%s, %s, %s, %s)",
        kept,
    )


def _stamp(conn, wing, drawer_table, min_count, *, verified_drift=None) -> None:
    now = _now()
    conn.execute(
        f"INSERT INTO {WINGS_TABLE} (wing, drawer_table, min_count, seeded_at, "
        "last_verified_at, last_drift) VALUES (%s, %s, %s, %s, %s, %s::jsonb) "
        "ON CONFLICT (wing) DO UPDATE SET drawer_table = EXCLUDED.drawer_table, "
        "min_count = EXCLUDED.min_count, seeded_at = EXCLUDED.seeded_at, "
        "last_verified_at = COALESCE(EXCLUDED.last_verified_at, "
        f"{WINGS_TABLE}.last_verified_at), "
        f"last_drift = COALESCE(EXCLUDED.last_drift, {WINGS_TABLE}.last_drift)",
        [
            wing,
            drawer_table,
            min_count,
            now,
            now if verified_drift is not None else None,
            json.dumps(verified_drift) if verified_drift is not None else None,
        ],
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rebuild and verify: the full recompute, writing the ledger
# ─────────────────────────────────────────────────────────────────────────────


def _full_ledger(conn, drawer_table, wing):
    """F over the wing read by SQL: (pair counts, pair room counts, spelling counts, file_keys)."""
    _, sql = _sql()
    rows = conn.execute(
        sql.SQL(
            "SELECT room, metadata->'entities', metadata->'is_sentinel' FROM {} "
            "WHERE wing = %s AND metadata ? 'entities'"
        ).format(sql.Identifier(drawer_table)),
        [wing],
    ).fetchall()
    states = [_state(e, s, room) for room, e, s in rows]
    spellings: dict = defaultdict(int)
    for meta in states:
        for spelling in set(_h._drawer_spellings(meta)):
            spellings[spelling] += 1
    file_keys = _h._spelling_map(spellings)
    counts, rooms = _contributions(states, file_keys)
    return counts, rooms, dict(spellings), file_keys


def _read_ledger(conn, wing):
    pairs = {
        (a, b): (count, rooms if isinstance(rooms, dict) else json.loads(rooms))
        for a, b, count, rooms in conn.execute(
            f"SELECT entity_a, entity_b, count, rooms FROM {PAIRS_TABLE} WHERE wing = %s", [wing]
        ).fetchall()
    }
    spellings = dict(
        conn.execute(
            f"SELECT spelling, drawers FROM {SPELLINGS_TABLE} WHERE wing = %s", [wing]
        ).fetchall()
    )
    return pairs, spellings


def _drift(conn, wing, counts, rooms, spellings, min_count) -> dict:
    """How far the ledger and hallway rows are from the full recompute."""
    ledger_pairs, ledger_spellings = _read_ledger(conn, wing)
    full = {p: (c, {r: n for r, n in rooms[p].items()}) for p, c in counts.items()}
    missing = sum(1 for p in full if p not in ledger_pairs)
    extra = sum(1 for p in ledger_pairs if p not in full)
    count_mismatch = sum(
        1 for p, (c, _) in full.items() if p in ledger_pairs and ledger_pairs[p][0] != c
    )
    room_mismatch = sum(
        1
        for p, (_, r) in full.items()
        if p in ledger_pairs and {k: v for k, v in ledger_pairs[p][1].items() if v} != r
    )
    expected_rows = {
        _h._hallway_id(wing, a, b): (c, sorted(r))
        for (a, b), (c, r) in full.items()
        if c >= min_count
    }
    actual_rows = {
        hid: (count, sorted(json.loads(r) if isinstance(r, str) else r))
        for hid, count, r in conn.execute(
            f"SELECT id, co_occurrence_count, rooms FROM {HALLWAY_TABLE} WHERE wing = %s", [wing]
        ).fetchall()
    }
    return {
        "pairs_missing": missing,
        "pairs_extra": extra,
        "count_mismatch": count_mismatch,
        "room_mismatch": room_mismatch,
        "spelling_mismatch": int(ledger_spellings != spellings),
        "hallway_rows_differ": sum(
            1
            for k in set(expected_rows) | set(actual_rows)
            if expected_rows.get(k) != actual_rows.get(k)
        ),
    }


def rebuild_wing(conn, drawer_table, wing, min_count, *, reason="rebuild", verify=False) -> dict:
    """Recompute the wing in full and rewrite its ledger and hallway rows.

    One REPEATABLE READ transaction: the drawers read, the ledger written,
    the hallway rows replaced, and the deltas *visible in that snapshot*
    deleted. A drawer write committing after the snapshot keeps its delta,
    which the next drain applies on top of this rebuild.
    """
    _, sql = _sql()
    delta = sql.Identifier(_names(drawer_table)["delta"])
    store = PostgresHallwayStore(dsn="")
    with _WingLock(conn, wing):
        with _transaction(conn):
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            counts, rooms, spellings, file_keys = _full_ledger(conn, drawer_table, wing)
            drift = _drift(conn, wing, counts, rooms, spellings, min_count) if verify else None
            conn.execute(f"DELETE FROM {PAIRS_TABLE} WHERE wing = %s", [wing])
            conn.execute(f"DELETE FROM {SPELLINGS_TABLE} WHERE wing = %s", [wing])
            _write_pairs(conn, wing, {p: (c, rooms[p]) for p, c in counts.items()})
            _write_spellings(conn, wing, spellings)
            # Keep accumulated dynamics, keyed as the full recompute keys them.
            existing = {
                tuple(sorted(file_keys.get(str(e), str(e)) for e in key)): dyn
                for key, dyn in store.dynamics_for_wing(wing, conn=conn).items()
            }
            created_at = _now()
            records = []
            for pair in sorted(counts):
                if counts[pair] < min_count:
                    continue
                record = _materialized(wing, pair, counts[pair], rooms[pair], created_at)
                record.update(existing.get(pair, {}))
                initialize_dynamics_fields(record)
                records.append(record)
            store.replace_wing(wing, records, conn=conn)
            conn.execute(sql.SQL("DELETE FROM {} WHERE wing = %s").format(delta), [wing])
            _stamp(conn, wing, drawer_table, min_count, verified_drift=drift)
    result = {"mode": "rebuild", "reason": reason, "hallways": len(records), "pairs": len(counts)}
    if drift is not None:
        result["drift"] = drift
    return result


def verify_wing(conn, drawer_table, wing, min_count) -> dict:
    """Report the ledger's drift from the full recompute, then rebuild the wing."""
    return rebuild_wing(conn, drawer_table, wing, min_count, reason="verify", verify=True)


# ─────────────────────────────────────────────────────────────────────────────
# Drain: apply one wing's deltas
# ─────────────────────────────────────────────────────────────────────────────


class _Rebuild(Exception):
    """The drain cannot apply these deltas incrementally; rebuild the wing."""


def _net(rows):
    """Per drawer: (state before the batch or None, state after or None).

    Rows come in seq order, which for one drawer is commit order (the row
    lock serializes its writers). The ops of one drawer must alternate.
    """
    by_drawer: dict = defaultdict(list)
    for _seq, op, drawer_id, room, entities, sentinel in rows:
        by_drawer[drawer_id].append((op, _state(entities, sentinel, room)))
    initial, final = [], []
    for ops in by_drawer.values():
        for (op_a, _), (op_b, _) in zip(ops, ops[1:]):
            if op_a == op_b:
                raise _Rebuild("delta sequence")
        if ops[0][0] == "-":
            initial.append(ops[0][1])
        if ops[-1][0] == "+":
            final.append(ops[-1][1])
    return initial, final


def _spelling_set(states) -> dict:
    out: dict = defaultdict(int)
    for meta in states:
        for spelling in set(_h._drawer_spellings(meta)):
            out[spelling] += 1
    return out


def _drain(conn, drawer_table, wing, min_count) -> dict:
    _, sql = _sql()
    delta = sql.Identifier(_names(drawer_table)["delta"])
    stamp = conn.execute(
        f"SELECT drawer_table, min_count FROM {WINGS_TABLE} WHERE wing = %s", [wing]
    ).fetchone()
    if stamp is None:
        raise _Rebuild("seed")
    if stamp[0] != drawer_table:
        raise _Rebuild("drawer table changed")
    if int(stamp[1]) != int(min_count):
        raise _Rebuild("min_count changed")
    rows = conn.execute(
        sql.SQL(
            "SELECT seq, op, drawer_id, room, entities, is_sentinel FROM {} "
            "WHERE wing = %s ORDER BY seq"
        ).format(delta),
        [wing],
    ).fetchall()
    if not rows:
        return {"mode": "incremental", "reason": "no changes", "hallways": 0, "deltas": 0}
    initial, final = _net(rows)

    removed, added = _spelling_set(initial), _spelling_set(final)
    keys = sorted({_h.entity_spelling_key(s) for s in set(removed) | set(added)})
    before = dict(
        conn.execute(
            f"SELECT spelling, drawers FROM {SPELLINGS_TABLE} WHERE wing = %s AND base_key = ANY(%s)",
            [wing, keys],
        ).fetchall()
    )
    after = dict(before)
    for spelling, n in removed.items():
        after[spelling] = after.get(spelling, 0) - n
    for spelling, n in added.items():
        after[spelling] = after.get(spelling, 0) + n
    if any(n < 0 for n in after.values()):
        raise _Rebuild("spelling underflow")
    map_before = _h._spelling_map(s for s, n in before.items() if n > 0)
    map_after = _h._spelling_map(s for s, n in after.items() if n > 0)
    for spelling in before:
        if before[spelling] > 0 and after[spelling] > 0:
            if map_before.get(spelling) != map_after.get(spelling):
                raise _Rebuild("spelling map changed")

    minus_counts, minus_rooms = _contributions(initial, map_before)
    plus_counts, plus_rooms = _contributions(final, map_after)
    touched = sorted(set(minus_counts) | set(plus_counts))
    current = {}
    if touched:
        a_col, b_col = zip(*touched)
        current = {
            (a, b): (count, rooms if isinstance(rooms, dict) else json.loads(rooms))
            for a, b, count, rooms in conn.execute(
                f"SELECT entity_a, entity_b, count, rooms FROM {PAIRS_TABLE} WHERE wing = %s "
                "AND (entity_a, entity_b) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
                [wing, list(a_col), list(b_col)],
            ).fetchall()
        }
    new_pairs: dict = {}
    for pair in touched:
        old_count, old_rooms = current.get(pair, (0, {}))
        count = old_count - minus_counts.get(pair, 0) + plus_counts.get(pair, 0)
        rooms = dict(old_rooms)
        for room, n in minus_rooms.get(pair, {}).items():
            rooms[room] = rooms.get(room, 0) - n
        for room, n in plus_rooms.get(pair, {}).items():
            rooms[room] = rooms.get(room, 0) + n
        if count < 0 or any(n < 0 for n in rooms.values()):
            raise _Rebuild("pair underflow")
        if (count, {r: n for r, n in rooms.items() if n}) != (
            old_count,
            {r: n for r, n in old_rooms.items() if n},
        ):
            new_pairs[pair] = (count, rooms, old_count)

    _write_pairs(conn, wing, {p: (c, r) for p, (c, r, _) in new_pairs.items()})
    _write_spellings(conn, wing, {s: after[s] for s in set(removed) | set(added)})

    created_at = _now()
    upserts, deletes = [], []
    for pair, (count, rooms, old_count) in new_pairs.items():
        if count >= min_count:
            record = _materialized(wing, pair, count, rooms, created_at)
            initialize_dynamics_fields(record)
            upserts.append(PostgresHallwayStore._insert_params(record))
        elif old_count >= min_count:
            deletes.append(_h._hallway_id(wing, *pair))
    _batched(conn, _HALLWAY_UPSERT_KEEP, _HALLWAY_ROW, upserts)
    if deletes:
        conn.execute(f"DELETE FROM {HALLWAY_TABLE} WHERE id = ANY(%s)", [deletes])
    conn.execute(
        sql.SQL("DELETE FROM {} WHERE seq = ANY(%s)").format(delta), [[r[0] for r in rows]]
    )
    return {
        "mode": "incremental",
        "reason": "deltas",
        "hallways": len(upserts) + len(deletes),
        "deltas": len(rows),
    }


def refresh_wing(conn, drawer_table, wing, min_count) -> dict:
    """Bring one wing's hallways up to date: drain its deltas, or rebuild it.

    Returns ``{"mode": "incremental"|"rebuild", "reason": …, "hallways": n}``.
    ``hallways`` is the number of hallway rows written or removed.
    """
    with _WingLock(conn, wing):
        try:
            with conn.transaction():
                return _drain(conn, drawer_table, wing, min_count)
        except _Rebuild as why:
            reason = str(why)
    logger.info("hallways: rebuilding wing %s in full (%s)", wing, reason)
    return rebuild_wing(conn, drawer_table, wing, min_count, reason=reason)


def connect(dsn: str):
    psycopg, _ = _sql()
    return psycopg.connect(dsn, autocommit=True)


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────


def _wings(conn, drawer_table) -> list[str]:
    _, sql = _sql()
    return [
        r[0]
        for r in conn.execute(
            sql.SQL("SELECT DISTINCT wing FROM {} ORDER BY wing").format(
                sql.Identifier(drawer_table)
            )
        ).fetchall()
    ]


def main(argv: Optional[list] = None) -> int:
    from .config import MempalaceConfig

    parser = argparse.ArgumentParser(prog="python -m mempalace.hallway_ledger")
    parser.add_argument("action", choices=("install", "uninstall", "verify", "status"))
    parser.add_argument("--wing", action="append", help="verify only this wing (repeatable)")
    parser.add_argument("--table", help="drawer table (default: the configured collection)")
    args = parser.parse_args(argv)
    config = MempalaceConfig()
    dsn = config.postgres_dsn
    if not dsn:
        print("no postgres DSN configured (MEMPALACE_POSTGRES_DSN / postgres_dsn)", file=sys.stderr)
        return 2
    table = args.table or config.collection_name
    conn = connect(dsn)
    try:
        if args.action == "install":
            install(conn, table)
            print(f"installed on {table}; each wing seeds on its next refresh")
        elif args.action == "uninstall":
            uninstall(conn, table)
            print(f"uninstalled from {table}; the ledger tables are kept")
        elif args.action == "status":
            print(f"{table}: {'installed' if is_installed(conn, table) else 'not installed'}")
        else:
            if not is_installed(conn, table):
                print(f"{table}: not installed", file=sys.stderr)
                return 2
            for wing in args.wing or _wings(conn, table):
                result = verify_wing(conn, table, wing, config.hallway_min_count)
                print(json.dumps({"wing": wing, **result}, sort_keys=True))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
