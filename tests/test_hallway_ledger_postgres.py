"""Incremental hallways on a real postgres: the drain equals the full recompute.

Design: ``docs/designs/incremental-hallways.md``. Writes go through a real
``PostgresCollection``; the expected hallways come from the unchanged full
recompute, ``compute_hallways_for_wing``, writing to a JSON file of its own,
so the check shares no code with the ledger's bookkeeping.

Each test gets its own database on the server named by TEST_POSTGRES_DSN,
dropped afterwards. Without that variable the tests skip.
"""

from __future__ import annotations

import os
import secrets
from types import SimpleNamespace

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from mempalace import hallway_ledger as L  # noqa: E402
from mempalace import hallways  # noqa: E402

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_DSN"),
    reason="TEST_POSTGRES_DSN not set; needs a throwaway postgres",
)

# Spellings chosen so a change moves the wing's spelling map: a deeper path
# takes over as canonical, a second directory makes a bare name ambiguous,
# a diff pair resolves, and unequal extensions stay apart.
SPELLINGS = [
    "main.zig",
    "src/main.zig",
    "app/src/main.zig",
    "a/x.py",
    "b/x.py",
    "x.py",
    "parser.c",
    "parser.h",
    "parser",
    "src/models/user.py",
    "tests/models/user.py",
    "user.py",
    "Aya",
    "Lumi",
    "Kiyo",
    "ChatStore",
    "ChatStore.swift",
]
# Spellings whose map never moves: one name per file.
STABLE = ["Aya", "Lumi", "Kiyo", "Orin", "Vale", "Tamsin"]
ROOMS = ["general", "design", ""]
WINGS = ["w", "v"]


@pytest.fixture
def pg_db():
    import psycopg
    from psycopg.conninfo import make_conninfo

    dsn = os.environ["TEST_POSTGRES_DSN"]
    name = "hallway_ledger_" + secrets.token_hex(4)
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    db = make_conninfo(dsn, dbname=name)
    with psycopg.connect(db, autocommit=True) as c:
        c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        c.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    try:
        yield db
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


class Palace:
    """A drawer collection with the ledger installed, and both ways to compute hallways."""

    def __init__(self, db, tmp_path, min_count=2):
        from mempalace.backends.postgres import PostgresCollection

        self.db = db
        self.table = "drawers_" + secrets.token_hex(3)
        self.col = PostgresCollection(db, table_name=self.table)
        self.col._open(create=True)
        self.conn = L.connect(db)
        L.install(self.conn, self.table)
        self.min_count = min_count
        self.tmp = tmp_path / self.table
        self.tmp.mkdir()
        self.modes: list = []

    def config(self, **over):
        base = dict(
            hallway_incremental=True,
            hallway_backend="postgres",
            postgres_dsn=self.db,
            hallway_file=str(self.tmp / "hallways.lock"),
            hallway_min_count=self.min_count,
        )
        base.update(over)
        return SimpleNamespace(**base)

    def put(self, drawer_id, wing, room, entities, sentinel=False):
        meta = {"wing": wing, "room": room, "entities": ";".join(entities)}
        if sentinel:
            meta["is_sentinel"] = True
        self.col.upsert(
            ids=[drawer_id],
            documents=[f"drawer {drawer_id}"],
            embeddings=[[0.0] * 384],
            metadatas=[meta],
        )

    def put_many(self, rows):
        self.col.upsert(
            ids=[r[0] for r in rows],
            documents=[f"drawer {r[0]}" for r in rows],
            embeddings=[[0.0] * 384 for _ in rows],
            metadatas=[{"wing": r[1], "room": r[2], "entities": ";".join(r[3])} for r in rows],
        )

    def delete(self, drawer_id):
        self.col.delete(ids=[drawer_id])

    def refresh(self, wing):
        result = hallways.refresh_hallways_for_wing(wing, col=self.col, config=self.config())
        self.modes.append(result)
        return result

    def stored(self, wing):
        rows = self.conn.execute(
            "SELECT entity_a, entity_b, co_occurrence_count, rooms FROM mempalace_hallways "
            "WHERE wing = %s",
            [wing],
        ).fetchall()
        return {(a, b): (n, sorted(r)) for a, b, n, r in rows}

    def expected(self, wing):
        """The full recompute, into a JSON file of its own."""
        path = self.tmp / f"expected-{secrets.token_hex(3)}.json"
        config = SimpleNamespace(
            hallway_backend="json", hallway_file=str(path), hallway_min_count=self.min_count
        )
        created = hallways.compute_hallways_for_wing(
            wing, col=self.col, min_count=self.min_count, config=config
        )
        return {
            (r["entity_a"], r["entity_b"]): (r["co_occurrence_count"], sorted(r["rooms"]))
            for r in created
        }

    def close(self):
        self.conn.close()


@pytest.fixture
def palace(pg_db, tmp_path):
    p = Palace(pg_db, tmp_path)
    try:
        yield p
    finally:
        p.close()


def _table_reads(palace):
    """Rows read from the drawer table so far, by every backend.

    The collection keeps one connection open, and an open backend flushes
    its read counts only now and then; closing it flushes them now.
    """
    palace.col._drop_conn()
    conn, table = palace.conn, palace.table
    conn.execute("SELECT pg_stat_clear_snapshot()")
    row = conn.execute(
        "SELECT coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) "
        "FROM pg_stat_user_tables WHERE relname = %s",
        [table],
    ).fetchone()
    return int(row[0])


# ---------------------------------------------------------------------------
# Exactness: random histories, compared with the full recompute after each step
# ---------------------------------------------------------------------------

_entities = st.lists(st.sampled_from(SPELLINGS), min_size=0, max_size=4, unique=True)
_op = st.one_of(
    st.tuples(
        st.just("put"),
        st.integers(0, 7),
        st.sampled_from(WINGS),
        st.sampled_from(ROOMS),
        _entities,
    ),
    st.tuples(st.just("sentinel"), st.integers(0, 7), st.sampled_from(WINGS), _entities),
    st.tuples(st.just("delete"), st.integers(0, 7)),
)
_steps = st.lists(st.lists(_op, min_size=1, max_size=5), min_size=1, max_size=6)


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(steps=_steps, min_count=st.integers(1, 3))
def test_every_refresh_equals_the_full_recompute(pg_db, tmp_path, steps, min_count):
    palace = Palace(pg_db, tmp_path, min_count=min_count)
    try:
        for step in steps:
            for op in step:
                if op[0] == "put":
                    palace.put(f"d{op[1]}", op[2], op[3], op[4])
                elif op[0] == "sentinel":
                    palace.put(f"d{op[1]}", op[2], "general", op[3], sentinel=True)
                else:
                    palace.delete(f"d{op[1]}")
            for wing in WINGS:
                result = palace.refresh(wing)
                assert result["mode"] in ("incremental", "rebuild"), result
                assert palace.stored(wing) == palace.expected(wing), (wing, result)
    finally:
        palace.close()


# ---------------------------------------------------------------------------
# The modes, one at a time
# ---------------------------------------------------------------------------


def test_the_first_refresh_seeds_then_a_change_drains(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.put("d2", "w", "design", ["Aya", "Lumi", "Kiyo"])

    assert palace.refresh("w")["reason"] == "seed"
    palace.put("d3", "w", "general", ["Lumi", "Kiyo"])
    result = palace.refresh("w")

    assert (result["mode"], result["deltas"]) == ("incremental", 1)
    assert palace.stored("w") == palace.expected("w")
    assert palace.stored("w")[("Kiyo", "Lumi")] == (2, ["design", "general"])
    assert palace.refresh("w")["reason"] == "no changes"


def test_a_delete_and_a_changed_drawer_subtract_their_pairs(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.put("d2", "w", "design", ["Aya", "Lumi"])
    palace.put("d3", "w", "design", ["Aya", "Kiyo"])
    palace.put("d4", "w", "design", ["Aya", "Kiyo"])
    palace.refresh("w")
    assert set(palace.stored("w")) == {("Aya", "Lumi"), ("Aya", "Kiyo")}

    palace.delete("d1")  # Aya↔Lumi falls below min_count
    palace.put("d3", "w", "general", ["Aya", "Kiyo"])  # same pair, another room
    result = palace.refresh("w")

    assert result["mode"] == "incremental"
    assert palace.stored("w") == {("Aya", "Kiyo"): (2, ["design", "general"])}
    assert palace.stored("w") == palace.expected("w")


def test_a_room_every_drawer_of_a_pair_leaves_drops_out_of_its_rooms(palace):
    palace.put("d1", "w", "design", ["Aya", "Kiyo"])
    palace.put("d2", "w", "design", ["Aya", "Kiyo"])
    palace.put("d3", "w", "general", ["Aya", "Kiyo"])
    palace.refresh("w")
    assert palace.stored("w") == {("Aya", "Kiyo"): (3, ["design", "general"])}

    palace.put("d1", "w", "general", ["Aya", "Kiyo"])  # the pair stays, design empties
    palace.delete("d2")
    result = palace.refresh("w")

    assert result["mode"] == "incremental"
    assert palace.stored("w") == {("Aya", "Kiyo"): (2, ["general"])}
    assert palace.stored("w") == palace.expected("w")


def test_a_drawer_moved_to_another_wing_leaves_one_and_joins_the_other(palace):
    for i in range(2):
        palace.put(f"d{i}", "w", "general", ["Aya", "Lumi"])
    palace.put("x", "v", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    palace.refresh("v")

    palace.put("d1", "v", "general", ["Aya", "Lumi"])
    assert palace.refresh("w")["mode"] == "incremental"
    assert palace.refresh("v")["mode"] == "incremental"

    assert palace.stored("w") == {} == palace.expected("w")
    assert palace.stored("v") == {("Aya", "Lumi"): (2, ["general"])} == palace.expected("v")


def test_a_spelling_that_moves_the_map_rebuilds_the_wing(palace):
    palace.put("d1", "w", "general", ["src/main.zig", "Aya"])
    palace.put("d2", "w", "general", ["main.zig", "Aya"])
    palace.refresh("w")
    assert ("Aya", "src/main.zig") in palace.stored("w")

    # A deeper path now names the same file: it becomes the canonical spelling.
    palace.put("d3", "w", "general", ["app/src/main.zig", "Lumi"])
    result = palace.refresh("w")

    assert (result["mode"], result["reason"]) == ("rebuild", "spelling map changed")
    assert palace.stored("w") == palace.expected("w")
    assert ("Aya", "app/src/main.zig") in palace.stored("w")


def test_a_new_min_count_rebuilds(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    assert palace.stored("w") == {}

    palace.min_count = 1
    result = palace.refresh("w")

    assert result["reason"] == "min_count changed"
    assert palace.stored("w") == palace.expected("w") == {("Aya", "Lumi"): (1, ["general"])}


def test_dynamics_and_created_at_survive_a_drain(palace):
    for i in range(2):
        palace.put(f"d{i}", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    palace.conn.execute(
        "UPDATE mempalace_hallways SET dynamics = dynamics || '{\"access_count\": 7}'::jsonb, "
        "created_at = '2026-01-01T00:00:00+00:00' WHERE wing = 'w'"
    )

    palace.put("d9", "w", "design", ["Aya", "Lumi"])
    palace.refresh("w")

    dyn, created, count = palace.conn.execute(
        "SELECT dynamics, created_at, co_occurrence_count FROM mempalace_hallways WHERE wing='w'"
    ).fetchone()
    assert (dyn["access_count"], created, count) == (7, "2026-01-01T00:00:00+00:00", 3)


def test_verify_reports_drift_and_repairs_it(palace):
    for i in range(3):
        palace.put(f"d{i}", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    clean = L.verify_wing(palace.conn, palace.table, "w", palace.min_count)
    assert all(v == 0 for v in clean["drift"].values()), clean

    # A change the triggers could not see: written while they were off.
    L.uninstall(palace.conn, palace.table)
    palace.put("d9", "w", "general", ["Aya", "Lumi"])
    L.install(palace.conn, palace.table)
    palace.conn.execute(
        "INSERT INTO mempalace_hallway_ledger_wings (wing, drawer_table, min_count, seeded_at) "
        "VALUES ('w', %s, %s, 'x')",
        [palace.table, palace.min_count],
    )
    drifted = L.verify_wing(palace.conn, palace.table, "w", palace.min_count)

    assert drifted["drift"]["count_mismatch"] == 1
    assert drifted["drift"]["hallway_rows_differ"] == 1
    assert palace.stored("w") == palace.expected("w") == {("Aya", "Lumi"): (4, ["general"])}


def test_uninstall_forgets_the_seed_so_a_reinstall_reseeds(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    L.uninstall(palace.conn, palace.table)
    palace.put("d2", "w", "general", ["Aya", "Lumi"])

    assert palace.refresh("w")["mode"] == "full"  # not installed: the full recompute
    L.install(palace.conn, palace.table)
    assert palace.refresh("w")["reason"] == "seed"
    assert palace.stored("w") == palace.expected("w")


def test_with_the_flag_off_nothing_changes(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.put("d2", "w", "general", ["Aya", "Lumi"])
    result = hallways.refresh_hallways_for_wing(
        "w", col=palace.col, config=palace.config(hallway_incremental=False)
    )
    assert (result["mode"], result["reason"], result["hallways"]) == (
        "full",
        "incremental off",
        1,
    )


def test_a_rolled_back_write_leaves_no_delta(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    import psycopg

    with psycopg.connect(palace.db) as c:
        c.execute(
            f'UPDATE "{palace.table}" SET metadata = jsonb_set(metadata, '
            "'{entities}', '\"Aya;Kiyo\"') WHERE id = 'd1'"
        )
        c.rollback()
    delta = f"{palace.table}{L.DELTA_SUFFIX}"
    assert palace.conn.execute(f'SELECT count(*) FROM "{delta}"').fetchone()[0] == 0


def test_an_update_that_changes_no_tracked_field_records_nothing(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    palace.conn.execute(
        f'UPDATE "{palace.table}" SET document = %s, '
        "metadata = metadata || '{\"filed_at\": \"2026-12-28\"}'::jsonb WHERE id = 'd1'",
        ["changed text, same entities"],
    )
    delta = f"{palace.table}{L.DELTA_SUFFIX}"
    assert palace.conn.execute(f'SELECT count(*) FROM "{delta}"').fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Cost: a drain reads no drawer row
# ---------------------------------------------------------------------------


def test_a_drain_reads_no_drawer_row(palace):
    """k new drawers in a seeded wing of N: 0 rows read from the drawer table.

    The positive control shows the counter sees the full recompute's read of
    the same wing.
    """
    n = 3000
    palace.put_many(
        [
            (f"d{i}", "w", "general", [STABLE[i % 6], STABLE[(i + 1) % 6], STABLE[(i + 3) % 6]])
            for i in range(n)
        ]
    )
    assert palace.refresh("w")["reason"] == "seed"

    before = _table_reads(palace)
    palace.expected("w")
    control = _table_reads(palace) - before
    assert control >= n, f"the counter saw {control} rows of the full recompute's {n}"

    palace.put_many([(f"new{i}", "w", "design", ["Aya", "Orin"]) for i in range(5)])
    before = _table_reads(palace)
    result = palace.refresh("w")
    reads = _table_reads(palace) - before

    assert (result["mode"], result["deltas"]) == ("incremental", 5)
    assert reads == 0, f"the drain read {reads} drawer rows"
    assert palace.stored("w") == palace.expected("w")


def test_install_is_idempotent_and_drops_nothing(palace):
    palace.put("d1", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    L.install(palace.conn, palace.table)
    L.install(palace.conn, palace.table)
    assert L.is_installed(palace.conn, palace.table)
    assert palace.stored("w") == palace.expected("w")
    assert (
        palace.conn.execute(
            "SELECT count(*) FROM mempalace_hallway_ledger_wings WHERE wing = 'w'"
        ).fetchone()[0]
        == 1
    )


def test_a_write_committing_during_a_rebuild_keeps_its_delta_for_the_next_drain(palace):
    """The rebuild deletes only the deltas its snapshot sees."""
    import psycopg

    for i in range(2):
        palace.put(f"d{i}", "w", "general", ["Aya", "Lumi"])
    palace.refresh("w")
    writer = psycopg.connect(palace.db)  # a transaction left open across the rebuild
    writer.execute(
        f'UPDATE "{palace.table}" SET metadata = jsonb_set(metadata, '
        "'{entities}', '\"Aya;Kiyo\"') WHERE id = 'd0'"
    )
    try:
        L.rebuild_wing(palace.conn, palace.table, "w", palace.min_count)
    finally:
        writer.commit()
        writer.close()

    result = palace.refresh("w")

    assert (result["mode"], result["deltas"]) == ("incremental", 2)
    assert palace.stored("w") == palace.expected("w") == {}
