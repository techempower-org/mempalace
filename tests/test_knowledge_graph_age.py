"""Integration tests for the AGE-backed KnowledgeGraph implementation.

Requires a live Postgres with Apache AGE installed. Set TEST_POSTGRES_DSN
to point at one (e.g. the homelab `mempalace-db` container documented in
`scratch/postgres-preflight-2026-05-10.md`); skipped by default so the
suite stays green on machines without a postgres at hand.

Pairs with `mempalace/knowledge_graph_age.py`. The classic SQLite-backed
`KnowledgeGraph` in `mempalace/knowledge_graph.py` stays the default;
the AGE backend is opt-in via `MEMPALACE_KG_BACKEND=age` once the
config-routing layer is wired.
"""

import os

import pytest

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")


# ── _cypher_literal (no postgres required) ───────────────────────────


def test_cypher_literal_none():
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal(None) == "NULL"


def test_cypher_literal_int():
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal(42) == "42"
    assert _cypher_literal(0) == "0"
    assert _cypher_literal(-7) == "-7"


def test_cypher_literal_float():
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal(3.14) == "3.14"
    assert _cypher_literal(1.0) == "1.0"


def test_cypher_literal_bool():
    """bool is rendered as Cypher true/false. Must be checked BEFORE int
    in the implementation because bool is a subclass of int in Python."""
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal(True) == "true"
    assert _cypher_literal(False) == "false"


def test_cypher_literal_simple_string():
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal("hello") == "'hello'"


def test_cypher_literal_escapes_single_quote():
    """Single quotes get backslash-escaped so the closing quote isn't ambiguous."""
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal("it's") == "'it\\'s'"


def test_cypher_literal_escapes_backslash():
    """Backslashes double up so AGE's parser doesn't consume them."""
    from mempalace.knowledge_graph_age import _cypher_literal

    assert _cypher_literal("a\\b") == "'a\\\\b'"


# ── AGE-backed tests (gate on real postgres) ─────────────────────────


pgmark = pytest.mark.skipif(
    POSTGRES_DSN is None,
    reason="set TEST_POSTGRES_DSN to run AGE knowledge-graph tests",
)


@pgmark
def test_age_kg_instantiates():
    """KnowledgeGraphAGE opens a connection and exits cleanly."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    assert kg is not None
    kg.close()


@pgmark
def test_age_graph_created():
    """`mempalace_kg` graph is registered in AGE's catalog after init."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        with kg._conn.cursor() as cur:
            cur.execute(
                "SELECT graphid FROM ag_catalog.ag_graph WHERE name = %s",
                (KnowledgeGraphAGE.GRAPH_NAME,),
            )
            row = cur.fetchone()
            assert row is not None, "mempalace_kg graph should exist after init"
            assert row[0] is not None, "graph should have a non-null graphid"
    finally:
        kg.close()


@pgmark
def test_age_context_manager():
    """`with KnowledgeGraphAGE(...) as kg:` closes the conn on exit."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    with KnowledgeGraphAGE(dsn=POSTGRES_DSN) as kg:
        assert kg._conn is not None
        assert not kg._conn.closed
    # After the with block, the connection should be closed.
    assert kg._conn.closed


@pgmark
def test_age_add_triple_basic():
    """add_triple persists a triple that query_triples can read back."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            subject="JP",
            relation_type="works_on",
            object_="mempalace",
            source="drawer_abc",
            valid_from="2026-05-01",
            valid_to=None,
            confidence=0.9,
        )
        triples = kg.query_triples(subject="JP")
        assert len(triples) == 1
        t = triples[0]
        assert t["subject"] == "JP"
        assert t["relation_type"] == "works_on"
        assert t["object"] == "mempalace"
        assert t["source"] == "drawer_abc"
        assert t["valid_from"] == "2026-05-01"
        assert t["confidence"] == 0.9
    finally:
        kg.close()


@pgmark
def test_age_add_triple_with_null_temporal_and_source():
    """add_triple must succeed when valid_from/valid_to/source are all None.

    Regression for #221: the static Cypher template emitted
    ``valid_from: NULL`` literals inside the property map, which AGE
    rejects with ``SyntaxError: a name constant is expected``. The fix
    omits the corresponding keys entirely when the value is None.
    """
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            subject="JP",
            relation_type="uses",
            object_="mempalace",
        )
        triples = kg.query_triples(subject="JP")
        assert len(triples) == 1
        t = triples[0]
        assert t["subject"] == "JP"
        assert t["relation_type"] == "uses"
        assert t["object"] == "mempalace"
        assert t["source"] is None
        assert t["valid_from"] is None
        assert t["valid_to"] is None
    finally:
        kg.close()


@pgmark
def test_age_add_triple_with_only_valid_from():
    """A triple with valid_from set but valid_to=None must write cleanly."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            subject="JP",
            relation_type="started",
            object_="run",
            valid_from="2026-05-01",
        )
        triples = kg.query_triples(subject="JP")
        assert len(triples) == 1
        assert triples[0]["valid_from"] == "2026-05-01"
        assert triples[0]["valid_to"] is None
    finally:
        kg.close()


@pgmark
def test_age_rejects_inverted_temporal_interval():
    """add_triple rejects valid_to < valid_from at write time."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        with pytest.raises(ValueError, match="valid_to.*valid_from"):
            kg.add_triple(
                subject="X",
                relation_type="r",
                object_="Y",
                valid_from="2026-05-10",
                valid_to="2026-05-01",  # inverted
            )
    finally:
        kg.close()


@pgmark
def test_age_query_triples_returns_empty_on_no_match():
    """query_triples returns [] when nothing matches the filter."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(subject="Alice", relation_type="knows", object_="Bob")
        triples = kg.query_triples(subject="NonExistent")
        assert triples == []
    finally:
        kg.close()


@pgmark
def test_age_clear_drops_and_recreates_graph():
    """clear() removes existing triples and restores empty graph."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(subject="A", relation_type="r", object_="B")
        assert len(kg.query_triples(subject="A")) == 1
        kg.clear()
        assert kg.query_triples(subject="A") == []
    finally:
        kg.close()


@pgmark
def test_age_as_of_filter():
    """as_of filter returns only triples whose interval contains the date."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        # Closed interval, ended last year
        kg.add_triple(
            "JP",
            "works_on",
            "old_project",
            valid_from="2024-01-01",
            valid_to="2025-12-31",
        )
        # Open-ended interval, still active
        kg.add_triple(
            "JP",
            "works_on",
            "mempalace",
            valid_from="2026-04-21",
            valid_to=None,
        )

        # As of 2026-05-01, only mempalace is active
        active = kg.query_triples(subject="JP", as_of="2026-05-01")
        assert len(active) == 1
        assert active[0]["object"] == "mempalace"

        # As of 2025-06-01, only old_project was active
        old = kg.query_triples(subject="JP", as_of="2025-06-01")
        assert len(old) == 1
        assert old[0]["object"] == "old_project"

        # As of 2023-01-01, neither was active yet — empty
        before = kg.query_triples(subject="JP", as_of="2023-01-01")
        assert before == []

        # Without as_of, both come back
        all_triples = kg.query_triples(subject="JP")
        assert len(all_triples) == 2
    finally:
        kg.close()


@pgmark
def test_age_as_of_with_no_valid_from():
    """A triple with valid_from=None is active forever in the past."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        # No temporal bounds at all — always active
        kg.add_triple("X", "is", "Y")
        for date in ("1900-01-01", "2026-05-13", "2099-12-31"):
            assert len(kg.query_triples(subject="X", as_of=date)) == 1, (
                f"unbounded triple should be active as of {date}"
            )
    finally:
        kg.close()


# ── stats() (#96) ─────────────────────────────────────────────────────


@pgmark
def test_age_stats_empty_graph():
    """Fresh graph returns zero counts and an empty relationship_types list."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        s = kg.stats()
        assert s == {
            "entities": 0,
            "triples": 0,
            "current_facts": 0,
            "expired_facts": 0,
            "relationship_types": [],
        }
    finally:
        kg.close()


@pgmark
def test_age_stats_shape_matches_sqlite_kg():
    """Result envelope matches the SQLite KG's stats() shape so palace-daemon's
    /graph KG panel and tool_kg_stats consumers don't have to special-case the
    backend."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        # 3 entities (JP, Alice, Bob), 4 triples — 3 active + 1 expired.
        kg.add_triple("JP", "married_to", "Alice")
        kg.add_triple("JP", "child_of", "Bob")
        kg.add_triple("Alice", "child_of", "Bob")
        kg.add_triple("JP", "loves", "Old_hobby", valid_from="2010-01-01", valid_to="2015-01-01")

        s = kg.stats()
        assert s["entities"] == 4  # JP, Alice, Bob, Old_hobby
        assert s["triples"] == 4
        assert s["current_facts"] == 3
        assert s["expired_facts"] == 1
        # Sorted alphabetically, deduped.
        assert s["relationship_types"] == ["child_of", "loves", "married_to"]
    finally:
        kg.close()


@pgmark
def test_age_stats_handles_all_expired():
    """A graph where every triple has valid_to set reports 0 current facts."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple("A", "was", "B", valid_from="2020-01-01", valid_to="2021-01-01")
        kg.add_triple("A", "was", "C", valid_from="2021-01-01", valid_to="2022-01-01")

        s = kg.stats()
        assert s["triples"] == 2
        assert s["current_facts"] == 0
        assert s["expired_facts"] == 2
    finally:
        kg.close()


# ── stats() fast path + fallback (#266) ───────────────────────────────


@pgmark
def test_age_stats_fast_path_matches_cypher_path():
    """Backing-table fast path returns the same envelope as the Cypher
    fallback. We exercise both paths on the same seeded graph and check
    every field for equality.

    This guards the #266 contract: switching to the fast path must not
    change observed values for any caller. Tests both paths against a
    real AGE-enabled postgres so the agtype ``->>`` cast actually runs.
    """
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple("JP", "married_to", "Alice")
        kg.add_triple("JP", "child_of", "Bob")
        kg.add_triple("Alice", "child_of", "Bob")
        kg.add_triple("JP", "loves", "Old_hobby", valid_from="2010-01-01", valid_to="2015-01-01")

        fast = kg._stats_fast()
        slow = kg._stats_cypher()
        assert fast == slow
        # Also confirm public stats() returns the same (it should pick fast).
        assert kg.stats() == fast
    finally:
        kg.close()


@pgmark
def test_age_stats_fast_path_reads_both_properties_without_a_walk(monkeypatch):
    """The backing-table reads of ``valid_to`` and ``relation_type`` run on a real AGE.

    The Cypher walks are made to fail, so this passes only if the fast path
    computed both fields itself (#513: an untyped ``->>`` key failed on AGE 1.6,
    and the old code then walked the graph for each field).
    """
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple("JP", "married_to", "Alice")
        kg.add_triple("JP", "child_of", "Bob")
        kg.add_triple("JP", "loves", "Old_hobby", valid_from="2010-01-01", valid_to="2015-01-01")

        def no_walk(self):
            raise AssertionError("the fast path walked the graph")

        monkeypatch.setattr(KnowledgeGraphAGE, "_current_facts_cypher", no_walk)
        monkeypatch.setattr(KnowledgeGraphAGE, "_relationship_types_cypher", no_walk)
        for s in (kg._stats_fast(allow_slow=True), kg.stats()):
            assert "reason" not in s
            assert s["triples"] == 3
            assert s["current_facts"] == 2
            assert s["expired_facts"] == 1
            assert s["relationship_types"] == ["child_of", "loves", "married_to"]
    finally:
        kg.close()


@pgmark
def test_age_stats_falls_back_when_fast_path_raises(monkeypatch):
    """If the backing-table counts fail (exotic AGE version), ``stats(allow_slow=True)``
    falls through to the Cypher path and still returns a correct envelope; without
    the flag it does not walk the graph (#513).
    """
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple("A", "knows", "B")
        kg.add_triple("A", "knows", "C", valid_from="2020-01-01", valid_to="2021-01-01")

        def boom(self, allow_slow=False):
            raise RuntimeError("backing tables not available")

        monkeypatch.setattr(KnowledgeGraphAGE, "_stats_fast", boom)
        fast_only = kg.stats()
        assert fast_only["triples"] is None
        assert "allow_slow=True" in fast_only["reason"]
        s = kg.stats(allow_slow=True)
        assert s["entities"] == 3
        assert s["triples"] == 2
        assert s["current_facts"] == 1
        assert s["expired_facts"] == 1
        assert s["relationship_types"] == ["knows"]
    finally:
        kg.close()


# ── SPOC context slot + temporal integration (#161) ──────────────────


@pgmark
def test_age_add_triple_persists_context_slot():
    """``context`` is stored on the RELATION edge and surfaces in reads."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            subject="JP",
            relation_type="works_on",
            object_="mempalace",
            valid_from="2026-04-21",
            context="drawer:abc123",
        )
        triples = kg.query_triples(subject="JP")
        assert len(triples) == 1
        assert triples[0]["context"] == "drawer:abc123"
    finally:
        kg.close()


@pgmark
def test_age_context_slot_optional_and_omitted():
    """A triple written without ``context`` reads back with ``context=None``
    so callers can distinguish set from unset without a missing-key check."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(subject="JP", relation_type="uses", object_="git")
        triples = kg.query_triples(subject="JP")
        assert len(triples) == 1
        assert triples[0]["context"] is None
    finally:
        kg.close()


@pgmark
def test_age_query_entity_returns_context():
    """``query_entity`` surfaces ``context`` on every result row."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            subject="Alice",
            relation_type="knows",
            object_="Bob",
            context="drawer:d1",
        )
        facts = kg.query_entity("Alice")
        assert len(facts) == 1
        assert facts[0]["context"] == "drawer:d1"
    finally:
        kg.close()


@pgmark
def test_age_timeline_with_as_of_filter():
    """``timeline(as_of=...)`` returns only triples whose interval contains
    the date — same as_of semantics as ``query_triples``."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            "JP",
            "works_on",
            "old_project",
            valid_from="2024-01-01",
            valid_to="2025-12-31",
        )
        kg.add_triple(
            "JP",
            "works_on",
            "mempalace",
            valid_from="2026-04-21",
            valid_to=None,
        )

        # Full timeline returns both.
        all_facts = kg.timeline("JP")
        assert len(all_facts) == 2

        # As of mid-2025, only old_project was active.
        old = kg.timeline("JP", as_of="2025-06-01")
        assert len(old) == 1
        assert old[0]["object"] == "old_project"

        # As of 2026-05-01, only mempalace is active.
        active = kg.timeline("JP", as_of="2026-05-01")
        assert len(active) == 1
        assert active[0]["object"] == "mempalace"
    finally:
        kg.close()


@pgmark
def test_age_timeline_paginates_with_stable_order_and_total():
    """AGE ``timeline`` honors ``limit``/``offset`` like the SQLite backend (2026-10 upstream sync), with a stable
    order across pages even when ``valid_from`` ties, and ``timeline_total`` counts every match with the same
    entity/``as_of`` filters."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        for i in range(7):
            # Three share a valid_from, so the order relies on the tie-breaker.
            vf = "2026-01-01" if i < 3 else f"2026-02-{i:02d}"
            kg.add_triple("JP", "touched", f"thing_{i}", valid_from=vf, valid_to=None)
        kg.add_triple("JP", "worked_on", "expired", valid_from="2024-01-01", valid_to="2024-12-31")

        pages = [kg.timeline("JP", limit=3, offset=o) for o in (0, 3, 6)]
        assert [len(p) for p in pages] == [3, 3, 2]
        seen = [f["object"] for p in pages for f in p]
        assert len(seen) == len(set(seen)) == 8, "pages must not overlap or skip"
        assert pages == [kg.timeline("JP", limit=3, offset=o) for o in (0, 3, 6)], (
            "page order must be stable"
        )

        assert kg.timeline_total("JP") == 8
        assert kg.timeline_total("JP", as_of="2026-03-01") == 7
        assert kg.timeline_total() == 8
        assert kg.timeline_total(as_of="2024-06-01") == 1
        assert len(kg.timeline(limit=100, offset=7)) == 1
    finally:
        kg.close()


@pgmark
def test_age_timeline_without_entity_filter_respects_as_of():
    """The full-graph branch of ``timeline()`` (no entity_name) honors
    ``as_of`` too. Guards the alternate Cypher template added in #161."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple(
            "A",
            "was",
            "B",
            valid_from="2020-01-01",
            valid_to="2021-01-01",
        )
        kg.add_triple(
            "C",
            "is",
            "D",
            valid_from="2026-01-01",
        )
        # No entity filter, no as_of — both rows return.
        assert len(kg.timeline()) == 2
        # As-of inside the older interval — only A→B.
        old_only = kg.timeline(as_of="2020-06-01")
        assert len(old_only) == 1
        assert old_only[0]["object"] == "B"
        # As-of in the current period — only C→D.
        current = kg.timeline(as_of="2026-05-01")
        assert len(current) == 1
        assert current[0]["object"] == "D"
    finally:
        kg.close()


@pgmark
def test_age_timeline_returns_context_field():
    """Every timeline row carries the ``context`` slot — even when None."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple("X", "is", "Y", context="drawer:dx")
        kg.add_triple("X", "uses", "Z")  # no context
        rows = kg.timeline("X")
        contexts = {(r["object"], r["context"]) for r in rows}
        assert ("Y", "drawer:dx") in contexts
        assert ("Z", None) in contexts
    finally:
        kg.close()


@pgmark
def test_age_stats_per_field_cypher_helpers_match_canonical():
    """The per-field Cypher helpers used by the fast-path savepoint
    fallback agree with the canonical ``_stats_cypher`` walk. Guards the
    contract that if the agtype ``->>`` cast misfires on a future AGE,
    the field-level fallbacks still produce identical values.
    """
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg.add_triple("X", "likes", "Y")
        kg.add_triple("X", "hates", "Z", valid_from="2020-01-01", valid_to="2021-01-01")

        slow = kg._stats_cypher()
        assert kg._current_facts_cypher() == slow["current_facts"]
        assert kg._relationship_types_cypher() == slow["relationship_types"]
    finally:
        kg.close()


# ── edge-endpoint indexes (mempalace#335 item 1) ─────────────────────


def test_edge_endpoint_index_targets_are_the_four_we_expect():
    """Guard the index name/label/column triples (no postgres required).

    Keeps the set in sync with palace-daemon's scripts/age_graph_indexes.sql
    + the operator-online POST /backfill-age/indexes route.
    """
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    assert set(KnowledgeGraphAGE._EDGE_ENDPOINT_INDEXES) == {
        ("idx_mentions_end_id", "MENTIONS", "end_id"),
        ("idx_mentions_start_id", "MENTIONS", "start_id"),
        ("idx_relation_start_id", "RELATION", "start_id"),
        ("idx_relation_end_id", "RELATION", "end_id"),
    }


@pgmark
def test_ensure_edge_endpoint_indexes_skips_absent_then_installs():
    """_ensure_edge_endpoint_indexes is a no-op while the edge label tables
    don't exist (fresh graph, no edges written), then installs all four once
    a MENTIONS and a RELATION edge have been created. Idempotent on re-run."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    graph = KnowledgeGraphAGE.GRAPH_NAME
    wanted = {n for n, _, _ in KnowledgeGraphAGE._EDGE_ENDPOINT_INDEXES}

    def _present(kg) -> set:
        with kg._conn.cursor() as cur:
            cur.execute(
                "SELECT c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = ANY(%s)",
                (graph, list(wanted)),
            )
            return {r[0] for r in cur.fetchall()}

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()  # fresh graph: no MENTIONS/RELATION label tables yet

        # No edge tables → no indexes created, no error.
        kg._ensure_edge_endpoint_indexes()
        assert _present(kg) == set(), "should skip while edge tables are absent"

        # Create one of each edge type so both label tables exist. add_triple
        # makes a RELATION edge; a raw MENTIONS edge mirrors backfill_age.
        kg.add_triple("A", "rel", "B", source="d1")
        with kg._conn.cursor() as cur:
            cur.execute("LOAD 'age'")
            cur.execute('SET search_path = ag_catalog, "$user", public')
            cur.execute(
                "SELECT * FROM cypher('mempalace_kg', $$ "
                "  MERGE (d:Drawer {id: 'd1'}) "
                "  MERGE (e:Entity {name: 'A'}) "
                "  CREATE (d)-[:MENTIONS {count: 1}]->(e) "
                "$$) AS (v agtype)"
            )
        kg._conn.commit()

        kg._ensure_edge_endpoint_indexes()
        assert _present(kg) == wanted, "all four indexes should now exist"

        # Idempotent: a second call neither errors nor changes anything.
        kg._ensure_edge_endpoint_indexes()
        assert _present(kg) == wanted
    finally:
        kg.close()


# ── drawer delete as plain SQL (apache/age#2588) ─────────────────────


def _cypher_count(kg, q: str) -> int:
    rows = kg._run_cypher(f"{q} RETURN count(*) AS n", {}, fetch=True)
    return int(rows[0]["n"] if isinstance(rows[0], dict) else rows[0][0])


@pgmark
def test_delete_drawers_removes_vertices_and_every_edge_label_touching_them():
    """Edges of all four labels, in both directions, go with their drawers; a kept drawer, its
    edges and the entities stay. Runs the plain-SQL path that replaced the Cypher DETACH DELETE."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        kg._run_cypher(
            "CREATE (w:Wing {name: 'w'}), (r:Room {name: 'r'}), (e:Entity {name: 'E'}),"
            " (d1:Drawer {id: 'd1'}), (d2:Drawer {id: 'd2'}), (k:Drawer {id: 'keep'}),"
            " (w)-[:CONTAINS]->(r),"
            " (r)-[:CONTAINS]->(d1), (r)-[:CONTAINS]->(d2), (r)-[:CONTAINS]->(k),"
            " (d1)-[:MENTIONS {count: 1}]->(e), (d2)-[:MENTIONS {count: 1}]->(e), (k)-[:MENTIONS {count: 1}]->(e),"
            " (e)-[:RELATION {relation_type: 'x'}]->(d1), (d2)-[:RELATION {relation_type: 'y'}]->(k),"
            " (d1)-[:SHARED_VIA {via_room: 'r'}]->(k), (k)-[:SHARED_VIA {via_room: 'r'}]->(d2)",
            {},
        )
        assert _cypher_count(kg, "MATCH ()-[x]->()") == 11

        assert kg.delete_drawers(["d1", "d2", "never-filed"]) == 2

        assert _cypher_count(kg, "MATCH (d:Drawer)") == 1
        assert _cypher_count(kg, "MATCH (d:Drawer {id: 'keep'})") == 1
        assert _cypher_count(kg, "MATCH (n:Entity)") == 1
        # left: w->r, r->keep, keep->E; every edge that touched d1 or d2 is gone
        assert _cypher_count(kg, "MATCH ()-[x]->()") == 3
        assert _cypher_count(kg, "MATCH (:Room)-[:CONTAINS]->(:Drawer {id: 'keep'})") == 1
        assert _cypher_count(kg, "MATCH (:Drawer {id: 'keep'})-[:MENTIONS]->(:Entity)") == 1
        with kg._conn.cursor() as cur:  # no edge row points at a deleted vertex
            cur.execute(
                "SELECT count(*) FROM mempalace_kg._ag_label_edge e WHERE NOT EXISTS"
                " (SELECT 1 FROM mempalace_kg._ag_label_vertex v WHERE v.id = e.start_id)"
                " OR NOT EXISTS (SELECT 1 FROM mempalace_kg._ag_label_vertex v WHERE v.id = e.end_id)"
            )
            assert cur.fetchone()[0] == 0
        kg._conn.commit()

        # idempotent, and the single-id form takes the same path
        assert kg.delete_drawers(["d1", "d2"]) == 0
        assert kg.delete_drawer("keep") == 1
        assert _cypher_count(kg, "MATCH (d:Drawer)") == 0
        assert _cypher_count(kg, "MATCH ()-[x]->()") == 1  # w->r
    finally:
        kg.close()


@pgmark
def test_delete_drawers_on_a_graph_with_no_drawer_label_is_a_no_op():
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        with kg._conn.cursor() as cur:
            cur.execute("SELECT to_regclass('mempalace_kg.\"Drawer\"')")
            has_drawer_table = cur.fetchone()[0] is not None
        kg._conn.commit()
        if has_drawer_table:
            pytest.skip(
                "init created the Drawer label (index bootstrap); the probe path is covered by the unit test"
            )
        assert kg.delete_drawers(["d1"]) == 0
        assert kg._conn.info.transaction_status == 0  # IDLE: the probe was committed
    finally:
        kg.close()


def _age_conn_with_edge_insert_in_flight(drawer_id: str):
    """A second connection that has inserted (not committed) a MENTIONS edge on ``drawer_id``."""
    import psycopg

    other = psycopg.connect(POSTGRES_DSN)
    with other.cursor() as cur:
        cur.execute("LOAD 'age'")
        cur.execute('SET search_path = ag_catalog, "$user", public')
        cur.execute(
            "SELECT * FROM cypher('mempalace_kg', $$ "
            f"MATCH (d:Drawer {{id: '{drawer_id}'}}), (e:Entity {{name: 'E'}}) "
            "CREATE (d)-[:MENTIONS {count: 2}]->(e) $$) AS (v agtype)"
        )
    return other


def _one_drawer_with_an_edge(kg) -> None:
    kg.clear()
    kg._run_cypher(
        "CREATE (d:Drawer {id: 'd1'})-[:MENTIONS {count: 1}]->(e:Entity {name: 'E'})", {}
    )


def _dangling_edges(kg) -> int:
    with kg._conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM mempalace_kg._ag_label_edge e WHERE NOT EXISTS"
            " (SELECT 1 FROM mempalace_kg._ag_label_vertex v WHERE v.id = e.start_id)"
            " OR NOT EXISTS (SELECT 1 FROM mempalace_kg._ag_label_vertex v WHERE v.id = e.end_id)"
        )
        n = cur.fetchone()[0]
    kg._conn.commit()
    return n


@pgmark
def test_delete_drawers_waits_for_an_edge_insert_in_flight_and_removes_that_edge_too():
    """AGE has no endpoint foreign keys: without the edge lock, an edge committed by another transaction
    while the delete runs would be left pointing at a deleted vertex."""
    import threading

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    other = None
    try:
        _one_drawer_with_an_edge(kg)
        other = _age_conn_with_edge_insert_in_flight("d1")
        result: dict = {}

        def run():
            try:
                result["n"] = kg.delete_drawers(["d1"])
            except Exception as e:  # noqa: BLE001
                result["error"] = e

        t = threading.Thread(target=run)
        t.start()
        t.join(1.0)
        assert t.is_alive(), f"the delete did not wait for the edge insert in flight: {result}"
        other.commit()
        t.join(10)
        assert not t.is_alive() and result.get("n") == 1, result
        assert _cypher_count(kg, "MATCH ()-[x]->()") == 0
        assert _dangling_edges(kg) == 0
    finally:
        if other is not None:
            other.close()
        kg.close()


@pgmark
def test_delete_drawers_gives_up_after_its_lock_timeout_and_deletes_nothing(monkeypatch):
    import threading

    import psycopg

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    other = None
    try:
        _one_drawer_with_an_edge(kg)
        other = _age_conn_with_edge_insert_in_flight("d1")
        monkeypatch.setattr(KnowledgeGraphAGE, "DELETE_LOCK_TIMEOUT_MS", 300)
        result: dict = {}

        def run():
            try:
                result["n"] = kg.delete_drawers(["d1"])
            except Exception as e:  # noqa: BLE001
                result["error"] = e

        t = threading.Thread(target=run)
        t.start()
        t.join(3.0)
        waited = t.is_alive()
        other.rollback()  # release the writer either way, so a failing run ends instead of hanging
        t.join(10)
        assert not waited, "the delete waited past its lock timeout"
        assert isinstance(result.get("error"), psycopg.errors.LockNotAvailable), result
        assert _cypher_count(kg, "MATCH (d:Drawer {id: 'd1'})") == 1
        assert _cypher_count(kg, "MATCH ()-[x]->()") == 1
        assert kg.delete_drawers(["d1"]) == 1  # the connection is usable again
        assert _dangling_edges(kg) == 0
    finally:
        if other is not None:
            other.close()
        kg.close()


@pgmark
def test_kg_setup_does_not_wait_for_a_writer_to_build_the_drawer_index():
    """#556 with real locks. The index is missing on every new graph until the first KG setup after the first
    drawer. A writer that held Drawer past the statement limit made that setup fail."""
    import time

    import psycopg

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE, dsn_with_statement_timeout

    def index(conn):
        sql = "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname = 'drawer_id_unique'"
        return conn.execute(sql, (KnowledgeGraphAGE.GRAPH_NAME,)).fetchone()[0]

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    writer = watch = late = None
    try:
        _one_drawer_with_an_edge(kg)
        watch = psycopg.connect(POSTGRES_DSN, autocommit=True)
        watch.execute('DROP INDEX IF EXISTS mempalace_kg."drawer_id_unique"')
        writer = psycopg.connect(POSTGRES_DSN)
        writer.execute(
            'LOCK TABLE mempalace_kg."Drawer" IN ROW EXCLUSIVE MODE'
        )  # any open Drawer write holds it

        start = time.monotonic()
        late = KnowledgeGraphAGE(dsn=dsn_with_statement_timeout(POSTGRES_DSN, 6000))
        assert time.monotonic() - start < 5
        assert index(watch) == 0  # skipped, not built
        assert (
            _cypher_count(late, "MATCH (d:Drawer {id: 'd1'})") == 1
        )  # and its connection is usable
        late._conn.rollback()

        writer.rollback()
        KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
        assert index(watch) == 1  # the next setup builds it
    finally:
        for conn in (writer, watch, late, kg):
            if conn is not None:
                conn.close()


# ── a btree on id on each vertex label (mempalace#607) ───────────────

_VERTEX_LABELS = {"Drawer", "Entity", "Wing", "Room"}


def _id_btrees(conn) -> dict:
    """Each label table in the KG graph -> the names of its valid plain btrees whose one key column is ``id``: the
    index AGE 1.8's edge write looks an endpoint up by (apache/age#2351). Expression and partial indexes are not."""
    rows = conn.execute(
        "SELECT c.relname, ic.relname FROM pg_index i"
        " JOIN pg_class c ON c.oid = i.indrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_class ic ON ic.oid = i.indexrelid"
        " JOIN pg_am am ON am.oid = ic.relam"
        " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]"
        " WHERE n.nspname = %s AND am.amname = 'btree' AND i.indnatts = 1 AND a.attname = 'id'"
        " AND i.indexprs IS NULL AND i.indpred IS NULL AND i.indisvalid",
        ("mempalace_kg",),
    ).fetchall()
    out: dict = {}
    for table, index in rows:
        out.setdefault(table, []).append(index)
    return {t: sorted(v) for t, v in out.items()}


def _one_vertex_of_each_label(kg) -> None:
    """A cleared graph with one vertex of each label, written after the setup that opened ``kg``."""
    kg.clear()
    kg._run_cypher(
        "CREATE (d:Drawer {id: 'd1'})-[:MENTIONS {count: 1}]->(e:Entity {name: 'E'}) "
        "CREATE (w:Wing {name: 'w'}) CREATE (r:Room {name: 'r'})",
        {},
    )


@pgmark
def test_kg_setup_puts_a_btree_on_id_on_each_vertex_label():
    """AGE 1.6 and 1.7 create a label's table with no index on id, and Postgres does not copy the parent's
    ``_ag_label_vertex_pkey`` to it; without one, AGE 1.8 still scans both endpoint tables on every edge write.
    ``drawer_id_unique`` is on ``properties->>'id'``, not on id, so it does not count."""
    import psycopg

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_vertex_of_each_label(kg)
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as watch:
            assert set(_id_btrees(watch)) & _VERTEX_LABELS == set(), "precondition: AGE made none"
            KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
            got = _id_btrees(watch)
            sql = "SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname = 'drawer_id_unique'"
            assert watch.execute(sql, ("mempalace_kg",)).fetchone()[0] == 1
        assert {t: got.get(t) for t in _VERTEX_LABELS} == {
            "Drawer": ["idx_drawer_id"],
            "Entity": ["idx_entity_id"],
            "Wing": ["idx_wing_id"],
            "Room": ["idx_room_id"],
        }
    finally:
        kg.close()


@pgmark
def test_kg_setup_keeps_an_id_btree_already_there_and_adds_no_second():
    """AGE 1.8 makes ``"<Label>_pkey"`` for a label it creates: that index is the one the lookup uses, so the
    setup adds nothing beside it. A second setup changes nothing."""
    import psycopg

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_vertex_of_each_label(kg)
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as watch:
            watch.execute(
                'CREATE UNIQUE INDEX "Drawer_pkey" ON mempalace_kg."Drawer" USING btree (id)'
            )
            KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
            first = _id_btrees(watch)
            KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
            assert _id_btrees(watch) == first
        assert first["Drawer"] == ["Drawer_pkey"]
        assert first["Entity"] == ["idx_entity_id"]
    finally:
        kg.close()


@pgmark
def test_kg_setup_on_a_graph_with_no_vertex_yet_installs_nothing():
    import psycopg

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as watch:
            assert set(_id_btrees(watch)) & _VERTEX_LABELS == set()
    finally:
        kg.close()


@pgmark
def test_kg_setup_does_not_wait_for_a_writer_to_build_a_vertex_id_index():
    """#556's rule for the new indexes: a label whose table a writer holds is skipped, the others are built and
    kept (each label commits on its own), and the next setup builds the skipped one."""
    import time

    import psycopg

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE, dsn_with_statement_timeout

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    writer = watch = late = None
    try:
        _one_vertex_of_each_label(kg)
        kg._ensure_drawer_unique_index()  # so only the new index has to wait for the writer
        watch = psycopg.connect(POSTGRES_DSN, autocommit=True)
        writer = psycopg.connect(POSTGRES_DSN)
        writer.execute('LOCK TABLE mempalace_kg."Drawer" IN ROW EXCLUSIVE MODE')

        start = time.monotonic()
        late = KnowledgeGraphAGE(dsn=dsn_with_statement_timeout(POSTGRES_DSN, 6000))
        assert time.monotonic() - start < 5
        got = _id_btrees(watch)
        assert "Drawer" not in got, "skipped, not built"
        assert {t for t in got if t in _VERTEX_LABELS} == {"Entity", "Wing", "Room"}
        assert _cypher_count(late, "MATCH (d:Drawer {id: 'd1'})") == 1  # its connection is usable
        late._conn.rollback()

        writer.rollback()
        KnowledgeGraphAGE(dsn=POSTGRES_DSN).close()
        assert _id_btrees(watch)["Drawer"] == ["idx_drawer_id"]
    finally:
        for conn in (writer, watch, late, kg):
            if conn is not None:
                conn.close()


@pgmark
def test_delete_drawers_without_commit_is_undone_by_a_rollback():
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_drawer_with_an_edge(kg)
        assert kg.delete_drawers(["d1"], commit=False) == 1
        kg._conn.rollback()
        assert _cypher_count(kg, "MATCH (d:Drawer {id: 'd1'})-[:MENTIONS]->(:Entity)") == 1
    finally:
        kg.close()


_WRITE_EDGE_TO_D1 = (
    "SELECT * FROM cypher('mempalace_kg', $$ MATCH (d:Drawer {id: 'd1'}), (e:Entity {name: 'E'}) "
    "CREATE (d)-[:MENTIONS {count: 2}]->(e) $$) AS (v agtype)"
)


def _age_conn():
    import psycopg

    c = psycopg.connect(POSTGRES_DSN)
    with c.cursor() as cur:
        cur.execute("LOAD 'age'")
        cur.execute('SET search_path = ag_catalog, "$user", public')
    c.commit()
    return c


def _delete_d1_with_a_writer_queued(kg, *, prepared: bool, hold_commit: bool = False) -> dict:
    """Run the real ``delete_drawers(["d1"])``; between its delete statement and its commit, start a Cypher
    writer on another connection and wait until ``pg_blocking_pids`` shows it waiting on the deleter. With
    ``prepared`` the writer's statement was prepared and run once before (a cached plan). With
    ``hold_commit`` the writer stays idle in its transaction after its statement until ``out["release"]()``
    is called (which commits it and closes the connections); otherwise that is done before returning."""
    import threading
    import time

    writer_conn, observer = _age_conn(), _age_conn()
    kw = {"prepare": True} if prepared else {}
    if prepared:
        with writer_conn.cursor() as cur:
            cur.execute(_WRITE_EDGE_TO_D1, **kw)
        writer_conn.commit()
    out: dict = {"blocked_by_deleter": False}
    held, statement_done = threading.Event(), threading.Event()
    if not hold_commit:
        held.set()

    def write_edge():
        try:
            with writer_conn.cursor() as cur:
                cur.execute(_WRITE_EDGE_TO_D1, **kw)
            statement_done.set()
            held.wait(30)
            writer_conn.commit()
            out["writer"] = "committed"
        except Exception as e:  # noqa: BLE001
            writer_conn.rollback()
            out["writer"] = e

    real = kg._conn
    threads: list = []

    class _Cur:
        def __init__(self, cur):
            self._cur = cur

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *a):
            return self._cur.__exit__(*a)

        def __getattr__(self, name):
            return getattr(self._cur, name)

        def execute(self, sql, params=None):
            r = self._cur.execute(sql, params)
            if sql.lstrip().upper().startswith("WITH V AS MATERIALIZED"):
                t = threading.Thread(target=write_edge)
                t.start()
                threads.append(t)
                end = time.monotonic() + 5
                while time.monotonic() < end and t.is_alive():
                    with observer.cursor() as oc:
                        oc.execute("SELECT pg_blocking_pids(%s)", (writer_conn.info.backend_pid,))
                        pids = oc.fetchone()[0]
                    observer.commit()
                    if real.info.backend_pid in pids:
                        out["blocked_by_deleter"] = True
                        break
                    time.sleep(0.02)
            return r

    class _Conn:
        def __getattr__(self, name):
            return getattr(real, name)

        def cursor(self):
            return _Cur(real.cursor())

    def release():
        held.set()
        for t in threads:
            t.join(10)
        writer_conn.close()
        observer.close()

    kg._conn = _Conn()
    try:
        out["deleted"] = kg.delete_drawers(["d1"])
    except BaseException:
        release()
        raise
    finally:
        kg._conn = real
    out["writer_ran"] = bool(threads)
    if hold_commit:
        out["statement_done"] = statement_done.wait(10)
        out["release"] = release
    else:
        release()
    return out


@pgmark
def test_a_fresh_edge_writer_queued_behind_the_delete_writes_nothing():
    """AGE takes the label-table lock while it parses a fresh statement, before the statement's snapshot: once
    let through, the writer no longer sees the deleted Drawer. Without the lock the writer is not blocked and
    commits an edge to the deleted vertex."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_drawer_with_an_edge(kg)
        out = _delete_d1_with_a_writer_queued(kg, prepared=False)
        assert out["writer_ran"] and out["deleted"] == 1, out
        assert out["blocked_by_deleter"], out
        assert out["writer"] == "committed", out
        assert _dangling_edges(kg) == 0
        assert _cypher_count(kg, "MATCH ()-[x]->()") == 0
    finally:
        kg.close()


@pgmark
def test_a_prepared_edge_writer_can_leave_a_dangling_edge_which_collection_removes():
    """A cached plan takes its label lock after its snapshot (measured 2026-12-11): the queued writer still
    sees the deleted Drawer and attaches an edge to it. The tombstone written by the delete lets
    collect_dangling_edges remove that edge."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_drawer_with_an_edge(kg)
        out = _delete_d1_with_a_writer_queued(kg, prepared=True)
        assert out["writer_ran"] and out["deleted"] == 1 and out["blocked_by_deleter"], out
        assert out["writer"] == "committed", out
        # AGE PG16 1.6.0: the cached plan locks after its snapshot. If an AGE upgrade makes this 0, the lock alone
        # covers prepared writers too; keep the collection tests by seeding the dangling edge by hand.
        assert _dangling_edges(kg) == 1, (
            "the AGE behaviour collection guards against was not reproduced"
        )

        assert kg.collect_dangling_edges() == {"marked": 1, "tombstones": 1, "edges": 1}
        assert _dangling_edges(kg) == 0
        assert kg.collect_dangling_edges() == {"marked": 0, "tombstones": 0, "edges": 0}
    finally:
        kg.close()


@pgmark
def test_a_tombstone_is_kept_while_a_writer_that_saw_its_vertex_is_still_in_its_transaction():
    """xreview round 4: the writer inserts its edge and then stays idle in its transaction. Collection must not
    forget the tombstone while that edge is uncommitted (it would never be found again); once the writer
    commits, the next collection removes the edge."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    out = None
    try:
        _one_drawer_with_an_edge(kg)
        out = _delete_d1_with_a_writer_queued(kg, prepared=True, hold_commit=True)
        assert out["deleted"] == 1 and out["blocked_by_deleter"] and out["statement_done"], out

        first = kg.collect_dangling_edges()
        assert first["marked"] == 1 and first["tombstones"] == 0, (
            first
        )  # the writer's transaction is still open
        assert _tombstone_count(kg) == 1

        out.pop("release")()  # the writer commits its edge to the deleted vertex
        assert out.get("writer") == "committed", out
        assert _dangling_edges(kg) == 1

        second = kg.collect_dangling_edges()
        assert second == {"marked": 0, "tombstones": 1, "edges": 1}, second
        assert _dangling_edges(kg) == 0 and _tombstone_count(kg) == 0
    finally:
        if out and "release" in out:
            out["release"]()
        kg.close()


@pgmark
def test_a_tombstone_committed_by_an_old_delete_transaction_waits_for_older_open_transactions():
    """xreview round 4: retirement is keyed to transactions, never to a clock. The delete's transaction is old
    when it commits; another transaction opened before that commit holds retirement back until it ends."""
    import time

    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    other = None
    try:
        _one_drawer_with_an_edge(kg)
        with kg._conn.cursor() as cur:
            cur.execute("SELECT 1")  # the delete's transaction starts here
        time.sleep(1.1)
        other = _age_conn()
        with other.cursor() as cur:
            cur.execute("SELECT 1")  # opened before the delete commits, left open
        assert kg.delete_drawers(["d1"], commit=False) == 1
        kg._conn.commit()

        first = kg.collect_dangling_edges()
        assert first["marked"] == 1 and first["tombstones"] == 0, first
        other.rollback()
        second = kg.collect_dangling_edges()
        assert second["tombstones"] == 1, second
        assert _tombstone_count(kg) == 0
    finally:
        if other is not None:
            other.close()
        kg.close()


def _tombstone_count(kg) -> int:
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    with kg._conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES}")
        n = cur.fetchone()[0]
    kg._conn.commit()
    return n


@pgmark
def test_tombstones_record_deleted_vertices_only_and_go_with_the_graph():
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        kg.clear()
        assert kg.collect_dangling_edges() == {}  # no tombstone table yet
        kg._run_cypher(
            "CREATE (:Drawer {id: 'a'}), (:Drawer {id: 'b'}), (:Drawer {id: 'keep'})", {}
        )
        with kg._conn.cursor() as cur:
            cur.execute(
                "SELECT d.id FROM mempalace_kg.\"Drawer\" d WHERE ((d.properties::text)::jsonb->>'id') IN ('a', 'b')"
            )
            doomed = sorted(str(r[0]) for r in cur.fetchall())
        kg._conn.commit()
        assert kg.delete_drawers(["a", "b", "never-filed"]) == 2
        with kg._conn.cursor() as cur:
            cur.execute(
                f"SELECT id::text FROM mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES} ORDER BY 1"
            )
            assert sorted(r[0] for r in cur.fetchall()) == doomed
        kg._conn.commit()
        kg.clear()  # drop_graph takes the tombstone table with the schema
        with kg._conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (f"mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES}",))
            assert cur.fetchone()[0] is None
        kg._conn.commit()
    finally:
        kg.close()


@pgmark
def test_delete_drawers_restores_the_callers_lock_timeout():
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_drawer_with_an_edge(kg)
        with kg._conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '2s'")
        assert kg.delete_drawers(["d1"], commit=False) == 1
        with kg._conn.cursor() as cur:
            cur.execute("SHOW lock_timeout")
            assert cur.fetchone()[0] == "2s"
        kg._conn.rollback()
    finally:
        kg.close()


@pgmark
def test_a_tombstone_committed_after_the_marking_waits_for_the_next_call():
    """Only marked tombstones retire. One committed between the mark and the retire statement has no
    mark, and a transaction that may have seen its vertex can still be open."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    deleter = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    other = None
    try:
        _one_drawer_with_an_edge(kg)
        kg._run_cypher("CREATE (:Drawer {id: 'd2'})", {})
        assert kg.delete_drawers(["d2"]) == 1  # the table exists and one tombstone is there to mark
        real = kg._with_conn_retry
        calls = []

        def after_mark(fn):
            r = real(fn)
            if not calls:  # right after the mark: a reader opens, then d1's delete commits
                nonlocal other
                other = _age_conn()
                with other.cursor() as cur:
                    cur.execute("SELECT 1")
                deleter.delete_drawers(["d1"])
            calls.append(fn)
            return r

        kg._with_conn_retry = after_mark
        out = kg.collect_dangling_edges()
        assert out["marked"] == 1, out
        with kg._conn.cursor() as cur:
            cur.execute(
                f"SELECT count(*) FROM mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES} WHERE mark IS NULL"
            )
            assert cur.fetchone()[0] == 1, "d1's tombstone was retired without being marked"
        kg._conn.commit()
    finally:
        if other is not None:
            other.close()
        deleter.close()
        kg.close()


@pgmark
def test_collection_upgrades_a_tombstone_table_from_an_earlier_shape():
    """xreview round 5: a tombstone table created before the mark column existed gets it, and its tombstones
    follow the normal mark-then-retire path."""
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    try:
        _one_drawer_with_an_edge(kg)
        with kg._conn.cursor() as cur:
            cur.execute(
                f"CREATE TABLE mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES}"
                " (id graphid PRIMARY KEY, deleted_at timestamptz NOT NULL DEFAULT now())"
            )
        kg._conn.commit()
        assert kg.delete_drawers(["d1"]) == 1
        assert kg.collect_dangling_edges() == {"marked": 1, "tombstones": 1, "edges": 0}
        assert _tombstone_count(kg) == 0
    finally:
        kg.close()


def _max_prepared_transactions() -> int:
    import psycopg

    with psycopg.connect(POSTGRES_DSN) as c:
        return int(c.execute("SHOW max_prepared_transactions").fetchone()[0])


@pgmark
def test_a_prepared_two_phase_transaction_holds_every_retirement_back():
    """xreview round 5: a writer that inserts its edge and then PREPAREs its transaction leaves the open-
    transaction view while its edge is still invisible. While any prepared transaction exists, nothing retires."""
    if _max_prepared_transactions() == 0:
        pytest.skip("max_prepared_transactions is 0: two-phase commit is off on this server")
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    writer = None
    try:
        _one_drawer_with_an_edge(kg)
        writer = _age_conn()
        with writer.cursor() as cur:  # saw d1 before the delete; it inserts its edge after
            cur.execute("SELECT 1")
        assert kg.delete_drawers(["d1"]) == 1
        with (
            kg._conn.cursor() as cur
        ):  # the edge a stale writer would write: seeded by hand, then 2PC-prepared
            cur.execute(
                "SELECT id FROM mempalace_kg.\"Entity\" WHERE ((properties::text)::jsonb->>'name') = 'E'"
            )
            entity = cur.fetchone()[0]
            cur.execute(f"SELECT id FROM mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES}")
            gone = cur.fetchone()[0]
        kg._conn.commit()
        with writer.cursor() as cur:
            cur.execute(
                'INSERT INTO mempalace_kg."MENTIONS" (start_id, end_id, properties)'
                " VALUES (%s::text::graphid, %s::text::graphid, '{}'::text::agtype)",
                (str(gone), str(entity)),
            )
            cur.execute("PREPARE TRANSACTION 'mp683'")
        writer.autocommit = True

        assert kg.collect_dangling_edges()["tombstones"] == 0
        assert _tombstone_count(kg) == 1
        with writer.cursor() as cur:
            cur.execute("COMMIT PREPARED 'mp683'")
        assert _dangling_edges(kg) == 1
        assert kg.collect_dangling_edges() == {"marked": 0, "tombstones": 1, "edges": 1}
        assert _dangling_edges(kg) == 0
    finally:
        if writer is not None:
            try:
                writer.autocommit = True
                writer.execute("ROLLBACK PREPARED 'mp683'")
            except Exception:  # noqa: BLE001
                pass
            writer.close()
        kg.close()


@pgmark
def test_a_writer_that_prepares_between_the_horizon_checks_holds_retirement_back():
    """xreview round 6: a writer with an uncommitted edge to a deleted vertex runs PREPARE TRANSACTION right
    after collection's first horizon check. Its vxid is then gone and it is listed as prepared; with the vxid
    check first and the prepared check after, nothing retires until COMMIT PREPARED makes its edge visible."""
    if _max_prepared_transactions() == 0:
        pytest.skip("max_prepared_transactions is 0: two-phase commit is off on this server")
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    kg = KnowledgeGraphAGE(dsn=POSTGRES_DSN)
    writer = None
    try:
        _one_drawer_with_an_edge(kg)
        writer = _age_conn()
        with writer.cursor() as cur:  # open before the delete commits, so it is in the mark
            cur.execute("SELECT 1")
        assert kg.delete_drawers(["d1"]) == 1
        with kg._conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM mempalace_kg.\"Entity\" WHERE ((properties::text)::jsonb->>'name') = 'E'"
            )
            entity = cur.fetchone()[0]
            cur.execute(f"SELECT id FROM mempalace_kg.{KnowledgeGraphAGE.TOMBSTONES}")
            gone = cur.fetchone()[0]
        kg._conn.commit()
        with writer.cursor() as cur:
            cur.execute(
                'INSERT INTO mempalace_kg."MENTIONS" (start_id, end_id, properties)'
                " VALUES (%s::text::graphid, %s::text::graphid, '{}'::text::agtype)",
                (str(gone), str(entity)),
            )

        real = kg._conn
        fired = []

        class _Cur:
            def __init__(self, cur):
                self._cur = cur

            def __enter__(self):
                self._cur.__enter__()
                return self

            def __exit__(self, *a):
                return self._cur.__exit__(*a)

            def __getattr__(self, name):
                return getattr(self._cur, name)

            def execute(self, sql, params=None):
                r = self._cur.execute(sql, params)
                q = sql.lstrip().upper()
                if (
                    not fired
                    and q.startswith("SELECT")
                    and ("PG_LOCKS" in q or "PG_PREPARED_XACTS" in q)
                ):
                    with writer.cursor() as wc:
                        wc.execute("PREPARE TRANSACTION 'mp683b'")
                    fired.append(q)
                return r

        class _Conn:
            def __getattr__(self, name):
                return getattr(real, name)

            def cursor(self):
                return _Cur(real.cursor())

        kg._conn = _Conn()
        try:
            first = kg.collect_dangling_edges()
        finally:
            kg._conn = real
        assert fired, "no horizon check ran"
        assert first["marked"] == 1 and first["tombstones"] == 0, first
        assert _tombstone_count(kg) == 1

        writer.autocommit = True
        with writer.cursor() as cur:
            cur.execute("COMMIT PREPARED 'mp683b'")
        assert _dangling_edges(kg) == 1
        assert kg.collect_dangling_edges() == {"marked": 0, "tombstones": 1, "edges": 1}
        assert _dangling_edges(kg) == 0
    finally:
        if writer is not None:
            try:
                writer.autocommit = True
                writer.execute("ROLLBACK PREPARED 'mp683b'")
            except Exception:  # noqa: BLE001
                pass
            writer.close()
        kg.close()
