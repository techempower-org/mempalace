"""The hybrid graph arm and RRF fusion dedup on the union merger's key.

Drawers filed live (``file_conversation_exchange``, ``tool_add_drawer``,
diary writes) share a ``source_file`` and are each chunk 0. The union merger
keys a candidate on the logical drawer id, full path and chunk index (fork
PR 731, upstream 83cb12ac), but the hybrid merger's graph arm and RRF fusion
still keyed on ``(source_file_full, chunk_index)`` alone, so a second live
drawer of one source was dropped from the graph arm and fused into the first
by RRF.

The controls keep the dedup the old key was written for: a chunk the vector
arm already surfaced is not re-added by the graph arm, including a chunk of
a chunked entry, where the vector arm reports the parent id and the graph
arm reads the stored chunk row.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from mempalace import searcher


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


def _vector_hit(drawer_id, text, source, chunk_index):
    """Shaped like a vector-arm hit: ``drawer_id`` is the parent-resolved id;
    there is no ``id`` key."""
    return {
        "drawer_id": drawer_id,
        "text": text,
        "wing": "w",
        "room": "r",
        "source_file": source.rsplit("/", 1)[-1],
        "source_path": source,
        "distance": 0.2,
        "effective_distance": 0.2,
        "closet_boost": 0.0,
        "matched_via": "drawer",
        "_source_file_full": source,
        "_chunk_index": chunk_index,
    }


LIVE = "/palace/live/mcp-session.jsonl"


def _graph(monkeypatch, rows):
    """Run only the graph arm: postgres config, a fake psycopg answering the
    drawer fetch with ``rows``, NER expansion naming every row."""

    class _PostgresConfig:
        backend = "postgres"
        postgres_dsn = "postgresql://palace@localhost:5433/test"

    monkeypatch.setattr("mempalace.config.MempalaceConfig", lambda: _PostgresConfig())
    mod = types.SimpleNamespace(connect=lambda *a, **k: _FakeConn(rows))
    monkeypatch.setitem(sys.modules, "psycopg", mod)
    monkeypatch.setattr(searcher, "_merge_bm25_union_candidates", lambda *a, **k: None)
    monkeypatch.setattr(searcher, "_ner_from_query", lambda q: ["Entity"])
    monkeypatch.setattr(
        searcher, "_graph_expand_from_entities", lambda names, dsn: [r[0] for r in rows]
    )
    monkeypatch.setattr(searcher, "_graph_expand_from_seeds", lambda ids, dsn: [])


class TestHybridGraphArm:
    def test_second_live_drawer_of_one_source_survives(self, monkeypatch):
        _graph(
            monkeypatch,
            [("drawer_B", "w", "r", "graph two", {"source_file": LIVE, "chunk_index": 0})],
        )
        hits = [_vector_hit("drawer_A", "alpha one", LIVE, 0)]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha one", "graph two"]

    def test_graph_hit_reports_the_resolved_drawer_id(self, monkeypatch):
        meta = {"source_file": "/f/entry.md", "chunk_index": 2, "parent_drawer_id": "P"}
        _graph(monkeypatch, [("P_c2", "w", "r", "chunk two", meta)])
        hits = [_vector_hit("P", "chunk one", "/f/entry.md", 1)]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [(h["text"], h.get("drawer_id")) for h in hits] == [
            ("chunk one", "P"),
            ("chunk two", "P"),
        ]

    def test_same_drawer_already_surfaced_is_not_re_added(self, monkeypatch):
        _graph(
            monkeypatch,
            [("drawer_A", "w", "r", "alpha one", {"source_file": LIVE, "chunk_index": 0})],
        )
        hits = [_vector_hit("drawer_A", "alpha one", LIVE, 0)]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha one"]

    def test_chunk_of_a_chunked_entry_already_surfaced_is_not_re_added(self, monkeypatch):
        meta = {"source_file": "/f/entry.md", "chunk_index": 1, "parent_drawer_id": "P"}
        _graph(monkeypatch, [("P_c1", "w", "r", "chunk one", meta)])
        hits = [_vector_hit("P", "chunk one", "/f/entry.md", 1)]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["chunk one"]

    def test_chunk_surfaced_without_a_drawer_id_is_not_re_added(self, monkeypatch):
        # A hit that names no drawer id keys on (path, chunk) as before; the
        # graph row for that chunk carries a resolved id, so its drawer key
        # differs. Its path blocks it, as on the union arm (xreview 731 r2 2).
        _graph(
            monkeypatch,
            [("drawer_A", "w", "r", "alpha one", {"source_file": LIVE, "chunk_index": 0})],
        )
        no_id = _vector_hit("drawer_A", "alpha one", LIVE, 0)
        del no_id["drawer_id"]
        hits = [no_id]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha one"]

    def test_legacy_graph_row_without_chunk_index_keeps_path_key(self, monkeypatch):
        # No chunk index: the drawer key does not apply (it would collapse a
        # parent's legacy rows), so the graph row keys on (path, None) as
        # before and a vector hit on another path does not block it.
        _graph(monkeypatch, [("old_1", "w", "r", "legacy row", {"source_file": "/old/a.md"})])
        hits = [_vector_hit("drawer_A", "alpha one", LIVE, 0)]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha one", "legacy row"]


class TestRrfIdentity:
    def test_live_drawers_of_one_source_are_distinct(self):
        cands = [
            _vector_hit("drawer_A", "alpha", LIVE, 0),
            _vector_hit("drawer_B", "alpha", LIVE, 0),
        ]
        ranked = searcher._rrf_rank(cands, "alpha")
        assert sorted(r["drawer_id"] for r in ranked) == ["drawer_A", "drawer_B"]

    def test_identity_differs_by_drawer(self):
        a = _vector_hit("drawer_A", "x", LIVE, 0)
        b = _vector_hit("drawer_B", "x", LIVE, 0)
        assert searcher._candidate_identity(a) != searcher._candidate_identity(b)

    def test_identity_without_chunk_index_keeps_the_legacy_fallback(self):
        # The drawer key needs a chunk index, as on the union arm.
        r = {"drawer_id": "d1", "id": "the-id", "source_file": "f.md"}
        assert searcher._candidate_identity(r) == "the-id"


def _sourceless_vector_hit(stored_id, text, chunk_index=0, parent=None):
    """Shaped like a vector-arm hit on a drawer filed with no source:
    ``tools_write`` stores ``source_file or ""``, so the path is empty and the
    display name is ``"?"``. ``_stored_drawer_id`` is the stored row's id."""
    return {
        "drawer_id": parent or stored_id,
        "text": text,
        "wing": "w",
        "room": "r",
        "source_file": "?",
        "source_path": "",
        "distance": 0.2,
        "effective_distance": 0.2,
        "closet_boost": 0.0,
        "matched_via": "drawer",
        "_source_file_full": "",
        "_chunk_index": chunk_index,
        "_stored_drawer_id": stored_id,
    }


class TestSourcelessDrawers:
    """Flow 1799b336 (Oracle comment 8085634741 on PR 769, findings 2-4)."""

    def test_rrf_keeps_distinct_sourceless_drawers(self):
        # Finding 2: every sourceless drawer used to key on the "?" display
        # name, so three distinct drawers fused into one.
        cands = [
            _sourceless_vector_hit("d1", "alpha"),
            _sourceless_vector_hit("d2", "alpha"),
            _sourceless_vector_hit("d3", "alpha"),
        ]
        ranked = searcher._rrf_rank(cands, "alpha")
        assert sorted(r["drawer_id"] for r in ranked) == ["d1", "d2", "d3"]

    def test_rrf_keeps_chunks_of_one_sourceless_drawer(self):
        # The stored row id names the chunk; the parent id alone would fuse
        # a sourceless chunked drawer's chunks.
        cands = [
            _sourceless_vector_hit("P_c0", "alpha", 0, parent="P"),
            _sourceless_vector_hit("P_c1", "alpha", 1, parent="P"),
        ]
        ranked = searcher._rrf_rank(cands, "alpha")
        assert sorted(r["_chunk_index"] for r in ranked) == [0, 1]

    def test_rrf_fuses_one_sourceless_drawer_seen_as_vector_and_bm25(self):
        # A vector hit names its row by ``_stored_drawer_id``; a graph hit or a
        # postgres BM25 hit by ``id``. One sourceless drawer in both shapes is one candidate,
        # its two ranks summed, not two.
        vec = _sourceless_vector_hit("d1", "alpha")
        lex = _sourceless_vector_hit("d1", "alpha")
        del lex["_stored_drawer_id"]
        lex.update(id="d1", distance=None, effective_distance=None, matched_via="bm25_sqlite")
        ranked = searcher._rrf_rank([vec, lex], "alpha")
        assert [r["drawer_id"] for r in ranked] == ["d1"]

    def test_graph_arm_does_not_re_add_a_sourceless_vector_hit(self, monkeypatch):
        # Finding 3: seen_ids read only ``id``, which vector hits lack, so
        # the graph row for a drawer the vector arm surfaced came back twice.
        _graph(monkeypatch, [("d1", "w", "r", "alpha", {"source_file": "", "chunk_index": 0})])
        hits = [_sourceless_vector_hit("d1", "alpha")]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha"]

    def test_graph_arm_does_not_re_add_a_sourceless_chunk(self, monkeypatch):
        meta = {"source_file": "", "chunk_index": 1, "parent_drawer_id": "P"}
        _graph(monkeypatch, [("P_c1", "w", "r", "chunk one", meta)])
        hits = [_sourceless_vector_hit("P_c1", "chunk one", 1, parent="P")]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["chunk one"]

    def test_graph_arm_adds_a_different_sourceless_drawer(self, monkeypatch):
        # Control: the seen check blocks only the same stored row.
        _graph(monkeypatch, [("d2", "w", "r", "beta", {"source_file": "", "chunk_index": 0})])
        hits = [_sourceless_vector_hit("d1", "alpha")]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha", "beta"]

    def test_graph_arm_keeps_two_legacy_rows_on_two_paths(self, monkeypatch):
        # Finding 4 pins the ``or (full_source, chunk_index)`` fallback: a
        # row without a chunk index has no drawer key, and without the
        # fallback its key is None, which the first such row puts in ``seen``
        # and so blocks every later one.
        _graph(
            monkeypatch,
            [
                ("old_1", "w", "r", "legacy one", {"source_file": "/old/a.md"}),
                ("old_2", "w", "r", "legacy two", {"source_file": "/old/b.md"}),
            ],
        )
        hits = [_vector_hit("drawer_A", "alpha one", LIVE, 0)]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha one", "legacy one", "legacy two"]

    def test_graph_arm_adds_two_different_sourceless_drawers(self, monkeypatch):
        # Two sourceless graph rows at chunk 0 shared the fallback key
        # ("", 0), so the second was dropped as a repeat of the first.
        _graph(
            monkeypatch,
            [
                ("d2", "w", "r", "beta", {"source_file": "", "chunk_index": 0}),
                ("d3", "w", "r", "gamma", {"source_file": "", "chunk_index": 0}),
            ],
        )
        hits = [_sourceless_vector_hit("d1", "alpha")]
        searcher._merge_hybrid_candidates(hits, None, "Entity", None, None, 5)
        assert [h["text"] for h in hits] == ["alpha", "beta", "gamma"]

    def test_rrf_keeps_sourceless_hits_without_any_id_apart(self):
        # No drawer key, no stored id, and the shared "?" name: each such hit
        # is its own identity rather than one "?" candidate.
        a = _sourceless_vector_hit("x", "alpha")
        b = _sourceless_vector_hit("y", "alpha")
        for h in (a, b):
            del h["_stored_drawer_id"]
        ranked = searcher._rrf_rank([a, b], "alpha")
        assert len(ranked) == 2


def _four_drawer_collection(metadatas):
    """A drawers collection whose vector query returns four distinct stored rows."""
    col = MagicMock()
    col.distance_metric = "cosine"
    col.query.return_value = {
        "ids": [[f"row-{i}" for i in range(4)]],
        "documents": [[f"alpha text {i}" for i in range(4)]],
        "metadatas": [metadatas],
        "distances": [[0.1, 0.2, 0.3, 0.4]],
    }
    return col


_RRF_CASES = {
    "no source": [{"wing": "w", "room": "r", "source_file": ""} for _ in range(4)],
    "one file, chunks 0 to 3": [
        {"wing": "w", "room": "r", "source_file": "/p/one.md", "chunk_index": i} for i in range(4)
    ],
    "one file, no chunk index": [
        {"wing": "w", "room": "r", "source_file": "/p/one.md"} for _ in range(4)
    ],
    "four files, one basename": [
        {"wing": "w", "room": "r", "source_file": f"/p/{i}/notes.md", "chunk_index": 0}
        for i in range(4)
    ],
}


class TestRrfSearchKeepsDrawersApart:
    """PR 896 r1 (the reader's table): in search_memories(fusion_mode="rrf") the
    identity fields were popped before the ranker ran, so four distinct drawers
    came out of RRF as one and the keyword refill hid it on the final page. The
    check is on what the ranker returns, not on the page."""

    @pytest.mark.parametrize("case", sorted(_RRF_CASES))
    def test_rrf_returns_four_distinct_drawers(self, case, monkeypatch):
        seen = []
        real = searcher._FUSION_RANKERS["rrf"]

        def spy(hits, query):
            out = real(hits, query)
            seen.append(len(out))
            return out

        monkeypatch.setitem(searcher._FUSION_RANKERS, "rrf", spy)
        col = _four_drawer_collection(_RRF_CASES[case])
        with patch("mempalace.searcher.get_collection", return_value=col):
            with patch(
                "mempalace.searcher.get_closets_collection",
                side_effect=RuntimeError("no closets"),
            ):
                searcher.search_memories("alpha", "/unused", n_results=4, fusion_mode="rrf")
        assert seen and seen[0] == 4, (case, seen)
