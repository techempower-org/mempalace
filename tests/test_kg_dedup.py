"""``mempalace kg dedup``: one Drawer vertex per id again, and the unique index back on.

Needs a Postgres with Apache AGE: set TEST_POSTGRES_DSN to a throwaway database. The tests drop and recreate the
``mempalace_kg`` graph there.
"""

from __future__ import annotations

import json
import os
import threading
import time

import pytest

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pgmark = pytest.mark.skipif(POSTGRES_DSN is None, reason="set TEST_POSTGRES_DSN to run AGE tests")

G = "mempalace_kg"


@pytest.fixture
def kg():
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    kg.clear()
    yield kg
    kg._rollback_quietly()
    kg.clear()
    kg.close()


@pytest.fixture
def db():
    import psycopg

    conn = psycopg.connect(POSTGRES_DSN, autocommit=True)
    conn.execute("LOAD 'age'")
    conn.execute('SET search_path = ag_catalog, "$user", public')
    yield conn
    conn.close()


def _cypher(db, body):
    db.execute(f"SELECT * FROM cypher('{G}', $$ {body} $$) AS (v agtype)")


def _vertices(db):
    sql = f'SELECT id::text, (properties::text)::jsonb->>\'id\' FROM "{G}"."Drawer" ORDER BY id'
    return [tuple(r) for r in db.execute(sql).fetchall()]


def _edges(db):
    """(label, start name, end name, count property) of every edge; a dangling end reads None."""
    rows = db.execute(
        f"SELECT x.tableoid::regclass::text, (s.properties::text)::jsonb, (e.properties::text)::jsonb,"
        f" (x.properties::text)::jsonb->>'count' FROM \"{G}\"._ag_label_edge x"
        f' LEFT JOIN "{G}"._ag_label_vertex s ON s.id = x.start_id'
        f' LEFT JOIN "{G}"._ag_label_vertex e ON e.id = x.end_id'
    ).fetchall()

    def name(p):
        return None if p is None else p.get("id") or p.get("name")

    return sorted((r[0].split(".")[-1].strip('"'), name(r[1]), name(r[2]), r[3]) for r in rows)


def _indexed(db):
    sql = "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname = 'drawer_id_unique'"
    return db.execute(sql, (G,)).fetchone()[0] == 1


def _duplicated(db):
    """a twice (the second copy holds one edge of its own and one the first has too), b three times, c once."""
    _cypher(db, "CREATE (r:Room {name: 'room'})")
    for name in "xyz":
        _cypher(db, f"CREATE (:Entity {{name: '{name}'}})")
    for ident, edges in (
        ("a", [("x", 1)]),
        ("b", []),
        ("a", [("x", 1), ("y", 2)]),
        ("b", [("z", 3)]),
        ("c", [("x", 9)]),
        ("b", [("z", 3)]),
    ):
        _cypher(db, f"CREATE (:Drawer {{id: '{ident}'}})")
        newest = f'(SELECT id FROM "{G}"."Drawer" ORDER BY id DESC LIMIT 1)'
        for entity, count in edges:
            _cypher(
                db,
                f"MATCH (d:Drawer {{id: '{ident}'}}), (e:Entity {{name: '{entity}'}})"
                f" CREATE (d)-[:MENTIONS {{count: {count}, fresh: true}}]->(e)",
            )
            # MATCH hits every copy: keep only the edge of the vertex just created
            db.execute(
                f'DELETE FROM "{G}"."MENTIONS" WHERE properties::text LIKE \'%fresh%\''
                f" AND start_id <> {newest}"
            )
            db.execute(
                f'UPDATE "{G}"."MENTIONS" SET properties = \'{{"count": {count}}}\'::agtype'
                " WHERE properties::text LIKE '%fresh%'"
            )
    _cypher(db, "MATCH (r:Room {name: 'room'}), (d:Drawer) CREATE (r)-[:CONTAINS]->(d)")


CLEAN_EDGES = [
    ("CONTAINS", "room", "a", None),
    ("CONTAINS", "room", "b", None),
    ("CONTAINS", "room", "c", None),
    ("MENTIONS", "a", "x", "1"),
    ("MENTIONS", "a", "y", "2"),
    ("MENTIONS", "b", "z", "3"),
    ("MENTIONS", "c", "x", "9"),
]


@pgmark
def test_a_dry_run_counts_and_changes_nothing(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    _duplicated(db)
    before = _vertices(db), _edges(db)
    out = dedup_drawers(POSTGRES_DSN)
    assert out["applied"] is False
    assert (out["ids"], out["vertices"]) == (2, 3)
    # dropped: a-x, b-z once, CONTAINS of the 3 extra copies; moved: a-y, b-z once
    assert (out["edges_moved"], out["edges_dropped"]) == (2, 5)
    assert out["index"] == "missing"
    assert (_vertices(db), _edges(db)) == before
    assert not _indexed(db)


@pgmark
def test_apply_keeps_the_earliest_vertex_and_every_distinct_edge(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    _duplicated(db)
    first = {}
    for gid, ident in _vertices(db):
        first.setdefault(ident, gid)
    plan = dedup_drawers(POSTGRES_DSN)
    out = dedup_drawers(POSTGRES_DSN, apply=True)
    assert {i: g for g, i in _vertices(db)} == first
    assert len(_vertices(db)) == 3
    assert _edges(db) == CLEAN_EDGES
    assert out["index"] == "built" and _indexed(db)
    for key in ("ids", "vertices", "edges_moved", "edges_dropped"):
        assert out[key] == plan[key], key
    again = dedup_drawers(POSTGRES_DSN, apply=True)
    assert (again["vertices"], again["index"]) == (0, "present")
    # a writer that ran from a cached plan may still hang an edge on a removed vertex: the sweep collects it
    assert db.execute(f'SELECT count(*) FROM "{G}".{kg.TOMBSTONES}').fetchone()[0] == 3


@pgmark
def test_parallel_edges_the_kept_vertex_already_had_stay(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    _cypher(db, "CREATE (:Entity {name: 'x'})")
    _cypher(db, "CREATE (:Drawer {id: 'a'})")
    for _ in range(2):
        _cypher(
            db,
            "MATCH (d:Drawer {id: 'a'}), (e:Entity {name: 'x'}) CREATE (d)-[:MENTIONS {count: 1}]->(e)",
        )
    _cypher(db, "CREATE (:Drawer {id: 'a'})")
    dedup_drawers(POSTGRES_DSN, apply=True)
    assert _edges(db) == [("MENTIONS", "a", "x", "1")] * 2


@pgmark
def test_an_edge_that_differs_only_in_its_properties_is_moved_not_dropped(kg, db):
    """Same label and same ends, another count: not the edge the kept vertex has, so both must stay."""
    from mempalace.kg_dedup import dedup_drawers

    _cypher(db, "CREATE (:Entity {name: 'x'})")
    _cypher(db, "CREATE (:Drawer {id: 'a'})-[:MENTIONS {count: 1}]->(:Entity {name: 'y'})")
    for count in (1, 2):
        _cypher(
            db,
            f"CREATE (:Drawer {{id: 'a'}})-[:MENTIONS {{count: {count}}}]->(:Entity {{name: 'tmp'}})",
        )
    x = f'(SELECT id FROM "{G}"."Entity" WHERE properties::text LIKE \'%"x"%\')'
    db.execute(f'UPDATE "{G}"."MENTIONS" SET end_id = {x}')
    out = dedup_drawers(POSTGRES_DSN, apply=True)
    assert (out["edges_moved"], out["edges_dropped"]) == (1, 1)
    assert _edges(db) == [("MENTIONS", "a", "x", "1"), ("MENTIONS", "a", "x", "2")]


@pgmark
def test_copies_with_different_properties_are_left_alone_and_named(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    _cypher(db, "CREATE (:Drawer {id: 'a'})")
    _cypher(db, "CREATE (:Drawer {id: 'a', note: 'only here'})")
    _cypher(db, "CREATE (:Drawer {id: 'b'})")
    _cypher(db, "CREATE (:Drawer {id: 'b'})")
    assert dedup_drawers(POSTGRES_DSN)["conflicts"] == ["a"]
    out = dedup_drawers(POSTGRES_DSN, apply=True)
    assert out["conflicts"] == ["a"]
    assert out["index"] == "blocked" and not _indexed(db)
    assert [i for _, i in _vertices(db)] == ["a", "a", "b"]


@pgmark
def test_vertices_without_an_id_do_not_block_the_index(kg, db):
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    _cypher(db, "CREATE (:Drawer {other: 1})")
    _cypher(db, "CREATE (:Drawer {other: 2})")
    _cypher(db, "CREATE (:Drawer {id: 'a'})")
    KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
    assert _indexed(db)


@pgmark
def test_a_graph_without_duplicates_gets_its_index(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    _cypher(db, "CREATE (:Drawer {id: 'a'})")
    assert dedup_drawers(POSTGRES_DSN)["index"] == "missing"
    assert not _indexed(db)
    assert dedup_drawers(POSTGRES_DSN, apply=True)["index"] == "built"
    assert _indexed(db)


@pgmark
def test_no_graph_is_reported_and_not_created(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    db.execute("SELECT drop_graph(%s, true)", (G,))
    for apply in (False, True):
        assert dedup_drawers(POSTGRES_DSN, apply=apply) == {"state": "no graph"}
    assert db.execute("SELECT count(*) FROM ag_graph WHERE name = %s", (G,)).fetchone()[0] == 0
    db.execute("SELECT create_graph(%s)", (G,))


@pgmark
def test_apply_gives_up_when_a_writer_keeps_the_table_and_changes_nothing(kg, db):
    import psycopg

    from mempalace.kg_dedup import DedupBusy, dedup_drawers

    _duplicated(db)
    before = _vertices(db), _edges(db)
    with psycopg.connect(POSTGRES_DSN) as writer:
        writer.execute(f'LOCK TABLE "{G}"."Drawer" IN ROW EXCLUSIVE MODE')
        start = time.monotonic()
        with pytest.raises(DedupBusy):
            dedup_drawers(POSTGRES_DSN, apply=True, wait_s=1.0)
        assert time.monotonic() - start < 6
        assert dedup_drawers(POSTGRES_DSN)["vertices"] == 3  # a dry run needs no lock
        writer.rollback()
    assert (_vertices(db), _edges(db)) == before


@pgmark
def test_apply_waits_for_a_writer_that_ends(kg, db):
    import psycopg

    from mempalace.kg_dedup import dedup_drawers

    _duplicated(db)
    writer = psycopg.connect(POSTGRES_DSN)
    writer.execute(f'LOCK TABLE "{G}"."Drawer" IN ROW EXCLUSIVE MODE')
    timer = threading.Timer(1.5, writer.rollback)
    timer.start()
    try:
        assert dedup_drawers(POSTGRES_DSN, apply=True, wait_s=30)["index"] == "built"
    finally:
        timer.join()
        writer.close()


# ── The write side: no new duplicate while the index is missing ──────────


class _Writer(threading.Thread):
    """A second writer. ``done`` waits for its end and raises what stopped it: a join alone hides that."""

    def __init__(self, call, *args, **kwargs):
        super().__init__(daemon=True)
        self._call, self._error = lambda: call(*args, **kwargs), None
        self.start()

    def run(self):
        try:
            self._call()
        except BaseException as e:
            self._error = e

    def done(self):
        self.join(10)
        assert not self.is_alive()
        if self._error is not None:
            raise self._error


@pgmark
@pytest.mark.parametrize("write", ["replace_mentions", "add_mention", "merge_drawer"])
def test_two_writers_of_one_id_make_one_vertex_without_the_index(kg, db, write):
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    def run(target, commit):
        if write == "replace_mentions":
            target.replace_mentions("d1", [("x", "concept", 1)], commit=commit)
        elif write == "add_mention":
            target.add_mention("d1", "x", commit=commit)
        else:
            target.merge_drawer("d1", commit=commit)

    run(kg, True)  # creates the labels
    db.execute(f'DELETE FROM "{G}"._ag_label_edge')
    db.execute(f'DELETE FROM "{G}"."Drawer"')
    other = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    db.execute(f'DROP INDEX IF EXISTS "{G}".drawer_id_unique')
    other._drawer_index_ready = False
    try:
        run(kg, False)
        t = _Writer(run, other, True)
        t.join(1.0)
        kg.commit()
        t.done()
        assert [i for _, i in _vertices(db)] == ["d1"]
    finally:
        other.close()


@pgmark
def test_writers_of_different_ids_do_not_wait_for_each_other(kg, db):
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg.merge_drawer("seed")
    other = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    db.execute(f'DROP INDEX IF EXISTS "{G}".drawer_id_unique')
    other._drawer_index_ready = False
    try:
        kg.merge_drawer("d1", commit=False)
        t = _Writer(other.merge_drawer, "d2")
        t.join(5)
        waited = t.is_alive()
        kg.commit()
        t.done()
        assert not waited
        assert sorted(i for _, i in _vertices(db)) == ["d1", "d2", "seed"]
    finally:
        other.close()


@pgmark
def test_no_id_lock_is_taken_once_the_index_is_there(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    locks = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = %s"
    kg.merge_drawer("d1", commit=False)
    pid = kg._conn.info.backend_pid
    assert db.execute(locks, (pid,)).fetchone()[0] == 1
    kg.commit()
    dedup_drawers(POSTGRES_DSN, apply=True)
    kg.merge_drawer("d2", commit=False)
    assert db.execute(locks, (pid,)).fetchone()[0] == 0
    kg.commit()


@pgmark
def test_the_index_is_looked_up_once_per_connection_not_per_write(kg, db):
    from mempalace.kg_dedup import dedup_drawers

    kg.merge_drawer("d0")  # a fresh graph has no Drawer table to index yet
    assert dedup_drawers(POSTGRES_DSN, apply=True)["index"] == "built"
    kg.merge_drawer("d1")  # this look finds the index

    class _NoStatement:
        def execute(self, *_a):
            raise AssertionError("the index was looked up again")

    kg._lock_drawer_id(_NoStatement(), "d2")


class _DropsOnce:
    """The connections of one KG instance. The first dies at ``dies_at``: after the lock, or during the MERGE."""

    def __init__(self, psycopg, dies_at):
        self.error, self.dies_at = psycopg.OperationalError, dies_at
        self.made = []

    def connect(self, _dsn):
        conn = _DropsOnceConn(self, last=bool(self.made))
        self.made.append(conn)
        return conn


class _DropsOnceConn:
    closed = 0

    def __init__(self, pool, last):
        self.pool, self.last, self.ran, self.commits = pool, last, [], 0

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        if self.closed:
            raise self.pool.error("the connection is closed")
        what = (
            "lock"
            if "pg_advisory_xact_lock" in sql
            else "merge"
            if "MERGE (d:Drawer" in sql
            else None
        )
        if what == "merge" and self.pool.dies_at == "merge" and not self.last:
            self.closed = 1
            raise self.pool.error("server closed the connection unexpectedly")
        if what:
            self.ran.append(what)
        if what == "lock" and self.pool.dies_at == "lock" and not self.last:
            self.closed = 1

    def fetchone(self):
        return (False, "")

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = 1


@pytest.mark.parametrize("dies_at", ["lock", "merge"])
@pytest.mark.parametrize("write", ["merge_drawer", "add_mention"])
def test_a_reconnect_between_the_lock_and_the_merge_takes_the_lock_again(
    monkeypatch, write, dies_at
):
    """The lock belongs to a transaction, so it is gone with the connection. The MERGE must not run without it."""
    psycopg = pytest.importorskip("psycopg")
    from mempalace import knowledge_graph_age as kga

    pool = _DropsOnce(psycopg, dies_at)
    monkeypatch.setattr(psycopg, "connect", pool.connect)
    kg = kga.KnowledgeGraphAGE.__new__(kga.KnowledgeGraphAGE)
    kg._dsn, kg._lock = "unused", threading.RLock()
    kg._connect()
    if write == "merge_drawer":
        kg.merge_drawer("d1")
    else:
        kg.add_mention("d1", "x")
    first, second = pool.made
    assert first.ran == ["lock"] and first.commits == 0
    assert second.ran == ["lock", "merge"] and second.commits == 1


def test_every_writer_of_a_drawer_vertex_takes_the_id_lock():
    """A MERGE or CREATE of a Drawer outside the KG class would skip the id lock and could duplicate."""
    import re
    from pathlib import Path

    import mempalace

    root = Path(mempalace.__file__).parent
    found = {
        p.relative_to(root).as_posix(): len(hits)
        for p in root.rglob("*.py")
        if (hits := re.findall(r"(?:MERGE|CREATE) \(\w*:Drawer \{id: \$", p.read_text("utf-8")))
    }
    # merge_drawer and add_mention: both pass lock_drawer (the two-writer test above)
    assert found == {"knowledge_graph_age.py": 2}


def test_the_batch_writethrough_takes_its_ids_in_order():
    """Two batches that lock the same ids in opposite orders would deadlock."""
    from mempalace.kg_writethrough import make_age_batch_writethrough

    class _KG:
        def __init__(self):
            self.ids = []

        def replace_mentions(self, drawer_id, mentions, **_k):
            self.ids.append(drawer_id)

        def commit(self):
            self.ids.append("commit")

    kg = _KG()
    hook = make_age_batch_writethrough(kg, lambda _doc: [])
    hook([{"drawer_id": i, "document": "t", "metadata": {}} for i in ("b", "c", "a")])
    assert kg.ids == ["a", "b", "c", "commit"]


# ── Setup that keeps finding the table busy says so ───────────────────────


@pgmark
def test_the_third_busy_setup_in_a_row_warns_and_a_built_index_resets_the_count(kg, db, caplog):
    import psycopg

    from mempalace.kg_dedup import dedup_drawers
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    def setup():
        caplog.clear()
        with caplog.at_level("INFO", logger="mempalace.knowledge_graph_age"):
            KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
        return [
            (r.levelname, r.getMessage())
            for r in caplog.records
            if "unique index" in r.getMessage()
        ]

    def busy(times):
        db.execute(f'DROP INDEX IF EXISTS "{G}".drawer_id_unique')
        with psycopg.connect(POSTGRES_DSN) as writer:
            writer.execute(f'LOCK TABLE "{G}"."Drawer" IN ROW EXCLUSIVE MODE')
            got = [setup() for _ in range(times)]
            writer.rollback()
        return got

    kg.merge_drawer("d1")
    first, second, third = busy(3)
    assert [first[0][0], second[0][0], third[0][0]] == ["INFO", "INFO", "WARNING"]
    assert "3 KG setups" in third[0][1] and "mempalace kg dedup" in third[0][1]
    assert setup() == [] and _indexed(db)
    assert busy(1)[0][0][0] == "INFO"
    busy(1)
    assert dedup_drawers(POSTGRES_DSN, apply=True)["index"] == "built"
    assert busy(1)[0][0][0] == "INFO"  # the command that built it resets the count too


# ── The command ───────────────────────────────────────────────────────────


def _run(monkeypatch, capsys, *argv, dsn=POSTGRES_DSN):
    import sys

    from mempalace import cli

    if dsn is None:
        monkeypatch.delenv("MEMPALACE_POSTGRES_DSN", raising=False)
        monkeypatch.delenv("MEMPALACE_PG_DSN", raising=False)
    else:
        monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    monkeypatch.setattr(sys, "argv", ["mempalace", "kg", "dedup", *argv])
    code = 0
    try:
        cli.main()
    except SystemExit as e:
        code = e.code or 0
    return code, capsys.readouterr()


def test_the_command_without_a_postgres_dsn_exits_2(monkeypatch, capsys):
    code, out = _run(monkeypatch, capsys, dsn=None)
    assert code == 2
    assert "MEMPALACE_POSTGRES_DSN" in out.err


@pgmark
def test_the_command_is_a_dry_run_until_yes(kg, db, monkeypatch, capsys):
    _duplicated(db)
    code, out = _run(monkeypatch, capsys)
    assert code == 0 and "--yes" in out.out and "3 extra" in out.out
    assert len(_vertices(db)) == 6
    code, out = _run(monkeypatch, capsys, "--yes", "--json")
    data = json.loads(out.out)
    assert code == 0 and data["applied"] is True and data["index"] == "built"
    assert len(_vertices(db)) == 3


@pgmark
def test_the_command_exits_1_when_conflicts_keep_the_index_off(kg, db, monkeypatch, capsys):
    _cypher(db, "CREATE (:Drawer {id: 'a'})")
    _cypher(db, "CREATE (:Drawer {id: 'a', note: 'x'})")
    code, out = _run(monkeypatch, capsys, "--yes")
    assert code == 1 and "a" in out.out


@pgmark
def test_the_command_exits_3_when_the_table_stays_busy(kg, db, monkeypatch, capsys):
    import psycopg

    _duplicated(db)
    with psycopg.connect(POSTGRES_DSN) as writer:
        writer.execute(f'LOCK TABLE "{G}"."Drawer" IN ROW EXCLUSIVE MODE')
        code, out = _run(monkeypatch, capsys, "--yes", "--wait", "1")
        writer.rollback()
    assert code == 3 and "busy" in out.err
