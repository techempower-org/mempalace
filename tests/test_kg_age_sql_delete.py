"""Drawer deletes in the AGE graph run as plain SQL, never as a Cypher DELETE.

AGE PG16 1.6.0 (production and CI) can open a table by a garbage label name
inside a Cypher ``DELETE`` / ``DETACH DELETE``: ``check_for_connected_edges``
reads edge-label names through pointers into heap tuples it holds no pin on
(apache/age#2588; fixed on master by PR #2351, not on the PG16 branch). The
orphan sweep's batched ``DETACH DELETE`` died on it on 2026-11-16 with
``UndefinedTable: relation "mempalace_kg.<garbage>" does not exist`` and has
been paused since. These tests need no Postgres; the AGE integration tests in
``test_knowledge_graph_age.py`` run the same paths against a real graph.
"""

from __future__ import annotations

import re
import threading

import pytest


class _RecCursor:
    def __init__(self, log, regclass, rowcount):
        self._log = log
        self._regclass = regclass
        self._rowcount = rowcount
        self.rowcount = -1
        self._last = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self._log.append(("execute", sql, params))
        self._last = sql
        self.rowcount = self._rowcount if _is_delete(sql) else -1

    def fetchone(self):
        if self._last and "to_regclass" in self._last:
            return (self._regclass,)
        if self._last and "current_setting('lock_timeout')" in self._last:
            return ("7s", "5000ms")
        return None

    def fetchall(self):
        return []


class _RecConn:
    def __init__(self, regclass='mempalace_kg."Drawer"', rowcount=2):
        self.log: list = []
        self.closed = False
        self._regclass = regclass
        self._rowcount = rowcount

    def cursor(self):
        return _RecCursor(self.log, self._regclass, self._rowcount)

    def commit(self):
        self.log.append(("commit", None, None))

    def rollback(self):
        self.log.append(("rollback", None, None))


def _is_delete(sql):
    return "DELETE FROM" in sql.upper()


def _kg(conn):
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE.__new__(KnowledgeGraphAGE)
    kg._conn = conn
    kg._lock = threading.RLock()
    kg._age_loaded = True
    kg._with_conn_retry = lambda fn: (
        fn()
    )  # the real one imports psycopg, absent from the plain CI job
    return kg


def _statements(conn):
    return [sql for kind, sql, _ in conn.log if kind == "execute"]


_CYPHER_DELETE = re.compile(r"cypher\s*\(.*\bDELETE\b", re.IGNORECASE | re.DOTALL)


@pytest.mark.parametrize("call", ["delete_drawers", "delete_drawer"])
def test_drawer_delete_runs_no_cypher_delete(call):
    conn = _RecConn()
    kg = _kg(conn)
    if call == "delete_drawers":
        kg.delete_drawers(["d1", "d2"])
    else:
        kg.delete_drawer("d1")
    stmts = _statements(conn)
    assert stmts, "no SQL ran"
    assert not [s for s in stmts if _CYPHER_DELETE.search(s)], stmts


def test_edges_and_vertices_go_in_one_statement_after_the_edge_lock():
    """One statement, one snapshot: the doomed set is chosen once and both deletes use it. The edge lock
    comes first, under a bounded lock_timeout that is reset before the delete."""
    conn = _RecConn()
    kg = _kg(conn)
    kg.delete_drawers(["d1", "d2"])
    stmts = _statements(conn)
    deletes = [i for i, s in enumerate(stmts) if _is_delete(s)]
    assert len(deletes) == 1, stmts
    sql = stmts[deletes[0]]
    # Every edge label inherits _ag_label_edge, so one DELETE on the parent reaches all of them.
    assert 'DELETE FROM "mempalace_kg"._ag_label_edge' in sql
    assert 'DELETE FROM "mempalace_kg"."Drawer"' in sql
    assert "start_id" in sql and "end_id" in sql
    assert sql.lstrip().upper().startswith("WITH V AS MATERIALIZED")
    i_lock = next(i for i, s in enumerate(stmts) if s.upper().startswith("LOCK TABLE"))
    assert '"mempalace_kg"._ag_label_edge IN SHARE ROW EXCLUSIVE MODE' in stmts[i_lock]
    assert "set_config('lock_timeout', %s, true)" in stmts[i_lock - 1]
    assert "set_config('lock_timeout', %s, true)" in stmts[i_lock + 1]
    params = [p for k, _, p in conn.log if k == "execute"]
    assert params[i_lock - 1] == ("5000ms",)
    assert params[i_lock + 1] == ("7s",)  # the caller's own lock_timeout, restored for the delete
    assert i_lock < deletes[0]
    commits = [i for i, (k, _, _) in enumerate(conn.log) if k == "commit"]
    assert commits == [len(conn.log) - 1], conn.log  # one commit, after the delete


def test_ids_are_passed_as_parameters_never_inlined():
    conn = _RecConn()
    kg = _kg(conn)
    kg.delete_drawers(["d1", "o'brien"])
    deletes = [
        (sql, params) for kind, sql, params in conn.log if kind == "execute" and _is_delete(sql)
    ]
    assert deletes
    for sql, params in deletes:
        assert "o'brien" not in sql
        assert params and any(isinstance(p, list) and "o'brien" in p for p in params)


def test_returns_the_vertex_rowcount():
    conn = _RecConn(rowcount=3)
    assert _kg(conn).delete_drawers(["a", "b", "c"]) == 3


def test_commit_false_leaves_the_transaction_open():
    conn = _RecConn()
    _kg(conn).delete_drawers(["d1"], commit=False)
    assert not [k for k, _, _ in conn.log if k == "commit"]


def test_no_drawer_label_table_means_nothing_to_delete():
    conn = _RecConn(regclass=None)
    assert _kg(conn).delete_drawers(["d1"]) == 0
    assert not [s for s in _statements(conn) if _is_delete(s)]
    # the probe opened a transaction; it is committed, not left idle (#574)
    assert conn.log[-1][0] == "commit"


def test_empty_list_touches_nothing():
    conn = _RecConn()
    assert _kg(conn).delete_drawers([]) == 0
    assert conn.log == []


def test_a_fresh_session_loads_age_before_the_deletes():
    """After a reconnect the session has no AGE search_path; the graphid operators live in ag_catalog."""
    conn = _RecConn()
    kg = _kg(conn)
    kg._age_loaded = False
    kg.delete_drawers(["d1"])
    stmts = _statements(conn)
    i_path = next(i for i, s in enumerate(stmts) if "search_path" in s)
    i_del = next(i for i, s in enumerate(stmts) if _is_delete(s))
    assert stmts[0] == "LOAD 'age'" and i_path < i_del
    kg.delete_drawers(["d2"])  # once per session
    assert sum("search_path" in s for s in _statements(conn)) == 1


def test_a_rollback_forgets_the_age_preamble():
    """SET is transactional: a rolled-back transaction undoes the search_path set inside it."""
    conn = _RecConn()
    kg = _kg(conn)
    kg._rollback_quietly()
    assert kg._age_loaded is False


def test_collection_retires_nothing_when_this_role_cannot_see_other_sessions():
    """Retirement waits for every older open transaction, read from pg_stat_activity; a role that cannot read
    other sessions there would see none and retire too early, so it retires nothing."""

    class _Cur(_RecCursor):
        def fetchone(self):
            if self._last and "to_regclass" in self._last:
                return ('"mempalace_kg".mempalace_vertex_tombstones',)
            if self._last and "pg_read_all_stats" in self._last:
                return (False,)
            raise AssertionError(f"unexpected fetch after {self._last!r}")

    class _Conn(_RecConn):
        def cursor(self):
            return _Cur(self.log, None, 0)

    conn = _Conn()
    out = _kg(conn).collect_dangling_edges()
    assert out == {"skipped": "cannot read other sessions in pg_stat_activity"}
    assert not [s for s in _statements(conn) if "UPDATE" in s or "DELETE" in s]
    assert conn.log[-1][0] == "commit"
