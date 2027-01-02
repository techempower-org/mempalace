"""PostgresCollection.delete_where_keys_absent is one conditional DELETE, with no server (the statement it sends).

The miner's cleanups use it to spare a drawer that holds a judgment (CodeRabbit 6513966476 on #822): the keys must
be tested by the DELETE itself, not by a read before it, or a verdict committed between the two is deleted with its
drawer. The live behaviour is in test_backends_postgres.py (needs TEST_POSTGRES_DSN).
"""

from __future__ import annotations

import mempalace.backends.postgres as pg


class _Sql:
    """Enough of psycopg2.sql to render a statement as text."""

    class SQL:
        def __init__(self, text):
            self.text = text

        def format(self, *parts):
            return _Sql.SQL(self.text.format(*(str(p) for p in parts)))

        def join(self, parts):
            return _Sql.SQL(self.text.join(str(p) for p in parts))

        def __str__(self):
            return self.text

    class Placeholder:
        def __str__(self):
            return "%s"

    class Identifier:
        def __init__(self, name):
            self.name = name

        def __str__(self):
            return f'"{self.name}"'


class _Cur:
    def __init__(self, returned):
        self.returned = returned
        self.sent = []

    def execute(self, q, params=None):
        self.sent.append((str(q), params))

    def fetchall(self):
        return [(i,) for i in self.returned]


def _collection(monkeypatch, cur):
    monkeypatch.setattr(pg, "_load_psycopg2", lambda: (None, _Sql))
    col = pg.PostgresCollection.__new__(pg.PostgresCollection)
    col.table_name = "drawers"
    monkeypatch.setattr(col, "_ensure_setup", lambda create=False: None, raising=False)
    monkeypatch.setattr(col, "_cursor", lambda: cur, raising=False)
    return col


def test_the_keys_are_tested_in_the_delete_and_the_hook_gets_what_it_returned(monkeypatch):
    cur = _Cur(returned=["a"])
    col = _collection(monkeypatch, cur)
    seen = []
    col._kg_deletethrough = lambda drawer_ids: seen.append(drawer_ids)
    col.delete_where_keys_absent(["a", "b"], ("judged_class", "judged_at", "judges"))
    assert cur.sent == [
        (
            'DELETE FROM "drawers" WHERE id IN (%s, %s) AND NOT (metadata ?| %s::text[]) RETURNING id',
            ["a", "b", ["judged_class", "judged_at", "judges"]],
        )
    ]
    assert seen == [["a"]], "the hook gets the ids the DELETE took, not the ids asked for"


def test_no_ids_sends_nothing(monkeypatch):
    cur = _Cur(returned=[])
    _collection(monkeypatch, cur).delete_where_keys_absent([], ("judged_at",))
    assert cur.sent == []


def test_the_embedding_wrapper_hands_it_to_the_inner_collection():
    # without the forward, BaseCollection's read-then-delete default would run on the wrapper instead, and a
    # postgres collection behind it would lose the one-statement delete
    from mempalace.backends import embedding_wrapper as ew

    calls = []

    class _Inner:
        def delete_where_keys_absent(self, ids, keys):
            calls.append((ids, keys))

    ew.EmbeddingCollection(_Inner()).delete_where_keys_absent(["a"], ("judged_at",))
    assert calls == [(["a"], ("judged_at",))]


import pytest  # noqa: E402


@pytest.mark.parametrize(
    "keys, named",
    [
        (("wing",), ["wing"]),
        (("judged_at", "room"), ["room"]),
        (("room", "wing"), ["room", "wing"]),
    ],
)
def test_wing_or_room_is_refused_and_named(monkeypatch, keys, named):
    # wing and room live in columns, not in the metadata JSON: a DELETE testing them there would read every row
    # as lacking them and delete it
    cur = _Cur(returned=["a"])
    col = _collection(monkeypatch, cur)
    with pytest.raises(ValueError) as err:
        col.delete_where_keys_absent(["a"], keys)
    for name in named:
        assert name in str(err.value)
    assert cur.sent == [], "nothing may be sent when the keys are refused"
