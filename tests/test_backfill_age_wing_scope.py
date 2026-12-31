"""A wing-filtered AGE backfill builds only that wing's palace structure (Flow 68fc6e29).

``backfill(wing_filter=...)`` scoped its entity phase to the wing, but its palace phase called
``populate_from_postgres`` with no wing: every wing's Wing and Room nodes, every Wing-CONTAINS-Room edge
and every SHARED_VIA tunnel (a ``MATCH (a:Wing), (b:Wing)`` per wing pair) were MERGEd again. A
31-drawer probe wing ran for 15+ minutes on the production palace. Now the structure pass reads only
the wing's rooms, and skips the tunnels, which are cross-wing by nature; an unfiltered run builds them.

DSN-free: a fake driver answers the drawer-table queries from a list of rows, and a fake graph records
every cypher statement. ``tests/test_backfill_age_wing_scope_live.py`` runs the same on a real AGE.
"""

from unittest.mock import MagicMock, patch

import pytest

from mempalace import backfill_age, palace_graph_age

# (id, wing, room): "shared" is in all three wings, so an unfiltered pass makes 3 tunnels from it.
DRAWERS = [
    ("p1", "probe", "shared"),
    ("p2", "probe", "probe-only"),
    ("a1", "alpha", "shared"),
    ("a2", "alpha", "alpha-only"),
    ("b1", "beta", "shared"),
    ("b2", "beta", "beta-room"),
    ("b3", "beta", "alpha-only"),
]


class _Cursor:
    def __init__(self, log):
        self.log = log
        self.rows = []
        self.itersize = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append((" ".join(sql.split()), tuple(params or ())))
        rows = DRAWERS
        if "wing = %s" in sql:
            rows = [d for d in rows if d[1] == params[-1]]
        if "array_agg" in sql:
            by_room: dict = {}
            for _id, wing, room in rows:
                by_room.setdefault(room, set()).add(wing)
            self.rows = [(room, sorted(wings)) for room, wings in sorted(by_room.items())]
        else:
            self.rows = list(rows)

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _Conn:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self, name=None):
        return _Cursor(self.log)

    def close(self):
        pass


class _Graph:
    def __init__(self):
        self.cypher = []

    def _run_cypher(self, cypher, params=None, fetch=False):
        self.cypher.append((" ".join(cypher.split()), dict(params or {})))
        return []


def _populate(**kw):
    sql_log = []
    fake_pg = MagicMock()
    fake_pg.connect.side_effect = lambda dsn: _Conn(sql_log)
    graph = _Graph()
    with patch("mempalace.backends.postgres._load_psycopg2", return_value=(fake_pg, None)):
        counters = palace_graph_age.populate_from_postgres(
            graph, dsn="postgresql://fake/none", **kw
        )
    return counters, graph.cypher, sql_log


def _merged(cypher, label):
    return sorted(
        p["name"] for c, p in cypher if c.startswith(f"MERGE ({label[0].lower()}:{label} ")
    )


def test_a_wing_filter_builds_only_that_wings_wing_and_rooms():
    counters, cypher, _ = _populate(wing_filter="probe", skip_drawers=True)
    assert _merged(cypher, "Wing") == ["probe"]
    assert _merged(cypher, "Room") == ["probe-only", "shared"]
    contains = [p for c, p in cypher if "MERGE (w)-[:CONTAINS]->(r)" in c]
    assert sorted((p["wing"], p["room"]) for p in contains) == [
        ("probe", "probe-only"),
        ("probe", "shared"),
    ]
    assert counters["wings"] == 1 and counters["rooms"] == 2 and counters["contains_edges"] == 2


def test_a_wing_filter_makes_no_tunnel():
    counters, cypher, _ = _populate(wing_filter="probe", skip_drawers=True)
    assert not [c for c, _ in cypher if "SHARED_VIA" in c]
    assert counters["shared_via_edges"] == 0


def test_a_wing_filter_reads_only_that_wing_from_the_drawer_table():
    _, _, sql_log = _populate(wing_filter="probe", skip_drawers=False)
    assert sql_log, "no drawer-table query was made"
    for sql, params in sql_log:
        assert "wing = %s" in sql and params[-1] == "probe", sql


def test_a_wing_filter_with_drawers_builds_only_that_wings_drawers():
    counters, cypher, _ = _populate(wing_filter="probe", skip_drawers=False)
    drawers = sorted(p["id"] for c, p in cypher if c.startswith("MERGE (d:Drawer "))
    assert drawers == ["p1", "p2"]
    assert counters["drawers"] == 2


def test_without_a_filter_every_wing_room_and_tunnel_is_built():
    # Control: the unfiltered pass is unchanged.
    counters, cypher, sql_log = _populate(skip_drawers=True)
    assert _merged(cypher, "Wing") == ["alpha", "beta", "probe"]
    assert _merged(cypher, "Room") == ["alpha-only", "beta-room", "probe-only", "shared"]
    tunnels = sorted((p["a"], p["b"], p["room"]) for c, p in cypher if "SHARED_VIA" in c)
    # One edge per wing pair: alpha-beta is made via alpha-only (first in room order), not again via shared.
    assert tunnels == [
        ("alpha", "beta", "alpha-only"),
        ("alpha", "probe", "shared"),
        ("beta", "probe", "shared"),
    ]
    assert counters["shared_via_edges"] == 3
    assert all("wing = %s" not in sql for sql, _ in sql_log)


@pytest.mark.parametrize("wing", ["probe", None])
def test_backfill_hands_its_wing_filter_to_the_palace_phase(wing):
    with (
        patch.object(backfill_age, "KnowledgeGraphAGE", MagicMock()),
        patch("mempalace.backends.postgres._load_psycopg2", return_value=(MagicMock(), None)),
        patch.object(backfill_age, "_ensure_checkpoint_table"),
        patch.object(backfill_age, "_checkpoint_done", return_value=False),
        patch.object(backfill_age, "_checkpoint_mark") as mark,
        patch.object(backfill_age, "populate_from_postgres", return_value={"wings": 1}) as populate,
    ):
        backfill_age.backfill(dsn="postgresql://fake/none", wing_filter=wing, skip_entities=True)
    populate.assert_called_once()
    assert populate.call_args.kwargs.get("wing_filter") == wing
    mark.assert_called_once()
    assert mark.call_args.args[1:] == ("palace", f"palace:{wing or 'ALL'}")
