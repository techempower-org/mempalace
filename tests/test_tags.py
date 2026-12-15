"""Multi-label tag tests (techempower-org/mempalace#39).

Covers the helper module, the chroma backend's tag post-filter, the MCP
tools that read/write tags, and the searcher integration. Postgres
backend coverage lives in ``tests/test_backends_postgres.py`` and is
gated on the optional dependency.
"""

from __future__ import annotations

import pytest

from mempalace.tags import (
    apply_tags_to_metadata,
    extract_tags_from_metadata,
    metadata_matches_all_tags,
    normalise_tag,
    normalise_tags,
    string_to_tags,
    tags_to_string,
)


# ---------------------------------------------------------------------------
# Helper module
# ---------------------------------------------------------------------------


class TestNormaliseTag:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("important", "important"),
            ("ImPortAnt", "important"),
            ("  spaced  ", "spaced"),
            ("Project X", "project-x"),
            ("foo_bar", "foo_bar"),
            ("v1.2.3", "v1.2.3"),
            ("with-hyphen", "with-hyphen"),
        ],
    )
    def test_canonical_forms(self, raw, expected):
        assert normalise_tag(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", "!@#$", None, 42, [], {}])
    def test_invalid_inputs_return_none(self, raw):
        assert normalise_tag(raw) is None

    def test_strips_disallowed_chars(self):
        assert normalise_tag("foo!bar@baz") == "foobarbaz"


class TestNormaliseTags:
    def test_dedupes_preserving_order(self):
        assert normalise_tags(["a", "b", "A", "B"]) == ["a", "b"]

    def test_drops_invalid_entries(self):
        assert normalise_tags(["good", "", None, "also-good"]) == ["good", "also-good"]

    def test_empty_input(self):
        assert normalise_tags(None) == []
        assert normalise_tags([]) == []


class TestSerialisation:
    def test_tags_to_string_wraps_with_pipes(self):
        assert tags_to_string(["a", "b", "c"]) == "|a|b|c|"

    def test_empty_list_serialises_to_empty_string(self):
        assert tags_to_string([]) == ""

    def test_round_trip(self):
        original = ["important", "project-x", "draft"]
        assert string_to_tags(tags_to_string(original)) == original

    def test_string_to_tags_empty(self):
        assert string_to_tags("") == []
        assert string_to_tags(None) == []


class TestApplyTagsToMetadata:
    def test_writes_both_list_and_string_form(self):
        meta = {"wing": "w"}
        result = apply_tags_to_metadata(meta, ["b", "a"])
        assert result == ["b", "a"]
        assert meta["tags"] == ["b", "a"]
        assert meta["tags_str"] == "|b|a|"

    def test_empty_clears_existing(self):
        meta = {"tags": ["old"], "tags_str": "|old|"}
        apply_tags_to_metadata(meta, [])
        assert "tags" not in meta
        assert "tags_str" not in meta

    def test_none_preserves_existing(self):
        meta = {"tags": ["keep"], "tags_str": "|keep|"}
        returned = apply_tags_to_metadata(meta, None)
        assert returned == ["keep"]
        assert meta["tags"] == ["keep"]


class TestExtractTagsFromMetadata:
    def test_reads_list_form(self):
        assert extract_tags_from_metadata({"tags": ["a", "b"]}) == ["a", "b"]

    def test_falls_back_to_string_form(self):
        assert extract_tags_from_metadata({"tags_str": "|x|y|"}) == ["x", "y"]

    def test_missing_returns_empty(self):
        assert extract_tags_from_metadata({}) == []
        assert extract_tags_from_metadata(None) == []


class TestMetadataMatchesAllTags:
    def test_all_present(self):
        meta = {"tags": ["a", "b", "c"]}
        assert metadata_matches_all_tags(meta, ["a", "c"])

    def test_partial_match_fails(self):
        meta = {"tags": ["a", "b"]}
        assert not metadata_matches_all_tags(meta, ["a", "z"])

    def test_empty_required_always_matches(self):
        assert metadata_matches_all_tags({"tags": []}, [])
        assert metadata_matches_all_tags(None, [])


# ---------------------------------------------------------------------------
# Chroma backend post-filtering (the legacy backend)
# ---------------------------------------------------------------------------


class TestChromaBackendTags:
    """Exercise the chroma collection's tag post-filter behaviour."""

    def _seed(self, palace_path):
        from mempalace.backends import PalaceRef
        from mempalace.backends.chroma import ChromaBackend

        backend = ChromaBackend()
        col = backend.get_collection(
            palace=PalaceRef(id=palace_path, local_path=palace_path),
            collection_name="mempalace_drawers",
            create=True,
        )
        col.upsert(
            ids=["d1", "d2", "d3", "d4"],
            documents=[
                "alpha document about indexing",
                "beta document about indexing",
                "gamma untagged document",
                "delta tagged with one tag",
            ],
            metadatas=[
                {
                    "wing": "w",
                    "room": "r",
                    "tags": ["important", "project-x"],
                    "tags_str": "|important|project-x|",
                },
                {
                    "wing": "w",
                    "room": "r",
                    "tags": ["important"],
                    "tags_str": "|important|",
                },
                {"wing": "w", "room": "r"},
                {
                    "wing": "w",
                    "room": "r",
                    "tags": ["project-x"],
                    "tags_str": "|project-x|",
                },
            ],
        )
        return col

    def test_get_filters_by_single_tag(self, palace_path):
        col = self._seed(palace_path)
        result = col.get(where={"tags": {"$contains_all": ["important"]}})
        assert set(result.ids) == {"d1", "d2"}

    def test_get_filters_with_and_logic(self, palace_path):
        col = self._seed(palace_path)
        result = col.get(where={"tags": {"$contains_all": ["important", "project-x"]}})
        assert result.ids == ["d1"]

    def test_get_returns_empty_when_no_drawer_has_all(self, palace_path):
        col = self._seed(palace_path)
        result = col.get(where={"tags": {"$contains_all": ["important", "nonexistent"]}})
        assert result.ids == []

    def test_get_combines_tag_filter_with_wing(self, palace_path):
        col = self._seed(palace_path)
        result = col.get(
            where={"$and": [{"wing": "w"}, {"tags": {"$contains_all": ["project-x"]}}]}
        )
        assert set(result.ids) == {"d1", "d4"}

    def test_contains_any(self, palace_path):
        col = self._seed(palace_path)
        result = col.get(where={"tags": {"$contains_any": ["project-x", "nonexistent"]}})
        assert set(result.ids) == {"d1", "d4"}

    def test_query_post_filters_results(self, palace_path):
        col = self._seed(palace_path)
        result = col.query(
            query_texts=["indexing"],
            n_results=10,
            where={"tags": {"$contains_all": ["important"]}},
        )
        # Expect d1+d2 (the indexing-mentioning docs that carry "important").
        returned = set(result.ids[0])
        assert returned <= {"d1", "d2"}
        assert returned, "tag-filtered query should return at least one hit"

    def test_query_without_tags_still_works(self, palace_path):
        col = self._seed(palace_path)
        result = col.query(query_texts=["indexing"], n_results=10)
        # Untagged drawer is included when no tag filter is applied.
        assert "d3" in set(result.ids[0])


# ---------------------------------------------------------------------------
# MCP tool integration
# ---------------------------------------------------------------------------


def _patch_mcp_server(monkeypatch, config, kg):
    """Mirror tests/test_mcp_server.py's helper for module-global patching."""
    from mempalace import mcp_server

    monkeypatch.setattr(mcp_server, "_config", config)
    monkeypatch.setattr(mcp_server, "_get_kg", lambda *a, **kw: kg)


class TestAddDrawerWithTags:
    def test_tags_persisted_and_normalised(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_get_drawer

        result = tool_add_drawer(
            wing="w",
            room="r",
            content="content for the tagged drawer",
            tags=["ImPortAnt", "Project X", "important"],  # dup + casing
        )
        assert result["success"] is True
        assert result["tags"] == ["important", "project-x"]

        fetched = tool_get_drawer(result["drawer_id"])
        assert fetched["tags"] == ["important", "project-x"]

    def test_no_tags_arg_triggers_auto_extraction(self, monkeypatch, config, palace_path, kg):
        # Pre-#201: omitting ``tags`` left the drawer untagged.
        # Post-#201: omitting ``tags`` triggers TF-IDF auto-extraction
        # against the wing/room corpus. ``tags=[]`` is still the
        # "explicit empty" escape hatch (covered separately).
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer

        result = tool_add_drawer(wing="w", room="r", content="untagged drawer content")
        assert result["success"] is True
        assert isinstance(result["tags"], list)
        # All output normalised — the contract from ``mempalace.tags``.
        for tag in result["tags"]:
            assert tag == tag.lower()
            assert " " not in tag

    def test_explicit_empty_tags_skips_auto_extraction(self, monkeypatch, config, palace_path, kg):
        # Explicit ``tags=[]`` is the caller saying "no tags" — auto-extract
        # must NOT fire even though the content has plenty of usable tokens.
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer

        result = tool_add_drawer(wing="w", room="r", content="untagged drawer content", tags=[])
        assert result["success"] is True
        assert result["tags"] == []


class TestUpdateDrawerTags:
    def test_replace_tag_list(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_update_drawer

        added = tool_add_drawer(wing="w", room="r", content="content to retag", tags=["original"])
        updated = tool_update_drawer(drawer_id=added["drawer_id"], tags=["new", "other"])
        assert updated["success"] is True
        assert updated["tags"] == ["new", "other"]

    def test_clear_with_empty_list(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_update_drawer

        added = tool_add_drawer(
            wing="w", room="r", content="content to clear tags from", tags=["x", "y"]
        )
        updated = tool_update_drawer(drawer_id=added["drawer_id"], tags=[])
        assert updated["tags"] == []

    def test_none_preserves_existing(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_update_drawer

        added = tool_add_drawer(
            wing="w", room="r", content="content with stable tags", tags=["keep-me"]
        )
        # Update only the room — tags must survive.
        updated = tool_update_drawer(drawer_id=added["drawer_id"], room="r2")
        assert updated["tags"] == ["keep-me"]


class TestListTags:
    def test_lists_tags_with_counts(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_list_tags

        tool_add_drawer(wing="listtags", room="r", content="d1 content alpha", tags=["a", "b"])
        tool_add_drawer(wing="listtags", room="r", content="d2 content beta", tags=["a"])
        tool_add_drawer(wing="listtags", room="r", content="d3 content gamma", tags=["c"])

        result = tool_list_tags(wing="listtags")
        by_tag = {item["tag"]: item["count"] for item in result["tags"]}
        assert by_tag == {"a": 2, "b": 1, "c": 1}
        assert result["total_unique_tags"] == 3

    def test_min_count_filter(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_list_tags

        tool_add_drawer(wing="mincount", room="r", content="d1 content one", tags=["popular"])
        tool_add_drawer(wing="mincount", room="r", content="d2 content two", tags=["popular"])
        tool_add_drawer(wing="mincount", room="r", content="d3 content three", tags=["rare"])

        result = tool_list_tags(wing="mincount", min_count=2)
        tags_returned = [item["tag"] for item in result["tags"]]
        assert tags_returned == ["popular"]

    def test_scoped_to_wing(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_list_tags

        tool_add_drawer(wing="w1", room="r", content="content w1 one", tags=["a"])
        tool_add_drawer(wing="w2", room="r", content="content w2 one", tags=["b"])

        result = tool_list_tags(wing="w1")
        tags_returned = [item["tag"] for item in result["tags"]]
        assert tags_returned == ["a"]


class TestListDrawersWithTags:
    def test_filter_by_tags(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_list_drawers

        tool_add_drawer(
            wing="tagfilter", room="r", content="match for tag filter alpha", tags=["a", "b"]
        )
        tool_add_drawer(
            wing="tagfilter", room="r", content="no match for tag filter beta", tags=["b"]
        )
        tool_add_drawer(
            wing="tagfilter", room="r", content="alternate match gamma", tags=["a", "b", "c"]
        )

        result = tool_list_drawers(wing="tagfilter", tags=["a", "b"])
        assert result["total"] == 2
        returned_tags = [set(d["tags"]) for d in result["drawers"]]
        assert all({"a", "b"} <= tags for tags in returned_tags)


# ---------------------------------------------------------------------------
# Searcher
# ---------------------------------------------------------------------------


class TestSearcherBuildWhere:
    def test_tags_added_with_and(self):
        from mempalace.searcher import build_where_filter

        where = build_where_filter(wing="w", room="r", tags=["a", "b"])
        # Wing + room + tags → three AND clauses.
        assert where == {
            "$and": [
                {"wing": "w"},
                {"room": "r"},
                {"tags": {"$contains_all": ["a", "b"]}},
            ]
        }

    def test_only_tags(self):
        from mempalace.searcher import build_where_filter

        where = build_where_filter(tags=["solo"])
        assert where == {"tags": {"$contains_all": ["solo"]}}

    def test_empty_tags_omits_clause(self):
        from mempalace.searcher import build_where_filter

        assert build_where_filter(tags=[]) == {}


class TestSearcherWithTags:
    @pytest.mark.parametrize("strategy", ["union", "hybrid"])
    def test_lexical_candidates_honour_the_tag_filter(
        self, monkeypatch, config, palace_path, kg, strategy
    ):
        # The BM25 union (and hybrid's BM25 step) used to add lexical candidates without the tag filter the vector
        # query applies. Different source files, so no dedup can hide it (found by the 2026-12-14 upstream sync:
        # upstream 83cb12ac fixed the dedup that had masked it in the test below).
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_search

        tool_add_drawer(
            wing="w",
            room="r",
            content="zebrafinch telemetry ledger alpha",
            source_file="a.md",
            tags=["auth"],
        )
        tool_add_drawer(
            wing="w",
            room="r",
            content="zebrafinch telemetry ledger beta",
            source_file="b.md",
            tags=["other"],
        )
        result = tool_search(
            query="zebrafinch telemetry ledger",
            tags=["auth"],
            limit=10,
            candidate_strategy=strategy,
        )
        texts = [h["text"] for h in result.get("results") or []]
        assert any("alpha" in t for t in texts), f"expected the auth-tagged drawer, got {texts}"
        assert not any("beta" in t for t in texts), (
            f"{strategy}: a drawer without the tag came back: {texts}"
        )

    def test_search_returns_only_tagged_drawers(self, monkeypatch, config, palace_path, kg):
        _patch_mcp_server(monkeypatch, config, kg)
        from mempalace.mcp_server import tool_add_drawer, tool_search

        tool_add_drawer(
            wing="w",
            room="r",
            content="JWT tokens and authentication flow notes one",
            tags=["auth"],
        )
        tool_add_drawer(
            wing="w",
            room="r",
            content="JWT tokens and authentication flow notes two",
            tags=["other"],
        )

        result = tool_search(query="JWT tokens authentication", tags=["auth"], limit=10)
        hits = result.get("results") or []
        assert hits, "expected at least one auth-tagged hit"
        for hit in hits:
            # ``tool_search`` doesn't echo tags per hit today (the searcher's
            # public shape predates tags); the assertion is that filtering
            # discarded the non-auth drawer.
            assert "two" not in hit["text"], "search returned a drawer that lacks the required tag"


class _FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        pass

    def fetchall(self):
        return self.rows


class _FakeConn(_FakeCursor):
    def cursor(self):
        return _FakeCursor(self.rows)


def _fake_psycopg(monkeypatch, rows):
    import sys
    import types

    mod = types.SimpleNamespace(connect=lambda *a, **k: _FakeConn(rows))
    monkeypatch.setitem(sys.modules, "psycopg", mod)


class TestPostgresCandidatePathsHonourTags:
    """The two postgres-only candidate sources, without a database: a fake psycopg hands back one drawer with the
    required tag and one without."""

    def test_postgres_bm25_drops_rows_without_the_tags(self, monkeypatch):
        from mempalace import searcher

        _fake_psycopg(
            monkeypatch,
            [
                ("d1", "w", "r", "alpha", {"tags": ["auth"], "source_file": "a.md"}, 1.0),
                ("d2", "w", "r", "beta", {"tags": ["other"], "source_file": "b.md"}, 0.9),
                ("d3", "w", "r", "gamma", '{"tags_str": "|auth|x|", "source_file": "c.md"}', 0.8),
            ],
        )
        out = searcher._bm25_only_via_postgres("q", "postgresql://x", tags=["auth"])
        assert [r["text"] for r in out["results"]] == ["alpha", "gamma"]
        both = searcher._bm25_only_via_postgres("q", "postgresql://x")
        assert [r["text"] for r in both["results"]] == ["alpha", "beta", "gamma"]

    def test_hybrid_graph_expansion_drops_drawers_without_the_tags(self, monkeypatch):
        from mempalace import searcher

        class _PostgresConfig:
            backend = "postgres"
            postgres_dsn = "postgresql://x"

        monkeypatch.setattr("mempalace.config.MempalaceConfig", lambda: _PostgresConfig())
        monkeypatch.setattr(searcher, "_merge_bm25_union_candidates", lambda *a, **k: None)
        monkeypatch.setattr(searcher, "_graph_expand_from_seeds", lambda ids, dsn: ["g1", "g2"])
        monkeypatch.setattr(searcher, "_ner_from_query", lambda q: [])
        _fake_psycopg(
            monkeypatch,
            [
                (
                    "g1",
                    "w",
                    "r",
                    "graph alpha",
                    {"tags": ["auth"], "source_file": "g1.md", "chunk_index": 0},
                ),
                (
                    "g2",
                    "w",
                    "r",
                    "graph beta",
                    {"tags": ["other"], "source_file": "g2.md", "chunk_index": 0},
                ),
            ],
        )
        hits = [
            {
                "id": "seed",
                "distance": 0.1,
                "text": "seed",
                "_source_file_full": "s.md",
                "_chunk_index": 0,
            }
        ]
        searcher._merge_hybrid_candidates(hits, None, "q", None, None, 5, tags=["auth"])
        assert [h["text"] for h in hits] == ["seed", "graph alpha"]


class TestEveryCandidatePathHonoursTags:
    """xreview r1 on #708: the Python guard must hold even when a backend ignores ``where``, and closet hydration
    must not splice a sibling drawer that lacks the tags into an eligible hit's text."""

    def test_lexical_guard_holds_when_the_backend_ignores_where(self, monkeypatch):
        import types

        from mempalace import searcher

        class _Cfg:
            backend = "chroma"

        monkeypatch.setattr("mempalace.config.MempalaceConfig", lambda: _Cfg())

        def hit(i, meta):
            return types.SimpleNamespace(id=f"d{i}", document=f"doc{i}", metadata=meta, score=1.0)

        class _IgnoresWhere:
            def lexical_search(self, **kwargs):
                return types.SimpleNamespace(
                    hits=[
                        hit(1, {"tags": ["auth", "x"], "source_file": "1.md", "chunk_index": 0}),
                        hit(2, {"tags": ["auth"], "source_file": "2.md", "chunk_index": 0}),
                        hit(3, {"tags": ["other"], "source_file": "3.md", "chunk_index": 0}),
                        hit(4, None),
                        hit(5, {"tags_str": "|x|auth|", "source_file": "5.md", "chunk_index": 0}),
                    ]
                )

        hits = []
        searcher._merge_bm25_union_candidates(
            hits, _IgnoresWhere(), "q", None, None, 5, tags=["auth", "x"]
        )
        assert sorted(h["text"] for h in hits) == ["doc1", "doc5"]

    def test_closet_hydration_skips_siblings_without_the_tags(self):
        import types

        from mempalace import searcher

        class _Col:
            def get(self, **kwargs):
                return types.SimpleNamespace(
                    documents=["alpha auth notes", "beta secret sibling", "gamma auth tail"],
                    metadatas=[
                        {"tags": ["auth"], "source_file": "s.md", "chunk_index": 0},
                        {"tags": ["other"], "source_file": "s.md", "chunk_index": 1},
                        {"tags": ["auth"], "source_file": "s.md", "chunk_index": 2},
                    ],
                )

        hits = [{"text": "alpha", "matched_via": "closet", "_source_file_full": "s.md"}]
        searcher._enrich_closet_hits(hits, _Col(), "alpha auth notes", tags=["auth"])
        assert "beta" not in hits[0]["text"], hits[0]["text"]


def test_search_hands_its_tags_to_closet_hydration(monkeypatch, config, palace_path, kg):
    from mempalace import searcher

    _patch_mcp_server(monkeypatch, config, kg)
    from mempalace.mcp_server import tool_add_drawer, tool_search

    seen = {}
    real = searcher._enrich_closet_hits

    def spy(*a, **k):
        seen["tags"] = k.get("tags")
        return real(*a, **k)

    monkeypatch.setattr(searcher, "_enrich_closet_hits", spy)
    tool_add_drawer(
        wing="w", room="r", content="quokka ledger notes", source_file="q.md", tags=["auth"]
    )
    tool_search(query="quokka ledger", tags=["auth"], limit=5)
    assert seen.get("tags") == ["auth"]


@pytest.mark.parametrize("strategy", ["vector", "union", "hybrid"])
def test_search_returns_only_tagged_drawers_even_when_where_drops_the_tags(
    monkeypatch, config, palace_path, kg, strategy
):
    """xreview r2 on #708: a backend that ignores the tags in ``where`` (simulated by dropping them) must still
    yield only tagged drawers: the vector loop, the lexical union and hydration each check metadata themselves."""
    from mempalace import searcher

    _patch_mcp_server(monkeypatch, config, kg)
    from mempalace.mcp_server import tool_add_drawer, tool_search

    real = searcher.build_where_filter
    monkeypatch.setattr(
        searcher, "build_where_filter", lambda *a, **k: real(*a, **{**k, "tags": None})
    )
    tool_add_drawer(
        wing="w", room="r", content="wombat cipher ledger alpha", source_file="a.md", tags=["auth"]
    )
    tool_add_drawer(
        wing="w", room="r", content="wombat cipher ledger beta", source_file="b.md", tags=["other"]
    )
    tool_add_drawer(
        wing="w", room="r", content="wombat cipher ledger gamma", source_file="a.md", tags=["other"]
    )
    result = tool_search(
        query="wombat cipher ledger", tags=["auth"], limit=10, candidate_strategy=strategy
    )
    texts = [h["text"] for h in result.get("results") or []]
    assert any("alpha" in t for t in texts), texts
    assert not any("beta" in t or "gamma" in t for t in texts), f"{strategy}: {texts}"
    assert not any(h.get("closet_preview") for h in result.get("results") or [])


def test_media_route_refuses_a_tag_filter(tmp_path):
    from mempalace import searcher

    out = searcher.search_memories("q", str(tmp_path), tags=["auth"], include_media=True)
    assert "error" in out and "tags" in out["error"]
