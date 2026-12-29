"""``replace_wing`` writes only the difference (the recompute after every mine).

The recompute used to DELETE the wing and re-INSERT every pair, so a mine that changed nothing
still rewrote every hallway row of its wing: about 342K rows for the largest wing measured. These
tests run the real ``compute_hallways_for_wing`` against the real ``PostgresHallwayStore``, whose
connection is an in-memory table that applies the statements the store sends, and count the rows
written.

The live test at the bottom runs the same property against a real postgres when
``TEST_POSTGRES_DSN`` is set, and checks it with ``xmin``: a row postgres did not rewrite keeps
its ``xmin``.
"""

import json
import os
import secrets

import pytest

from mempalace import hallway_store as hs
from mempalace import hallways as hallways_mod

TABLE = hs.HALLWAY_TABLE
COLUMNS = (*hs._PROMOTED, "dynamics", "extra")


# ---------------------------------------------------------------------------
# An in-memory table that applies what the store sends
# ---------------------------------------------------------------------------


class _Table:
    def __init__(self):
        self.rows = {}  # id -> dict of COLUMNS, as psycopg hands them back (jsonb decoded)
        self.writes = []  # ("insert" | "delete", id) per row written, committed or not
        self.statements = 0  # every statement sent, on any connection


class _UniqueViolation(Exception):
    """What the driver raises when a plain INSERT meets a key already stored."""

    sqlstate = "23505"


class _Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.result = []
        self.itersize = None
        self.rowcount = -1
        self.returning = False

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        self.conn.table.statements += 1
        rows = self.conn.view()
        if text.startswith("SELECT pg_advisory_xact_lock"):
            self.result = [(None,)]
        elif text == f"SELECT {', '.join(COLUMNS)} FROM {TABLE} WHERE wing = %s":
            self.result = [
                tuple(r[c] for c in COLUMNS) for r in rows.values() if r["wing"] == params[0]
            ]
        elif text.startswith(f"SELECT entity_a, entity_b, dynamics FROM {TABLE} WHERE wing = %s"):
            self.result = [
                (r["entity_a"], r["entity_b"], r["dynamics"])
                for r in rows.values()
                if r["wing"] == params[0]
            ]
        elif text.startswith(
            f"DELETE FROM {TABLE} WHERE wing = %s"
        ):  # the whole-wing swap this replaced
            for hallway_id in [k for k, r in rows.items() if r["wing"] == params[0]]:
                del rows[hallway_id]
                self.conn.table.writes.append(("delete", hallway_id))
        elif text.startswith(f"DELETE FROM {TABLE} WHERE id = ANY(%s)"):
            for hallway_id in params[0]:
                if rows.pop(hallway_id, None) is not None:
                    self.conn.table.writes.append(("delete", hallway_id))
        elif text.startswith(f"INSERT INTO {TABLE}"):
            # One or more VALUES rows; a plain INSERT, or an upsert that may RETURN the ids.
            upsert = " ON CONFLICT (id) DO UPDATE " in text
            same_wing = f"WHERE {TABLE}.wing = EXCLUDED.wing" in text
            self.returning = text.endswith("RETURNING id")
            self.result, self.rowcount = [], 0
            for at in range(0, len(params), len(COLUMNS)):
                row = dict(zip(COLUMNS, params[at : at + len(COLUMNS)]))
                for column in ("rooms", "dynamics", "extra"):
                    row[column] = json.loads(row[column])
                held = rows.get(row["id"])
                if held is not None and not upsert:
                    raise _UniqueViolation(row["id"])
                if held is not None and same_wing and held["wing"] != row["wing"]:
                    continue  # ON CONFLICT ... DO UPDATE ... WHERE false: nothing written
                rows[row["id"]] = row
                self.conn.table.writes.append(("insert", row["id"]))
                self.rowcount += 1
                if self.returning:
                    self.result.append((row["id"],))
        else:
            raise AssertionError(f"the fake table does not model: {text[:80]}")
        if self.conn.autocommit:
            self.conn.table.rows = rows

    def fetchall(self):
        if self.returning and self.conn.dict_rows:
            return [{"id": r[0]} for r in self.result]
        return list(self.result)

    def fetchone(self):
        return self.result[0] if self.result else None

    def __iter__(self):
        if self.conn.dict_rows:  # psycopg's dict_row: each row maps column name to value
            return iter([dict(zip(COLUMNS, r)) for r in self.result])
        return iter(list(self.result))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, table, dict_rows=False):
        self.table = table
        self.autocommit = True
        self.pending = None
        self.dict_rows = dict_rows

    def view(self):
        if self.autocommit:
            return {k: dict(v) for k, v in self.table.rows.items()}
        if self.pending is None:
            self.pending = {k: dict(v) for k, v in self.table.rows.items()}
        return self.pending

    def cursor(self, name=None):
        return _Cursor(self)

    def commit(self):
        if self.pending is not None:
            self.table.rows = self.pending
        self.pending = None

    def rollback(self):
        self.pending = None

    def close(self):
        pass


@pytest.fixture()
def table(monkeypatch):
    t = _Table()
    store = hs.PostgresHallwayStore(dsn="postgresql://fake/db")
    monkeypatch.setattr(store, "_connect", lambda: _Conn(t))
    monkeypatch.setattr(hallways_mod, "_hallway_store", lambda config=None: store)
    t.store = store
    return t


class _Col:
    def __init__(self, metadatas):
        self._metadatas = metadatas

    def count(self):
        return len(self._metadatas)

    def get(self, where=None, limit=None, offset=0, include=None):
        rows = self._metadatas
        if where and "wing" in where:
            rows = [m for m in rows if m.get("wing") == where["wing"]]
        return {"metadatas": rows[offset : offset + (limit or len(rows))]}


def _drawers(wing="kiyo", **pairs):
    """``Aya_Lumi=3`` -> three drawers in ``wing`` that name Aya and Lumi."""
    out = []
    for key, n in pairs.items():
        a, b = key.split("_")
        out += [{"wing": wing, "room": "diary", "entities": f"{a};{b}"}] * n
    return out


def _recompute(drawers, wing="kiyo"):
    return hallways_mod.compute_hallways_for_wing(wing, col=_Col(drawers), min_count=2)


def _snapshot(table):
    return {k: dict(v) for k, v in table.rows.items()}


# ---------------------------------------------------------------------------
# The property: an identical recompute writes nothing
# ---------------------------------------------------------------------------


def test_an_identical_recompute_writes_no_rows(table):
    """The case that runs after every mine that changed nothing in the wing's entities."""
    drawers = _drawers(Aya_Lumi=3, Aya_Kiyo=2, Lumi_Kiyo=4)
    _recompute(drawers)
    assert len(table.rows) == 3
    before = _snapshot(table)
    table.writes.clear()

    _recompute(drawers)

    assert table.writes == [], "an identical recompute must write 0 rows"
    assert _snapshot(table) == before, "and leave every column, created_at included, as it was"


def test_a_changed_pair_is_updated_once_and_keeps_its_created_at(table):
    _recompute(_drawers(Aya_Lumi=3, Aya_Kiyo=2))
    first = _snapshot(table)
    table.writes.clear()

    _recompute(_drawers(Aya_Lumi=4, Aya_Kiyo=2))

    changed = hallways_mod._hallway_id("kiyo", "Aya", "Lumi")
    assert table.writes == [("insert", changed)], "only the pair whose count moved is written"
    assert table.rows[changed]["co_occurrence_count"] == 4
    assert "4 drawers" in table.rows[changed]["label"]
    assert table.rows[changed]["created_at"] == first[changed]["created_at"], (
        "an updated pair keeps the time it first appeared"
    )


def test_a_pair_whose_rooms_change_at_the_same_count_is_updated(table):
    """Every stored column is compared, not just the count."""
    _recompute(_drawers(Aya_Lumi=3))
    table.writes.clear()
    moved = _drawers(Aya_Lumi=2) + [{"wing": "kiyo", "room": "letters", "entities": "Aya;Lumi"}]

    _recompute(moved)

    hallway_id = hallways_mod._hallway_id("kiyo", "Aya", "Lumi")
    assert table.writes == [("insert", hallway_id)]
    assert table.rows[hallway_id]["rooms"] == ["diary", "letters"]


def test_a_pair_that_falls_below_min_count_is_deleted_and_the_rest_untouched(table):
    _recompute(_drawers(Aya_Lumi=3, Aya_Kiyo=2))
    table.writes.clear()

    _recompute(_drawers(Aya_Lumi=3, Aya_Kiyo=1))

    assert table.writes == [("delete", hallways_mod._hallway_id("kiyo", "Aya", "Kiyo"))]
    assert set(table.rows) == {hallways_mod._hallway_id("kiyo", "Aya", "Lumi")}


def test_a_new_pair_is_inserted_and_the_rest_untouched(table):
    _recompute(_drawers(Aya_Lumi=3))
    table.writes.clear()

    _recompute(_drawers(Aya_Lumi=3, Lumi_Kiyo=2))

    assert table.writes == [("insert", hallways_mod._hallway_id("kiyo", "Kiyo", "Lumi"))]
    assert len(table.rows) == 2


def test_dynamics_written_since_the_last_recompute_survive_without_a_rewrite(table):
    """Use accumulates strength and access_count between mines; the recompute carries them over."""
    drawers = _drawers(Aya_Lumi=3)
    _recompute(drawers)
    hallway_id = hallways_mod._hallway_id("kiyo", "Aya", "Lumi")
    table.rows[hallway_id]["dynamics"] = dict(
        table.rows[hallway_id]["dynamics"], strength=0.91, access_count=7
    )
    table.writes.clear()

    _recompute(drawers)

    assert table.writes == []
    assert table.rows[hallway_id]["dynamics"]["strength"] == 0.91
    assert table.rows[hallway_id]["dynamics"]["access_count"] == 7


def test_an_empty_recompute_still_clears_the_wing(table):
    """A wing whose pairs all fell below min_count must end with no rows, as before."""
    _recompute(_drawers(Aya_Lumi=3, Aya_Kiyo=2))

    _recompute(_drawers(Aya_Lumi=1))

    assert table.rows == {}


def test_other_wings_are_neither_read_into_the_diff_nor_written(table):
    _recompute(_drawers(wing="other", Aya_Lumi=3), wing="other")
    other = _snapshot(table)
    table.writes.clear()

    _recompute(_drawers(Aya_Lumi=3, Aya_Kiyo=2))
    _recompute(_drawers(Aya_Kiyo=2))

    assert all(hallway_id not in other for _kind, hallway_id in table.writes)
    assert {k: v for k, v in table.rows.items() if k in other} == other


def test_replace_wing_reports_what_it_wrote(table):
    record = {
        "id": "hallway_kiyo_Aya_Lumi_x",
        "wing": "kiyo",
        "entity_a": "Aya",
        "entity_b": "Lumi",
        "co_occurrence_count": 3,
        "rooms": ["diary"],
        "label": "l",
        "created_at": "2026-01-01T00:00:00+00:00",
        "created_by": "auto",
    }
    assert table.store.replace_wing("kiyo", [record]) == {
        "inserted": 1,
        "updated": 0,
        "deleted": 0,
        "unchanged": 0,
    }
    assert table.store.replace_wing("kiyo", [dict(record, created_at="later")]) == {
        "inserted": 0,
        "updated": 0,
        "deleted": 0,
        "unchanged": 1,
    }
    assert table.store.replace_wing("kiyo", [dict(record, co_occurrence_count=4)]) == {
        "inserted": 0,
        "updated": 1,
        "deleted": 0,
        "unchanged": 0,
    }
    assert table.store.replace_wing("kiyo", []) == {
        "inserted": 0,
        "updated": 0,
        "deleted": 1,
        "unchanged": 0,
    }


def test_a_stored_row_with_null_json_columns_compares_equal_to_empty(table):
    """Rows written before the dynamics/extra columns were filled hold NULL there."""
    record = {
        "id": "hallway_kiyo_Aya_Lumi_x",
        "wing": "kiyo",
        "entity_a": "Aya",
        "entity_b": "Lumi",
        "co_occurrence_count": 3,
        "rooms": [],
        "label": "l",
        "created_at": "t0",
        "created_by": "auto",
    }
    table.store.replace_wing("kiyo", [record])
    for column in ("rooms", "dynamics", "extra"):
        table.rows[record["id"]][column] = None
    table.writes.clear()

    assert table.store.replace_wing("kiyo", [record])["unchanged"] == 1
    assert table.writes == []


def test_a_caller_connection_with_dict_rows_reads_the_stored_ids(table):
    """A caller may pass a connection whose rows are dicts (psycopg's dict_row). The diff must
    read the stored id and created_at, not the column names."""
    captured = {}
    replace_wing = table.store.replace_wing

    def spy(wing, records, *args, **kwargs):
        captured["records"] = records
        return replace_wing(wing, records, *args, **kwargs)

    table.store.replace_wing = spy
    _recompute(_drawers(Aya_Lumi=3, Aya_Kiyo=2))
    del table.store.replace_wing
    assert len(table.rows) == 2
    conn = _Conn(table, dict_rows=True)
    conn.autocommit = False  # a caller's connection must be inside a transaction
    table.writes.clear()

    counts = table.store.replace_wing("kiyo", captured["records"], conn=conn)

    assert counts == {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 2}
    assert table.writes == [], "an identical replace on the caller's connection writes 0 rows"

    counts = table.store.replace_wing("kiyo", [], conn=conn)
    conn.commit()

    assert counts["deleted"] == 2
    assert table.rows == {}, "an empty replace clears the wing by its real ids"


def _kiyo_record(**over):
    record = {
        "id": "hallway_kiyo_Aya_Lumi_x",
        "wing": "kiyo",
        "entity_a": "Aya",
        "entity_b": "Lumi",
        "co_occurrence_count": 3,
        "rooms": ["diary"],
        "label": "l",
        "created_at": "t0",
        "created_by": "auto",
    }
    record.update(over)
    return record


_FULL = dict(strength=0.5, stability=1.0, last_activated="t0", access_count=1, note="n")


@pytest.mark.parametrize(
    "column, change",
    [
        ("entity_a", {"entity_a": "Aya B"}),
        ("entity_b", {"entity_b": "Lumi B"}),
        ("co_occurrence_count", {"co_occurrence_count": 4}),
        ("rooms", {"rooms": ["letters", "diary"]}),  # the same rooms in another order
        ("label", {"label": "another label"}),
        ("created_by", {"created_by": "someone"}),
        ("dynamics", {"access_count": 2}),
        ("extra", {"note": "another note"}),
    ],
)
def test_a_pair_that_differs_in_one_column_alone_is_updated(table, column, change):
    record = _kiyo_record(rooms=["diary", "letters"], **_FULL)
    other = _kiyo_record(id="hallway_kiyo_other", entity_b="Kiyo", **_FULL)
    table.store.replace_wing("kiyo", [record, other])
    before = _snapshot(table)
    table.writes.clear()

    counts = table.store.replace_wing("kiyo", [dict(record, **change), other])

    assert counts == {"inserted": 0, "updated": 1, "deleted": 0, "unchanged": 1}
    assert table.writes == [("insert", record["id"])]
    was, now = before[record["id"]], table.rows[record["id"]]
    assert [c for c in COLUMNS if was[c] != now[c]] == [column]


@pytest.mark.parametrize(
    "custom",
    [
        {1: "x", "b": "y"},
        {2: "x", 10: "y"},
        {None: "x", True: "y", 1.5: "z"},
        {"deep": [{1: "x", "b": "y"}]},
    ],
    ids=["mixed", "numbers", "constants", "nested"],
)
def test_a_record_whose_json_keys_are_not_strings_is_unchanged_the_second_time(table, custom):
    """JSON keys are strings: the stored row holds "1" where the record holds 1 (CodeRabbit 5069816892)."""
    store = table.store
    store.replace_wing("kiyo", [_kiyo_record(custom=custom)])
    again = store.replace_wing("kiyo", [_kiyo_record(custom=custom)])
    assert again == {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 1}
    changed = {**custom, "new": "value"}
    assert store.replace_wing("kiyo", [_kiyo_record(custom=changed)])["updated"] == 1


def test_the_one_column_cases_cover_every_compared_column():
    marks = test_a_pair_that_differs_in_one_column_alone_is_updated.pytestmark
    covered = {case[0] for mark in marks for case in mark.args[1]}
    # wing: a record of another wing is refused. created_at: the stored value is kept.
    assert covered == set(hs.PostgresHallwayStore._DIFF_COLUMNS) - {"wing", "created_at"}


def test_a_caller_connection_in_autocommit_is_refused_before_any_statement(table):
    """In autocommit each statement commits alone: the advisory lock would end with its SELECT and
    a failure part-way would leave the wing half-written. So such a connection is refused."""
    table.store.replace_wing("kiyo", [_kiyo_record()])
    before, sent = _snapshot(table), table.statements
    conn = _Conn(table)  # autocommit, as psycopg.connect(..., autocommit=True) gives
    assert conn.autocommit

    with pytest.raises(ValueError, match="autocommit"):
        table.store.replace_wing("kiyo", [], conn=conn)

    assert table.statements == sent, "nothing is sent"
    assert _snapshot(table) == before


def test_a_record_of_another_wing_is_refused_before_any_statement(table):
    table.store.replace_wing("other", [_kiyo_record(id="hallway_other_x", wing="other")])
    before, sent = _snapshot(table), table.statements

    with pytest.raises(ValueError, match="'other'"):
        table.store.replace_wing("kiyo", [_kiyo_record(), _kiyo_record(id="y", wing="other")])

    assert table.statements == sent, "nothing is sent"
    assert _snapshot(table) == before


def test_an_id_stored_in_another_wing_is_never_moved_into_this_one(table):
    """The upsert updates a conflicting id only within the same wing. An id held by another wing
    raises, and the store's own transaction rolls back: that wing's row stays where it was."""
    table.store.replace_wing("other", [_kiyo_record(wing="other")])
    before = _snapshot(table)
    table.writes.clear()

    with pytest.raises(ValueError, match="another wing"):
        table.store.replace_wing("kiyo", [_kiyo_record(id="hallway_kiyo_new"), _kiyo_record()])

    assert _snapshot(table) == before, "rolled back: nothing of kiyo's committed, other's row kept"
    assert table.rows["hallway_kiyo_Aya_Lumi_x"]["wing"] == "other"


# ---------------------------------------------------------------------------
# Live postgres: the same property, checked by xmin
# ---------------------------------------------------------------------------

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pgmark = pytest.mark.skipif(
    POSTGRES_DSN is None, reason="set TEST_POSTGRES_DSN to run the live replace_wing test"
)


@pgmark
def test_live_an_identical_recompute_rewrites_no_tuple():
    store = hs.PostgresHallwayStore(dsn=POSTGRES_DSN)
    store.ensure_schema()
    wing = f"test_diff_{secrets.token_hex(4)}"

    def records(created_at, count_ab=3):
        out = []
        for a, b, n in (("Aya", "Lumi", count_ab), ("Aya", "Kiyo", 2), ("Kiyo", "Lumi", 5)):
            out.append(
                {
                    "id": hallways_mod._hallway_id(wing, a, b),
                    "wing": wing,
                    "entity_a": a,
                    "entity_b": b,
                    "co_occurrence_count": n,
                    "rooms": ["diary", "letters"],
                    "label": f"{a} ↔ {b} ({n})",
                    "created_at": created_at,
                    "created_by": "auto",
                    # Dynamics carry over between recomputes (dynamics_for_wing), so they stay fixed
                    # here; 0.1 + 0.2 checks a float that only round-trips through jsonb exactly.
                    "strength": 0.1 + 0.2,
                    "stability": 1.0,
                    "last_activated": "t0",
                    "access_count": 0,
                }
            )
        return out

    def state():
        sql = f"SELECT id, xmin::text, created_at, co_occurrence_count FROM {TABLE} WHERE wing = %s"
        return {r[0]: r[1:] for r in store._run([(sql, [wing])], fetch="all")}

    try:
        assert store.replace_wing(wing, records("t0"))["inserted"] == 3
        first = state()

        counts = store.replace_wing(wing, records("t1"))

        assert counts == {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 3}
        assert state() == first, "no tuple rewritten (xmin unchanged) and created_at kept"

        counts = store.replace_wing(wing, records("t2", count_ab=4))

        assert counts["updated"] == 1 and counts["unchanged"] == 2
        after = state()
        changed = hallways_mod._hallway_id(wing, "Aya", "Lumi")
        assert after[changed][0] != first[changed][0], "the changed pair is a new tuple"
        assert after[changed][1] == "t0", "and keeps its created_at"
        assert after[changed][2] == 4
        assert {k: v for k, v in after.items() if k != changed} == {
            k: v for k, v in first.items() if k != changed
        }
    finally:
        store._run([(f"DELETE FROM {TABLE} WHERE wing = %s", [wing])])


@pgmark
def test_live_a_dict_row_caller_connection_diffs_by_the_stored_ids():
    import psycopg
    from psycopg.rows import dict_row

    store = hs.PostgresHallwayStore(dsn=POSTGRES_DSN)
    store.ensure_schema()
    wing = f"test_diff_{secrets.token_hex(4)}"
    records = [
        {
            "id": hallways_mod._hallway_id(wing, a, b),
            "wing": wing,
            "entity_a": a,
            "entity_b": b,
            "co_occurrence_count": 2,
            "rooms": ["diary"],
            "label": f"{a} ↔ {b} (2)",
            "created_at": "t0",
            "created_by": "auto",
        }
        for a, b in (("Aya", "Lumi"), ("Aya", "Kiyo"))
    ]
    try:
        assert store.replace_wing(wing, records)["inserted"] == 2
        with psycopg.connect(POSTGRES_DSN, row_factory=dict_row) as conn:
            assert store.replace_wing(wing, records, conn=conn) == {
                "inserted": 0,
                "updated": 0,
                "deleted": 0,
                "unchanged": 2,
            }
            assert store.replace_wing(wing, [], conn=conn)["deleted"] == 2
            conn.commit()
        left = store._run([(f"SELECT count(*) FROM {TABLE} WHERE wing = %s", [wing])], fetch="one")
        assert left[0] == 0
    finally:
        store._run([(f"DELETE FROM {TABLE} WHERE wing = %s", [wing])])


@pgmark
def test_live_autocommit_is_refused_and_a_cross_wing_id_stays_put():
    import psycopg

    store = hs.PostgresHallwayStore(dsn=POSTGRES_DSN)
    store.ensure_schema()
    tag = secrets.token_hex(4)
    wing, other = f"test_diff_{tag}", f"test_diff_other_{tag}"
    held = _kiyo_record(id=f"hallway_live_{tag}", wing=other)

    def wing_of(hallway_id):
        sql = f"SELECT wing FROM {TABLE} WHERE id = %s"
        row = store._run([(sql, [hallway_id])], fetch="one")
        return row and row[0]

    try:
        assert store.replace_wing(other, [held])["inserted"] == 1
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as conn:
            with pytest.raises(ValueError, match="autocommit"):
                store.replace_wing(wing, [dict(held, wing=wing)], conn=conn)
        with pytest.raises(ValueError, match="another wing"):
            store.replace_wing(
                wing, [_kiyo_record(id=f"new_{tag}", wing=wing), dict(held, wing=wing)]
            )
        assert wing_of(held["id"]) == other, "the other wing's row is not moved"
        assert wing_of(f"new_{tag}") is None, "and the failed replace committed nothing"

        # A row stored in another wing is outside this wing's read: an empty replace, which deletes
        # every row it reads, reports 0 and leaves that row in place.
        assert store.replace_wing(wing, [])["deleted"] == 0
        assert wing_of(held["id"]) == other
    finally:
        for w in (wing, other):
            store._run([(f"DELETE FROM {TABLE} WHERE wing = %s", [w])])


def test_a_stored_json_column_that_is_not_json_reads_as_changed_not_as_a_crash():
    """CodeRabbit on #726 (hallway_store.py, ``_same``): a stored value that is a text but no JSON
    must make the row count as changed (it is rewritten), never raise out of the recompute."""
    row = {c: 1 for c in hs.PostgresHallwayStore._DIFF_COLUMNS}
    row.update(rooms=[], dynamics={}, extra={})
    stored = dict(row, extra="this is not json")
    assert hs.PostgresHallwayStore._same(stored, row) is False
    assert hs.PostgresHallwayStore._same(dict(row), row) is True
