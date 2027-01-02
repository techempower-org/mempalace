"""A wing-filtered AGE backfill on a real AGE builds only that wing's structure.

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


def _pairs(kg):
    rows = kg._run_cypher(
        "MATCH (a:Wing)-[e:SHARED_VIA]->(b:Wing) RETURN a.name AS a, b.name AS b", {}, fetch=True
    )
    return sorted((kg._unwrap_agtype(r[0]), kg._unwrap_agtype(r[1])) for r in rows)


# review 8269522791 on #875 (row 1): a wing's new drawer in a room another wing holds makes a tunnel, and a
# filtered run must draw it (main's full rebuild did; an unfiltered pass is skipped while palace:ALL is marked)
def test_a_filtered_run_draws_the_tunnels_its_new_shared_room_makes(kg):
    from mempalace.palace_graph_age import populate_from_postgres

    _sql([(f'DELETE FROM "{TABLE}" WHERE id = %s', ("p1",))])  # probe holds only probe-only
    populate_from_postgres(kg, dsn=POSTGRES_DSN, table_name=TABLE, skip_drawers=True)
    assert _pairs(kg) == [("alpha", "beta")]

    _sql(
        [
            (
                f'INSERT INTO "{TABLE}" (id, document, wing, room) VALUES (%s, %s, %s, %s)',
                ("p1", "text", "probe", "shared"),
            )
        ]
    )
    first = populate_from_postgres(
        kg, dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_drawers=True
    )
    assert _pairs(kg) == [("alpha", "beta"), ("alpha", "probe"), ("beta", "probe")]
    assert first["shared_via_edges"] == 2  # review 8269820366 (row 5): edges written

    # a second filtered run adds nothing, and says so
    again = populate_from_postgres(
        kg, dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_drawers=True
    )
    assert _pairs(kg) == [("alpha", "beta"), ("alpha", "probe"), ("beta", "probe")]
    assert again["shared_via_edges"] == 0


# review 8269820366 on #875 (row 4): the filtered pass picks its via room in code-point order, an unfiltered pass
# in its SQL's order; an unfiltered pass that MERGEd on via_room drew a twin beside the filtered tunnel.
# "Zeta" sorts first by code point, "alpha" first under a natural-language collation.
def test_a_later_unfiltered_pass_adds_no_twin_beside_a_filtered_tunnel(kg):
    from mempalace.palace_graph_age import populate_from_postgres

    insert = f'INSERT INTO "{TABLE}" (id, document, wing, room) VALUES (%s, %s, %s, %s)'
    rooms = ["Zeta", "alpha", "mu"]
    _sql([(insert, (f"o{i}", "text", "omega", r)) for i, r in enumerate(rooms)])
    populate_from_postgres(kg, dsn=POSTGRES_DSN, table_name=TABLE, skip_drawers=True)
    pair = "(:Wing {name: 'omega'})-[e:SHARED_VIA]-(:Wing {name: 'probe'})"
    assert _count(kg, pair) == 0

    _sql([(insert, (f"q{i}", "text", "probe", r)) for i, r in enumerate(rooms)])
    populate_from_postgres(
        kg, dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_drawers=True
    )
    assert _count(kg, pair) == 1
    populate_from_postgres(kg, dsn=POSTGRES_DSN, table_name=TABLE, skip_drawers=True)
    assert _count(kg, pair) == 1, "the unfiltered pass drew a twin through another room"


def test_a_filtered_run_adds_no_second_edge_beside_an_existing_tunnel(kg):
    # An unfiltered pass picks a pair's via_room by its own room order; a filtered run must not add a second
    # edge for the same pair through another room, in either direction.
    from mempalace.palace_graph_age import populate_from_postgres

    populate_from_postgres(kg, dsn=POSTGRES_DSN, table_name=TABLE, skip_drawers=True)
    kg._run_cypher(
        "MATCH (a:Wing {name: $a}), (b:Wing {name: $b}) MATCH (a)-[e:SHARED_VIA]->(b) DELETE e",
        {"a": "alpha", "b": "probe"},
    )
    kg._run_cypher(
        "MATCH (a:Wing {name: $a}), (b:Wing {name: $b}) CREATE (b)-[:SHARED_VIA {via_room: $room}]->(a)",
        {"a": "alpha", "b": "probe", "room": "an-older-room"},
    )
    populate_from_postgres(
        kg, dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_drawers=True
    )
    assert _pairs(kg) == [("alpha", "beta"), ("beta", "probe"), ("probe", "alpha")]


def test_a_wing_filter_builds_only_that_wings_structure_and_no_tunnel(kg):
    from mempalace.palace_graph_age import populate_from_postgres

    populate_from_postgres(
        kg, dsn=POSTGRES_DSN, table_name=TABLE, wing_filter="probe", skip_drawers=True
    )
    assert _names(kg, "Wing") == ["probe"]
    assert _names(kg, "Room") == ["probe-only", "shared"]
    assert _count(kg, "(:Wing)-[e:CONTAINS]->(:Room)") == 2
    # alpha and beta are not in the graph: a filtered run builds no other wing, so no tunnel can be drawn to them
    assert _count(kg, "(:Wing)-[e:SHARED_VIA]->(:Wing)") == 0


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
