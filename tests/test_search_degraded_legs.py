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
    assert not result.get("degraded")
    assert "degraded_legs" not in result


def test_healthy_search_with_closets_is_not_degraded(with_closets):
    result = search_memories("JWT authentication", with_closets)
    assert result["results"]
    assert any(h.get("matched_via") == "drawer+closet" for h in result["results"])
    assert not result.get("degraded")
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
