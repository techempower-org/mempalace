"""Integration smoke tests for the postgres backend.

These tests require a live Postgres with the `vector` extension installed.
Set `TEST_POSTGRES_DSN` to the connection string (e.g.
`postgresql://palace@familiar:5433/mempalace_test` or a local DSN);
without it, the tests are skipped so the default suite stays green on
machines that don't have a Postgres at hand.

The substrate the fork uses for these tests is the docker container
documented in `scratch/postgres-preflight-2026-05-10.md` —
`apache/age:release_PG16_1.6.0` with `postgresql-16-pgvector` apt-installed
on top. The AGE graph extension is loaded but not exercised by these
tests; knowledge-graph coverage lives in its own test module.

Pairs with the postgres backend code in `mempalace/backends/postgres.py`
(upstream PR #665) and the BaseCollection contract in
`mempalace/backends/base.py`.
"""

import os
import uuid

import pytest

from mempalace.backends import get_backend
from mempalace.backends.base import BaseCollection
from mempalace.backends.postgres import PostgresBackend, PostgresCollection

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    POSTGRES_DSN is None,
    reason="set TEST_POSTGRES_DSN to run postgres backend tests",
)


def _palace_ref(path: str):
    """Build a PalaceRef compatible with the postgres backend's get_collection."""
    from mempalace.backends import PalaceRef

    return PalaceRef(id=path, local_path=path)


def test_postgres_backend_is_registered():
    """`get_backend("postgres")` returns a PostgresBackend singleton."""
    backend = get_backend("postgres")
    assert isinstance(backend, PostgresBackend)
    # Singleton property: repeated calls return the same instance.
    assert get_backend("postgres") is backend


def test_postgres_backend_smoke():
    """End-to-end: get a collection, add a drawer, read it back, clean up by id."""
    backend = get_backend("postgres")
    palace = _palace_ref("smoke_test_palace")
    collection_name = "smoke_test_drawers"

    col = backend.get_collection(
        palace=palace,
        collection_name=collection_name,
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    assert isinstance(col, (BaseCollection, PostgresCollection))

    # Idempotent setup: delete any leftover row from a prior run, then add.
    try:
        col.delete(ids=["smoke_d1"])
    except Exception:
        pass

    col.add(
        ids=["smoke_d1"],
        documents=["hello world from the postgres smoke test"],
        embeddings=[[0.1] * 384],
        metadatas=[{"wing": "test", "room": "smoke", "filed_at": "2026-05-11T00:00:00Z"}],
    )

    res = col.get(ids=["smoke_d1"])
    assert res["documents"] == ["hello world from the postgres smoke test"]
    assert res["metadatas"][0]["wing"] == "test"

    # Clean up the row we added — leaves the table in place for the next test.
    col.delete(ids=["smoke_d1"])


def test_postgres_vector_distance_query():
    """A vector query returns rows ordered by L2 distance to the query embedding."""
    backend = get_backend("postgres")
    palace = _palace_ref("smoke_test_palace")
    collection_name = "smoke_test_distance"

    col = backend.get_collection(
        palace=palace,
        collection_name=collection_name,
        create=True,
        options={"dsn": POSTGRES_DSN},
    )

    # Idempotent setup
    try:
        col.delete(ids=["near", "far"])
    except Exception:
        pass

    col.add(
        ids=["near", "far"],
        documents=["close to the query", "very different"],
        embeddings=[[0.1] * 384, [0.9] * 384],
        metadatas=[{"wing": "test"}, {"wing": "test"}],
    )

    query_emb = [[0.1] * 384]
    qres = col.query(query_embeddings=query_emb, n_results=2)
    assert qres["ids"][0][0] == "near", "nearest neighbor should be 'near' drawer"
    assert qres["ids"][0][1] == "far"

    col.delete(ids=["near", "far"])


def test_maybe_create_vector_index_recognizes_offname_hnsw():
    """A pre-existing HNSW index under a non-canonical name is recognized.

    Regression test for techempower-org/mempalace#73 priority 1. Before the
    structure-based check, _maybe_create_vector_index queried only by literal
    name (`{table}_vec_idx`). An HNSW index created out-of-band by the
    migration tool under e.g. `{table}_embedding_hnsw` was invisible to it,
    so every threshold crossing fell through to CREATE INDEX and stacked
    duplicate full HNSW builds holding ACCESS EXCLUSIVE.
    """
    import psycopg as psycopg2

    backend = get_backend("postgres")
    palace = _palace_ref("smoke_test_palace")
    collection_name = "smoke_test_offname_idx"

    col = backend.get_collection(
        palace=palace,
        collection_name=collection_name,
        create=True,
        options={"dsn": POSTGRES_DSN},
    )

    # Wipe any prior state on this table (idempotent re-runs).
    conn = psycopg2.connect(POSTGRES_DSN)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX IF EXISTS "{col.table_name}_vec_idx"')
            cur.execute(f'DROP INDEX IF EXISTS "{col.table_name}_offname_hnsw"')

        # Need at least one row so HNSW build succeeds.
        try:
            col.delete(ids=["seed"])
        except Exception:
            pass
        col.add(
            ids=["seed"],
            documents=["just to keep the table non-empty"],
            embeddings=[[0.0] * 384],
            metadatas=[{"wing": "test"}],
        )

        # Create the HNSW index under a non-canonical name (mimics migration
        # tool / operator pre-creating it). Same column + amname + ops as
        # _maybe_create_vector_index would have used.
        offname = f"{col.table_name}_offname_hnsw"
        with conn.cursor() as cur:
            cur.execute(
                f'CREATE INDEX "{offname}" '
                f'ON "{col.table_name}" USING hnsw (embedding vector_cosine_ops)'
            )

        # Force the helper past its row-budget gate without needing 5k rows.
        # (The structural check we're exercising runs BEFORE _estimated_count.)
        col._rows_since_index_check = 10_000
        col._vector_index_ready = False
        col._maybe_create_vector_index(inserted_rows=0)

        # After the call: ready flag flips True and no second index appears.
        assert col._vector_index_ready, "structural check should mark index ready"
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT count(*) FROM pg_index idx
                JOIN pg_class ix ON ix.oid = idx.indexrelid
                JOIN pg_class t ON t.oid = idx.indrelid
                JOIN pg_am am ON am.oid = ix.relam
                WHERE t.relname = %s AND am.amname = 'hnsw' AND idx.indisvalid
                """,
                (col.table_name,),
            )
            count = cur.fetchone()[0]
        assert count == 1, (
            f"expected exactly 1 HNSW index after structural-recognition path, "
            f"got {count} — duplicate-build regression?"
        )

        # Cleanup
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX IF EXISTS "{offname}"')
        col.delete(ids=["seed"])
    finally:
        conn.close()


def test_postgres_write_guard_wing_never_empty():
    """Writes that omit wing land in FALLBACK_WING, not the '' column default (#381)."""
    from mempalace.backends.postgres import FALLBACK_WING

    backend = get_backend("postgres")
    palace = _palace_ref("smoke_test_palace")
    col = backend.get_collection(
        palace=palace,
        collection_name="smoke_test_drawers",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    ids = ["wingless_d1", "hyphen_d1"]
    try:
        col.delete(ids=ids)
    except Exception:
        pass

    col.add(
        ids=ids,
        documents=["no wing at all", "hyphenated dirname wing"],
        embeddings=[[0.1] * 384, [0.2] * 384],
        metadatas=[{"room": "smoke"}, {"wing": "Kiyo-XHCI-Fix", "room": "smoke"}],
    )
    try:
        res = col.get(ids=ids)
        by_id = dict(zip(res["ids"], res["metadatas"]))
        assert by_id["wingless_d1"]["wing"] == FALLBACK_WING
        assert by_id["hyphen_d1"]["wing"] == "kiyo_xhci_fix"
    finally:
        col.delete(ids=ids)


def test_postgres_update_and_rename_guard_wing():
    """update() and rename_wing() apply the same wing coercion as writes (#381)."""
    backend = get_backend("postgres")
    palace = _palace_ref("smoke_test_palace")
    col = backend.get_collection(
        palace=palace,
        collection_name="smoke_test_drawers",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    try:
        col.delete(ids=["renorm_d1"])
    except Exception:
        pass

    col.add(
        ids=["renorm_d1"],
        documents=["update path coercion"],
        embeddings=[[0.3] * 384],
        metadatas=[{"wing": "test", "room": "smoke"}],
    )
    try:
        col.update(ids=["renorm_d1"], metadatas=[{"wing": "Renamed-Wing"}])
        res = col.get(ids=["renorm_d1"])
        assert res["metadatas"][0]["wing"] == "renamed_wing"

        # rename_wing coerces the destination so it can't mint a malformed wing.
        stats = col.rename_wing(from_wing="renamed_wing", to_wing="Renamed-Wing-2")
        assert stats["renamed"] == 1
        res = col.get(ids=["renorm_d1"])
        assert res["metadatas"][0]["wing"] == "renamed_wing_2"
    finally:
        col.delete(ids=["renorm_d1"])


def test_postgres_count_where_matches_a_paged_walk(tmp_path):
    """``count_where`` is the scope count the searcher reports as
    ``available_in_scope``. It must equal what a paged ``get`` of the same
    filter returns, for every filter shape the backend translates, because
    both go through ``_where_to_sql``. Before it existed the searcher paged
    the whole scope to count it: 6.9 s for a 57K-drawer wing in production."""
    import uuid

    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref(str(tmp_path)),
        collection_name=f"count_where_{uuid.uuid4().hex[:8]}",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    rows = [("a", "r1")] * 7 + [("a", "r2")] * 5 + [("b", "r1")] * 4
    col.add(
        ids=[f"d{i:03d}" for i in range(len(rows))],
        documents=[f"doc {i}" for i in range(len(rows))],
        metadatas=[{"wing": w, "room": r} for w, r in rows],
        embeddings=[[0.01 * (i % 7)] * 384 for i in range(len(rows))],
    )

    def paged(where):
        n, offset = 0, 0
        while True:
            page = col.get(limit=4, offset=offset, include=[], where=where)
            if not page["ids"]:
                return n
            n += len(page["ids"])
            offset += len(page["ids"])

    cases = [
        ({"wing": "a"}, 12),
        ({"wing": "b"}, 4),
        ({"wing": "nope"}, 0),
        ({"$and": [{"wing": "a"}, {"room": "r2"}]}, 5),
        ({"$or": [{"wing": "b"}, {"room": "r2"}]}, 9),
        ({"wing": {"$in": ["a", "b"]}}, 16),
        ({"wing": {"$ne": "a"}}, 4),
    ]
    for where, expected in cases:
        assert col.count_where(where) == expected == paged(where), where
    # No filter: the same as count().
    assert col.count_where(None) == col.count() == 16


def test_new_collection_indexes_source_file_and_reports_it(tmp_path, caplog):
    """A new table gets the ``metadata->>'source_file'`` expression index, and
    ``has_source_file_index`` reads pg_index rather than the backend type: an
    older palace without the index must not take the any-size scoped path,
    where every lookup would be a full scan (#567)."""
    import logging
    import uuid

    import psycopg as psycopg2

    from mempalace.backends import postgres as pg
    from mempalace.palace import _indexed_scope

    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref(str(tmp_path)),
        collection_name=f"sf_idx_{uuid.uuid4().hex[:8]}",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    col.add(
        ids=["d1"],
        documents=["doc"],
        metadatas=[{"wing": "w", "source_file": "/s/a.jsonl"}],
        embeddings=[[0.0] * 384],
    )
    index = pg.lookup_index_name(col.table_name, "source_file")
    conn = psycopg2.connect(POSTGRES_DSN)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SET enable_seqscan = off")
            cur.execute(
                f'EXPLAIN SELECT id FROM "{col.table_name}" '
                "WHERE metadata->>'source_file' = '/s/a.jsonl'"
            )
            plan = "\n".join(row[0] for row in cur.fetchall())
        assert index in plan, plan
        assert col.has_source_file_index()
        assert _indexed_scope(col)

        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{index}"')
        bare = PostgresCollection(POSTGRES_DSN, table_name=col.table_name)
        pg._WARNED_NO_SOURCE_FILE_INDEX.discard(col.table_name)
        with caplog.at_level(logging.WARNING, logger="mempalace.postgres"):
            assert not bare.has_source_file_index()
            assert not _indexed_scope(bare)
        warnings = [
            r for r in caplog.records if "no index on metadata->>'source_file'" in r.message
        ]
        assert len(warnings) == 1, "named once per table, not on every check"

        # A False is not cached: an operator's later CONCURRENTLY build is seen.
        with conn.cursor() as cur:
            cur.execute(
                f'CREATE INDEX CONCURRENTLY "{index}" '
                f"ON \"{col.table_name}\" ((metadata->>'source_file'))"
            )
        assert bare.has_source_file_index()

        # None of these serves `metadata->>'source_file' = %s`, so none counts: a partial
        # index, the expression as a second key, and keys whose literal differs only in
        # the characters a looser comparison would strip.
        for shape in (
            "((metadata->>'source_file')) WHERE wing = 'w'",
            "(wing, (metadata->>'source_file'))",
            "((metadata->>'source_(file)'))",
            "((metadata->>'source_ file'))",
        ):
            with conn.cursor() as cur:
                cur.execute(f'DROP INDEX IF EXISTS "{index}"')
                cur.execute(f'CREATE INDEX "{index}" ON "{col.table_name}" {shape}')
            assert not PostgresCollection(
                POSTGRES_DSN, table_name=col.table_name
            ).has_source_file_index(), shape
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def _lookup_table(tmp_path, rows=20000, autovacuum=True):
    """A new collection plus ``rows`` drawers inserted in SQL: 1 in 50 with parent_drawer_id, 1 in 50 with
    parent_entry_id, the rest with source_file only (the production mix is ~98.6 % without a parent key).
    ``autovacuum=False`` turns it off before the insert, so no autoanalyze can add statistics behind a test."""
    import uuid

    import psycopg

    col = get_backend("postgres").get_collection(
        palace=_palace_ref(str(tmp_path)),
        collection_name=f"lk_idx_{uuid.uuid4().hex[:8]}",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    col.add(ids=["seed"], documents=["d"], metadatas=[{"wing": "w"}], embeddings=[[0.0] * 384])
    conn = psycopg.connect(POSTGRES_DSN, autocommit=True)
    with conn.cursor() as cur:
        if not autovacuum:
            cur.execute(f'ALTER TABLE "{col.table_name}" SET (autovacuum_enabled = false)')
        cur.execute(
            f'INSERT INTO "{col.table_name}" (id, wing, room, document, metadata) '
            "SELECT 'd' || lpad(g::text, 8, '0'), 'w', 'r', 'x', CASE "
            "WHEN g %% 50 = 0 THEN jsonb_build_object('parent_drawer_id', 'p' || g) "
            "WHEN g %% 50 = 1 THEN jsonb_build_object('parent_entry_id', 'e' || g) "
            "ELSE jsonb_build_object('source_file', '/f/' || (g %% 300)) END "
            "FROM generate_series(1, %s) g ORDER BY random()",
            (rows,),
        )
    return col, conn


def test_a_new_collection_gets_every_lookup_index(tmp_path):
    """source_file, parent_drawer_id and parent_entry_id each get their expression index at CREATE TABLE."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=0)
    try:
        report = col.ensure_lookup_indexes(dry_run=True)
        assert [(r["key"], r["state"]) for r in report] == [
            (k, "present") for k in pg.LOOKUP_INDEX_KEYS
        ]
        assert report[1]["index"] == f"{col.table_name}_meta_parent_drawer_id_idx"
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_an_existing_palace_builds_the_missing_ones_analyzes_and_its_plans_use_them(tmp_path):
    """The 2026-11-21 production gap: a palace created before the parent-id indexes. ensure_lookup_indexes builds
    them CONCURRENTLY, ANALYZEs (an expression index has no statistics until then, and the planner keeps its
    default guess), and the judged-parent lookup's plan uses each index. A rerun builds nothing."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path)
    try:
        with conn.cursor() as cur:
            for key in ("parent_drawer_id", "parent_entry_id"):
                cur.execute(f'DROP INDEX "{col.table_name}_meta_{key}_idx"')
        # the parent keys are dropped; source_file and source_key (#815) are built at CREATE TABLE
        rebuilt = {"parent_drawer_id", "parent_entry_id"}
        dry = col.ensure_lookup_indexes(dry_run=True)
        assert [r["state"] for r in dry] == [
            "missing" if k in rebuilt else "present" for k in pg.LOOKUP_INDEX_KEYS
        ]

        report = col.ensure_lookup_indexes(plan_check_min_pages=0)
        assert [r["state"] for r in report] == [
            "built" if k in rebuilt else "present" for k in pg.LOOKUP_INDEX_KEYS
        ]
        built = [r for r in report if r["key"] in rebuilt]
        assert all(r["marked"] for r in built), report
        assert all(r["plan_uses_index"] for r in built), report
        assert all(r["generic_plan_uses_index"] for r in built), report
        assert report[0]["plan_note"] == "no judged-parent lookup on this key"
        with conn.cursor() as cur:
            for r in built:
                cur.execute("SELECT count(*) FROM pg_stats WHERE tablename = %s", (r["index"],))
                assert cur.fetchone()[0] > 0, f"{r['index']} has no statistics: ANALYZE did not run"

        again = col.ensure_lookup_indexes(plan_check_min_pages=0)
        assert [r["state"] for r in again] == ["present"] * len(pg.LOOKUP_INDEX_KEYS)
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def _invalid_lookup_index(conn, table, name, *, marked):
    """An INVALID single-column lookup index on parent_entry_id under ``name``, as a failed CONCURRENTLY build
    leaves it; ``marked`` adds this tool's build mark, as a run does when it can't drop its own leftover."""
    from mempalace.backends import postgres as pg

    with conn.cursor() as cur:
        cur.execute(f'DROP INDEX IF EXISTS "{name}"')
        cur.execute(f'CREATE INDEX "{name}" ON "{table}" ((metadata->>\'parent_entry_id\'))')
        cur.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)", (name,)
        )
        if marked:
            cur.execute(f"COMMENT ON INDEX \"{name}\" IS '{pg._LOOKUP_BUILD_MARK}earlier-run'")


def _invalid_source_file_index(conn, table, name, columns):
    """An INVALID index under ``name`` on ``columns``, carrying this tool's build mark (a failed run's leftover)."""
    from mempalace.backends import postgres as pg

    with conn.cursor() as cur:
        cur.execute(f'DROP INDEX IF EXISTS "{name}"')
        cur.execute(f'CREATE INDEX "{name}" ON "{table}" {columns}')
        cur.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)", (name,)
        )
        cur.execute(f"COMMENT ON INDEX \"{name}\" IS '{pg._LOOKUP_BUILD_MARK}earlier-run'")


def test_an_invalid_ordered_source_file_leftover_is_dropped_and_rebuilt(tmp_path):
    """The leftover rule holds for the two-column source_file index: a marked INVALID one of exactly that shape is
    the tool's own, dropped and rebuilt valid."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=1000)
    name = pg.lookup_index_name(col.table_name, "source_file")
    try:
        _invalid_source_file_index(conn, col.table_name, name, "((metadata->>'source_file'), id)")
        assert col.ensure_lookup_indexes(dry_run=True)[0]["state"] == "missing"
        row = col.ensure_lookup_indexes()[0]
        assert row["state"] == "built" and row["marked"] is True, row
        assert _index_columns(conn, name) == ["metadata ->> 'source_file'::text", "id"]
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


# Indexes that are not exactly ((metadata->>'source_file'), id): another second column, no second column, or the same
# two columns with a non-default operator class, collation or order. The per-column deparse prints none of those
# decorations, so a check on the deparse alone would take the last four for the lookup index (xreview r1, #662).
_NOT_THE_ORDERED_SHAPE = (
    "((metadata->>'source_file'))",
    "((metadata->>'source_file'), wing)",
    "((metadata->>'source_file'), id text_pattern_ops)",
    "((metadata->>'source_file'), id COLLATE \"C\")",
    "((metadata->>'source_file'), id DESC)",
    "((metadata->>'source_file') text_pattern_ops, id)",
)


def _index_oid(conn, name):
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)::oid", (name,))
        return cur.fetchone()[0]


def test_a_single_column_index_under_the_ordered_name_is_a_name_conflict_never_dropped(tmp_path):
    """An index under the source_file lookup name that is not exactly ((metadata->>'source_file'), id) with default
    operator classes, collations and order is not a lookup index of that key, even INVALID and marked: it is
    reported as a name conflict and left intact, never dropped as the tool's leftover."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=1000)
    name = pg.lookup_index_name(col.table_name, "source_file")
    try:
        for columns in _NOT_THE_ORDERED_SHAPE:
            _invalid_source_file_index(conn, col.table_name, name, columns)
            oid = _index_oid(conn, name)
            row = col.ensure_lookup_indexes()[0]
            assert row["state"] == "failed", (columns, row)
            assert "name conflict" in row.get("leftover", ""), (columns, row)
            assert _index_oid(conn, name) == oid, f"{columns}: the index was dropped or replaced"
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_a_valid_index_of_a_near_shape_does_not_count_as_the_ordered_lookup_index(tmp_path):
    """Discovery takes a valid index as source_file's lookup index only if it can return a value's matches in the
    order `ORDER BY id` asks for: id second, with its default operator class, its own collation and ascending order.
    A near shape leaves the key missing (the ordered one gets built), and the near shape stays."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=1000)
    name = pg.lookup_index_name(col.table_name, "source_file")
    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{name}"')
        for n, columns in enumerate(_NOT_THE_ORDERED_SHAPE[2:]):
            near = f"{col.table_name}_near_{n}"
            with conn.cursor() as cur:
                cur.execute(f'CREATE INDEX "{near}" ON "{col.table_name}" {columns}')
            row = col.ensure_lookup_indexes(dry_run=True)[0]
            assert row["state"] == "missing", (columns, row)
            with conn.cursor() as cur:
                cur.execute(f'DROP INDEX "{near}"')
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_an_invalid_leftover_is_dropped_and_rebuilt(tmp_path):
    """A failed CREATE INDEX CONCURRENTLY leaves an INVALID index under the lookup name; it is not counted as
    present, and when it carries this tool's build mark the next run drops and rebuilds it (and marks the new one)."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=1000)
    name = f"{col.table_name}_meta_parent_entry_id_idx"
    try:
        _invalid_lookup_index(conn, col.table_name, name, marked=True)
        assert [r["state"] for r in col.ensure_lookup_indexes(dry_run=True)][2] == "missing"
        report = col.ensure_lookup_indexes()
        assert report[2]["state"] == "built"
        assert report[2]["marked"] is True
        assert report[2]["plan_note"] == "small table"
        with conn.cursor() as cur:
            cur.execute(
                "SELECT indisvalid, obj_description(indexrelid, 'pg_class') FROM pg_index "
                "WHERE indexrelid = to_regclass(%s)",
                (name,),
            )
            valid, comment = cur.fetchone()
            assert valid is True
            assert comment.startswith(pg._LOOKUP_BUILD_MARK) and not comment.endswith("earlier-run")
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_an_unmarked_invalid_index_of_the_same_shape_is_reported_not_dropped(tmp_path):
    """#655 r3 ruling: the definition alone (name, table, validity, expression) doesn't prove this tool built an
    index; a person can build the same shape by hand. An INVALID one without the build mark is reported and left
    intact, never dropped."""
    col, conn = _lookup_table(tmp_path, rows=1000)
    name = f"{col.table_name}_meta_parent_entry_id_idx"
    try:
        _invalid_lookup_index(conn, col.table_name, name, marked=False)
        row = col.ensure_lookup_indexes()[2]
        assert row["state"] == "failed", row
        assert "did not build" in row["leftover"], row
        with conn.cursor() as cur:
            cur.execute(
                "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", (name,)
            )
            assert cur.fetchone() == (False,), "the hand-built index was dropped"
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def _statement_text(query, conn) -> str:
    """The SQL text psycopg sends for ``query`` (a str, or a psycopg.sql Composed rendered on ``conn``). The driver
    binds parameters server-side, so the text keeps its placeholders and the values travel separately."""
    return query if isinstance(query, str) else query.as_string(conn)


def _record_side_connection(monkeypatch, hook=None):
    """Route ensure_lookup_indexes' side connection through a recorder: every statement it executes is logged as
    (text, params), the text being what psycopg sends. ``hook(real_cursor, query, params, text)`` runs before each
    statement and may raise in its place."""
    import types

    from mempalace.backends import postgres as pg

    psycopg, sql = pg._load_psycopg2()
    log = []

    class Cur:
        def __init__(self, real):
            self._real = real

        def execute(self, query, params=None):
            text = _statement_text(query, self._real.connection)
            log.append((text, None if params is None else list(params)))
            if hook is not None:
                hook(self._real, query, params, text)
            return self._real.execute(query, params)

        def __getattr__(self, name):
            return getattr(self._real, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._real.close()

    class Conn:
        def __init__(self, real):
            object.__setattr__(self, "_real", real)

        def __setattr__(self, name, value):
            setattr(self._real, name, value)

        def __getattr__(self, name):
            return getattr(self._real, name)

        def cursor(self):
            return Cur(self._real.cursor())

    fake = types.SimpleNamespace(connect=lambda dsn: Conn(psycopg.connect(dsn)))
    monkeypatch.setattr(pg, "_load_psycopg2", lambda: (fake, sql))
    return log


def _drop_lookup_table(col, conn):
    with conn.cursor() as cur:
        cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
    conn.close()


def test_the_plan_check_explains_the_statement_the_judged_parent_lookup_sends(
    tmp_path, monkeypatch
):
    """#655 r1 (1): the probe must be the real lookup, not a look-alike. The searcher calls
    get(where={key: {"$in": ids}}, include=["metadatas"], limit=_JUDGED_PARENT_ROW_LIMIT); the plan check EXPLAINs
    exactly the statement text get() sends for that call, with the same bound parameters (psycopg binds them
    server-side). Since round 2 the lookup key is inlined, so it is no parameter at all."""
    import re

    from mempalace import searcher
    from mempalace.backends import postgres as pg

    assert pg._LOOKUP_PROBE_LIMIT == searcher._JUDGED_PARENT_ROW_LIMIT
    assert pg._JUDGED_PARENT_KEYS == searcher._PARENT_ID_KEYS
    col, conn = _lookup_table(tmp_path, rows=2000)
    try:
        sent = []
        real_execute = pg._RetryingCursor.execute

        def spy(self, q, params=None):
            sent.append((q, params))
            return real_execute(self, q, params)

        monkeypatch.setattr(pg._RetryingCursor, "execute", spy)
        col.get(
            where={"parent_drawer_id": {"$in": list(pg._LOOKUP_PROBE_IDS)}},
            include=["metadatas"],
            limit=searcher._JUDGED_PARENT_ROW_LIMIT,
        )
        monkeypatch.setattr(pg._RetryingCursor, "execute", real_execute)
        get_query, get_params = sent[-1]
        get_text = _statement_text(get_query, conn)
        assert get_text.startswith("SELECT id, NULL::text, wing, room, metadata FROM"), get_text

        log = _record_side_connection(monkeypatch)
        col.ensure_lookup_indexes(plan_check_min_pages=0)
        explains = [(t, p) for t, p in log if t.startswith("EXPLAIN ") and "parent_drawer_id" in t]
        assert explains == [("EXPLAIN (FORMAT JSON) " + get_text, list(get_params))], (
            explains,
            get_text,
        )
        # The generic-plan check prepares that same text, its placeholders numbered.
        numbers = iter(range(1, len(get_params) + 1))
        numbered = re.sub(r"%s", lambda _m: f"${next(numbers)}", get_text)
        assert ("PREPARE mempalace_lookup_probe AS " + numbered, None) in log
    finally:
        _drop_lookup_table(col, conn)


def test_a_warmed_production_connection_keeps_using_the_index_under_a_generic_plan(tmp_path):
    """#655 r2 (1, 2): the lookup on the backend's own connection, prepared by psycopg (prepare_threshold=0, so from
    the first call) and run repeatedly under plan_cache_mode = force_generic_plan: the plan postgres reuses for every
    value must still use the parent index. A key bound as $1 can't match the expression index; an inlined one can."""
    from mempalace import searcher
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path)
    try:
        col.ensure_lookup_indexes(
            plan_check_min_pages=0
        )  # ANALYZE, so the planner has the index's statistics
        live = col._get_conn()
        live.prepare_threshold = 0
        col._cursor().execute("SET plan_cache_mode = force_generic_plan")
        sent = []
        real_execute = pg._RetryingCursor.execute

        def spy(self, q, params=None):
            sent.append(params)
            return real_execute(self, q, params)

        lookup = {
            "where": {"parent_drawer_id": {"$in": ["p50", "p100"]}},
            "include": ["metadatas"],
            "limit": searcher._JUDGED_PARENT_ROW_LIMIT,
        }
        pg._RetryingCursor.execute = spy
        try:
            for _ in range(6):
                assert len(col.get(**lookup)["ids"]) == 2
        finally:
            pg._RetryingCursor.execute = real_execute
        cur = col._cursor()
        cur.execute(
            # Matched by table and shape, not by key: a bound key never appears in the statement text.
            "SELECT name, generic_plans FROM pg_prepared_statements "
            "WHERE statement LIKE %s AND statement LIKE %s AND statement NOT LIKE %s",
            (f'%"{col.table_name}" WHERE%', "%ORDER BY id LIMIT%", "%pg_prepared_statements%"),
        )
        prepared = cur.fetchall()
        assert len(prepared) == 1 and prepared[0][1] >= 6, prepared
        args = ", ".join("'" + str(v).replace("'", "''") + "'" for v in sent[-1])
        cur.execute(f'EXPLAIN (FORMAT JSON) EXECUTE "{prepared[0][0]}"({args})')
        plan = cur.fetchone()[0]
        index = pg.lookup_index_name(col.table_name, "parent_drawer_id")
        assert index in pg._plan_index_names(plan), plan
    finally:
        _drop_lookup_table(col, conn)


def test_a_second_run_waits_its_turn_and_changes_nothing(tmp_path):
    """#655 r1 (2): two runs must never drop or build under each other. A run takes the table's advisory lock before
    it reads any state; while another session holds it, the run raises LookupIndexesBusy and touches nothing."""
    from mempalace.backends.postgres import LookupIndexesBusy

    col, conn = _lookup_table(tmp_path, rows=1000)
    name = f"{col.table_name}_meta_parent_entry_id_idx"
    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{name}"')
            cur.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 0))",
                (f"mempalace.lookup_indexes:{col.table_name}",),
            )
        with pytest.raises(LookupIndexesBusy):
            col.ensure_lookup_indexes()
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (name,))
            assert cur.fetchone()[0] is None, "a run that did not hold the lock built an index"
            cur.execute("SELECT pg_advisory_unlock_all()")
        assert col.ensure_lookup_indexes()[2]["state"] == "built"
    finally:
        _drop_lookup_table(col, conn)


def test_a_failed_build_is_reported_and_its_leftover_dropped_in_the_same_run(
    tmp_path, monkeypatch, capsys
):
    """#655 r1 (3): a CONCURRENTLY build that fails part-way leaves an INVALID index. The run must say so (state
    "failed", the error, the index named; the CLI exits 1) and drop the leftover itself, not leave it for the next
    run to trip over."""
    import types

    import psycopg

    col, conn = _lookup_table(tmp_path, rows=1000)
    name = f"{col.table_name}_meta_parent_entry_id_idx"

    def fail_the_parent_entry_build(real_cur, query, params, text):
        if text.startswith("CREATE INDEX CONCURRENTLY") and "parent_entry_id" in text:
            real_cur.execute(query, params)  # the build gets as far as a catalog entry ...
            with conn.cursor() as cur:  # ... and is then cancelled, which leaves it INVALID
                cur.execute(
                    "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)",
                    (name,),
                )
            raise psycopg.errors.QueryCanceled("injected: canceling statement due to lock timeout")

    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{name}"')
        _record_side_connection(monkeypatch, hook=fail_the_parent_entry_build)
        report = col.ensure_lookup_indexes()
        row = report[2]
        assert row["state"] == "failed" and row["index"] == name
        assert "injected" in row["error"]
        assert row["leftover"] == "dropped"
        assert [r["state"] for r in report[:2]] == ["present", "present"]
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", (name,))
            assert cur.fetchone()[0] is None, "the INVALID leftover is still there"

        from mempalace import cli  # the cmd_*.py fragments share this one namespace

        monkeypatch.setattr(cli, "_selected_backend_for_palace", lambda _p: "postgres")
        monkeypatch.setattr("mempalace.palace.get_collection", lambda *_a, **_k: col)
        with pytest.raises(SystemExit) as exit_info:
            cli.cmd_lookup_indexes(types.SimpleNamespace(palace=str(tmp_path), dry_run=False))
        assert exit_info.value.code == 1
        assert f"{name}  BUILD FAILED" in capsys.readouterr().out
    finally:
        _drop_lookup_table(col, conn)


def test_a_rerun_analyzes_a_palace_whose_indexes_exist_without_statistics(tmp_path):
    """#655 r1 (4): the 2026-11-21 production case. The indexes exist and are valid, but nothing has ANALYZEd them,
    so the planner keeps its default guess and walks the primary key. A rerun that builds nothing must still
    ANALYZE, and the plans then use the indexes."""
    col, conn = _lookup_table(tmp_path, autovacuum=False)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_stats WHERE tablename LIKE %s",
                (f"{col.table_name}_meta_%",),
            )
            assert cur.fetchone()[0] == 0, (
                "precondition: the expression indexes have no statistics yet"
            )
        from mempalace.backends import postgres as pg

        report = col.ensure_lookup_indexes(plan_check_min_pages=0)
        assert [r["state"] for r in report] == ["present"] * len(pg.LOOKUP_INDEX_KEYS)
        # the judged-parent keys: the ones whose plans the run checks
        parents = [r for r in report if r["key"] in ("parent_drawer_id", "parent_entry_id")]
        with conn.cursor() as cur:
            for r in parents:
                cur.execute("SELECT count(*) FROM pg_stats WHERE tablename = %s", (r["index"],))
                assert cur.fetchone()[0] > 0, f"{r['index']} still has no statistics"
        assert all(r["plan_uses_index"] for r in parents), report
    finally:
        _drop_lookup_table(col, conn)


def test_discovery_and_the_plan_check_accept_the_same_indexes(tmp_path):
    """#655 r1 (5): discovery counts any valid btree on the expression, whatever its name, so the plan check must
    accept that same index. A hand-built index under another name is reported as the index, and its plan passes."""
    col, conn = _lookup_table(tmp_path)
    custom = f"{col.table_name}_hand_built_pd"
    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{col.table_name}_meta_parent_drawer_id_idx"')
            cur.execute(
                f'CREATE INDEX "{custom}" ON "{col.table_name}" ((metadata->>\'parent_drawer_id\'))'
            )
        report = col.ensure_lookup_indexes(plan_check_min_pages=0)
        row = report[1]
        assert (row["state"], row["index"]) == ("present", custom)
        assert row["plan_uses_index"] is True, row
    finally:
        _drop_lookup_table(col, conn)


def test_plan_index_names_reads_every_scan_node_of_a_json_plan():
    """The plan check reads ``Index Name`` from EXPLAIN (FORMAT JSON), so a quoted name or one name inside another
    can't be misread (CodeRabbit on #655)."""
    from mempalace.backends.postgres import _plan_index_names

    plan = [
        {
            "Plan": {
                "Node Type": "Limit",
                "Plans": [
                    {
                        "Node Type": "Bitmap Heap Scan",
                        "Plans": [
                            {"Node Type": "Bitmap Index Scan", "Index Name": 'odd"name_idx'},
                        ],
                    },
                    {"Node Type": "Index Scan", "Index Name": "t_meta_parent_drawer_id_idx"},
                ],
            }
        }
    ]
    assert _plan_index_names(plan) == {'odd"name_idx', "t_meta_parent_drawer_id_idx"}
    assert _plan_index_names([{"Plan": {"Node Type": "Seq Scan"}}]) == set()


def test_long_table_names_get_distinct_lookup_index_names_that_fit():
    """PostgreSQL truncates identifiers to 63 bytes. A name that doesn't fit keeps a prefix and gains a hash of the
    full name, so the two parent-index names of a long table stay distinct; a short name is unchanged."""
    from mempalace.backends.postgres import LOOKUP_INDEX_KEYS, lookup_index_name

    assert lookup_index_name("t", "parent_drawer_id") == "t_meta_parent_drawer_id_idx"
    assert lookup_index_name("t", "source_file") == "t_source_file_id_idx"
    for table in ("x" * 50, "x" * 63, "é" * 31):
        names = [lookup_index_name(table, key) for key in LOOKUP_INDEX_KEYS]
        assert len(set(names)) == len(LOOKUP_INDEX_KEYS), names
        assert all(len(n.encode()) <= 63 for n in names), names


def _index_columns(conn, index):
    """The deparsed key columns of ``index`` (expression parentheses trimmed), in order."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT idx.indnatts, idx.indexrelid FROM pg_index idx JOIN pg_class ix ON ix.oid = idx.indexrelid "
            "WHERE ix.relname = %s",
            (index,),
        )
        row = cur.fetchone()
        assert row is not None, f"no index {index}"
        cols = []
        for n in range(1, row[0] + 1):
            cur.execute("SELECT btrim(pg_get_indexdef(%s, %s, false), '()')", (row[1], n))
            cols.append(cur.fetchone()[0])
        return cols


def test_the_source_file_lookup_index_carries_id_so_limited_reads_come_out_in_order(tmp_path):
    """get() orders every limited read by id. The source_file lookup index is ((metadata->>'source_file'), id), so a
    value's matches come out of one index already in id order."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=0)
    try:
        name = pg.lookup_index_name(col.table_name, "source_file")
        assert _index_columns(conn, name) == ["metadata ->> 'source_file'::text", "id"]
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_a_palace_with_only_the_single_column_source_file_index_builds_the_ordered_one(tmp_path):
    """A palace from before the ordered index has ((metadata->>'source_file')) only. That one does not count as the
    lookup index: ensure_lookup_indexes builds the ordered one, and leaves the old index alone (it was never this
    tool's to drop). The other keys keep their single-column indexes."""
    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=2000)
    name = pg.lookup_index_name(col.table_name, "source_file")
    old = f"{col.table_name}_source_file_idx"
    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{name}"')
            cur.execute(
                f'CREATE INDEX "{old}" ON "{col.table_name}" ((metadata->>\'source_file\'))'
            )
        dry = col.ensure_lookup_indexes(dry_run=True)
        assert [r["state"] for r in dry] == ["missing"] + ["present"] * (
            len(pg.LOOKUP_INDEX_KEYS) - 1
        ), dry
        report = col.ensure_lookup_indexes(plan_check_min_pages=0)
        assert report[0]["state"] == "built" and report[0]["index"] == name, report[0]
        assert report[0]["marked"], report[0]
        assert _index_columns(conn, name) == ["metadata ->> 'source_file'::text", "id"]
        assert _index_columns(conn, old) == ["metadata ->> 'source_file'::text"]
        assert [r["state"] for r in col.ensure_lookup_indexes()] == ["present"] * len(
            pg.LOOKUP_INDEX_KEYS
        )
        for key in ("parent_drawer_id", "parent_entry_id"):
            assert len(_index_columns(conn, pg.lookup_index_name(col.table_name, key))) == 1
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_a_common_source_file_does_not_walk_the_primary_key_for_a_limited_read(tmp_path):
    """The 2026-11-24 production gap: for the most common source_file values (24k-70k rows each) the planner chose a
    primary-key walk with a filter for `= %s ORDER BY id LIMIT 1000`, pricing it as if the matches were spread evenly
    through the ids. They sit together, so the walk read 9-90 % of the table into the statement timeout. Here one
    value holds 20 % of the rows, all at the end of id order, in a heap filled in random order (as on the palace).
    The read must come from the source_file lookup index and still return the first 1000 ids in order."""
    import uuid

    import psycopg

    from mempalace.backends import postgres as pg

    col = get_backend("postgres").get_collection(
        palace=_palace_ref(str(tmp_path)),
        collection_name=f"sf_ord_{uuid.uuid4().hex[:8]}",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    conn = psycopg.connect(POSTGRES_DSN, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f'INSERT INTO "{col.table_name}" (id, wing, room, document, metadata) '
                "SELECT 'd' || lpad(g::text, 8, '0'), 'w', 'r', 'x', jsonb_build_object('source_file', "
                "CASE WHEN g > 240000 THEN '/heavy.jsonl' ELSE '/f/' || (g % 3000) END) "
                "FROM generate_series(1, 300000) g ORDER BY random()"
            )
            cur.execute(f'ANALYZE "{col.table_name}"')
            cur.execute(
                f'EXPLAIN (FORMAT JSON) SELECT id, metadata FROM "{col.table_name}" '
                "WHERE (metadata->>'source_file' = %s) ORDER BY id LIMIT 1000",
                ("/heavy.jsonl",),
            )
            plan = cur.fetchone()[0]
        used = pg._plan_index_names(plan)
        assert pg.lookup_index_name(col.table_name, "source_file") in used, used
        assert f"{col.table_name}_pkey" not in used, used

        # The read must stop after its 1000 rows: an ordered Index Scan straight under the Limit, with no Sort and no
        # bitmap scan anywhere (a Bitmap Heap Scan + Sort would read every match first; xreview r1, #662).
        def nodes(n):
            yield n
            for k in n.get("Plans", []):
                yield from nodes(k)

        top = plan[0]["Plan"]
        types = [n["Node Type"] for n in nodes(top)]
        assert top["Node Type"] == "Limit", types
        assert top["Plans"][0]["Node Type"] == "Index Scan", types
        assert top["Plans"][0]["Index Name"] == pg.lookup_index_name(col.table_name, "source_file")
        assert not any(t == "Sort" or t.startswith("Bitmap") for t in types), types
        got = col.get(where={"source_file": "/heavy.jsonl"}, limit=1000)
        assert got["ids"] == [f"d{g:08d}" for g in range(240001, 241001)]
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{col.table_name}"')
        conn.close()


def test_a_collection_with_a_long_name_gets_every_lookup_index(tmp_path):
    """Before the hashed names, a 50-character table gave both parent indexes the same truncated name, and creating
    the second one stopped collection setup."""
    import uuid

    import psycopg

    from mempalace.backends import postgres as pg

    name = f"lk_long_{uuid.uuid4().hex}"[:12] + "x" * 38
    col = get_backend("postgres").get_collection(
        palace=_palace_ref(str(tmp_path)),
        collection_name=name,
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    conn = psycopg.connect(POSTGRES_DSN, autocommit=True)
    try:
        col.add(ids=["seed"], documents=["d"], metadatas=[{"wing": "w"}], embeddings=[[0.0] * 384])
        report = col.ensure_lookup_indexes(dry_run=True)
        assert [r["state"] for r in report] == ["present"] * len(pg.LOOKUP_INDEX_KEYS), report
        assert len({r["index"] for r in report}) == len(pg.LOOKUP_INDEX_KEYS)
        assert [r["index"] for r in report] == [
            pg.lookup_index_name(col.table_name, k) for k in pg.LOOKUP_INDEX_KEYS
        ]
    finally:
        _drop_lookup_table(col, conn)


def test_the_table_is_found_where_the_collections_own_statements_find_it(tmp_path):
    """With search_path = <another schema>, public, the collection's statements reach the table in public, but
    current_schema() is the other schema. Discovery must look at the table the statements reach, not
    current_schema() (CodeRabbit on #655): a dry run reports the indexes present, and a run builds nothing."""
    import uuid

    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from mempalace.backends import postgres as pg

    col, conn = _lookup_table(tmp_path, rows=1000)
    other = f"lk_other_{uuid.uuid4().hex[:8]}"
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{other}"')
        # make_conninfo works for a URI or a keyword DSN, and keeps any options already set.
        parts = conninfo_to_dict(POSTGRES_DSN)
        parts["options"] = f"{parts.get('options', '')} -csearch_path={other},public".strip()
        dsn = make_conninfo(**parts)
        elsewhere = pg.PostgresCollection(dsn, table_name=col.table_name)
        n = len(pg.LOOKUP_INDEX_KEYS)
        assert [r["state"] for r in elsewhere.ensure_lookup_indexes(dry_run=True)] == [
            "present"
        ] * n
        assert [r["state"] for r in elsewhere.ensure_lookup_indexes()] == ["present"] * n
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA IF EXISTS "{other}" CASCADE')
        _drop_lookup_table(col, conn)


def test_an_unrelated_index_under_the_lookup_name_is_never_dropped(tmp_path):
    """Only an INVALID leftover of our own build is dropped. Another index that happens to hold the lookup name
    (here an INVALID unique index on id, which may still enforce uniqueness) is a name conflict: reported, left intact
    (CodeRabbit on #655)."""
    col, conn = _lookup_table(tmp_path, rows=1000)
    name = f"{col.table_name}_meta_parent_entry_id_idx"
    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{name}"')
            cur.execute(f'CREATE UNIQUE INDEX "{name}" ON "{col.table_name}" (id)')
            cur.execute(
                "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)", (name,)
            )
        row = col.ensure_lookup_indexes()[2]
        assert row["state"] == "failed", row
        assert row["leftover"].startswith("name conflict"), row
        with conn.cursor() as cur:
            cur.execute(
                "SELECT indisunique FROM pg_index WHERE indexrelid = to_regclass(%s)", (name,)
            )
            assert cur.fetchone() == (True,), "the unrelated index was dropped"
    finally:
        _drop_lookup_table(col, conn)


def test_an_invalid_index_of_another_definition_is_not_dropped_as_a_leftover(tmp_path):
    """Discovery matches the leading expression only, so an INVALID two-column index on
    ((metadata->>'parent_entry_id'), id) under the lookup name looks like a leftover. The first drop must check the
    exact definition too: it is somebody else's index, reported as a name conflict and left intact (CodeRabbit on
    #655)."""
    col, conn = _lookup_table(tmp_path, rows=1000)
    name = f"{col.table_name}_meta_parent_entry_id_idx"
    try:
        with conn.cursor() as cur:
            cur.execute(f'DROP INDEX "{name}"')
            cur.execute(
                f'CREATE INDEX "{name}" ON "{col.table_name}" ((metadata->>\'parent_entry_id\'), id)'
            )
            cur.execute(
                "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)", (name,)
            )
        row = col.ensure_lookup_indexes()[2]
        assert row["state"] == "failed", row
        assert row["leftover"].startswith("name conflict"), row
        with conn.cursor() as cur:
            cur.execute("SELECT indnatts FROM pg_index WHERE indexrelid = to_regclass(%s)", (name,))
            assert cur.fetchone() == (2,), "the two-column index was dropped"
    finally:
        _drop_lookup_table(col, conn)


def test_a_re_mine_keeps_the_judged_flag_on_postgres():
    """The upsert statement carries judged_class / judged_at / judges and marks new text (#639)."""
    from test_judged_keys_survive_upsert import run_scenario

    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref("judged_carry_palace"),
        collection_name="judged_carry_drawers",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    ids = ["judged_pg_d1", "plain_judged_pg_d1"]
    col.delete(ids=ids)
    try:
        run_scenario(col, dim=384, drawer_id="judged_pg_d1")
    finally:
        col.delete(ids=ids)


def test_a_judged_flag_survives_a_sliced_postgres_upsert(monkeypatch):
    """The same carry holds when a large write goes in several INSERT statements."""
    from mempalace.backends.judged import needs_rejudge

    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref("judged_carry_palace"),
        collection_name="judged_carry_drawers",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    monkeypatch.setattr(PostgresCollection, "INSERT_STATEMENT_ROWS", 2)
    ids = [f"judged_slice_{i}" for i in range(5)]
    col.delete(ids=ids)
    try:
        vecs = [[0.1 * (i + 1)] + [0.0] * 383 for i in range(5)]
        col.upsert(
            ids=ids,
            documents=[f"t{i}" for i in range(5)],
            metadatas=[{"wing": "w"}] * 5,
            embeddings=vecs,
        )
        col.update(
            ids=ids[3:4],
            metadatas=[{"judged_class": "stale", "judged_at": "2026-11-16", "judges": ["a"]}],
        )
        col.upsert(
            ids=ids,
            documents=["t0", "t1", "t2", "t3 grown", "t4"],
            metadatas=[{"wing": "w"}] * 5,
            embeddings=vecs,
        )
        got = col.get(ids=ids, include=["metadatas"])
        by_id = dict(zip(got.ids, got.metadatas))
        assert by_id["judged_slice_3"]["judged_class"] == "stale" and needs_rejudge(
            by_id["judged_slice_3"]
        )
        assert all("judged_class" not in by_id[i] for i in ids if i != "judged_slice_3")
    finally:
        col.delete(ids=ids)


def test_a_document_update_never_rolls_back_a_newer_verdict_on_postgres(monkeypatch):
    """A verdict written between a document update's read and its write stays, and is marked.

    The base update reads the row, merges, then upserts. If a triage run writes a newer verdict in
    between, the copied (older) verdict must not replace it: the update copies no judged key the
    caller did not send, and the upsert statement carries the stored ones and marks the new text.
    """
    from mempalace.backends.judged import needs_rejudge

    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref("judged_carry_palace"),
        collection_name="judged_carry_drawers",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    rid = "judged_race_d1"
    col.delete(ids=[rid])
    try:
        col.upsert(
            ids=[rid],
            documents=["old text"],
            metadatas=[{"wing": "w"}],
            embeddings=[[0.2] + [0.0] * 383],
        )
        col.update(
            ids=[rid], metadatas=[{"judged_class": "stale", "judged_at": "t1", "judges": ["a"]}]
        )
        stale_read = col.get(ids=[rid], include=["documents", "metadatas"])
        # The triage run's newer verdict lands after the update has read the row.
        col.update(ids=[rid], metadatas=[{"judged_class": "chatter", "judged_at": "t2"}])
        monkeypatch.setattr(PostgresCollection, "get", lambda self, **kw: stale_read)

        col.update(ids=[rid], documents=["new text"], embeddings=[[0.3] + [0.0] * 383])

        monkeypatch.undo()
        meta = col.get(ids=[rid], include=["metadatas"]).metadatas[0]
        assert (meta["judged_class"], meta["judged_at"]) == ("chatter", "t2")
        assert needs_rejudge(meta)
    finally:
        col.delete(ids=[rid])


@pytest.fixture
def stale_tail_palace(monkeypatch, config, kg):
    """The MCP write tools on a Postgres table of the test's own, dropped afterwards."""
    import uuid

    import psycopg
    from _mcp_server_helpers import _patch_mcp_server
    from _stale_tail_palace import Palace

    from mempalace import mcp_server

    table = f"stale_tail_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("MEMPALACE_BACKEND", "postgres")
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", POSTGRES_DSN)
    monkeypatch.setenv("MEMPALACE_COLLECTION_NAME", table)
    monkeypatch.delenv("MEMPALACE_KG_WRITETHROUGH", raising=False)
    _patch_mcp_server(monkeypatch, config, kg)
    col = mcp_server._get_collection(create=True)
    assert isinstance(col, PostgresCollection) and col.table_name == table
    try:
        yield Palace(monkeypatch, config, col)
    finally:
        col.close()
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as conn:
            conn.execute(f'DROP TABLE IF EXISTS "{table}"')


def _new_layouts():
    from _stale_tail_palace import chunks

    return [
        pytest.param(1600, chunks(4), id="fewer-chunks"),
        pytest.param(10_000, {"": None}, id="one-row"),
    ]


def _stored(palace, drawer_id):
    """{id suffix: text} of every row of the drawer, read from the table itself."""
    got = palace.col.get(include=["documents"])
    n = len(drawer_id)
    return {i[n:]: d for i, d in zip(got.ids, got.documents) if i.startswith(drawer_id)}


@pytest.mark.parametrize("size,rows", _new_layouts())
def test_add_drawer_removes_the_stale_tail_on_postgres(stale_tail_palace, size, rows):
    from _stale_tail_palace import WORDS, chunks

    palace = stale_tail_palace
    other = palace.add("other " * 400, size=800)["drawer_id"]
    others = _stored(palace, other)
    did = palace.add(size=800)["drawer_id"]
    assert palace.rows(did) == chunks(7)
    again = palace.add(size=size)
    assert again["success"] is True and again["drawer_id"] == did
    assert palace.rows(did) == rows
    assert palace.text(did) == WORDS
    assert _stored(palace, other) == others, "another drawer's rows are not this one's to delete"
    assert palace.add(size=size).get("reason") == "already_exists"


@pytest.mark.parametrize("size,rows", _new_layouts())
def test_add_drawer_leaves_a_split_edit_alone_on_postgres(stale_tail_palace, size, rows):
    from mempalace.mcp_server import tool_update_drawer

    palace = stale_tail_palace
    edit = " ".join(f"edited{i}" for i in range(900))
    did = palace.add(size=800)["drawer_id"]
    assert tool_update_drawer(did, content=edit)["success"] is True
    before = _stored(palace, did)
    assert len(before) > 1 and set(before) != set(rows), (
        "precondition: a split edit, another layout"
    )
    assert palace.add(size=size).get("reason") == "already_exists"
    assert _stored(palace, did) == before
    assert palace.text(did) == edit


@pytest.mark.parametrize("fault", ["last-row-not-written", "last-row-not-read"])
@pytest.mark.parametrize("size,rows", _new_layouts())
def test_a_partial_read_back_leaves_the_old_rows_on_postgres(stale_tail_palace, size, rows, fault):
    from _stale_tail_palace import WORDS

    palace = stale_tail_palace
    did = palace.add(size=800)["drawer_id"]
    before = _stored(palace, did)
    written, deleted = [], []

    def upsert(real, *, ids, documents, metadatas):
        n = len(ids) - (fault == "last-row-not-written")
        written.append(ids)
        if n:
            real(ids=ids[:n], documents=documents[:n], metadatas=metadatas[:n])

    def get(real, **kw):
        got = real(**kw)
        if fault == "last-row-not-read" and written and kw.get("ids"):
            keep = [i for i, rid in enumerate(got.ids) if rid != written[-1][-1]]
            for field in ("ids", "documents", "metadatas"):
                values = getattr(got, field)
                if values:
                    setattr(got, field, [values[i] for i in keep])
        return got

    def delete(real, **kw):
        deleted.append(kw)
        real(**kw)

    restore = palace.wrap(upsert=upsert, get=get, delete=delete)
    assert palace.add(size=size)["success"] is False
    restore()
    assert written and deleted == []
    after = _stored(palace, did)
    replaced = {rid[len(did) :] for rid in written[-1]}
    assert {k: after.get(k) for k in before if k not in replaced} == {
        k: v for k, v in before.items() if k not in replaced
    }
    assert set(before) <= set(after)

    assert palace.add(size=size)["success"] is True
    assert palace.rows(did) == rows and palace.text(did) == WORDS


@pytest.mark.parametrize("at", ["read-back", "delete"])
@pytest.mark.parametrize("size,rows", _new_layouts())
def test_an_exception_before_the_delete_leaves_the_old_rows_on_postgres(
    stale_tail_palace, size, rows, at
):
    from _stale_tail_palace import WORDS

    palace = stale_tail_palace
    did = palace.add(size=800)["drawer_id"]
    before = _stored(palace, did)
    written, deleted = [], []

    def upsert(real, *, ids, **kw):
        real(ids=ids, **kw)
        written.append(ids)

    def get(real, **kw):
        if at == "read-back" and written:
            raise RuntimeError("connection lost")
        return real(**kw)

    def delete(real, **kw):
        deleted.append(kw)
        if at == "delete":
            raise RuntimeError("connection lost")
        real(**kw)

    restore = palace.wrap(upsert=upsert, get=get, delete=delete)
    got = palace.add(size=size)
    restore()
    assert got["success"] is False and written, got
    assert len(deleted) == (at == "delete")
    after = _stored(palace, did)
    replaced = {rid[len(did) :] for rid in written[-1]}
    assert {k: v for k, v in after.items() if k not in replaced} == {
        k: v for k, v in before.items() if k not in replaced
    }

    again = palace.add(size=size)
    assert again["success"] is True and again.get("reason") != "already_exists"
    assert palace.rows(did) == rows and palace.text(did) == WORDS


@pytest.mark.parametrize("stamped", [True, False], ids=["stamped", "unstamped"])
def test_an_edit_beside_a_placeholder_is_left_alone_on_postgres(stale_tail_palace, stamped):
    """Oracle r1 M1 on #834: words cut right after a placeholder read as text the redaction took."""
    from _stale_tail_palace import with_token

    palace = stale_tail_palace
    did = palace.add(with_token(), size=800)["drawer_id"]
    gone = {f"word{i}" for i in range(51, 300)}
    cut = " ".join(w for w in palace.text(did).split(" ") if w not in gone)
    palace.update(did, stamped, content=cut)
    before = _stored(palace, did)
    assert "[redacted github" in palace.text(did) and len(before) != 4
    assert palace.add(with_token(), size=1600).get("reason") == "already_exists"
    assert _stored(palace, did) == before and palace.text(did) == cut


@pytest.mark.parametrize("second", ["add", "update"])
@pytest.mark.parametrize("size", [1600, 10_000])
def test_the_delete_is_a_compare_and_set_on_postgres(stale_tail_palace, size, second):
    """Oracle r1 L1 on #834: rows a second writer stored after the read-back are not the old ones."""
    from _stale_tail_palace import WORDS

    palace = stale_tail_palace
    edit = " ".join(f"edited{i}" for i in range(900))
    did = palace.add(size=800)["drawer_id"]
    landed = []

    def write():
        if second == "add":
            palace.rewrite(did, 800)
        else:
            palace.rewrite(did, 800)
            palace.col.delete(ids=[did])
            palace.update(did, content=edit)
        landed.append({k: v for k, v in _stored(palace, did).items() if k})

    ran = palace.just_before_the_delete(write)
    assert palace.add(size=size)["success"] is True and ran and landed
    assert {k: v for k, v in _stored(palace, did).items() if k} == landed[0]
    assert palace.text(did) == (WORDS if second == "add" else edit)


@pytest.mark.parametrize("size", [10_000, 1600], ids=["one-row", "split"])
@pytest.mark.parametrize("first_chunk", ["there", "gone"])
def test_chunks_beside_the_one_row_go_with_the_next_add_on_postgres(
    stale_tail_palace, size, first_chunk
):
    """Oracle's A4 on #834: what a failed delete left, whichever chunks are left and whatever the size."""
    from _stale_tail_palace import WORDS

    palace = stale_tail_palace
    did = palace.unfinished()
    if first_chunk == "gone":
        palace.col.delete(ids=[f"{did}_chunk_000000"])
    again = palace.add(size=size)
    assert again["success"] is True and again.get("reason") != "already_exists", again
    assert _stored(palace, did) == {"": WORDS}
    assert palace.add(size=size).get("reason") == "already_exists"


@pytest.mark.parametrize("edit", [False, True], ids=["copy", "edit"])
def test_rows_with_no_last_modified_are_told_by_their_text_on_postgres(stale_tail_palace, edit):
    import psycopg
    from _stale_tail_palace import WORDS, chunks, words

    palace = stale_tail_palace
    did = palace.add(size=800)["drawer_id"]
    if edit:
        palace.update(did, content=words(200, 700))
    with psycopg.connect(POSTGRES_DSN, autocommit=True) as conn:
        conn.execute(
            f"UPDATE \"{palace.col.table_name}\" SET metadata = metadata - 'last_modified'"
        )
    metas = palace.col.get(include=["metadatas"]).metadatas
    assert metas and not any("last_modified" in m for m in metas)
    before = _stored(palace, did)
    again = palace.add(size=1600)
    if edit:
        assert again.get("reason") == "already_exists" and _stored(palace, did) == before
    else:
        assert again["success"] is True and again.get("reason") != "already_exists"
        assert palace.rows(did) == chunks(4) and palace.text(did) == WORDS


def test_the_kg_delete_hook_hears_only_of_rows_that_went_on_postgres(stale_tail_palace):
    """A row the condition spared keeps its graph node; ids alone still go to the hook as given."""
    col = stale_tail_palace.col
    did = stale_tail_palace.add(size=800)["drawer_id"]
    ids = [f"{did}_chunk_{i:06d}" for i in range(3)]
    col.update(ids=ids[:1], metadatas=[{"last_modified": "2030-01-01T00:00:00"}])
    then = col.get(ids=ids[1:2], include=["metadatas"]).metadatas[0]["last_modified"]
    told = []
    col.set_kg_deletethrough(lambda drawer_ids: told.append(sorted(drawer_ids)))
    try:
        col.delete(ids=ids, where={"last_modified": then})
        col.delete(where={"last_modified": "2030-01-01T00:00:00"})
        col.delete(ids=["never_stored"])
        col.delete(ids=["never_stored"], where={"last_modified": then})
    finally:
        col.set_kg_deletethrough(None)
    assert told == [ids[1:], ids[:1], ["never_stored"]]


def test_collections_aliased_onto_one_table_set_it_up_once(monkeypatch):
    """Two palaces on one table get a PostgresCollection each, so the index-check counter and the local row estimate
    are per object (#803). What the table ends up with must not depend on that: the second
    alias adds no index at setup, and finds the vector index the first one built instead of building another."""
    import psycopg

    import mempalace.backends.postgres as pg

    monkeypatch.setattr(pg, "VECTOR_INDEX_MIN_ROWS", 1)
    monkeypatch.setattr(pg, "VECTOR_INDEX_CHECK_INTERVAL_ROWS", 2)
    table = f"alias_test_{uuid.uuid4().hex[:12]}"
    backend = PostgresBackend(dsn=POSTGRES_DSN)

    def alias(name):
        return backend.get_collection(
            palace=_palace_ref(name),
            collection_name=name,
            create=True,
            options={"table_name": table},
        )

    def add(col, *ids):
        col.add(
            ids=list(ids),
            documents=[f"document {i}" for i in ids],
            embeddings=[[0.1 * (n + 1)] * 384 for n in range(len(ids))],
            metadatas=[{"wing": "test"} for _ in ids],
        )

    with psycopg.connect(POSTGRES_DSN, autocommit=True) as conn:

        def indexes():
            rows = conn.execute(
                "SELECT indexname FROM pg_indexes WHERE tablename = %s ORDER BY 1", (table,)
            )
            return [r[0] for r in rows.fetchall()]

        try:
            first = alias("alias_one")
            at_setup = indexes()
            second = alias("alias_two")
            assert first is not second and first.table_name == second.table_name
            assert at_setup and indexes() == at_setup, "the second alias's setup added no index"

            add(first, "a", "b")
            assert first._vector_index_ready
            built = indexes()
            assert set(built) - set(at_setup) == {f"{table}_vec_idx"}
            # Another name, as a migration leaves it: IF NOT EXISTS alone would not stop a second build.
            conn.execute(f'ALTER INDEX "{table}_vec_idx" RENAME TO "{table}_embedding_hnsw"')
            built = indexes()

            assert not second._vector_index_ready, "the state is per object"
            add(second, "c", "d")
            assert second._vector_index_ready, "the second alias found the first one's index"
            assert indexes() == built, "and built none of its own"
            assert first.count() == second.count() == 4
        finally:
            backend.close()
            conn.execute(f'DROP TABLE IF EXISTS "{table}"')


def test_delete_where_keys_absent_spares_a_judged_row_in_one_delete():
    """The keys are tested in the DELETE itself: a row holding one stays, the others go."""
    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref("smoke_test_palace"),
        collection_name="smoke_test_keys_absent",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    ids = ["ka_plain", "ka_judged", "ka_judges"]
    try:
        col.delete(ids=ids)
    except Exception:
        pass
    col.add(
        ids=ids,
        documents=["plain", "judged", "judges"],
        embeddings=[[0.1] * 384] * 3,
        metadatas=[
            {"wing": "test"},
            {"wing": "test", "judged_at": "t"},
            {"wing": "test", "judges": "j"},
        ],
    )
    col.delete_where_keys_absent(ids + ["ka_gone"], ("judged_class", "judged_at", "judges"))
    assert sorted(col.get(ids=ids, include=[])["ids"]) == ["ka_judged", "ka_judges"]
    col.delete(ids=ids)


def _race_a_verdict_against(delete, col, rid, keys):
    """A second session writes a verdict on ``rid`` and holds it uncommitted; ``delete([rid], keys)`` runs in a thread
    until the server shows it waiting on that row's lock; then the verdict commits. Returns (waited, still_there)."""
    import threading
    import time

    import psycopg

    col.add(ids=[rid], documents=["x"], embeddings=[[0.1] * 384], metadatas=[{"wing": "test"}])
    errors = []

    def run():
        try:
            delete([rid], keys)
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(repr(exc))

    watch = psycopg.connect(
        POSTGRES_DSN, autocommit=True
    )  # its own view of pg_stat_activity, outside any txn
    with watch, psycopg.connect(POSTGRES_DSN) as triage:
        triage.execute(
            col._sql.SQL("UPDATE {} SET metadata = metadata || %s::jsonb WHERE id = %s").format(
                col._table_id
            ),
            ['{"judged_at": "2026-11-16T03:32:00Z"}', rid],
        )
        triage_pid = triage.info.backend_pid
        worker = threading.Thread(target=run)
        worker.start()
        waited = False
        for _ in range(100):  # up to 10 s for the DELETE to queue behind the verdict's row lock
            row = watch.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND pid <> %s "
                "AND %s = ANY(pg_blocking_pids(pid))",
                [triage_pid, triage_pid],
            ).fetchone()
            if row[0]:
                waited = True
                break
            time.sleep(0.1)
        triage.commit()
        worker.join(15)
    assert not worker.is_alive() and not errors, errors
    still_there = rid in (col.get(ids=[rid], include=[])["ids"] or [])
    col.delete(ids=[rid])
    return waited, still_there


def test_a_verdict_committed_while_the_delete_waits_on_its_row_is_kept():
    """The race the conditional delete is for, on a real server.

    Triage writes a verdict and has not committed; the cleanup's DELETE reaches the row and waits on its lock; the
    verdict commits. Under READ COMMITTED the DELETE re-checks its condition against the committed row, so the keys
    test in the DELETE sees the verdict and keeps the row. The control is the base read-then-delete form on the same
    collection: its read saw no verdict, its DELETE is by id alone, and the verdict goes with the row.
    """
    backend = get_backend("postgres")
    col = backend.get_collection(
        palace=_palace_ref("smoke_test_palace"),
        collection_name="smoke_test_keys_race",
        create=True,
        options={"dsn": POSTGRES_DSN},
    )
    keys = ("judged_class", "judged_at", "judges")
    try:
        col.delete(ids=["race_control", "race_conditional"])
    except Exception:
        pass

    waited, kept = _race_a_verdict_against(
        lambda i, k: BaseCollection.delete_where_keys_absent(col, i, k), col, "race_control", keys
    )
    assert waited, "control: the read-then-delete DELETE never waited on the verdict's row lock"
    assert not kept, (
        "control: the read-then-delete form is expected to lose the verdict (the race is real)"
    )

    waited, kept = _race_a_verdict_against(
        col.delete_where_keys_absent, col, "race_conditional", keys
    )
    assert waited, "the conditional DELETE never waited on the verdict's row lock"
    assert kept, "a verdict committed while the DELETE waited was deleted with its drawer"
