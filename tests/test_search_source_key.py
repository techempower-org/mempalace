"""Search tells two sources apart by their source_key when their stored paths are one.

The write boundary redacts a drawer's ``source_file``, so two files whose paths differ only inside a redacted span
("/notes/PIN 4821 plan.md", "/notes/PIN 7390 plan.md") are stored under one path. Each row also carries
``source_key``, the sha256 of the path as the miner knew it (mempalace.ids.source_key). The closet boost, the
enrichment fetch and the rendered-copy dedupe go by that key for a stored path holding a redaction placeholder;
a placeholder path with no key may be any file's, so it gets no boost and no enrichment. A stored path with no
placeholder was never rewritten: it is its own file, keyed or not, as before.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mempalace.ids import source_key
from mempalace.palace import get_backend_for_palace, get_closets_collection, get_collection
from mempalace.searcher import (
    _closet_boosts,
    _dedupe_rendered_hits,
    _enrich_closet_hits,
    search_memories,
)

PATH_A = "/notes/PIN 4821 plan.md"
PATH_B = "/notes/PIN 7390 plan.md"
STORED = "/notes/PIN [redacted code] plan.md"
KEY_A, KEY_B = source_key(PATH_A), source_key(PATH_B)


def _meta(path, chunk):
    return {"wing": "w", "room": "r", "source_file": path, "chunk_index": chunk}


@pytest.fixture
def two_files_one_stored_path(tmp_path):
    """A and B are stored under one path; only A has a closet. Synthetic text, no parent groups (the project miner)."""
    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    col.upsert(
        ids=["A0", "A1", "B0", "B1"],
        documents=[
            "alphaword kafka consumer rebalance timeout tuning",
            "alphaword kafka consumer appendix with alphaonly context",
            "bravoword kafka consumer lag dashboard",
            "bravoword kafka consumer appendix with bravoonly context",
        ],
        metadatas=[_meta(PATH_A, 0), _meta(PATH_A, 1), _meta(PATH_B, 0), _meta(PATH_B, 1)],
    )
    closets = get_closets_collection(palace)
    closets.upsert(
        ids=["closet_A_01", "closet_sentinel"],
        documents=["kafka consumer rebalance|;|→A0", "unrelated stabilization topic"],
        metadatas=[
            {"wing": "w", "room": "r", "source_file": PATH_A},
            {"wing": "w", "room": "r", "source_file": "/elsewhere/sentinel.md"},
        ],
    )
    try:
        get_backend_for_palace(palace).close_palace(palace)
    except Exception:
        pass
    return palace


def test_the_fixture_stores_one_path_under_two_keys(two_files_one_stored_path):
    got = get_collection(two_files_one_stored_path).get(ids=["A0", "B0"], include=["metadatas"])
    metas = dict(zip(got["ids"], got["metadatas"]))
    assert metas["A0"]["source_file"] == metas["B0"]["source_file"] == STORED
    assert (metas["A0"]["source_key"], metas["B0"]["source_key"]) == (KEY_A, KEY_B)


def _hits(result):
    """Every hit (one drawer can come back on more than one arm)."""
    assert "results" in result, result
    return [(h["drawer_id"], h) for h in result["results"]]


def test_a_closet_boosts_only_its_own_source(two_files_one_stored_path):
    """(a) B's hit takes no boost and no preview from A's closet."""
    hits = _hits(search_memories("kafka consumer", two_files_one_stored_path, n_results=4))
    assert any(d.startswith("B") for d, _ in hits), hits
    for drawer_id, hit in hits:
        if drawer_id.startswith("B"):
            assert hit["matched_via"] != "drawer+closet", hit
            assert not hit.get("closet_boost"), hit
            assert "closet_preview" not in hit, hit
    a_closet = [h for d, h in hits if d == "A0" and h["matched_via"] == "drawer+closet"]
    assert a_closet, hits


def test_enrichment_never_splices_another_sources_text(two_files_one_stored_path):
    """(b) A hit's text comes from its own source's drawers only."""
    for query in ("kafka consumer", "kafka consumer rebalance timeout"):
        for drawer_id, hit in _hits(search_memories(query, two_files_one_stored_path, n_results=4)):
            other = "bravo" if drawer_id.startswith("A") else "alpha"
            assert other not in hit["text"], (query, drawer_id, hit["text"])
            assert hit.get("total_drawers") in (None, 2), (
                query,
                drawer_id,
                hit.get("total_drawers"),
            )
    # and A's own closet hit is still enriched, from its two drawers
    hits = _hits(
        search_memories("kafka consumer rebalance timeout", two_files_one_stored_path, n_results=4)
    )
    enriched = [h for d, h in hits if d == "A0" and h["matched_via"] == "drawer+closet"]
    assert enriched and enriched[0].get("total_drawers") == 2, hits


class _Closets:
    """A closet collection answering with fixed rows, by the lexical arm or the vector arm."""

    def __init__(self, metas, lexical):
        self.metas = metas
        caps = {"supports_lexical_search"} if lexical else set()
        self._backend = SimpleNamespace(capabilities=frozenset(caps))

    def lexical_search(self, query, n_results, where=None):
        hits = [SimpleNamespace(metadata=m, document=f"doc {i}") for i, m in enumerate(self.metas)]
        return SimpleNamespace(hits=hits)

    def query(self, **kwargs):
        n = len(self.metas)
        return {
            "documents": [[f"doc {i}" for i in range(n)]],
            "metadatas": [list(self.metas)],
            "distances": [[0.1] * n],
        }


@pytest.mark.parametrize("lexical", [True, False], ids=["lexical-arm", "vector-arm"])
def test_the_closet_map_keys_a_placeholder_path_by_its_source_key(lexical):
    metas = [
        {"source_file": STORED, "source_key": KEY_A},
        {"source_file": STORED, "source_key": KEY_B},
        {"source_file": STORED},  # (c) a keyless placeholder path: any file's
        {"source_file": "/plain/one.md"},  # (d) a keyless plain path: its own, as before
        {"source_file": "/plain/two.md", "source_key": source_key("/plain/two.md")},
    ]
    boosts = _closet_boosts(_Closets(metas, lexical), query="q", n_results=5, where={})
    ranks = {sid: value[0] for sid, value in boosts.items()}
    assert ranks == {
        ("key", KEY_A): 0,
        ("key", KEY_B): 1,
        ("path", "/plain/one.md"): 3,
        ("path", "/plain/two.md"): 4,
    }


def _enrich(hit, docs_by_where):
    drawers_col = MagicMock()
    calls = []

    def get(*, where, include):
        calls.append(where)
        docs, metas = docs_by_where(where)
        return SimpleNamespace(documents=docs, metadatas=metas)

    drawers_col.get.side_effect = get
    _enrich_closet_hits([hit], drawers_col, "token")
    return calls


def test_enrichment_fetches_a_placeholder_path_by_path_and_key():
    hit = {
        "text": "raw",
        "matched_via": "drawer+closet",
        "_source_file_full": STORED,
        "_source_key": KEY_B,
    }
    calls = _enrich(
        hit, lambda where: (["token b0", "b1"], [{"chunk_index": 0}, {"chunk_index": 1}])
    )
    assert calls == [{"$and": [{"source_file": STORED}, {"source_key": KEY_B}]}]
    assert "token b0" in hit["text"]


def test_a_keyless_placeholder_hit_is_not_enriched():
    """(c) a legacy row under a placeholder path may be any file's: its text stays its own drawer's."""
    hit = {"text": "raw", "matched_via": "drawer+closet", "_source_file_full": STORED}
    assert _enrich(hit, lambda where: (["x", "y"], [{"chunk_index": 0}, {"chunk_index": 1}])) == []
    assert hit["text"] == "raw"


def test_a_plain_path_hit_is_enriched_as_before():
    """(d) a stored path with no placeholder was never rewritten: fetched by its path, keyed or not."""
    for extra in ({}, {"_source_key": source_key("/plain/one.md")}):
        hit = {
            "text": "raw",
            "matched_via": "drawer+closet",
            "_source_file_full": "/plain/one.md",
            **extra,
        }
        calls = _enrich(
            hit, lambda where: (["token a", "b"], [{"chunk_index": 0}, {"chunk_index": 1}])
        )
        assert calls == [{"source_file": "/plain/one.md"}]
        assert "token a" in hit["text"]


def test_enrichment_caches_each_source_key_apart():
    hits = [
        {
            "text": "a",
            "matched_via": "drawer+closet",
            "_source_file_full": STORED,
            "_source_key": KEY_A,
        },
        {
            "text": "b",
            "matched_via": "drawer+closet",
            "_source_file_full": STORED,
            "_source_key": KEY_B,
        },
    ]
    drawers_col = MagicMock()
    drawers_col.get.side_effect = lambda *, where, include: SimpleNamespace(
        documents=[f"token {where['$and'][1]['source_key'][:4]}", "x"],
        metadatas=[{"chunk_index": 0}, {"chunk_index": 1}],
    )
    _enrich_closet_hits(hits, drawers_col, "token")
    assert drawers_col.get.call_count == 2
    assert KEY_A[:4] in hits[0]["text"] and KEY_B[:4] in hits[1]["text"]


def test_the_rendered_copy_dedupe_keeps_two_sources_under_one_stored_path():
    hits = [
        {
            "drawer_id": d,
            "text": "same passage",
            "matched_via": "drawer+closet",
            "_source_file_full": STORED,
            "_source_key": k,
        }
        for d, k in (("a", KEY_A), ("b", KEY_B), ("a-again", KEY_A))
    ]
    assert [h["drawer_id"] for h in _dedupe_rendered_hits(hits)] == ["a", "b"]
