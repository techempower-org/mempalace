"""Tests for ``candidate_strategy="union"`` in ``search_memories``.

The default ``"vector"`` strategy gathers candidates from the vector index
only. Docs with strong BM25 signal but vector embeddings far from the query
get skipped — terminology guides looked up by narrative-shaped queries are
the canonical case.

The ``"union"`` strategy also pulls top-K BM25-only candidates from sqlite
FTS5 and merges them into the rerank pool. Both signal sources contribute
candidates; the hybrid rerank picks the best from a richer pool.

Default behavior is unchanged ("vector") — these tests exercise opt-in
"union" mode.
"""

import pytest

from mempalace.convo_miner import file_conversation_exchange
from mempalace.palace import get_collection
from mempalace.searcher import _merge_bm25_union_candidates, search_memories


def _seed_drawers(palace_path):
    """Seed a corpus where the right doc for one query is BM25-strong but
    vector-distant.

    D1-D3 are short narrative tickets that semantically cluster around
    "customer support / order / shipped" vocabulary. D4 is a meta-document
    of bullet rules ("brand voice") that contains rare keywords like
    "Absolutely" and "apologize" the query repeats verbatim — strong BM25
    signal but stylistically far from the narrative tickets.
    """
    col = get_collection(palace_path, create=True)
    col.upsert(
        ids=["D1", "D2", "D3", "D4"],
        documents=[
            "Customer wrote in asking why their order shipped without "
            "the promo sticker. Standard reply explaining the threshold.",
            "Order delivery delayed three days; customer requested a "
            "refund. Support agent processed return via ticket queue.",
            "Customer asked about the missing freebie; the reply "
            "explained the campaign mechanics and shipped status.",
            "Brand voice rules: dry, sturdy, never effusive. "
            "Never 'Absolutely!' Never apologize for policy — explain it. "
            "Avoid premium / curated / elevated vocabulary.",
        ],
        metadatas=[
            {"wing": "shop", "room": "support", "source_file": "ticket_D1.md"},
            {"wing": "shop", "room": "support", "source_file": "ticket_D2.md"},
            {"wing": "shop", "room": "support", "source_file": "ticket_D3.md"},
            {"wing": "shop", "room": "guides", "source_file": "brand_voice_D4.md"},
        ],
    )


_NARRATIVE_QUERY = (
    "A support agent is drafting a reply to a customer asking why their "
    "order shipped without a free sticker. Draft the reply, but never say "
    "'Absolutely!' and do not apologize for policy."
)


class TestCandidateUnion:
    def test_default_vector_strategy_unchanged(self, tmp_path):
        """Default behavior must be identical to omitting the parameter."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        without = search_memories(_NARRATIVE_QUERY, palace, n_results=5)
        with_default = search_memories(
            _NARRATIVE_QUERY, palace, n_results=5, candidate_strategy="vector"
        )
        ids_a = [h["source_file"] for h in without["results"]]
        ids_b = [h["source_file"] for h in with_default["results"]]
        assert ids_a == ids_b, "explicit candidate_strategy='vector' must match default"

    def test_union_surfaces_bm25_strong_vector_distant_doc(self, tmp_path):
        """The brand-voice doc has strong BM25 signal for the query but is
        stylistically far from the narrative tickets. Union mode must
        retrieve it; vector-only mode is allowed to miss it."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        result = search_memories(_NARRATIVE_QUERY, palace, n_results=5, candidate_strategy="union")
        ids = [h["source_file"] for h in result["results"]]
        assert "brand_voice_D4.md" in ids, (
            f"union mode must surface BM25-strong docs even when vector signal is weak; got {ids}"
        )

    def test_union_preserves_vector_hits(self, tmp_path):
        """Union mode must not drop docs that vector-only mode finds —
        the rerank pool grows, it doesn't shrink."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        vector = search_memories(_NARRATIVE_QUERY, palace, n_results=5, candidate_strategy="vector")
        union = search_memories(_NARRATIVE_QUERY, palace, n_results=5, candidate_strategy="union")
        vec_ids = {h["source_file"] for h in vector["results"]}
        union_ids = {h["source_file"] for h in union["results"]}
        # In a 4-doc corpus with n_results=5, both should return all 4.
        # The invariant is: union should not lose anything vector found.
        missing = vec_ids - union_ids
        assert not missing, f"union dropped docs that vector found: {missing}"

    def test_union_handles_empty_palace(self, tmp_path):
        """No drawers — union mode should return empty results, not crash."""
        palace = str(tmp_path / "palace")
        get_collection(palace, create=True)  # create empty collection
        result = search_memories("anything", palace, n_results=5, candidate_strategy="union")
        assert result.get("results", []) == []

    def test_invalid_candidate_strategy_raises(self, tmp_path):
        """Bad arg should raise rather than silently fall back."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        import pytest

        with pytest.raises(ValueError, match="candidate_strategy"):
            search_memories("anything", palace, n_results=5, candidate_strategy="bogus")

    def test_invalid_strategy_raises_even_when_vector_disabled(self, tmp_path):
        """Validation must happen before the ``vector_disabled`` early return —
        invalid values must fail consistently regardless of routing."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        import pytest

        with pytest.raises(ValueError, match="candidate_strategy"):
            search_memories(
                "anything",
                palace,
                n_results=5,
                vector_disabled=True,
                candidate_strategy="bogus",
            )

    def test_union_respects_n_results_limit(self, tmp_path):
        """When the merged candidate set is larger than ``n_results``, the
        result must be trimmed back to the requested size — the MCP
        ``limit`` contract depends on this invariant."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        # 4-doc corpus, n_results=2 → union pool can grow to ~8 candidates,
        # rerank reorders them, but final list must respect the cap.
        result = search_memories(_NARRATIVE_QUERY, palace, n_results=2, candidate_strategy="union")
        assert len(result["results"]) <= 2, (
            f"union must trim to n_results=2; got {len(result['results'])} results"
        )

    def test_union_respects_max_distance_set(self, tmp_path):
        """``max_distance`` remains a vector-distance threshold in union mode:
        lexical candidates may join only when they have a real distance that
        satisfies it."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        # Sanity: without max_distance, union surfaces the BM25-strong doc.
        unfiltered = search_memories(
            _NARRATIVE_QUERY, palace, n_results=5, candidate_strategy="union"
        )
        assert "brand_voice_D4.md" in {h["source_file"] for h in unfiltered["results"]}

        # With a tight max_distance, every returned hit must have a real
        # (non-None) distance that satisfies the threshold.
        filtered = search_memories(
            _NARRATIVE_QUERY,
            palace,
            n_results=5,
            candidate_strategy="union",
            max_distance=0.5,
        )
        for h in filtered["results"]:
            assert h.get("distance") is not None, (
                f"union under max_distance must not inject unscored candidates; offending hit: {h}"
            )
            assert h["distance"] <= 0.5, f"hit violates max_distance=0.5: distance={h['distance']}"

    def test_union_dedup_is_chunk_precise_not_basename(self, tmp_path):
        """Two files with the same basename in different directories must
        not collide — union must dedup on full path (or chunk-level key),
        not on basename alone. Otherwise a BM25-strong README from one
        directory silently shadows a BM25-strong README from another.
        """
        palace = str(tmp_path / "palace")
        col = get_collection(palace, create=True)
        col.upsert(
            ids=["A_README", "B_README", "narrative"],
            documents=[
                # Both README files share the basename README.md but live
                # in different directories. Each contains distinctive
                # terminology a query might surface via BM25.
                "PROJECT ALPHA: configuration for the Frobnitz subsystem. "
                "Set FROBNITZ_TIMEOUT=30 to enable widget rotation.",
                "PROJECT BETA: configuration for the Wibble subsystem. "
                "Set WIBBLE_THRESHOLD=0.5 to enable signal smoothing.",
                "Engineers occasionally chat about how the legacy "
                "subsystems all need their config knobs tweaked.",
            ],
            metadatas=[
                {"wing": "code", "room": "docs", "source_file": "alpha/README.md"},
                {"wing": "code", "room": "docs", "source_file": "beta/README.md"},
                {"wing": "code", "room": "docs", "source_file": "chat.md"},
            ],
        )
        # Query that hits BM25 for BOTH READMEs (distinct vocab from each).
        # Vector-only might pick the chat doc as semantically "closest";
        # union must surface both READMEs without basename collision.
        result = search_memories(
            "FROBNITZ_TIMEOUT WIBBLE_THRESHOLD configuration",
            palace,
            n_results=5,
            candidate_strategy="union",
        )
        sources = [h["source_file"] for h in result["results"]]
        readme_count = sum(1 for s in sources if s == "README.md")
        assert readme_count >= 2, (
            f"union must surface both README.md files from different dirs "
            f"(basename collision would drop one); got sources={sources}"
        )

    def test_union_keeps_live_filed_drawers_that_share_a_source_file(self, tmp_path):
        """``file_conversation_exchange`` writes every drawer with
        ``chunk_index`` 0, so drawers filed under one ``source_file`` (e.g. one
        Hermes session) looked like the same chunk to the union dedup and only
        one of them was admitted as a lexical candidate.

        The merge step is called directly: the test embedder is a bag of words
        that finds these drawers on the vector side too, which would hide the
        lexical-side drop.
        """
        token = "qzx7741"
        palace = str(tmp_path / "palace")
        col = get_collection(palace, create=True)
        wanted = set()
        for n in range(5):
            wanted.add(
                file_conversation_exchange(
                    col,
                    wing="w",
                    room="conversations",
                    text=f"User: update {n}\n\nAssistant: noted, the reference is {token}.",
                    source_file="session:A",
                    agent="test",
                )
            )
        hits = []
        _merge_bm25_union_candidates(hits, col, token, None, None, n_results=10)
        found = {h["drawer_id"] for h in hits}
        assert found == wanted, f"union dropped drawers sharing a source_file: {wanted - found}"

    def test_union_still_surfaces_each_chunk_of_one_chunked_drawer(self, tmp_path):
        """Chunks of one logical drawer share ``parent_drawer_id``; keying the
        dedup on the drawer id alone would let one chunk shadow the others."""
        palace = str(tmp_path / "palace")
        col = get_collection(palace, create=True)
        col.upsert(
            ids=["P_c0", "P_c1", "other"],
            documents=[
                "Notes on the Frobnitz subsystem: FROBNITZ_TIMEOUT controls rotation.",
                "Notes on the Wibble subsystem: WIBBLE_THRESHOLD controls smoothing.",
                "Engineers occasionally chat about legacy config knobs.",
            ],
            metadatas=[
                {
                    "wing": "code",
                    "room": "docs",
                    "source_file": "/p/notes.md",
                    "chunk_index": 0,
                    "parent_drawer_id": "P",
                },
                {
                    "wing": "code",
                    "room": "docs",
                    "source_file": "/p/notes.md",
                    "chunk_index": 1,
                    "parent_drawer_id": "P",
                },
                {"wing": "code", "room": "docs", "source_file": "/p/chat.md", "chunk_index": 0},
            ],
        )
        hits = []
        _merge_bm25_union_candidates(
            hits, col, "FROBNITZ_TIMEOUT WIBBLE_THRESHOLD", None, None, n_results=10
        )
        texts = [h["text"] for h in hits]
        assert any("FROBNITZ_TIMEOUT" in t for t in texts), texts
        assert any("WIBBLE_THRESHOLD" in t for t in texts), texts

    def test_union_respects_source_file_filter(self, tmp_path):
        """Union pulls BM25 candidates from sqlite FTS5 directly; the
        source_file filter must constrain that pool too, not just the vector
        path — otherwise union silently re-injects other sources (#1815)."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        result = search_memories(
            _NARRATIVE_QUERY,
            palace,
            n_results=5,
            candidate_strategy="union",
            source_file="ticket_D2.md",
        )
        sources = {h["source_file"] for h in result["results"]}
        assert sources <= {"ticket_D2.md"}, (
            f"union must honor source_file on the BM25 pool; got {sources}"
        )
        # The BM25-strong brand-voice doc must NOT leak past the filter.
        assert "brand_voice_D4.md" not in sources


class TestHybridRankTolerantOfMissingDistance:
    """``_hybrid_rank`` accepts ``distance=None`` — required for BM25-only
    candidates injected by union mode."""

    def test_distance_none_scored_as_zero_vector_sim(self):
        from mempalace.searcher import _hybrid_rank

        results = [
            {"text": "alpha beta gamma", "distance": 0.2},  # close vector match
            {"text": "alpha alpha alpha", "distance": None},  # BM25-only — heavy term repetition
        ]
        # Query matches "alpha" heavily; the BM25-only candidate with no
        # vector signal should still rank competitively on BM25 alone.
        ranked = _hybrid_rank(results, "alpha")
        assert all("bm25_score" in r for r in ranked), "rerank should add bm25_score"
        # Both must survive — neither should crash on distance=None.
        assert len(ranked) == 2


class TestHybridWeightsEnvKnob:
    """``_hybrid_weights`` exposes the convex blend as a live env knob
    (PALACE_HYBRID_VECTOR_WEIGHT / PALACE_HYBRID_BM25_WEIGHT) for the #111
    scorer-weight tuning. Defaults reproduce the historical 0.6/0.4 blend so
    behavior is unchanged unless an operator sets the env."""

    def test_default_weights_are_historical_blend(self, monkeypatch):
        from mempalace.searcher import _hybrid_weights

        monkeypatch.delenv("PALACE_HYBRID_VECTOR_WEIGHT", raising=False)
        monkeypatch.delenv("PALACE_HYBRID_BM25_WEIGHT", raising=False)
        assert _hybrid_weights() == (0.6, 0.4)

    def test_env_overrides_both_weights(self, monkeypatch):
        from mempalace.searcher import _hybrid_weights

        monkeypatch.setenv("PALACE_HYBRID_VECTOR_WEIGHT", "0.85")
        monkeypatch.setenv("PALACE_HYBRID_BM25_WEIGHT", "0.15")
        assert _hybrid_weights() == (0.85, 0.15)

    def test_unparseable_and_negative_fall_back_to_default(self, monkeypatch):
        from mempalace.searcher import _hybrid_weights

        monkeypatch.setenv("PALACE_HYBRID_VECTOR_WEIGHT", "not-a-float")
        monkeypatch.setenv("PALACE_HYBRID_BM25_WEIGHT", "-0.3")
        assert _hybrid_weights() == (0.6, 0.4)

    def test_hybrid_rank_reads_env_when_weights_omitted(self, monkeypatch):
        from mempalace.searcher import _hybrid_rank

        # Two candidates: A has the better vector distance, B has the heavier
        # BM25 term. A high vector weight must rank A first; a high BM25 weight
        # must rank B first — proving _hybrid_rank consumes the env knob when
        # called the way the fusion dispatch calls it (no explicit weights).
        def pool():
            return [
                {"text": "alpha beta", "distance": 0.20},  # A: better vector
                {"text": "alpha alpha alpha", "distance": 0.40},  # B: heavier BM25
            ]

        monkeypatch.setenv("PALACE_HYBRID_VECTOR_WEIGHT", "0.95")
        monkeypatch.setenv("PALACE_HYBRID_BM25_WEIGHT", "0.05")
        ranked = _hybrid_rank(pool(), "alpha")
        assert ranked[0]["distance"] == 0.20  # vector-dominant → A first

        monkeypatch.setenv("PALACE_HYBRID_VECTOR_WEIGHT", "0.05")
        monkeypatch.setenv("PALACE_HYBRID_BM25_WEIGHT", "0.95")
        ranked = _hybrid_rank(pool(), "alpha")
        assert ranked[0]["distance"] == 0.40  # BM25-dominant → B first

    def test_explicit_kwargs_bypass_env(self, monkeypatch):
        from mempalace.searcher import _hybrid_rank

        # Env says BM25-dominant, but an explicit vector-dominant kwarg wins —
        # tests stay deterministic regardless of ambient env.
        monkeypatch.setenv("PALACE_HYBRID_VECTOR_WEIGHT", "0.05")
        monkeypatch.setenv("PALACE_HYBRID_BM25_WEIGHT", "0.95")
        results = [
            {"text": "alpha beta", "distance": 0.20},
            {"text": "alpha alpha alpha", "distance": 0.40},
        ]
        ranked = _hybrid_rank(results, "alpha", vector_weight=0.95, bm25_weight=0.05)
        assert ranked[0]["distance"] == 0.20


class TestUnionPostgresPath:
    """The postgres dispatch inside ``_merge_bm25_union_candidates``.

    Fork-only branch: upstream's merger has a single ``lexical_search``
    path, so upstream tests never exercise the ``use_postgres`` arm.
    Regression guard for the b46f18d upstream-sync merge, where the
    postgres results were clobbered by an unconditional ``bm25_extra = []``
    and the follow-up loop read ``lexical`` — a name only bound on the
    capability path (UnboundLocalError, techempower-org/mempalace#378).
    """

    @staticmethod
    def _fake_pg_hit():
        return {
            "text": "Brand voice rules: dry, sturdy, never effusive.",
            "wing": "shop",
            "room": "guides",
            "source_file": "brand_voice_D4.md",
            "source_path": "/palace/shop/guides/brand_voice_D4.md",
            "created_at": "2026-08-01T00:00:00",
            "authored_at": "2026-08-01T00:00:00",
            "similarity": None,
            "distance": None,
            "effective_distance": None,
            "closet_boost": 0.0,
            "matched_via": "bm25_postgres",
            "bm25_score": 1.234,
            "_source_file_full": "/palace/shop/guides/brand_voice_D4.md",
            "_chunk_index": 0,
        }

    def test_postgres_path_merges_bm25_hits_without_lexical_fetch(self, monkeypatch):
        from mempalace import searcher

        class _PostgresConfig:
            backend = "postgres"
            postgres_dsn = "postgresql://palace@localhost:5433/test"

        monkeypatch.setattr("mempalace.config.MempalaceConfig", lambda: _PostgresConfig())
        monkeypatch.setattr(
            searcher,
            "_bm25_only_via_postgres",
            lambda *args, **kwargs: {"results": [self._fake_pg_hit()]},
        )

        class _NoLexicalCollection:
            def lexical_search(self, **kwargs):
                raise AssertionError("postgres path must not call the collection's lexical_search")

        hits = []
        searcher._merge_bm25_union_candidates(
            hits,
            _NoLexicalCollection(),
            query="brand voice rules",
            wing="shop",
            room="",
            n_results=5,
        )

        assert [h["source_file"] for h in hits] == ["brand_voice_D4.md"], (
            "postgres BM25 candidates must survive the merge, not be clobbered"
        )
        assert hits[0]["matched_via"] == "bm25_postgres"
        assert hits[0]["distance"] is None  # BM25-only entries carry no vector distance


def _vector_hit(drawer_id, full, chunk_index, text="vector side"):
    """A hit as the vector side builds it (query.py): resolved drawer id, full path, chunk index."""
    return {
        "drawer_id": drawer_id,
        "text": text,
        "source_file": full.rsplit("/", 1)[-1],
        "_source_file_full": full,
        "_chunk_index": chunk_index,
        "matched_via": "vector",
    }


class TestUnionDedupKey:
    """xreview 731 r1: the union dedup key names one stored chunk on both sides, never collapses rows the
    old key kept, and keeps the no-drawer fallback order (full path + chunk index before the basename)."""

    def test_postgres_arm_does_not_duplicate_a_vector_hit_on_the_same_chunk(self, monkeypatch):
        """The postgres arm built its entries with ``id`` (the raw stored id), never ``drawer_id``, so a chunk
        the vector side already returned under its resolved drawer id keyed differently and came back twice."""
        import sys
        import types

        rows = [
            (
                "P_c0",
                "code",
                "docs",
                "FROBNITZ_TIMEOUT controls rotation.",
                {"source_file": "/p/notes.md", "chunk_index": 0, "parent_drawer_id": "P"},
                0.9,
            )
        ]

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params):
                pass

            def fetchall(self):
                return rows

        class _Conn(_Cur):
            def cursor(self):
                return _Cur()

        fake = types.ModuleType("psycopg")
        fake.connect = lambda dsn: _Conn()
        monkeypatch.setitem(sys.modules, "psycopg", fake)

        class _PostgresConfig:
            backend = "postgres"
            postgres_dsn = "postgresql://palace@localhost:5433/test"

        monkeypatch.setattr("mempalace.config.MempalaceConfig", lambda: _PostgresConfig())

        class _NoLexicalCollection:
            def lexical_search(self, **kwargs):
                raise AssertionError("postgres path must not call the collection's lexical_search")

        hits = [_vector_hit("P", "/p/notes.md", 0)]
        _merge_bm25_union_candidates(
            hits, _NoLexicalCollection(), "FROBNITZ_TIMEOUT", "code", "", n_results=5
        )
        assert len(hits) == 1, (
            f"the same stored chunk came back twice: {[h.get('matched_via') for h in hits]}"
        )

    @pytest.mark.parametrize("missing_id", [None, ""])
    def test_postgres_arm_does_not_duplicate_a_vector_hit_that_lacks_a_drawer_id(
        self, monkeypatch, missing_id
    ):
        """xreview 731 r2 item 2, postgres arm: a vector hit with an absent or empty drawer id and the postgres row
        of the same chunk with a resolved id. The old key matched them on (full path, chunk index); so must this."""
        import sys
        import types

        rows = [
            (
                "P_c0",
                "code",
                "docs",
                "FROBNITZ_TIMEOUT controls rotation.",
                {"source_file": "/p/notes.md", "chunk_index": 0, "parent_drawer_id": "P"},
                0.9,
            )
        ]

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params):
                pass

            def fetchall(self):
                return rows

        class _Conn(_Cur):
            def cursor(self):
                return _Cur()

        fake = types.ModuleType("psycopg")
        fake.connect = lambda dsn: _Conn()
        monkeypatch.setitem(sys.modules, "psycopg", fake)

        class _PostgresConfig:
            backend = "postgres"
            postgres_dsn = "postgresql://palace@localhost:5433/test"

        monkeypatch.setattr("mempalace.config.MempalaceConfig", lambda: _PostgresConfig())

        class _NoLexicalCollection:
            def lexical_search(self, **kwargs):
                raise AssertionError("postgres path must not call the collection's lexical_search")

        hits = [_vector_hit(missing_id, "/p/notes.md", 0)]
        _merge_bm25_union_candidates(
            hits, _NoLexicalCollection(), "FROBNITZ_TIMEOUT", "code", "", n_results=5
        )
        assert len(hits) == 1, (
            f"the same stored chunk came back twice: {[h.get('matched_via') for h in hits]}"
        )

    def test_rows_of_one_parent_without_chunk_index_are_all_kept(self, tmp_path):
        """Two legacy rows resolving to one parent with no chunk_index and distinct sources: the old key kept
        both (basename fallback); a drawer key with chunk index None made them one."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["L1", "L2"],
            documents=["QUUXALPHA legacy row one.", "QUUXALPHA legacy row two."],
            metadatas=[
                {"wing": "w", "room": "r", "source_file": "/p/one.md", "parent_drawer_id": "P"},
                {"wing": "w", "room": "r", "source_file": "/p/two.md", "parent_drawer_id": "P"},
            ],
        )
        hits = []
        _merge_bm25_union_candidates(hits, col, "QUUXALPHA", None, None, n_results=10)
        assert sorted(h["source_file"] for h in hits) == ["one.md", "two.md"], hits

    def test_a_legacy_row_without_source_or_chunk_index_keeps_the_old_skip(self, tmp_path):
        """A legacy row that resolves to a parent but has neither a source_file nor a chunk_index takes the old
        fallback, whose key is empty, so it is skipped as before; a drawer key without a chunk index would admit it
        (the mutant the 731 r1 fix run left alive)."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["L1", "S1"],
            documents=["QUUXDELTA legacy row with no source.", "QUUXDELTA row with a source."],
            metadatas=[
                {"wing": "w", "room": "r", "parent_drawer_id": "P"},
                {"wing": "w", "room": "r", "source_file": "/p/s.md", "parent_drawer_id": "S"},
            ],
        )
        hits = []
        _merge_bm25_union_candidates(hits, col, "QUUXDELTA", None, None, n_results=10)
        assert [h.get("source_file") for h in hits] == ["s.md"], hits

    def test_one_parent_and_chunk_index_under_two_paths_are_both_kept(self, tmp_path):
        """Same resolved drawer id and chunk index but different full paths: two stored chunks, both kept."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["A0", "B0"],
            documents=["QUUXBETA under a.", "QUUXBETA under b."],
            metadatas=[
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/a/x.md",
                    "chunk_index": 0,
                    "parent_drawer_id": "P",
                },
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/b/x.md",
                    "chunk_index": 0,
                    "parent_drawer_id": "P",
                },
            ],
        )
        hits = []
        _merge_bm25_union_candidates(hits, col, "QUUXBETA", None, None, n_results=10)
        assert sorted(h["_source_file_full"] for h in hits) == ["/a/x.md", "/b/x.md"], hits

    def test_a_vector_hit_blocks_the_same_chunk_and_only_it(self, tmp_path):
        """Mixed sides: a vector hit on chunk 0 of P blocks the lexical copy of that chunk, not chunk 1."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["P_c0", "P_c1"],
            documents=["QUUXGAMMA chunk zero.", "QUUXGAMMA chunk one."],
            metadatas=[
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/p/n.md",
                    "chunk_index": 0,
                    "parent_drawer_id": "P",
                },
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/p/n.md",
                    "chunk_index": 1,
                    "parent_drawer_id": "P",
                },
            ],
        )
        hits = [_vector_hit("P", "/p/n.md", 0)]
        _merge_bm25_union_candidates(hits, col, "QUUXGAMMA", None, None, n_results=10)
        assert [h["_chunk_index"] for h in hits] == [0, 1], hits
        assert hits[0]["matched_via"] == "vector"

    def test_no_drawer_fallback_prefers_full_path_and_chunk_over_basename(self, tmp_path):
        """A vector hit with no drawer id keys on (full path, chunk index); a lexical row with no chunk index
        keys on its basename. Same basename, other directory: both kept. Keying the no-drawer case on the
        basename alone would drop the lexical row."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["N1"],
            documents=["QUUXDELTA in b."],
            metadatas=[{"wing": "w", "room": "r", "source_file": "/b/notes.md"}],
        )
        hits = [_vector_hit(None, "/a/notes.md", 0)]
        _merge_bm25_union_candidates(hits, col, "QUUXDELTA", None, None, n_results=10)
        assert len(hits) == 2, hits

    @pytest.mark.parametrize("missing_id", [None, ""])
    def test_a_vector_hit_without_a_drawer_id_blocks_the_lexical_copy(self, tmp_path, missing_id):
        """xreview 731 r2 item 2, lexical arm: a vector hit with an absent or empty drawer id on chunk 0 of
        /p/n.md, and the lexical row of that chunk with resolved id P. The old key matched them on (full path,
        chunk index); a drawer key on one side only lets the chunk in twice. Chunk 1 still comes in."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["P_c0", "P_c1"],
            documents=["QUUXEPSILON chunk zero.", "QUUXEPSILON chunk one."],
            metadatas=[
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/p/n.md",
                    "chunk_index": 0,
                    "parent_drawer_id": "P",
                },
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/p/n.md",
                    "chunk_index": 1,
                    "parent_drawer_id": "P",
                },
            ],
        )
        hits = [_vector_hit(missing_id, "/p/n.md", 0)]
        _merge_bm25_union_candidates(hits, col, "QUUXEPSILON", None, None, n_results=10)
        assert [h["_chunk_index"] for h in hits] == [0, 1], hits
        assert hits[0]["matched_via"] == "vector"

    def test_a_lexical_hit_without_a_drawer_id_is_blocked_by_a_vector_hit_on_its_chunk(self):
        """xreview 731 r2 item 2, the other direction: a lexical hit whose id resolves to "" (no parent id) keys on
        (full path, chunk index), and the vector side already holds that chunk under resolved id P. The old key
        matched them; the id-less entry must be blocked by any entry seen on its path (the mutant the r2 fix run
        left alive: no test fed a lexical hit without an id)."""
        from mempalace.backends.base import LexicalHit, LexicalResult

        class _Collection:
            def lexical_search(self, **kwargs):
                meta = {"wing": "w", "room": "r", "source_file": "/p/n.md", "chunk_index": 0}
                return LexicalResult(
                    hits=[
                        LexicalHit(id="", document="QUUXETA chunk zero.", metadata=meta, score=1.0)
                    ]
                )

        hits = [_vector_hit("P", "/p/n.md", 0)]
        _merge_bm25_union_candidates(hits, _Collection(), "QUUXETA", None, None, n_results=10)
        assert len(hits) == 1, (
            f"the same stored chunk came back twice: {[h.get('matched_via') for h in hits]}"
        )
        assert hits[0]["matched_via"] == "vector"

    def test_a_row_with_a_chunk_index_but_no_source_keeps_the_old_skip(self, tmp_path):
        """xreview 731 r2 item 3: without a full path the key keeps the old source discriminator. A row that
        resolves to a parent and has a chunk index but no source_file shows "?" as its source; the old key skipped
        it, and a drawer key with no path (one key for every pathless chunk 0 of P) admitted it."""
        col = get_collection(str(tmp_path / "palace"), create=True)
        col.upsert(
            ids=["L1", "S1"],
            documents=["QUUXZETA pathless row.", "QUUXZETA row with a source."],
            metadatas=[
                {"wing": "w", "room": "r", "chunk_index": 0, "parent_drawer_id": "P"},
                {
                    "wing": "w",
                    "room": "r",
                    "source_file": "/p/s.md",
                    "chunk_index": 0,
                    "parent_drawer_id": "S",
                },
            ],
        )
        hits = []
        _merge_bm25_union_candidates(hits, col, "QUUXZETA", None, None, n_results=10)
        assert [h.get("source_file") for h in hits] == ["s.md"], hits
