"""Vector-seeded graph expansion runs on real hits and speaks the graph's source ids (issue 768, Flow c0c04e7c).

Two faults kept the hybrid strategy's graph arms from adding anything in production:

* the seeds were read as ``h.get("id")``, and no vector hit (query.py) carries ``id``: it carries the parent-resolved
  ``drawer_id``, so ``_graph_expand_from_seeds`` was never called;
* the triple worker writes ``r.source = "drawer:<stored id>"`` (kg_triple_worker.py), so plain ids never matched a seed, and
  the ``drawer:``-prefixed sources the expansions returned never matched ``mempalace_drawers.id`` in the fetch.

The live palace was sampled read-only on 2026-12-20 (``MATCH ()-[r:RELATION]->() RETURN r.source LIMIT 6``): every row was
``drawer:drawer_...``; a non-drawer source (a file path) exists too.
"""

import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from mempalace import searcher
from mempalace.searcher import search_memories


def _vector_collection():
    col = MagicMock()
    col.distance_metric = "cosine"
    col.query.return_value = {
        "ids": [["logical-parent_chunk_000001", "single-drawer"]],
        "documents": [["chunk text", "single text"]],
        "metadatas": [
            [
                {
                    "wing": "work",
                    "room": "notes",
                    "source_file": "/palace/chunked.md",
                    "parent_drawer_id": "logical-parent",
                    "chunk_index": 1,
                },
                {"wing": "work", "room": "notes", "source_file": "/palace/single.md"},
            ]
        ],
        "distances": [[0.1, 0.2]],
    }
    return col


def _postgres_config():
    cfg = MagicMock()
    cfg.backend = "postgres"
    cfg.postgres_dsn = "postgresql://unused"
    # search_memories reads the same config for its optional rerank
    cfg.cross_encoder_rerank = False
    return cfg


def test_hybrid_search_seeds_graph_expansion_with_the_stored_ids_of_real_vector_hits():
    seen_seeds = []

    def record(seeds, dsn, *a, **k):
        seen_seeds.append(list(seeds))
        return []

    with (
        patch("mempalace.searcher.get_collection", return_value=_vector_collection()),
        patch("mempalace.searcher.get_closets_collection", side_effect=RuntimeError("no closets")),
        patch("mempalace.searcher._merge_bm25_union_candidates"),
        patch("mempalace.config.MempalaceConfig", return_value=_postgres_config()),
        patch("mempalace.searcher._graph_expand_from_seeds", side_effect=record),
        patch("mempalace.searcher._ner_from_query", return_value=[]),
    ):
        result = search_memories(
            "drawer identity", "/unused", n_results=5, candidate_strategy="hybrid"
        )

    assert seen_seeds, "vector-seeded graph expansion never ran"
    # graph node ids are the STORED drawer ids (a chunk's own id), never the parent the result reports
    assert seen_seeds[0] == ["logical-parent_chunk_000001", "single-drawer"]
    assert all(not any(k == "_stored_drawer_id" for k in hit) for hit in result["results"])


def test_a_bm25_only_hit_among_the_top_five_is_not_a_seed():
    """The seeds are vector hits: an entry the union arm added carries ``distance=None``."""
    seen_seeds = []

    def union(hits, *a, **k):
        hits.insert(
            0,
            {
                "id": "bm25-only",
                "drawer_id": "bm25-only",
                "text": "keyword text",
                "wing": "work",
                "room": "notes",
                "source_file": "keyword.md",
                "distance": None,
            },
        )

    def record(seeds, dsn, *a, **k):
        seen_seeds.append(list(seeds))
        return []

    with (
        patch("mempalace.searcher.get_collection", return_value=_vector_collection()),
        patch("mempalace.searcher.get_closets_collection", side_effect=RuntimeError("no closets")),
        patch("mempalace.searcher._merge_bm25_union_candidates", side_effect=union),
        patch("mempalace.config.MempalaceConfig", return_value=_postgres_config()),
        patch("mempalace.searcher._graph_expand_from_seeds", side_effect=record),
        patch("mempalace.searcher._ner_from_query", return_value=[]),
    ):
        search_memories("drawer identity", "/unused", n_results=5, candidate_strategy="hybrid")

    assert seen_seeds == [["logical-parent_chunk_000001", "single-drawer"]]


class _Cur:
    def __init__(self, rows_for):
        self.rows_for, self.sql, self.last = rows_for, [], ""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self.last = sql

    def fetchall(self):
        return self.rows_for(self.last)


class _Conn:
    def __init__(self, cur):
        self.cur, self.autocommit = cur, False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return self.cur

    def transaction(self):
        return self


def _fake_psycopg(rows_for):
    cur = _Cur(rows_for)
    mod = types.ModuleType("psycopg")
    mod.connect = lambda dsn: _Conn(cur)
    return mod, cur


def _rows(sql):
    if "e.name AS name" in sql:
        return [('"Raven"',)]
    if "r.source AS source" in sql:
        return [
            ('"drawer:seed-drawer"',),
            ('"drawer:other-drawer"',),
            ('"other-plain"',),
            ("null",),
        ]
    return []


def test_seed_expansion_matches_drawer_prefixed_sources_and_returns_plain_drawer_ids():
    mod, cur = _fake_psycopg(_rows)
    with patch.dict(sys.modules, {"psycopg": mod}):
        out = searcher._graph_expand_from_seeds(["seed-drawer"], "postgresql://unused")
    seed_sql = [s for s in cur.sql if "WHERE r.source IN" in s]
    assert seed_sql, "no seed Cypher ran"
    assert all("'drawer:seed-drawer'" in s for s in seed_sql)
    assert "other-drawer" in out
    assert "other-plain" in out
    assert "seed-drawer" not in out
    assert not any(d.startswith("drawer:") for d in out)


def test_seed_ids_with_unexpected_characters_are_skipped(caplog):
    mod, cur = _fake_psycopg(_rows)
    with (
        patch.dict(sys.modules, {"psycopg": mod}),
        caplog.at_level("DEBUG", logger=searcher.logger.name),
    ):
        out = searcher._graph_expand_from_seeds(
            ["seed-drawer", "odd$one", "second-seed"], "postgresql://unused"
        )
    seed_sql = [s for s in cur.sql if "WHERE r.source IN" in s]
    assert seed_sql, "no seed Cypher ran"
    assert not any("odd$one" in s for s in cur.sql)
    assert all("'drawer:seed-drawer'" in s and "'drawer:second-seed'" in s for s in seed_sql)
    assert "other-drawer" in out
    assert "skipped 1 seed" in caplog.text
    assert "odd$one" not in caplog.text


def test_no_query_runs_when_every_seed_id_is_skipped():
    mod, cur = _fake_psycopg(_rows)
    with patch.dict(sys.modules, {"psycopg": mod}):
        assert searcher._graph_expand_from_seeds(["odd$one"], "postgresql://unused") == []
    assert cur.sql == []


def test_entity_names_with_unexpected_characters_are_skipped():
    """A name read back from the graph gets the seed ids' check before it goes in the second query."""

    def rows(sql):
        if "e.name AS name" in sql:
            return [('"Raven"',), ('"odd$name"',)]
        return _rows(sql)

    mod, cur = _fake_psycopg(rows)
    with patch.dict(sys.modules, {"psycopg": mod}):
        out = searcher._graph_expand_from_seeds(["seed-drawer"], "postgresql://unused")
    assert not any("odd$name" in s for s in cur.sql)
    assert any("name: 'Raven'" in s for s in cur.sql), "the other name was not looked up"
    assert "other-drawer" in out


def test_entity_expansion_returns_plain_drawer_ids():
    mod, _cur = _fake_psycopg(_rows)
    with patch.dict(sys.modules, {"psycopg": mod}):
        out = searcher._graph_expand_from_entities(["Raven"], "postgresql://unused")
    assert "other-drawer" in out and "seed-drawer" in out
    assert not any(d.startswith("drawer:") for d in out)


def test_entity_expansion_skips_a_source_that_names_no_drawer():
    """A bare ``drawer:`` source strips to nothing: no empty id leaves the entity arm."""
    mod, _cur = _fake_psycopg(
        lambda sql: [('"drawer:"',), ('"drawer:other-drawer"',)] if "r.source AS" in sql else []
    )
    with patch.dict(sys.modules, {"psycopg": mod}):
        out = searcher._graph_expand_from_entities(["Raven"], "postgresql://unused")
    assert out == ["other-drawer"]


@pytest.mark.parametrize("arm", ["seeded", "ner"])
def test_a_source_file_filter_drops_a_graph_row_from_another_file(arm):
    """Graph rows obey ``source_file`` as the union arm's do: an exact match on the stored path."""
    rows = [
        ("same-file", "work", "notes", "same", {"source_file": "/p/a.md", "chunk_index": 0}),
        ("other-file", "work", "notes", "other", {"source_file": "/p/b.md", "chunk_index": 0}),
        ("same-name", "work", "notes", "name", {"source_file": "/q/a.md", "chunk_index": 0}),
        ("no-file", "work", "notes", "none", None),
    ]
    ids = [r[0] for r in rows]
    mod, _cur = _fake_psycopg(lambda sql: rows)

    def merged(source_file):
        hits = [{"drawer_id": "seed", "_stored_drawer_id": "seed", "distance": 0.1}]
        with (
            patch.dict(sys.modules, {"psycopg": mod}),
            patch("mempalace.searcher._merge_bm25_union_candidates"),
            patch("mempalace.config.MempalaceConfig", return_value=_postgres_config()),
            patch(
                "mempalace.searcher._graph_expand_from_seeds",
                return_value=ids if arm == "seeded" else [],
            ),
            patch("mempalace.searcher._ner_from_query", return_value=["Raven"]),
            patch(
                "mempalace.searcher._graph_expand_from_entities",
                return_value=ids if arm == "ner" else [],
            ),
        ):
            searcher._merge_hybrid_candidates(
                hits, None, "Raven", None, None, 5, source_file=source_file
            )
        return [h["id"] for h in hits[1:]]

    assert merged(None) == ids  # control: without the filter every row enters
    assert merged("/p/a.md") == ["same-file"]


@pytest.mark.parametrize("fusion_mode", ["convex", "rrf"])
def test_search_results_do_not_carry_the_internal_ids(fusion_mode):
    """The internal identity fields reach the fusion ranker (PR 896 r1: popped
    before it, RRF fused distinct drawers) and never the caller: ``query.py``
    strips them after the ranking."""
    with patch("mempalace.searcher.get_collection", return_value=_vector_collection()):
        with patch(
            "mempalace.searcher.get_closets_collection",
            side_effect=RuntimeError("no closets"),
        ):
            out = searcher.search_memories("chunk", "/unused", n_results=5, fusion_mode=fusion_mode)
    assert sorted(h["drawer_id"] for h in out["results"]) == ["logical-parent", "single-drawer"]
    for key in ("_stored_drawer_id", "_source_file_full", "_chunk_index", "_sort_key"):
        assert all(key not in h for h in out["results"]), key


def _one_drawer_sqlite(tmp_path):
    import sqlite3

    conn = sqlite3.connect(tmp_path / "chroma.sqlite3")
    conn.executescript(
        """
        CREATE VIRTUAL TABLE embedding_fulltext_search USING fts5(string_value, tokenize='trigram');
        CREATE TABLE embedding_metadata (id INTEGER, key TEXT, string_value TEXT, int_value INTEGER);
        CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE segments (id TEXT PRIMARY KEY, collection TEXT);
        CREATE TABLE embeddings (id INTEGER PRIMARY KEY, segment_id TEXT, embedding_id TEXT, created_at TEXT);
        INSERT INTO collections VALUES ('c1', 'mempalace_drawers');
        INSERT INTO segments VALUES ('s1', 'c1');
        INSERT INTO embeddings VALUES (1, 's1', 'drawer-cat-1', '2026-05-03');
        INSERT INTO embedding_fulltext_search (rowid, string_value) VALUES (1, 'the cat sat');
        INSERT INTO embedding_metadata VALUES (1, 'chroma:document', 'the cat sat', NULL);
        INSERT INTO embedding_metadata VALUES (1, 'wing', 'general', NULL);
        INSERT INTO embedding_metadata VALUES (1, 'room', 'inbox', NULL);
        INSERT INTO embedding_metadata VALUES (1, 'source_file', '/x/cat.md', NULL);
        INSERT INTO embedding_metadata VALUES (1, 'filed_at', '2026-05-03', NULL);
        """
    )
    conn.commit()
    conn.close()


def test_bm25_only_fallback_never_carries_the_stored_id(tmp_path):
    # The BM25-only fallback (vector search disabled; cli_search) is a public response: the internal stored id is
    # never carried (each hit is rebuilt from named fields; the stored id lives only on the intermediate row). A pin, green at base.
    _one_drawer_sqlite(tmp_path)
    out = searcher._bm25_only_via_sqlite(
        "cat sat", str(tmp_path), n_results=5, collection_name="mempalace_drawers"
    )
    assert out["results"], "the fixture drawer was not found"
    assert all("_stored_drawer_id" not in h for h in out["results"])
