"""``replace_wing`` sends its writes a batch at a time, on a real server.

``replace_wing`` reads the wing's stored rows and writes only the pairs that changed
(``tests/test_hallway_replace_wing_diff.py``). The writes went one ``INSERT ... ON CONFLICT``
statement per pair, so the first recompute of a wing with 20,000 pairs sent 20,000 statements,
each with its own primary-key lookup. These tests count the statements and the primary-key index
scans, and check that what lands is what one statement per pair left: the same rows, the stored
``created_at`` kept, another wing's id refused, and nothing written when any statement fails.

Each test gets its own database on the server named by TEST_POSTGRES_DSN, dropped afterwards.
Without that variable the tests skip.
"""

from __future__ import annotations

import math
import os
import secrets
from types import SimpleNamespace

import pytest

from mempalace import hallway_store as hs
from mempalace import hallways

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_DSN"),
    reason="TEST_POSTGRES_DSN not set; needs a throwaway postgres",
)

N = 1200  # three batches of 500: more than one, and not a round number of them
BATCH = 500
PKEY = "mempalace_hallways_pkey"
PG_MAX_PARAMS = 65535


@pytest.fixture
def pg_db():
    """A fresh database for one test, dropped afterwards."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    dsn = os.environ["TEST_POSTGRES_DSN"]
    name = "hallway_batch_" + secrets.token_hex(4)
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield make_conninfo(dsn, dbname=name)
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


class _CountingCursor:
    """A real cursor that logs each statement and its parameter count."""

    def __init__(self, cur, log):
        object.__setattr__(self, "_cur", cur)
        object.__setattr__(self, "_log", log)

    def execute(self, sql, params=None):
        self._log.append((" ".join(str(sql).split()), len(params or ())))
        return self._cur.execute(sql, params)

    def __iter__(self):
        return iter(self._cur)

    def __enter__(self):
        self._cur.__enter__()
        return self

    def __exit__(self, *exc):
        return self._cur.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._cur, name)

    def __setattr__(self, name, value):
        setattr(self._cur, name, value)


class _KeptConnection:
    """One real connection the store reuses, counting every statement.

    The store closes the connection it opens after each call. This one stays open, so the test
    can read the backend's own statistics afterwards.
    """

    def __init__(self, conn):
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "statements", [])

    def cursor(self, *args, **kwargs):
        return _CountingCursor(self._conn.cursor(*args, **kwargs), self.statements)

    def close(self):
        """Leave the connection as a fresh one starts: no transaction, autocommit."""
        if not self._conn.autocommit:
            self._conn.rollback()
            self._conn.autocommit = True

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        setattr(self._conn, name, value)


@pytest.fixture
def counted(pg_db, monkeypatch):
    """A store on ``pg_db`` whose statements are counted, and its kept connection."""
    import psycopg

    raw = psycopg.connect(pg_db, autocommit=True)
    kept = _KeptConnection(raw)
    store = hs.PostgresHallwayStore(pg_db)
    store.ensure_schema()
    monkeypatch.setattr(store, "_connect", lambda: kept)
    try:
        yield store, kept
    finally:
        raw.close()


def _record(wing, i, **extra):
    record = {
        "id": f"hallway_{wing}_a{i:05d}_b{i:05d}",
        "wing": wing,
        "entity_a": f"a{i:05d}",
        "entity_b": f"b{i:05d}",
        "co_occurrence_count": 2 + i % 7,
        "rooms": ["general", f"room{i % 3}"],
        "label": f"a{i:05d} ↔ b{i:05d}",
        "created_at": "2026-12-01T00:00:00+00:00",
        "created_by": "auto",
        "strength": 1.0 + i / 10_000,
        "stability": 1.0,
        "last_activated": "2026-12-01T00:00:00+00:00",
        "access_count": i % 4,
    }
    record.update(extra)
    return record


def _rows(store, wing):
    return {r["id"]: r for r in store.list(wing=wing)}


def _writes(conn):
    """The INSERT and DELETE statements sent, as (kind, parameter count)."""
    return [(s.split()[0], n) for s, n in conn.statements if s.startswith(("INSERT", "DELETE"))]


def _pkey_scans(conn):
    """This backend's primary-key index scans, flushed and re-read."""
    conn.execute("SELECT pg_stat_force_next_flush()")
    conn.execute("SELECT pg_stat_clear_snapshot()")
    row = conn.execute(
        "SELECT idx_scan FROM pg_stat_user_indexes WHERE indexrelname = %s", [PKEY]
    ).fetchone()
    return int(row[0] or 0)


def test_a_new_wing_is_written_in_one_statement_per_batch(counted):
    """1,200 new pairs reach the server in three INSERTs, not 1,200."""
    store, conn = counted
    records = [_record("w", i) for i in range(N)]

    counts = store.replace_wing("w", records, batch_size=BATCH)

    assert counts == {"inserted": N, "updated": 0, "deleted": 0, "unchanged": 0}
    inserts = [w for w in _writes(conn) if w[0] == "INSERT"]
    assert len(inserts) == math.ceil(N / BATCH), f"{len(inserts)} INSERTs for {N} pairs"
    assert set(_rows(store, "w")) == {r["id"] for r in records}


def test_a_changed_wing_writes_only_its_changes_a_batch_at_a_time(counted):
    """Updated, new and gone pairs go a batch at a time; updated pairs keep their created_at."""
    store, conn = counted
    store.replace_wing("w", [_record("w", i) for i in range(N)], batch_size=BATCH)
    del conn.statements[:]

    later = "2026-12-28T00:00:00+00:00"
    records = [_record("w", i, created_at=later) for i in range(200, N)]  # 0..199 are gone
    for r in records[:700]:  # 200..899 change
        r["co_occurrence_count"] += 100
    records += [_record("w", i, created_at=later) for i in range(N, N + 300)]  # 300 are new

    counts = store.replace_wing("w", records, batch_size=BATCH)

    assert counts == {"inserted": 300, "updated": 700, "deleted": 200, "unchanged": 300}
    writes = _writes(conn)
    assert sum(1 for w in writes if w[0] == "INSERT") <= math.ceil(1000 / BATCH) + 1, writes
    assert sum(1 for w in writes if w[0] == "DELETE") == 1, writes
    rows = _rows(store, "w")
    assert set(rows) == {r["id"] for r in records}
    for i in (200, 899, 900, N - 1):  # first and last changed, first and last unchanged
        assert rows[_record("w", i)["id"]]["created_at"] == "2026-12-01T00:00:00+00:00", i
    assert rows[_record("w", 200)["id"]]["co_occurrence_count"] == 2 + 200 % 7 + 100
    assert rows[_record("w", N)["id"]]["created_at"] == later, "a new pair carries its own"


def test_an_unchanged_rerun_writes_nothing_and_keeps_created_at(counted):
    store, conn = counted
    store.replace_wing("w", [_record("w", i) for i in range(N)], batch_size=BATCH)
    before = _rows(store, "w")
    del conn.statements[:]

    later = "2026-12-28T00:00:00+00:00"
    counts = store.replace_wing("w", [_record("w", i, created_at=later) for i in range(N)])

    assert counts == {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": N}
    assert _writes(conn) == []
    assert _rows(store, "w") == before


def test_a_new_wing_does_no_primary_key_lookups(counted):
    """A pair this wing does not hold goes in as a plain INSERT: no arbiter lookup per row.

    The positive control first shows the instrument counts one scan per keyed lookup.
    """
    store, conn = counted
    store.replace_wing("other", [_record("other", i) for i in range(30)])

    before = _pkey_scans(conn)
    for i in range(25):
        conn.execute("SELECT 1 FROM mempalace_hallways WHERE id = %s", [_record("other", i)["id"]])
    control = _pkey_scans(conn) - before
    assert control >= 25, f"the instrument saw {control} of 25 keyed lookups"

    before = _pkey_scans(conn)
    store.replace_wing("w", [_record("w", i) for i in range(N)], batch_size=BATCH)
    scans = _pkey_scans(conn) - before

    assert scans == 0, f"{scans} primary-key lookups to write {N} new pairs"


@pytest.mark.parametrize("batch_size", [1_000_000, 7_000])
def test_no_statement_carries_more_parameters_than_postgres_takes(counted, batch_size):
    """Whatever batch_size asks for, each statement stays under the 65,535-parameter limit."""
    store, conn = counted
    n = 7_000
    store.replace_wing("w", [_record("w", i) for i in range(n)], batch_size=batch_size)
    store.replace_wing(
        "w", [_record("w", i, co_occurrence_count=99) for i in range(n)], batch_size=batch_size
    )

    writes = _writes(conn)
    assert max(p for _, p in writes) <= PG_MAX_PARAMS, max(p for _, p in writes)
    assert len(writes) <= 2 * math.ceil(n / (PG_MAX_PARAMS // 11)), writes
    assert {r["co_occurrence_count"] for r in _rows(store, "w").values()} == {99}


def test_a_repeated_id_keeps_its_last_record(counted):
    """One row per id holding the record that came last, also across batches."""
    store, _ = counted
    records = [_record("w", i) for i in range(N)]
    records.append(_record("w", 7, co_occurrence_count=99))  # 7 is in the first batch

    counts = store.replace_wing("w", records, batch_size=BATCH)

    assert counts["inserted"] == N
    rows = _rows(store, "w")
    assert len(rows) == N
    assert rows[_record("w", 7)["id"]]["co_occurrence_count"] == 99


def test_an_id_another_wing_holds_is_refused_and_nothing_is_written(counted):
    """The batch keeps main's refusal: the whole call rolls back, the other wing keeps its row."""
    store, _ = counted
    store.replace_wing("w", [_record("w", i) for i in range(5)])
    before = _rows(store, "w")
    shared = _record("w", 1000)["id"]
    store.replace_wing("other", [_record("other", 0, id=shared)])

    with pytest.raises(ValueError, match="another wing"):
        store.replace_wing("w", [_record("w", i) for i in range(N)], batch_size=BATCH)

    assert _rows(store, "w") == before
    assert _rows(store, "other")[shared]["wing"] == "other"


def test_on_a_callers_connection_a_refusal_leaves_its_transaction_usable(counted, pg_db):
    """A plain INSERT that collides would abort the caller's transaction: there the batch upserts."""
    import psycopg

    store, _ = counted
    shared = _record("w", 1000)["id"]
    store.replace_wing("other", [_record("other", 0, id=shared)])

    with psycopg.connect(pg_db) as caller:
        caller.execute("CREATE TEMP TABLE callers_own (x int)")  # the caller's earlier work
        caller.execute("INSERT INTO callers_own VALUES (1)")
        with pytest.raises(ValueError, match="another wing"):
            store.replace_wing("w", [_record("w", i) for i in range(N)], conn=caller)
        assert caller.execute("SELECT x FROM callers_own").fetchone() == (1,), "never rolled back"
        caller.rollback()
    assert _rows(store, "w") == {}


def test_a_statement_failing_in_a_later_batch_leaves_the_wing_as_it_was(counted):
    import psycopg

    store, kept = counted
    (column_type,) = kept.execute(
        "SELECT data_type FROM information_schema.columns"
        " WHERE table_name = %s AND column_name = 'co_occurrence_count'",
        [hs.HALLWAY_TABLE],
    ).fetchone()
    assert column_type == "integer", "2**40 below only overflows a 32-bit column"
    store.replace_wing("w", [_record("w", i) for i in range(N)], batch_size=BATCH)
    before = _rows(store, "w")
    records = [_record("w", i, co_occurrence_count=50) for i in range(N + 100)]
    # past postgres integer: refused in the last upsert batch, after the new pairs' INSERT and two upsert
    # batches have run in the same transaction, so the rollback has written rows to undo (CodeRabbit 5089584850)
    records[N - 1]["co_occurrence_count"] = 2**40
    del kept.statements[:]

    # the overflow itself (SQLSTATE 22003), not any failure: a connection error or a bug that stops
    # replace_wing before it writes would leave the wing as it was too (CodeRabbit 5091345637)
    with pytest.raises(psycopg.errors.NumericValueOutOfRange):
        store.replace_wing("w", records, batch_size=BATCH)

    # the statement log ends with the one the server refused; the writes before it ran in the same
    # transaction, so the rollback below has rows to undo
    inserts = [sql for sql, _ in kept.statements if sql.startswith("INSERT INTO")]
    assert inserts, "the error came from a write the store sent, not from before its first write"
    *sent, refused = inserts
    assert "ON CONFLICT" in refused, "the refused statement is an upsert batch"
    assert [s for s in sent if "ON CONFLICT" not in s], "the new pairs' INSERT ran first"
    assert [s for s in sent if "ON CONFLICT" in s], (
        "an upsert batch was written before the refused one"
    )
    assert _rows(store, "w") == before


class _Drawers:
    """A collection that answers the paged, wing-scoped get the recompute uses."""

    def __init__(self, metadatas):
        self._metadatas = metadatas

    def get(self, where=None, limit=None, offset=0, include=None):
        rows = [m for m in self._metadatas if m.get("wing") == (where or {}).get("wing")]
        return {"metadatas": rows[offset : offset + limit]}


def test_a_mine_recompute_writes_its_wing_a_batch_at_a_time(pg_db, tmp_path, monkeypatch):
    """The caller: ``compute_hallways_for_wing`` at the end of a mine, then again unchanged."""
    import psycopg

    raw = psycopg.connect(pg_db, autocommit=True)
    kept = _KeptConnection(raw)
    monkeypatch.setattr(hs.PostgresHallwayStore, "_connect", lambda self: kept)
    config = SimpleNamespace(
        hallway_backend="postgres",
        postgres_dsn=pg_db,
        hallway_file=str(tmp_path / "hallways.json"),
        hallway_min_count=1,
    )
    hs.PostgresHallwayStore(pg_db).ensure_schema()
    names = [f"Entity{i:02d}" for i in range(50)]  # 1,225 pairs in one drawer
    drawers = _Drawers([{"wing": "w", "room": "general", "entities": ";".join(names)}])
    try:
        created = hallways.compute_hallways_for_wing("w", drawers, min_count=1, config=config)
        assert len(created) == 50 * 49 // 2
        assert sum(1 for w in _writes(kept) if w[0] == "INSERT") == 1  # batch_size 2000
        stamped = {r["id"]: r["created_at"] for r in hs.PostgresHallwayStore(pg_db).list(wing="w")}
        assert len(stamped) == len(created)

        del kept.statements[:]
        hallways.compute_hallways_for_wing("w", drawers, min_count=1, config=config)
        assert _writes(kept) == []
        again = {r["id"]: r["created_at"] for r in hs.PostgresHallwayStore(pg_db).list(wing="w")}
        assert again == stamped
    finally:
        raw.close()


def test_a_gone_row_another_wing_took_before_the_delete_stays_in_that_wing(counted, pg_db):
    """The recompute's DELETE of the ids it read as gone keeps to its own wing, on a real server.

    Between the recompute's read and its DELETE, a second connection commits an ``upsert_many`` that
    moves one of those ids to another wing (no wing lock is taken there, and its upsert moves the wing
    on conflict). Under READ COMMITTED the DELETE sees that committed row; an id-only DELETE removes it.
    """
    store, kept = counted
    store.replace_wing("w", [_record("w", i) for i in range(3)])
    moved = _record("w", 1)["id"]
    other = hs.PostgresHallwayStore(pg_db)  # its own connection, committed on return
    fired = []
    real_cursor = kept.cursor

    class _MoveBeforeDelete:
        def __init__(self, cur):
            self._cur = cur

        def execute(self, sql, params=None):
            if str(sql).lstrip().startswith("DELETE") and not fired:
                fired.append(other.upsert_many([_record("v", 1, id=moved)]))
            return self._cur.execute(sql, params)

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

        def __iter__(self):
            return iter(self._cur)

        def __getattr__(self, name):
            return getattr(self._cur, name)

    object.__setattr__(kept, "cursor", lambda *a, **k: _MoveBeforeDelete(real_cursor(*a, **k)))
    store.replace_wing("w", [_record("w", 0)])

    assert fired == [1], "the move committed before the DELETE ran"
    assert set(_rows(store, "v")) == {moved}, "the row the other wing took stays there"
    assert set(_rows(store, "w")) == {_record("w", 0)["id"]}, "the rest of the gone rows went"
