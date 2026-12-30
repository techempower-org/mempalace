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
