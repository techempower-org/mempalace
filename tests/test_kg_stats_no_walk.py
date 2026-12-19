"""`KnowledgeGraphAGE.stats()` never walks the graph in a request path (#513).

Incident behind it: the agtype ``->>`` count in ``_stats_fast`` failed, so
each ``stats()`` fell through to a full ``MATCH ()-[r:RELATION]`` walk
(10-20 s on ~1.6M edges) under the instance lock, re-issued for hours after
the callers had timed out. On AGE 1.6 that read fails on every call: an
untyped key literal resolves to ``agtype ->> agtype``. The key is now typed
``text``, with a ``jsonb`` second try. Now a failed field is ``None`` with a
``reason``, the walk only runs behind ``stats(allow_slow=True)``, and the MCP
server's cached KG connection carries a ``statement_timeout``.

No Postgres here: a fake driver and connection record every statement, and the
assertion is on the statement text itself. The live-AGE checks are in
tests/test_knowledge_graph_age.py (they need TEST_POSTGRES_DSN).
"""

import threading
import types

import pytest

from mempalace import knowledge_graph_age as kga
from mempalace.knowledge_graph_age import KnowledgeGraphAGE

WALK = "MATCH ()-[r:RELATION]"


class FakeError(Exception):
    pass


class FakeQueryCanceled(FakeError):
    sqlstate = "57014"


class FakeUndefinedFunction(FakeError):
    sqlstate = "42883"


class FakeOperationalError(FakeError):
    pass


class FakeInterfaceError(FakeError):
    pass


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._next = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        conn = self.conn
        conn.log.append(sql)
        if conn.dead:
            raise FakeOperationalError("server closed the connection unexpectedly")
        if "to_regclass" in sql:
            self._next = [conn.labels]
        elif sql.startswith("SELECT count(*)") and '"Entity"' in sql:
            if conn.fail_counts:
                raise FakeError("could not read the Entity table")
            self._next = [(conn.entities,)]
        elif conn.no_text_key and "'::text" in sql and "::jsonb" not in sql:
            raise FakeUndefinedFunction("operator does not exist: agtype ->> text")
        elif "->>'valid_to'" in sql:
            if conn.fail_current:
                raise FakeQueryCanceled("canceling statement due to statement timeout")
            self._next = [(conn.current,)]
        elif "->>'relation_type'" in sql:
            if conn.fail_types:
                raise FakeQueryCanceled("canceling statement due to statement timeout")
            self._next = [(t,) for t in conn.types]
        elif sql.startswith("SELECT count(*)") and '"RELATION"' in sql:
            self._next = [(conn.triples,)]
        else:
            self._next = []

    def fetchone(self):
        return self._next[0] if self._next else None

    def fetchall(self):
        return list(self._next or [])


class FakeConn:
    def __init__(self, **kw):
        self.log = []
        self.closed = 0
        self.dead = kw.get("dead", False)
        self.labels = kw.get("labels", ("mempalace_kg.Entity", "mempalace_kg.RELATION"))
        self.entities = kw.get("entities", 5)
        self.triples = kw.get("triples", 7)
        self.current = kw.get("current", 4)
        self.types = kw.get("types", ["knows", "child_of"])
        self.fail_counts = kw.get("fail_counts", False)
        self.fail_current = kw.get("fail_current", False)
        self.fail_types = kw.get("fail_types", False)
        self.no_text_key = kw.get("no_text_key", False)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = 1


@pytest.fixture
def make_kg(monkeypatch):
    """A KnowledgeGraphAGE on a fake connection; returns (kg, statements)."""

    def build(reconnect=None, **kw):
        conn = FakeConn(**kw)
        fake_driver = types.SimpleNamespace(
            Error=FakeError,
            OperationalError=FakeOperationalError,
            InterfaceError=FakeInterfaceError,
            connect=lambda dsn: FakeConn(**(kw if reconnect is None else reconnect)),
        )
        monkeypatch.setattr(kga, "_load_psycopg2", lambda: fake_driver)
        kg = KnowledgeGraphAGE.__new__(KnowledgeGraphAGE)
        kg._dsn = "postgresql://user:fake@db.example/kg"
        kg._conn = conn
        kg._lock = threading.RLock()
        kg._age_loaded = True
        statements = conn.log

        def run_cypher(cypher, params, fetch=False, commit=True):
            statements.append(cypher)
            if "RETURN count(r) AS total" in cypher:
                return [(7, 4)]
            if "RETURN count(r)" in cypher or "count(n)" in cypher:
                return [(4,)]
            return [("knows",), ("child_of",)]

        monkeypatch.setattr(kg, "_run_cypher", run_cypher)
        monkeypatch.setattr(kg, "_unwrap_agtype", lambda v: v)
        return kg, statements

    return build


def _walked(statements):
    return [s for s in statements if WALK in s]


# ── request path: no walk, a null and a reason ─────────────────────────


def test_failed_current_facts_count_gives_null_and_a_reason_not_a_walk(make_kg):
    kg, statements = make_kg(fail_current=True)
    s = kg.stats()
    assert _walked(statements) == []
    assert (s["entities"], s["triples"]) == (5, 7)
    assert s["current_facts"] is None
    assert s["expired_facts"] is None
    assert s["relationship_types"] == ["child_of", "knows"]
    assert "current_facts" in s["reason"] and "FakeQueryCanceled" in s["reason"]
    assert "allow_slow=True" in s["reason"]


def test_failed_relationship_types_query_gives_null_and_a_reason_not_a_walk(make_kg):
    kg, statements = make_kg(fail_types=True)
    s = kg.stats()
    assert _walked(statements) == []
    assert s["current_facts"] == 4
    assert s["expired_facts"] == 3
    assert s["relationship_types"] is None
    assert "relationship_types" in s["reason"]


def test_both_fields_failing_name_both(make_kg):
    kg, statements = make_kg(fail_current=True, fail_types=True)
    s = kg.stats()
    assert _walked(statements) == []
    assert "current_facts" in s["reason"] and "relationship_types" in s["reason"]


def test_failed_counts_give_an_all_null_envelope_not_three_walks(make_kg):
    kg, statements = make_kg(fail_counts=True)
    s = kg.stats()
    assert _walked(statements) == []
    assert not any("MATCH (n:Entity)" in x for x in statements)
    assert {k: s[k] for k in ("entities", "triples", "current_facts", "expired_facts")} == {
        "entities": None,
        "triples": None,
        "current_facts": None,
        "expired_facts": None,
    }
    assert s["relationship_types"] is None
    assert "FakeError" in s["reason"]


def test_a_dead_connection_is_raised_not_reported_as_nulls(make_kg):
    """tool_kg_stats turns a connection error into backend_unavailable; nulls would hide it."""
    kg, statements = make_kg(dead=True)
    with pytest.raises(FakeOperationalError):
        kg.stats()
    assert _walked(statements) == []


def test_a_dropped_socket_is_reconnected_once(make_kg):
    """The Cypher fallback used to heal a dead socket by reconnecting; the fast path must too."""
    kg, statements = make_kg(dead=True, reconnect={})
    s = kg.stats()
    assert s["triples"] == 7
    assert "reason" not in s


def test_a_healthy_graph_has_the_full_envelope_and_no_reason(make_kg):
    kg, statements = make_kg()
    s = kg.stats()
    assert s == {
        "entities": 5,
        "triples": 7,
        "current_facts": 4,
        "expired_facts": 3,
        "relationship_types": ["child_of", "knows"],
    }
    assert _walked(statements) == []


def test_labels_not_created_yet_count_zero_without_a_query(make_kg):
    """A fresh palace: AGE creates a label's table on first use."""
    kg, statements = make_kg(labels=(None, None))
    s = kg.stats()
    assert s == {
        "entities": 0,
        "triples": 0,
        "current_facts": 0,
        "expired_facts": 0,
        "relationship_types": [],
    }
    assert not any(x.startswith("SELECT count(*)") for x in statements)
    assert _walked(statements) == []


# ── offline: allow_slow keeps the walks ────────────────────────────────


def test_allow_slow_walks_for_the_failed_field(make_kg):
    kg, statements = make_kg(fail_current=True)
    s = kg.stats(allow_slow=True)
    assert len(_walked(statements)) == 1
    assert s["current_facts"] == 4
    assert "reason" not in s


def test_allow_slow_falls_back_to_the_cypher_stats(make_kg):
    kg, statements = make_kg(fail_counts=True)
    s = kg.stats(allow_slow=True)
    assert _walked(statements)
    assert s["triples"] == 7
    assert "reason" not in s


# ── the request-path statement limit ───────────────────────────────────


@pytest.mark.parametrize(
    ("env", "expected"),
    [(None, 5000), ("2500", 2500), ("0", 0), ("-3", 0), ("soon", 5000)],
)
def test_statement_timeout_setting(monkeypatch, env, expected):
    if env is None:
        monkeypatch.delenv("MEMPALACE_KG_STATEMENT_TIMEOUT_MS", raising=False)
    else:
        monkeypatch.setenv("MEMPALACE_KG_STATEMENT_TIMEOUT_MS", env)
    assert kga.kg_statement_timeout_ms() == expected


def test_dsn_gets_the_limit_and_keeps_its_own_options():
    pytest.importorskip("psycopg")
    from psycopg.conninfo import conninfo_to_dict

    plain = conninfo_to_dict(
        kga.dsn_with_statement_timeout("postgresql://u:fake@db.example/kg", 5000)
    )
    assert plain["options"] == "-c statement_timeout=5000"
    assert (plain["host"], plain["dbname"], plain["user"]) == ("db.example", "kg", "u")

    kept = conninfo_to_dict(
        kga.dsn_with_statement_timeout(
            "host=db.example dbname=kg options='-c search_path=ag_catalog'", 2500
        )
    )
    assert kept["options"] == "-c search_path=ag_catalog -c statement_timeout=2500"


def test_zero_leaves_the_dsn_alone():
    dsn = "postgresql://u:fake@db.example/kg"
    assert kga.dsn_with_statement_timeout(dsn, 0) == dsn


def test_the_mcp_servers_cached_kg_is_built_with_the_limit(monkeypatch):
    from mempalace import mcp_server

    built = []

    class Recorder:
        def __init__(self, dsn):
            built.append(dsn)

    monkeypatch.setattr(kga, "KnowledgeGraphAGE", Recorder)
    monkeypatch.setattr(
        kga,
        "dsn_with_statement_timeout",
        lambda dsn, ms: f"{dsn} [limit {ms}]",
        raising=False,
    )
    monkeypatch.delenv("MEMPALACE_KG_STATEMENT_TIMEOUT_MS", raising=False)
    monkeypatch.setattr(
        mcp_server,
        "_config",
        types.SimpleNamespace(kg_backend="age", postgres_dsn="postgresql://u:fake@db.example/kg"),
    )
    monkeypatch.setattr(mcp_server, "_kg_by_path", {})
    mcp_server._get_kg()
    assert built == ["postgresql://u:fake@db.example/kg [limit 5000]"]


# ── how a property is read (#513 r2) ───────────────────────────────────


def _property_reads(statements, key):
    return [x for x in statements if f"->>'{key}'" in x]


def test_the_property_key_is_typed_text(make_kg):
    """An untyped key literal resolves to ``agtype ->> agtype`` and fails on AGE 1.6."""
    kg, statements = make_kg()
    s = kg.stats()
    assert "reason" not in s
    for key in ("valid_to", "relation_type"):
        reads = _property_reads(statements, key)
        assert len(reads) == 1, reads
        assert f"properties->>'{key}'::text" in reads[0]


def test_an_age_without_the_text_form_reads_through_jsonb(make_kg):
    kg, statements = make_kg(no_text_key=True)
    s = kg.stats()
    assert _walked(statements) == []
    assert "reason" not in s
    assert (s["current_facts"], s["expired_facts"]) == (4, 3)
    assert s["relationship_types"] == ["child_of", "knows"]
    for key in ("valid_to", "relation_type"):
        reads = _property_reads(statements, key)
        assert len(reads) == 2, reads
        assert f"(properties::text)::jsonb->>'{key}'" in reads[1]


def test_a_cancelled_read_is_not_tried_again_in_the_slower_form(make_kg):
    kg, statements = make_kg(fail_current=True, fail_types=True)
    s = kg.stats()
    assert s["current_facts"] is None and s["relationship_types"] is None
    for key in ("valid_to", "relation_type"):
        assert len(_property_reads(statements, key)) == 1
