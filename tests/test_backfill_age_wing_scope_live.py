"""A wing-filtered AGE backfill on a real AGE builds only that wing's structure (Flow 68fc6e29).

Needs Postgres with Apache AGE: set ``TEST_POSTGRES_DSN`` (the test-postgres CI job does). It uses a
drawer table of its own and clears the ``mempalace_kg`` graph before and after, as the other AGE tests
do. ``tests/test_backfill_age_wing_scope.py`` is the DSN-free half.
"""

import os

import pytest

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    not POSTGRES_DSN, reason="set TEST_POSTGRES_DSN to run the AGE backfill wing-scope tests"
)

TABLE = "bfw_scope_drawers"
DRAWERS = [
    ("p1", "probe", "shared"),
    ("p2", "probe", "probe-only"),
    ("a1", "alpha", "shared"),
    ("a2", "alpha", "alpha-only"),
    ("b1", "beta", "shared"),
    ("b2", "beta", "beta-room"),
    ("b3", "beta", "alpha-only"),
]


def _sql(statements):
    from mempalace.backends.postgres import _load_psycopg2

    psycopg2, _ = _load_psycopg2()
    conn = psycopg2.connect(POSTGRES_DSN)
    try:
        with conn:
            with conn.cursor() as cur:
                for sql, params in statements:
                    cur.execute(sql, params)
    finally:
        conn.close()


@pytest.fixture
def kg():
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    _sql(
        [
            (f'DROP TABLE IF EXISTS "{TABLE}"', None),
            (
                f'CREATE TABLE "{TABLE}" (id text PRIMARY KEY, document text, wing text, room text)',
                None,
            ),
        ]
        + [
            (
                f'INSERT INTO "{TABLE}" (id, document, wing, room) VALUES (%s, %s, %s, %s)',
                (i, "text", w, r),
            )
            for i, w, r in DRAWERS
        ]
    )
    graph = KnowledgeGraphAGE(POSTGRES_DSN)
    graph.clear()
    try:
        yield graph
    finally:
        graph.clear()
        graph.close()
        _sql([(f'DROP TABLE IF EXISTS "{TABLE}"', None)])


def _names(kg, label):
    rows = kg._run_cypher(f"MATCH (n:{label}) RETURN n.name AS name", {}, fetch=True)
    return sorted(kg._unwrap_agtype(r[0]) for r in rows)


def _count(kg, pattern):
    rows = kg._run_cypher(f"MATCH {pattern} RETURN count(e) AS n", {}, fetch=True)
    return int(kg._unwrap_agtype(rows[0][0]))


def test_a_wing_filter_builds_only_that_wings_structure_and_no_tunnel(kg):
    from mempalace.palace_graph_age import populate_from_postgres

    counters = populate_from_postgres(
        kg, dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_drawers=True
    )
    assert _names(kg, "Wing") == ["probe"]
    assert _names(kg, "Room") == ["probe-only", "shared"]
    assert _count(kg, "(:Wing)-[e:CONTAINS]->(:Room)") == 2
    assert _count(kg, "(:Wing)-[e:SHARED_VIA]->(:Wing)") == 0
    assert counters["shared_via_edges"] == 0


def test_an_unfiltered_pass_still_builds_every_wing_and_tunnel(kg):
    from mempalace.palace_graph_age import populate_from_postgres

    populate_from_postgres(kg, dsn=POSTGRES_DSN, table_name=TABLE, skip_drawers=True)
    assert _names(kg, "Wing") == ["alpha", "beta", "probe"]
    assert _count(kg, "(:Wing)-[e:SHARED_VIA]->(:Wing)") == 3


def test_a_wing_filtered_backfill_builds_only_that_wing(kg):
    from mempalace.backfill_age import backfill

    backfill(
        dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_entities=True, restart=True
    )
    assert _names(kg, "Wing") == ["probe"]
    assert _count(kg, "(:Wing)-[e:SHARED_VIA]->(:Wing)") == 0
