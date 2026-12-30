"""Tests for the hybrid closet+drawer retrieval in search_memories.

The hybrid path queries drawers directly (the floor) AND closets, applying a
rank-based boost to drawers whose source_file appears in top closet hits.
This avoids the "weak-closets regression" where low-signal closets (from
regex extraction on narrative content) could hide drawers that direct
search would have found.
"""

import mempalace.searcher as searcher_mod
from mempalace.palace import (
    get_backend_for_palace,
    get_closets_collection,
    get_collection,
    upsert_closet_lines,
)
from mempalace.searcher import (
    _hybrid_rank,
    _resolve_hybrid_rank_weights,
    search_memories,
)


def _close_palace(palace_path: str) -> None:
    """Release chromadb client handles so the next open rebuilds from disk.

    Windows CI intermittently returns zero hybrid hits right after a fast
    seed write (same class of flake as "Nothing found on disk" on tiny
    closet collections). Closing the cached client forces the next
    ``search_memories`` open to re-read segments that have been flushed.
    """
    try:
        get_backend_for_palace(palace_path).close_palace(palace_path)
    except Exception:
        pass


def _search(query: str, palace: str, **kwargs):
    """Search, retrying once after a client reopen if results are empty."""
    result = search_memories(query, palace, **kwargs)
    if result.get("results"):
        return result
    _close_palace(palace)
    return search_memories(query, palace, **kwargs)


def _seed_drawers(palace_path):
    """Insert 4 short drawers with deterministic content."""
    col = get_collection(palace_path, create=True)
    col.upsert(
        ids=["D1", "D2", "D3", "D4"],
        documents=[
            "We switched the auth service to use JWT tokens with a 24h expiry.",
            "Database migration to PostgreSQL 15 completed last Tuesday.",
            "The frontend team is debating whether to adopt TanStack Query.",
            "Kafka consumer rebalance timeout set to 45 seconds after incident.",
        ],
        metadatas=[
            {"wing": "backend", "room": "auth", "source_file": "fixture_D1.md"},
            {"wing": "backend", "room": "db", "source_file": "fixture_D2.md"},
            {"wing": "frontend", "room": "state", "source_file": "fixture_D3.md"},
            {"wing": "backend", "room": "queue", "source_file": "fixture_D4.md"},
        ],
    )
    _close_palace(palace_path)


def _seed_strong_closet_for(palace_path, drawer_id, source_file, topics):
    """Insert a closet whose content strongly overlaps the query keywords."""
    col = get_closets_collection(palace_path)
    lines = [f"{t}||→{drawer_id}" for t in topics]
    upsert_closet_lines(
        col,
        closet_id_base=f"closet_{drawer_id}",
        lines=lines,
        metadata={
            "wing": "backend",
            "room": "auth",
            "source_file": source_file,
            "generated_by": "test",
        },
    )
    # Keep this fixture above Chroma's batch_size=2 persistence floor. A
    # single-row closet collection can intermittently query as "Nothing found on
    # disk" on Windows when the deterministic test embedder makes writes fast.
    col.upsert(
        ids=[f"closet_{drawer_id}_sentinel"],
        documents=["test sentinel unrelated stabilization topic"],
        metadatas=[
            {
                "wing": "backend",
                "room": "auth",
                "source_file": f"{source_file}#sentinel",
                "generated_by": "test",
            }
        ],
    )
    _close_palace(palace_path)


# ── core invariant: closets can only HELP, never HIDE ─────────────────────


class TestHybridInvariant:
    def test_no_closets_degrades_to_direct_drawer_search(self, tmp_path):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        # No closets created.
        result = _search("Kafka rebalance timeout", palace, n_results=3)
        ids = [h["source_file"] for h in result["results"]]
        assert ids, "should return results"
        assert "fixture_D4.md" in ids, "direct drawer search alone should surface the Kafka drawer"

    def test_weak_closets_do_not_hide_direct_drawer_hits(self, tmp_path):
        """A closet that points at a wrong drawer must NOT suppress the
        drawer that direct search would have ranked first."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        # Seed a misleading closet: it matches a generic phrase but points at D3.
        _seed_strong_closet_for(
            palace,
            drawer_id="D3",
            source_file="fixture_D3.md",
            topics=["Kafka queue tuning", "consumer rebalance config"],
        )
        result = _search("Kafka consumer rebalance timeout", palace, n_results=5)
        ids = [h["source_file"] for h in result["results"]]
        assert "fixture_D4.md" in ids, (
            "D4 must appear — direct drawer search alone would rank it first. "
            "Closet pointing to D3 should only boost D3, never hide D4."
        )

    def test_closet_boost_lifts_matching_drawer(self, tmp_path):
        """When a closet agrees with direct search, the matching drawer
        should be boosted to rank 1."""
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        _seed_strong_closet_for(
            palace,
            drawer_id="D1",
            source_file="fixture_D1.md",
            topics=["JWT auth tokens", "session expiry", "authentication service"],
        )
        result = _search("JWT auth tokens expiry", palace, n_results=3)
        ids = [h["source_file"] for h in result["results"]]
        assert ids, f"expected hybrid hits after seeding drawers+closets; got {result!r}"
        assert ids[0] == "fixture_D1.md"
        top = result["results"][0]
        assert top["matched_via"] == "drawer+closet"
        assert top["closet_boost"] > 0


# ── closet_boost metadata ────────────────────────────────────────────────


class TestClosetMetadata:
    def test_closet_preview_exposed_when_boosted(self, tmp_path):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        _seed_strong_closet_for(
            palace,
            drawer_id="D1",
            source_file="fixture_D1.md",
            topics=["JWT auth tokens", "session expiry", "authentication service"],
        )
        result = _search("JWT auth tokens expiry", palace, n_results=2)
        top = result["results"][0]
        assert top["source_file"] == "fixture_D1.md"
        assert top["matched_via"] == "drawer+closet"
        assert top["closet_boost"] > 0
        assert "closet_preview" in top

    def test_drawer_only_hits_have_no_closet_preview(self, tmp_path):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        # No closets
        result = _search("TanStack Query", palace, n_results=2)
        assert result["results"]
        for h in result["results"]:
            assert h["matched_via"] == "drawer"
            assert "closet_preview" not in h
            assert h["closet_boost"] == 0.0


# ── source_file filter scopes both drawer and closet queries (#1815) ──────


class TestSourceFileFilter:
    def test_source_file_filter_excludes_other_sources(self, tmp_path):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        result = _search(
            "Kafka consumer rebalance timeout",
            palace,
            n_results=5,
            source_file="fixture_D4.md",
        )
        ids = [h["source_file"] for h in result["results"]]
        assert ids, "the matching source_file drawer should be returned"
        assert set(ids) == {"fixture_D4.md"}

    def test_source_file_filter_overrides_closet_boost_for_other_source(self, tmp_path):
        # A strong closet pointing at D1 must NOT leak D1 in when the search
        # is scoped to a different source_file — the where clause is applied
        # to the closet query too, not just the drawer query.
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        _seed_strong_closet_for(
            palace,
            drawer_id="D1",
            source_file="fixture_D1.md",
            topics=["Kafka queue tuning", "consumer rebalance config"],
        )
        result = _search(
            "Kafka consumer rebalance",
            palace,
            n_results=5,
            source_file="fixture_D4.md",
        )
        ids = [h["source_file"] for h in result["results"]]
        assert "fixture_D1.md" not in ids
        assert set(ids) <= {"fixture_D4.md"}


def test_hybrid_rank_breaks_score_ties_by_authored_at():
    """Identical-content hits get identical vector + BM25 scores; the tie must break
    toward the more recently authored drawer, not arbitrary backend order."""
    older = {
        "text": "alpha beta gamma",
        "distance": 0.2,
        "metadata": {"authored_at": "2026-06-21T10:00:00.000Z"},
    }
    newer = {
        "text": "alpha beta gamma",
        "distance": 0.2,
        "metadata": {"authored_at": "2026-06-27T10:00:00.000Z"},
    }
    # Input order puts the older drawer first; the tiebreak should reorder it.
    results = [older, newer]
    _hybrid_rank(results, "alpha beta gamma")
    assert results[0]["metadata"]["authored_at"] == "2026-06-27T10:00:00.000Z"
    assert results[1]["metadata"]["authored_at"] == "2026-06-21T10:00:00.000Z"


def test_hybrid_rank_tiebreak_handles_top_level_authored_at():
    """The search_memories path puts authored_at at the top level (no `metadata`
    nesting); the tie-break must read it there too."""
    older = {"text": "alpha beta gamma", "distance": 0.2, "authored_at": "2026-06-21T10:00:00.000Z"}
    newer = {"text": "alpha beta gamma", "distance": 0.2, "authored_at": "2026-06-27T10:00:00.000Z"}
    results = [older, newer]
    _hybrid_rank(results, "alpha beta gamma")
    assert results[0]["authored_at"] == "2026-06-27T10:00:00.000Z"
    assert results[1]["authored_at"] == "2026-06-21T10:00:00.000Z"


# ── configurable vector/BM25 blend weights (#2298) ───────────────────────
# The re-rank blend (vector vs BM25) used to be hardcoded 0.6/0.4. It now
# resolves MempalaceConfig().hybrid_rank_*_weight (env > config.json >
# default) through _resolve_hybrid_rank_weights, and _hybrid_rank accepts the
# weights as explicit params. These tests prove the whole chain is live and
# that a bad config value can never take a search down.


def test_resolve_hybrid_rank_weights_defaults_when_config_unset(monkeypatch):
    monkeypatch.delenv("MEMPALACE_HYBRID_VECTOR_WEIGHT", raising=False)
    monkeypatch.delenv("MEMPALACE_HYBRID_BM25_WEIGHT", raising=False)
    vector_weight, bm25_weight = _resolve_hybrid_rank_weights()
    assert (vector_weight, bm25_weight) == (0.6, 0.4)


def test_resolve_hybrid_rank_weights_honors_env(monkeypatch):
    monkeypatch.setenv("MEMPALACE_HYBRID_VECTOR_WEIGHT", "0.9")
    monkeypatch.setenv("MEMPALACE_HYBRID_BM25_WEIGHT", "0.1")
    vector_weight, bm25_weight = _resolve_hybrid_rank_weights()
    assert (vector_weight, bm25_weight) == (0.9, 0.1)


def test_resolve_hybrid_rank_weights_falls_back_when_config_raises(monkeypatch):
    """A config that blows up must not take a search down — resolver returns defaults."""

    class _Boom:
        def __init__(self):
            raise RuntimeError("config dir unreadable")

    monkeypatch.setattr(searcher_mod, "MempalaceConfig", _Boom)
    vector_weight, bm25_weight = _resolve_hybrid_rank_weights()
    assert (vector_weight, bm25_weight) == (0.6, 0.4)


def test_hybrid_rank_weights_change_the_blend_and_therefore_order():
    """The weight params must actually reach the blend, not just be accepted.

    A (distance 0.0 -> vector sim 1.0, no lexical overlap -> BM25 norm 0) vs B
    (distance 1.0 -> vector sim 0.0, matches the query -> BM25 norm 1.0).
    The vector-favoured default 0.6/0.4 gives A = 0.6, B = 0.4, so A wins; a
    BM25-favoured 0.1/0.9 gives A = 0.1, B = 0.9, so B wins. Same two
    candidates, same query, opposite winners - proof the configurable weights
    flow into _hybrid_rank's scored sort key rather than being accepted and
    ignored.
    """
    query = "quantum entanglement"
    # distance 0.0 keeps A inside the cosine [0, 2] range; distance 1.0 is
    # orthogonal (sim max(0, 1-1)=0), leaving B's whole score to BM25.
    a = {"text": "zebra quark", "distance": 0.0}
    b = {"text": "quantum entanglement", "distance": 1.0}

    default_order = [r["text"] for r in _hybrid_rank([dict(a), dict(b)], query)]
    assert default_order[0] == "zebra quark", "default 0.6/0.4 should favour the vector hit"

    custom_order = [
        r["text"]
        for r in _hybrid_rank([dict(a), dict(b)], query, vector_weight=0.1, bm25_weight=0.9)
    ]
    assert custom_order[0] == "quantum entanglement", (
        "a BM25-heavy blend must favour the lexical hit"
    )


def test_no_closet_preview_under_a_tag_filter(tmp_path, monkeypatch):
    """xreview r2 on techempower-org/mempalace#708: a closet spans its whole source, whose drawers may carry other
    tags, so a tag-filtered search never shows its preview. The closets' own where normally keeps them out under a
    tag filter; this simulates a backend that ignores the tags (dropped from where) so the closet still boosts."""
    from mempalace import searcher
    from mempalace.tags import apply_tags_to_metadata

    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    meta = {"wing": "backend", "room": "auth", "source_file": "fixture_D1.md"}
    apply_tags_to_metadata(meta, ["auth"])
    col.upsert(
        ids=["D1"],
        documents=["We switched the auth service to use JWT tokens with a 24h expiry."],
        metadatas=[meta],
    )
    _seed_strong_closet_for(
        palace,
        drawer_id="D1",
        source_file="fixture_D1.md",
        topics=["JWT auth tokens", "session expiry", "authentication service"],
    )
    plain = _search("JWT auth tokens expiry", palace, n_results=2)["results"][0]
    assert (
        plain["matched_via"] == "drawer+closet" and "closet_preview" in plain
    )  # the control: a preview exists
    real = searcher.build_where_filter
    monkeypatch.setattr(
        searcher, "build_where_filter", lambda *a, **k: real(*a, **{**k, "tags": None})
    )
    tagged = _search("JWT auth tokens expiry", palace, n_results=2, tags=["auth"])["results"][0]
    assert tagged["matched_via"] == "drawer+closet" and "closet_preview" not in tagged


# ── per-stage timing in the include_trace trace ───────────────────────────
# search_memories(include_trace=True) reports exclusive wall-clock ms per stage
# (embed, vector, bm25, graph, rrf, rerank, filters). The stages must add up to the call
# within trace["tolerance_ms"], and a slow stand-in stage must dominate. The tolerance is a
# target, not a bound: these stand-ins time every stage, so the check holds here, while a real
# call can leave more than it in unattributed_ms (see stage_trace).

import time  # noqa: E402

import pytest  # noqa: E402

from mempalace.stage_trace import STAGES, stage, tracing  # noqa: E402

_SLOW_S = 0.25


class _FakeClock:
    """``stage_trace``'s ``time`` in the slow-stage tests: only the stand-in's ``sleep`` advances ``perf_counter``,
    so every other stage measures 0 ms. With the real clock a loaded host (a lane host running two suites) grew the
    other stages until the 250 ms stand-in was under half the call (#804's suite on gpu0: 2 of these tests failed;
    15 runs on an idle host passed)."""

    def __init__(self):
        self.now = 1000.0

    def perf_counter(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def fake_clock(monkeypatch):
    import mempalace.stage_trace as stage_trace_mod

    clock = _FakeClock()
    monkeypatch.setattr(stage_trace_mod, "time", clock)
    return clock


def _assert_only_the_stand_in_took_time(trace, stage_name):
    """The fake clock is what the trace read: the stand-in's 250 ms is the whole call."""
    assert trace["stages_ms"][stage_name] == pytest.approx(_SLOW_S * 1000)
    assert trace["total_ms"] == pytest.approx(_SLOW_S * 1000)


def _traced(palace, **kwargs):
    result = _search("JWT auth tokens", palace, n_results=3, include_trace=True, **kwargs)
    return result["trace"]


def _assert_sums_to_call(trace):
    assert set(trace["stages_ms"]) == set(STAGES)
    stages_total = sum(trace["stages_ms"].values())
    assert abs(trace["total_ms"] - stages_total) <= trace["tolerance_ms"]
    assert trace["unattributed_ms"] == pytest.approx(trace["total_ms"] - stages_total, abs=0.01)


class TestStageTiming:
    def test_trace_lists_every_stage_and_sums_to_the_call(self, tmp_path):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        trace = _traced(palace)
        _assert_sums_to_call(trace)
        assert trace["stages_ms"]["vector"] > 0
        assert trace["stages_ms"]["filters"] > 0

    def test_no_trace_unless_asked(self, tmp_path):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        assert "trace" not in _search("JWT auth tokens", palace, n_results=3)

    @pytest.mark.parametrize(
        ("stage_name", "patch_target"),
        [
            ("vector", "_query_drawers_with_filter_fallback"),
            ("bm25", "_hybrid_rank"),
        ],
    )
    def test_slow_stand_in_stage_dominates(
        self, tmp_path, monkeypatch, fake_clock, stage_name, patch_target
    ):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        real = getattr(searcher_mod, patch_target)

        def slow(*args, **kwargs):
            fake_clock.sleep(_SLOW_S)
            return real(*args, **kwargs)

        monkeypatch.setattr(searcher_mod, patch_target, slow)
        trace = _traced(palace)
        _assert_sums_to_call(trace)
        slowest = max(trace["stages_ms"], key=trace["stages_ms"].get)
        assert slowest == stage_name
        assert trace["stages_ms"][stage_name] >= _SLOW_S * 1000 * 0.9
        # no other stage came near it: the slow stage dominates the call
        assert trace["stages_ms"][stage_name] > 0.5 * trace["total_ms"]
        _assert_only_the_stand_in_took_time(trace, stage_name)

    def test_slow_embed_stage_dominates_and_is_not_counted_as_vector(
        self, tmp_path, monkeypatch, fake_clock
    ):
        from mempalace.backends import embedding_wrapper

        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        real = embedding_wrapper._embed_texts

        def slow(*args, **kwargs):
            fake_clock.sleep(_SLOW_S)
            return real(*args, **kwargs)

        monkeypatch.setattr(embedding_wrapper, "_embed_texts", slow)
        trace = _traced(palace)
        _assert_sums_to_call(trace)
        assert max(trace["stages_ms"], key=trace["stages_ms"].get) == "embed"
        assert trace["stages_ms"]["embed"] > 0.5 * trace["total_ms"]
        # embed runs inside the vector query; exclusive time keeps it out of vector
        assert trace["stages_ms"]["vector"] < _SLOW_S * 1000 * 0.5
        _assert_only_the_stand_in_took_time(trace, "embed")

    def test_slow_graph_stage_dominates(self, tmp_path, monkeypatch, fake_clock):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)

        def slow_hybrid_merger(*args, **kwargs):
            fake_clock.sleep(_SLOW_S)  # graph expansion's stand-in; adds no candidates

        monkeypatch.setitem(searcher_mod._CANDIDATE_MERGERS, "hybrid", slow_hybrid_merger)
        trace = _traced(palace, candidate_strategy="hybrid")
        _assert_sums_to_call(trace)
        assert max(trace["stages_ms"], key=trace["stages_ms"].get) == "graph"
        assert trace["stages_ms"]["graph"] > 0.5 * trace["total_ms"]
        _assert_only_the_stand_in_took_time(trace, "graph")

    def test_slow_fusion_stage_dominates(self, tmp_path, monkeypatch, fake_clock):
        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        real = searcher_mod._FUSION_RANKERS["rrf"]

        def slow(*args, **kwargs):
            fake_clock.sleep(_SLOW_S)
            return real(*args, **kwargs)

        monkeypatch.setitem(searcher_mod._FUSION_RANKERS, "rrf", slow)
        trace = _traced(palace, fusion_mode="rrf")
        _assert_sums_to_call(trace)
        assert max(trace["stages_ms"], key=trace["stages_ms"].get) == "rrf"
        assert trace["stages_ms"]["rrf"] > 0.5 * trace["total_ms"]
        _assert_only_the_stand_in_took_time(trace, "rrf")

    def test_slow_rerank_stage_dominates(self, tmp_path, monkeypatch, fake_clock):
        """xreview r1 on #804: the optional cross-encoder rerank ran in no stage, so its time was unattributed."""
        import mempalace.cross_encoder_rerank as cer_mod

        palace = str(tmp_path / "palace")
        _seed_drawers(palace)

        def slow_rerank(query, hits, **kwargs):
            fake_clock.sleep(_SLOW_S)
            return hits

        monkeypatch.setattr(
            searcher_mod, "_cross_encoder_rerank_config", lambda: {"model": "stand-in", "top_n": 5}
        )
        monkeypatch.setattr(cer_mod, "rerank", slow_rerank)
        trace = _traced(palace)
        _assert_sums_to_call(trace)
        _assert_only_the_stand_in_took_time(trace, "rerank")

    def test_a_search_that_raises_in_the_scope_checks_still_times_them(
        self, tmp_path, monkeypatch, fake_clock
    ):
        """xreview r1 on #804: the scope-check stage was started and stopped by hand, so an exception between the two
        left it open and its time unrecorded. Here the scope checks take 250 ms and then raise."""
        import sys

        palace = str(tmp_path / "palace")
        _seed_drawers(palace)
        real = searcher_mod._aligned_query_ids

        def raise_in_scope_checks(*args, **kwargs):
            if sys._getframe(1).f_code.co_name == "_search_memories_impl":
                fake_clock.sleep(_SLOW_S)
                raise RuntimeError("scope check failed")
            return real(*args, **kwargs)

        monkeypatch.setattr(searcher_mod, "_aligned_query_ids", raise_in_scope_checks)
        with tracing() as trace:
            with pytest.raises(RuntimeError, match="scope check failed"):
                search_memories("JWT auth tokens", palace, n_results=3)
        assert trace.report()["stages_ms"]["filters"] == pytest.approx(_SLOW_S * 1000)


class TestStageTraceUnit:
    def test_nested_stage_time_is_exclusive(self, fake_clock):
        # The fake clock (CodeRabbit on #804): a host pause in the outer-only part can no longer push
        # a correct vector time past a bound; the exclusive times are asserted exactly.
        with tracing() as trace:
            with stage("vector"):
                fake_clock.sleep(0.02)
                with stage("embed"):
                    fake_clock.sleep(0.1)
        report = trace.report()
        assert report["stages_ms"]["embed"] == pytest.approx(100)
        assert report["stages_ms"]["vector"] == pytest.approx(
            20
        )  # the embed time is not counted twice
        assert report["total_ms"] == pytest.approx(120)
        _assert_sums_to_call(report)

    def test_two_contexts_keep_their_own_nesting(self, fake_clock):
        """xreview r1 on #804: the nesting stack lived on the shared trace, so stages in two contexts that copied it
        (child tasks, threads) popped each other's entries. Here vector runs 10 ms in one and bm25 15 ms in another."""
        import contextvars

        with tracing() as trace:
            ctx_a, ctx_b = contextvars.copy_context(), contextvars.copy_context()
            vector = ctx_a.run(lambda: stage("vector").start())
            bm25 = ctx_b.run(lambda: stage("bm25").start())
            fake_clock.sleep(0.010)
            ctx_a.run(vector.stop)
            fake_clock.sleep(0.005)
            ctx_b.run(bm25.stop)
        stages_ms = trace.report()["stages_ms"]
        assert stages_ms["vector"] == pytest.approx(10.0)
        assert stages_ms["bm25"] == pytest.approx(15.0)

    def test_two_contexts_keep_their_own_nesting_when_the_later_stage_stops_first(self, fake_clock):
        """The other order: bm25 (another context) stops first, after 5 ms; vector, 10 ms, is not charged for it."""
        import contextvars

        with tracing() as trace:
            ctx_a, ctx_b = contextvars.copy_context(), contextvars.copy_context()
            vector = ctx_a.run(lambda: stage("vector").start())
            bm25 = ctx_b.run(lambda: stage("bm25").start())
            fake_clock.sleep(0.005)
            ctx_b.run(bm25.stop)
            fake_clock.sleep(0.005)
            ctx_a.run(vector.stop)
        stages_ms = trace.report()["stages_ms"]
        assert stages_ms["bm25"] == pytest.approx(5.0)
        assert stages_ms["vector"] == pytest.approx(10.0)

    def test_sibling_stages_both_nest_under_the_outer_one(self, fake_clock):
        """A stage that has stopped is no longer the open one: the next sibling nests under the outer stage, so the
        outer stage's own time excludes both siblings."""
        with tracing() as trace:
            with stage("filters"):
                with stage("vector"):
                    fake_clock.sleep(0.005)
                with stage("bm25"):
                    fake_clock.sleep(0.007)
        stages_ms = trace.report()["stages_ms"]
        assert stages_ms["vector"] == pytest.approx(5.0)
        assert stages_ms["bm25"] == pytest.approx(7.0)
        assert stages_ms["filters"] == pytest.approx(0.0, abs=1e-6)

    def test_a_stage_in_a_thread_nests_under_the_stage_that_started_it(self, fake_clock):
        """A worker thread run in a copy of the caller's context (as asyncio.to_thread does) counts its stage as
        nested in the caller's open stage, so the time is not counted twice."""
        import contextvars
        import threading

        with tracing() as trace:
            with stage("vector"):
                fake_clock.sleep(0.002)

                def work():
                    with stage("embed"):
                        fake_clock.sleep(0.010)

                ctx = contextvars.copy_context()
                t = threading.Thread(target=ctx.run, args=(work,))
                t.start()
                t.join()
        stages_ms = trace.report()["stages_ms"]
        assert stages_ms["embed"] == pytest.approx(10.0)
        assert stages_ms["vector"] == pytest.approx(2.0)

    def test_stage_is_a_no_op_without_a_trace(self):
        with stage("rrf"):
            pass

    def test_unknown_stage_is_refused(self):
        with pytest.raises(ValueError):
            stage("nope")


def test_mcp_tool_search_asks_for_stage_times_and_keeps_them(monkeypatch):
    """tool_search(include_trace=True) passes include_trace down and merges the stage
    times under its own trace keys; without it search_memories is not asked to trace."""
    from mempalace import mcp_server

    captured = []
    stage_trace = {
        "stages_ms": {name: 1.0 for name in STAGES},
        "total_ms": 7.5,
        "unattributed_ms": 0.5,
        "tolerance_ms": 5.0,
    }

    def fake_search(*args, **kwargs):
        captured.append(kwargs)
        result = {"results": [{"matched_via": "drawer"}]}
        if kwargs.get("include_trace"):
            result["trace"] = dict(stage_trace)
        return result

    monkeypatch.setattr(mcp_server, "search_memories", fake_search)
    traced = mcp_server.tool_search(query="anything", include_trace=True)
    assert captured[-1].get("include_trace") is True
    assert traced["trace"]["stages_ms"] == stage_trace["stages_ms"]
    for key in ("total_ms", "unattributed_ms", "tolerance_ms"):  # passed through unchanged
        assert traced["trace"][key] == stage_trace[key]
    assert traced["trace"]["sources"] == {"drawer": 1}
    assert "candidate_strategy" in traced["trace"] and "fusion_mode" in traced["trace"]

    plain = mcp_server.tool_search(query="anything")
    assert not captured[-1].get("include_trace")
    assert "trace" not in plain


class TestStagesOutsideTheWrapper:
    """Embedding that does not pass through EmbeddingCollection.query still lands in ``embed``
    (CodeRabbit on #804: 5048508861 and 5048508879)."""

    def test_union_lexical_hit_embedding_is_embed_not_bm25(self, monkeypatch, fake_clock):
        from types import SimpleNamespace

        from mempalace.backends import embedding_wrapper

        def slow(texts, **_kwargs):
            fake_clock.sleep(_SLOW_S)
            return [[1.0, 0.0] for _ in texts]

        monkeypatch.setattr(embedding_wrapper, "_embed_texts", slow)

        class _Col:
            def get(self, ids, include):
                return {"ids": list(ids), "embeddings": [[1.0, 0.0] for _ in ids]}

        with tracing() as trace:
            with stage("bm25"):
                got = searcher_mod._lexical_hit_vector_distances(
                    _Col(), "q", [SimpleNamespace(id="d1")], "cosine"
                )
        assert got  # the distance was computed
        report = trace.report()
        assert report["stages_ms"]["embed"] == pytest.approx(_SLOW_S * 1000)
        assert report["stages_ms"]["bm25"] == pytest.approx(0)

    def test_multi_encoder_query_encoding_is_embed_not_vector(self, monkeypatch, fake_clock):
        from mempalace import multi_encoder as mc
        import importlib.util
        import pathlib

        sibling = pathlib.Path(__file__).with_name("test_multi_encoder.py")
        spec = importlib.util.spec_from_file_location("_sibling_multi_encoder", sibling)
        helpers = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helpers)
        _FakeCollection, _env, _hit = helpers._FakeCollection, helpers._env, helpers._hit

        mc.reset_encoder_cache()
        fake = _FakeCollection({(0.1, 0.2): [_hit("D1", "fileA.py", 0, 0.10)]})

        def encoder(_text):
            fake_clock.sleep(_SLOW_S)
            return [0.1, 0.2]

        monkeypatch.setattr(mc, "get_encoder", lambda spec: encoder)
        with _env(PALACE_RRF_ENCODERS=None):
            with tracing() as trace:
                with stage("vector"):
                    result = mc.fused_query(
                        query="q",
                        palace_path="/dev/null",
                        n_results=1,
                        collection_getter=lambda _p: fake,
                    )
        assert result["ids"][0] == ["D1"]
        report = trace.report()
        assert report["stages_ms"]["embed"] == pytest.approx(_SLOW_S * 1000)
        assert report["stages_ms"]["vector"] == pytest.approx(0)
