"""search_memories marks each search leg required or optional (#388).

An optional leg (closet boost, closet enrichment, cross-encoder rerank,
calibration) that raises must not sink the search: the drawer hits still come
back, flagged ``degraded: True`` with the leg named in ``degraded_legs``. A
required leg (the fusion ranker) that raises propagates. A healthy search
carries no ``degraded`` flag.
"""

import pytest

import mempalace.searcher as searcher
from mempalace.palace import get_closets_collection, upsert_closet_lines
from mempalace.searcher import search_memories


def _boom(*_a, **_k):
    raise RuntimeError("leg exploded")


@pytest.fixture
def with_closets(palace_path, seeded_collection):
    """A closets collection that agrees with the auth.py drawer, so the closet boost leg runs.

    Without one the boost leg never starts (no closets is a normal palace, not a
    degraded one), and a test that breaks the leg proves nothing.
    """
    upsert_closet_lines(
        get_closets_collection(palace_path),
        closet_id_base="closet_proj_backend_aaa",
        lines=[
            "JWT auth tokens|;|→drawer_proj_backend_aaa",
            "session expiry authentication module|;|→drawer_proj_backend_aaa",
        ],
        metadata={"wing": "project", "room": "backend", "source_file": "auth.py"},
    )
    return palace_path


def test_healthy_search_is_not_degraded(palace_path, seeded_collection):
    result = search_memories("JWT authentication", palace_path)
    assert result["results"]
    assert "degraded" not in result
    assert "degraded_legs" not in result


def test_healthy_search_with_closets_is_not_degraded(with_closets):
    result = search_memories("JWT authentication", with_closets)
    assert result["results"]
    assert any(h.get("matched_via") == "drawer+closet" for h in result["results"])
    assert "degraded" not in result
    assert "degraded_legs" not in result


def test_leg_table_marks_required_and_optional():
    legs = searcher._SEARCH_LEGS
    assert legs["fusion"] is True
    for name in ("closet_boost", "closet_enrichment", "cross_encoder_rerank", "calibration"):
        assert legs[name] is False, name


def test_closet_boost_failure_degrades(with_closets, monkeypatch):
    monkeypatch.setattr(searcher, "_closet_boosts", _boom)
    result = search_memories("JWT authentication", with_closets)
    assert result["results"], "drawer hits survive a failed optional leg"
    assert result["degraded"] is True
    assert result["degraded_legs"] == ["closet_boost"]
    # The failed boost contributed nothing: no hit claims closet agreement.
    assert all(h.get("matched_via") == "drawer" for h in result["results"])


def test_closet_enrichment_failure_degrades(palace_path, seeded_collection, monkeypatch):
    monkeypatch.setattr(searcher, "_enrich_closet_hits", _boom)
    result = search_memories("JWT authentication", palace_path)
    assert result["results"]
    assert result["degraded"] is True
    assert result["degraded_legs"] == ["closet_enrichment"]


def _ids(result):
    return [h.get("drawer_id") for h in result["results"]]


def test_cross_encoder_failure_degrades(palace_path, seeded_collection, monkeypatch):
    import mempalace.cross_encoder_rerank as cer

    fused = search_memories("JWT authentication", palace_path)  # no rerank configured
    monkeypatch.setattr(
        searcher, "_cross_encoder_rerank_config", lambda: {"model": "m", "top_n": 5}
    )
    monkeypatch.setattr(cer, "rerank", _boom)
    result = search_memories("JWT authentication", palace_path)
    assert result["degraded"] is True
    assert result["degraded_legs"] == ["cross_encoder_rerank"]
    # The failed rerank hands back the fused hits, in the fused order: nothing lost.
    assert _ids(result) and _ids(result) == _ids(fused)


@pytest.mark.parametrize(
    "scorer",
    [
        _boom,
        lambda pairs: [0.5] * (len(pairs) - 1),
        lambda pairs: [None] * len(pairs),
        lambda pairs: [float("nan")] * len(pairs),
    ],
    ids=["raises", "too-few-scores", "not-a-number", "nan"],
)
def test_a_scorer_that_fails_inside_the_real_rerank_degrades(
    palace_path, seeded_collection, monkeypatch, scorer
):
    """Only the model is stubbed: a GPU out of memory is a RuntimeError raised by the scorer, inside rerank()."""
    import mempalace.cross_encoder_rerank as cer

    fused = search_memories("JWT authentication", palace_path)  # no rerank configured
    monkeypatch.setattr(
        searcher, "_cross_encoder_rerank_config", lambda: {"model": "m", "top_n": 5}
    )
    monkeypatch.setattr(cer, "get_scorer", lambda _model: scorer)
    result = search_memories("JWT authentication", palace_path)
    assert result["degraded"] is True
    assert result["degraded_legs"] == ["cross_encoder_rerank"]
    assert _ids(result) and _ids(result) == _ids(fused)
    assert all("cross_encoder_score" not in h for h in result["results"])


def test_a_rerank_that_mutates_then_raises_leaves_the_fused_hits_untouched(
    palace_path, seeded_collection, monkeypatch
):
    """xreview r1 on #802: the fallback must be the pre-rerank state, not a reference to it."""
    import mempalace.cross_encoder_rerank as cer

    fused = search_memories("JWT authentication", palace_path)  # no rerank configured

    def _mutate_then_boom(_query, hits, **_k):
        for h in hits:
            h["rerank_score"] = 9.9  # annotate each hit dict
            h["text"] = "rewritten"
        hits.reverse()  # reorder the list it was given
        hits.pop()  # and drop one
        raise RuntimeError("leg exploded half-way")

    monkeypatch.setattr(
        searcher, "_cross_encoder_rerank_config", lambda: {"model": "m", "top_n": 5}
    )
    monkeypatch.setattr(cer, "rerank", _mutate_then_boom)
    result = search_memories("JWT authentication", palace_path)
    assert result["degraded_legs"] == ["cross_encoder_rerank"]
    assert _ids(result) and _ids(result) == _ids(fused)
    assert [h["text"] for h in result["results"]] == [h["text"] for h in fused["results"]]
    assert all("rerank_score" not in h for h in result["results"])


def test_calibration_failure_degrades(palace_path, seeded_collection, monkeypatch):
    import mempalace.calibration as calibration

    monkeypatch.setattr(searcher, "_load_calibrator", lambda: object())
    monkeypatch.setattr(calibration, "apply_calibrator", _boom)
    result = search_memories("JWT authentication", palace_path)
    assert result["results"]
    assert result["degraded"] is True
    assert result["degraded_legs"] == ["calibration"]
    # A failed calibration leaves no partial confidence behind (never faked).
    assert all("confidence" not in h for h in result["results"])


def test_several_failed_legs_are_all_named(with_closets, monkeypatch):
    monkeypatch.setattr(searcher, "_closet_boosts", _boom)
    monkeypatch.setattr(searcher, "_enrich_closet_hits", _boom)
    result = search_memories("JWT authentication", with_closets)
    assert result["degraded_legs"] == ["closet_boost", "closet_enrichment"]


def test_required_leg_failure_raises(palace_path, seeded_collection, monkeypatch):
    monkeypatch.setitem(searcher._FUSION_RANKERS, "convex", _boom)
    with pytest.raises(RuntimeError, match="leg exploded"):
        search_memories("JWT authentication", palace_path)


# --- follow-ups from the #800-#802 reviews ---


def test_memory_error_in_an_optional_leg_propagates(with_closets, monkeypatch):
    """A MemoryError is the process running out of memory, not a leg failing: never swallowed."""

    def _oom(*_a, **_k):
        raise MemoryError

    monkeypatch.setattr(searcher, "_closet_boosts", _oom)
    with pytest.raises(MemoryError):
        search_memories("JWT authentication", with_closets)


def test_run_search_leg_docstring_states_the_catch_policy():
    doc = searcher._run_search_leg.__doc__
    assert "MemoryError" in doc and "propagates" in doc


def test_an_enrichment_that_edits_two_hits_then_raises_leaves_every_hit_valid(
    palace_path, seeded_collection, monkeypatch
):
    """The leg's edits are committed on success only: a half-run leaves no half-edited hit."""
    clean = search_memories("JWT authentication", palace_path)

    def _edit_two_then_boom(hits, *_a, **_k):
        for h in hits[:2]:
            h["text"] = "half-written"
            h["drawer_index"] = 99
            h["total_drawers"] = 99
        raise RuntimeError("enrichment exploded after two hits")

    monkeypatch.setattr(searcher, "_enrich_closet_hits", _edit_two_then_boom)
    result = search_memories("JWT authentication", palace_path)
    assert result["degraded_legs"] == ["closet_enrichment"]
    assert [h["text"] for h in result["results"]] == [h["text"] for h in clean["results"]]
    assert all("drawer_index" not in h for h in result["results"])


def test_a_closet_open_that_fails_for_a_real_reason_is_a_degraded_leg(
    palace_path, seeded_collection, monkeypatch
):
    """'No closets collection' is a plain drawer-only search; a PermissionError is not."""

    def _denied(*_a, **_k):
        raise PermissionError("closets dir is not readable")

    monkeypatch.setattr(searcher, "get_closets_collection", _denied)
    result = search_memories("JWT authentication", palace_path)
    assert result["results"]
    assert result["degraded"] is True
    assert result["degraded_legs"] == ["closet_boost"]


def test_no_closets_collection_is_not_degraded(palace_path, seeded_collection, monkeypatch):
    """The open is stubbed, so this proves the except clause only. What a real backend raises for a missing
    collection is covered by test_healthy_search_is_not_degraded: its palace has no closets."""
    from mempalace.backends.base import CollectionNotInitializedError

    def _absent(*_a, **_k):
        raise CollectionNotInitializedError("no closets yet")

    monkeypatch.setattr(searcher, "get_closets_collection", _absent)
    result = search_memories("JWT authentication", palace_path)
    assert result["results"]
    assert "degraded" not in result


def _fusion_recording_also_in(monkeypatch):
    """Wrap the convex ranker: give every fused hit a nested ``also_in`` and record its output list."""
    real = searcher._FUSION_RANKERS["convex"]
    out = {}

    def _fuse(hits, query):
        fused = real(hits, query)
        for h in fused:
            h["also_in"] = [{"drawer_id": "copy_of_" + str(h.get("drawer_id")), "wing": "w"}]
        out["fused"] = fused
        return fused

    monkeypatch.setitem(searcher._FUSION_RANKERS, "convex", _fuse)
    return out


def test_a_rerank_that_mutates_nested_also_in_then_raises_leaves_it_untouched(
    palace_path, seeded_collection, monkeypatch
):
    """The copy must be DEEP: a shallow one shares each hit's nested ``also_in`` with the fused hits."""
    import mempalace.cross_encoder_rerank as cer

    rec = _fusion_recording_also_in(monkeypatch)

    def _mutate_nested_then_boom(_query, hits, **_k):
        for h in hits:  # past top_n too: the whole pool is the reranker's own copy
            h["also_in"][0]["drawer_id"] = "rewritten"
            h["also_in"].append({"drawer_id": "injected"})
        raise RuntimeError("leg exploded half-way")

    monkeypatch.setattr(
        searcher, "_cross_encoder_rerank_config", lambda: {"model": "m", "top_n": 1}
    )
    monkeypatch.setattr(cer, "rerank", _mutate_nested_then_boom)
    result = search_memories("JWT authentication", palace_path)
    assert result["degraded_legs"] == ["cross_encoder_rerank"]
    for h in result["results"]:
        assert [c["drawer_id"] for c in h["also_in"]] == ["copy_of_" + str(h.get("drawer_id"))]
    assert len(rec["fused"]) > 1, "the pool has a tail past top_n"
    for h in rec["fused"]:
        assert [c["drawer_id"] for c in h["also_in"]] == ["copy_of_" + str(h.get("drawer_id"))]


def test_memory_error_opening_the_closets_propagates(palace_path, seeded_collection, monkeypatch):
    def _oom(*_a, **_k):
        raise MemoryError

    monkeypatch.setattr(searcher, "get_closets_collection", _oom)
    with pytest.raises(MemoryError):
        search_memories("JWT authentication", palace_path)


def test_memory_error_in_the_enrichments_neighbor_fetch_propagates():
    """The leg's own handler for a failed fetch must not hide it from the leg runner (CodeRabbit on #870)."""

    class _Oom:
        def get(self, **_k):
            raise MemoryError

    hits = [{"matched_via": "drawer+closet", "_source_file_full": "auth.py", "text": "t"}]
    with pytest.raises(MemoryError):
        searcher._enrich_closet_hits(hits, _Oom(), "JWT")


def test_memory_error_in_the_rerank_scorer_propagates(palace_path, seeded_collection, monkeypatch):
    """The same for the reranker: any other scorer failure is a degraded leg, this one is not."""
    import mempalace.cross_encoder_rerank as cer

    def _oom(_pairs):
        raise MemoryError

    monkeypatch.setattr(
        searcher, "_cross_encoder_rerank_config", lambda: {"model": "m", "top_n": 5}
    )
    monkeypatch.setattr(cer, "get_scorer", lambda _model: _oom)
    with pytest.raises(MemoryError):
        search_memories("JWT authentication", palace_path)
