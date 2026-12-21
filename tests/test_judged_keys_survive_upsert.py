"""A re-mine's upsert keeps a drawer's judged-class flag (#639).

A triage run flags a drawer by merging ``judged_class`` / ``judged_at`` / ``judges`` into its
metadata. A re-mine re-files the drawer under the same id with metadata built from the source
alone; a replacing upsert used to drop the three keys, so a drawer hidden as chatter or stale came
back into default search. ``run_scenario`` is the contract every backend meets; the postgres
backend runs it in test_backends_postgres.py (it needs TEST_POSTGRES_DSN).
"""

import re

import pytest

from mempalace.backends import PalaceRef
from mempalace.backends.chroma import ChromaBackend
from mempalace.backends.judged import (
    CARRIED_KEYS,
    REJUDGE_KEY,
    carry_judged,
    carry_judged_batch,
    needs_rejudge,
)
from mempalace.backends.rust_exact import RustExactBackend
from mempalace.backends.sqlite_exact import SQLiteExactBackend

FLAG = {
    "judged_class": "secret",
    "judged_at": "2026-11-16T03:32:00Z",
    "judges": ["j1", "j2", "tiebreak"],
}
SOURCE = {
    "wing": "judged_w",
    "room": "judged_r",
    "source_file": "/fake/transcript.jsonl",
    "chunk_index": 7,
}


def _meta(col, drawer_id):
    got = col.get(ids=[drawer_id], include=["metadatas", "documents"])
    assert list(got.ids) == [drawer_id]
    return got.metadatas[0], got.documents[0]


def run_scenario(col, *, dim, drawer_id="judged_d1", replaces_metadata=True):
    """Flag a drawer, re-mine it, change its text, re-judge it: the judged keys follow the rule."""

    def emb(v):
        return [[v] + [0.0] * (dim - 1)]

    col.upsert(
        ids=[drawer_id],
        documents=["the first text"],
        metadatas=[{**SOURCE, "extra": "x"}],
        embeddings=emb(0.1),
    )
    col.update(ids=[drawer_id], metadatas=[dict(FLAG)])  # the triage run's metadata merge

    # 1. Re-mine, same text, metadata from the source alone: the flag survives, nothing marked.
    col.upsert(
        ids=[drawer_id],
        documents=["the first text"],
        metadatas=[{**SOURCE, "filed_at": "re-mined"}],
        embeddings=emb(0.1),
    )
    meta, _ = _meta(col, drawer_id)
    assert {k: meta.get(k) for k in FLAG} == FLAG
    assert meta["filed_at"] == "re-mined"
    assert REJUDGE_KEY not in meta and not needs_rejudge(meta)
    if replaces_metadata:
        assert "extra" not in meta  # every other key is still replaced, as before

    # 2. Re-mine with changed text: the flag stays and the drawer is marked for a re-judge.
    col.upsert(
        ids=[drawer_id],
        documents=["the first text, and more"],
        metadatas=[dict(SOURCE)],
        embeddings=emb(0.2),
    )
    meta, doc = _meta(col, drawer_id)
    assert doc == "the first text, and more"
    assert meta["judged_class"] == "secret"
    assert meta[REJUDGE_KEY] == FLAG["judged_at"] and needs_rejudge(meta)

    # 3. The mark survives a later re-mine of the same text.
    col.upsert(
        ids=[drawer_id],
        documents=["the first text, and more"],
        metadatas=[dict(SOURCE)],
        embeddings=emb(0.2),
    )
    assert needs_rejudge(_meta(col, drawer_id)[0])

    # 4. A new verdict (metadata merge with a new judged_at) clears the need without deleting a key.
    col.update(
        ids=[drawer_id], metadatas=[{"judged_class": "keep", "judged_at": "2026-12-01T00:00:00Z"}]
    )
    meta, _ = _meta(col, drawer_id)
    assert meta["judged_class"] == "keep" and not needs_rejudge(meta)

    # 5. A document update with no new verdict marks it again (update path, #639 "other write paths").
    col.update(ids=[drawer_id], documents=["edited through update"], embeddings=emb(0.3))
    meta, doc = _meta(col, drawer_id)
    assert doc == "edited through update"
    assert (
        meta["judged_class"] == "keep"
        and meta[REJUDGE_KEY] == "2026-12-01T00:00:00Z"
        and needs_rejudge(meta)
    )

    # 6. An upsert that brings its own verdict wins, and new text under a new verdict is not marked.
    col.upsert(
        ids=[drawer_id],
        documents=["text judged in the same write"],
        metadatas=[{**SOURCE, "judged_class": "chatter", "judged_at": "2026-12-02T00:00:00Z"}],
        embeddings=emb(0.4),
    )
    meta, _ = _meta(col, drawer_id)
    assert meta["judged_class"] == "chatter" and meta["judged_at"] == "2026-12-02T00:00:00Z"
    assert not needs_rejudge(meta)

    # 7. A drawer never flagged gets no judged key from any of this.
    col.upsert(
        ids=["plain_" + drawer_id],
        documents=["plain"],
        metadatas=[dict(SOURCE)],
        embeddings=emb(0.5),
    )
    col.upsert(
        ids=["plain_" + drawer_id],
        documents=["plain, changed"],
        metadatas=[dict(SOURCE)],
        embeddings=emb(0.5),
    )
    plain, _ = _meta(col, "plain_" + drawer_id)
    assert not any(key in plain for key in CARRIED_KEYS)


def _local(backend_cls, tmp_path):
    backend = backend_cls()
    ref = PalaceRef(id=str(tmp_path / "palace"), local_path=str(tmp_path / "palace"))
    return backend, backend.get_collection(
        palace=ref, collection_name="mempalace_drawers", create=True
    )


@pytest.mark.parametrize(
    "backend_cls,replaces",
    [
        pytest.param(SQLiteExactBackend, True, id="sqlite_exact"),
        pytest.param(RustExactBackend, True, id="rust_exact"),
    ],
)
def test_a_re_mine_keeps_the_judged_flag_on_local_backends(backend_cls, replaces, tmp_path):
    backend, col = _local(backend_cls, tmp_path)
    try:
        run_scenario(col, dim=4, replaces_metadata=replaces)
    finally:
        backend.close()


def test_chroma_keeps_the_flag_by_itself_and_does_not_mark(tmp_path):
    """Chroma's upsert keeps omitted metadata keys, so the flag survives a re-mine. It sets no
    re-judge mark on new text: a bound of this change, stated in the fork-change entry."""
    backend, col = _local(ChromaBackend, tmp_path)
    try:
        vec = [[0.1, 0.0, 0.0, 0.0]]
        col.upsert(ids=["c1"], documents=["text"], metadatas=[dict(SOURCE)], embeddings=vec)
        col.update(ids=["c1"], metadatas=[dict(FLAG)])
        col.upsert(ids=["c1"], documents=["text, grown"], metadatas=[dict(SOURCE)], embeddings=vec)
        meta, _ = _meta(col, "c1")
        assert {k: meta.get(k) for k in FLAG} == FLAG
        assert REJUDGE_KEY not in meta
    finally:
        backend.close()


def test_a_re_mine_keeps_the_judged_flag_on_qdrant(tmp_path, monkeypatch):
    from test_qdrant_backend import _collection, fake_qdrant  # noqa: F401  (fixture body reused below)

    import mempalace.backends.qdrant as qdrant
    from test_qdrant_backend import _FakeQdrantClient

    _FakeQdrantClient.instances.clear()
    monkeypatch.setattr(qdrant, "_QdrantRESTClient", _FakeQdrantClient)
    for var in ("MEMPALACE_QDRANT_URL", "MEMPALACE_QDRANT_API_KEY", "MEMPALACE_QDRANT_NAMESPACE"):
        monkeypatch.delenv(var, raising=False)
    _backend, col = _collection(tmp_path)
    run_scenario(col, dim=4)


def test_a_re_mine_keeps_the_judged_flag_on_pgvector(tmp_path, monkeypatch):
    import mempalace.backends.pgvector as pgvector
    from test_pgvector_backend import _collection, _FakePgVectorClient

    _FakePgVectorClient.instances.clear()
    monkeypatch.setattr(pgvector, "_PgVectorClient", _FakePgVectorClient)
    for var in (
        "MEMPALACE_PGVECTOR_DSN",
        "MEMPALACE_PGVECTOR_NAMESPACE",
        "MEMPALACE_PGVECTOR_SHARED_NAMESPACE",
    ):
        monkeypatch.delenv(var, raising=False)
    _backend, col = _collection(tmp_path)
    run_scenario(col, dim=4)


def test_a_re_mine_keeps_the_judged_flag_on_milvus_lite(tmp_path):
    from test_milvus_backend import _new_lite_collection

    _backend, _palace, col = _new_lite_collection(tmp_path)
    run_scenario(col, dim=4)


# --- the rule itself ---------------------------------------------------------------------------


def test_carry_rule_incoming_keys_win_and_missing_ones_are_carried():
    prev = {**FLAG, "a": 1}
    assert carry_judged(prev, "t", {"b": 2}, "t") == {"b": 2, **FLAG}
    assert carry_judged(prev, "t", {"judged_class": "keep"}, "t")["judged_class"] == "keep"
    assert carry_judged(None, None, {"b": 2}, "t") == {"b": 2}
    assert carry_judged({"a": 1}, "t", {"b": 2}, "u") == {"b": 2}


def test_a_changed_text_under_a_secret_flag_is_marked_not_trusted():
    out = carry_judged(dict(FLAG), "old text", {"b": 2}, "new text")
    assert out["judged_class"] == "secret" and out[REJUDGE_KEY] == FLAG["judged_at"]
    assert needs_rejudge(out)
    same = carry_judged(dict(FLAG), "old text", {"b": 2}, "old text")
    assert REJUDGE_KEY not in same and not needs_rejudge(same)
    renewed = carry_judged(dict(FLAG), "old text", {"judged_at": "2026-12-01"}, "new text")
    assert not needs_rejudge(renewed)
    assert REJUDGE_KEY not in renewed  # a write that brings its verdict leaves no mark at all


def test_a_flag_without_judged_at_is_still_marked():
    out = carry_judged({"judged_class": "stale"}, "a", {}, "b")
    assert out[REJUDGE_KEY] == "" and needs_rejudge(out)


def test_needs_rejudge_is_false_without_a_flag_or_a_mark():
    assert not needs_rejudge(None)
    assert not needs_rejudge({REJUDGE_KEY: ""})
    assert not needs_rejudge(dict(FLAG))
    assert not needs_rejudge({**FLAG, REJUDGE_KEY: "2026-01-01"})


class _Rows:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def get(self, *, ids, include):
        self.calls += 1
        hit = [i for i in ids if i in self.rows]

        class R:
            pass

        r = R()
        r.ids = hit
        r.documents = [self.rows[i][0] for i in hit]
        r.metadatas = [self.rows[i][1] for i in hit]
        return r


def test_the_batch_helper_returns_the_input_when_no_row_is_judged():
    rows = _Rows({"a": ("t", {"x": 1})})
    metas = [{"y": 2}, {"z": 3}]
    assert carry_judged_batch(rows, ["a", "new"], ["t", "u"], metas) is metas
    assert rows.calls == 1


def test_the_batch_helper_carries_per_row_and_leaves_new_rows_alone():
    rows = _Rows({"a": ("t", dict(FLAG))})
    out = carry_judged_batch(rows, ["a", "new"], ["changed", "u"], [{"y": 2}, None])
    assert out[0]["judged_class"] == "secret" and needs_rejudge(out[0]) and out[0]["y"] == 2
    assert out[1] == {}


def test_the_postgres_statement_carries_the_same_keys_as_the_reference_rule():
    from mempalace.backends.postgres import _JUDGED_CARRY_SQL

    listed = re.search(r"j\.key IN \(([^)]*)\)", _JUDGED_CARRY_SQL).group(1)
    assert tuple(k.strip().strip("'") for k in listed.split(",")) == CARRIED_KEYS
    assert f"'{REJUDGE_KEY}'" in _JUDGED_CARRY_SQL.split("THEN", 1)[1]


def test_the_batch_helper_compares_the_text_as_the_backend_stores_it():
    rows = _Rows({"a": ("ab", dict(FLAG))})
    out = carry_judged_batch(
        rows, ["a"], ["a\x00b"], [{}], normalize=lambda d: d.replace("\x00", "")
    )
    assert REJUDGE_KEY not in out[0] and out[0]["judged_class"] == "secret"
    changed = carry_judged_batch(
        rows, ["a"], ["a\x00bc"], [{}], normalize=lambda d: d.replace("\x00", "")
    )
    assert needs_rejudge(changed[0])


def test_pgvector_does_not_mark_text_it_stores_unchanged(tmp_path, monkeypatch):
    """A NUL byte pgvector strips on write is not a change of the judged text (#752 review).

    The real client strips NUL bytes in ``upsert_rows``; the fake stores what it is given, so the
    stored form ("ab") is seeded directly and the re-mine sends the raw source text."""
    import mempalace.backends.pgvector as pgvector
    from test_pgvector_backend import _collection, _FakePgVectorClient

    _FakePgVectorClient.instances.clear()
    monkeypatch.setattr(pgvector, "_PgVectorClient", _FakePgVectorClient)
    for var in (
        "MEMPALACE_PGVECTOR_DSN",
        "MEMPALACE_PGVECTOR_NAMESPACE",
        "MEMPALACE_PGVECTOR_SHARED_NAMESPACE",
    ):
        monkeypatch.delenv(var, raising=False)
    _backend, col = _collection(tmp_path)
    vec = [[0.1, 0.0, 0.0, 0.0]]
    col.upsert(ids=["n1"], documents=["ab"], metadatas=[dict(SOURCE)], embeddings=vec)
    col.update(ids=["n1"], metadatas=[dict(FLAG)])
    col.upsert(ids=["n1"], documents=["a\x00b"], metadatas=[dict(SOURCE)], embeddings=vec)
    meta, _ = _meta(col, "n1")
    assert meta["judged_class"] == "secret" and not needs_rejudge(meta)
    col.upsert(ids=["n1"], documents=["a\x00b grown"], metadatas=[dict(SOURCE)], embeddings=vec)
    assert needs_rejudge(_meta(col, "n1")[0])


def test_milvus_upsert_checks_batch_lengths_before_the_carry(tmp_path):
    from test_milvus_backend import _new_lite_collection

    _backend, _palace, col = _new_lite_collection(tmp_path)
    vec = [[0.1, 0.0, 0.0, 0.0]]
    col.upsert(ids=["m1"], documents=["t"], metadatas=[dict(SOURCE)], embeddings=vec)
    col.update(ids=["m1"], metadatas=[dict(FLAG)])
    with pytest.raises(ValueError, match="documents length"):
        col.upsert(ids=["m1", "m2"], documents=["t"], metadatas=[{}, {}], embeddings=vec * 2)
    with pytest.raises(ValueError, match="metadatas length"):
        col.upsert(ids=["m1"], documents=["t"], metadatas=[], embeddings=vec)


class _Got:
    def __init__(self, ids, documents, metadatas):
        self.ids, self.documents, self.metadatas = ids, documents, metadatas


class _MergeRecorder:
    """Enough of a collection for BaseCollection.update: one stored row, records the upsert."""

    def __init__(self, carries):
        self._upsert_carries_judged = carries
        self.written = None

    def get(self, *, ids, include):
        return _Got(["d1"], ["old"], [{"wing": "w", **FLAG}])

    def upsert(self, *, documents, ids, metadatas, embeddings=None):
        self.written = metadatas


def test_a_document_update_copies_no_judged_key_when_the_upsert_carries_them():
    from mempalace.backends.base import BaseCollection

    col = _MergeRecorder(carries=True)
    BaseCollection.update(col, ids=["d1"], documents=["new"])
    assert col.written == [{"wing": "w"}]

    col = _MergeRecorder(carries=True)
    BaseCollection.update(col, ids=["d1"], documents=["new"], metadatas=[{"judged_at": "t9"}])
    assert col.written == [{"wing": "w", "judged_at": "t9"}]


def test_a_document_update_still_copies_them_when_the_upsert_does_not_carry():
    from mempalace.backends.base import BaseCollection

    col = _MergeRecorder(carries=False)
    BaseCollection.update(col, ids=["d1"], documents=["new"])
    assert col.written == [{"wing": "w", **FLAG}]


def test_a_repeated_id_in_one_batch_carries_from_the_earlier_occurrence():
    """Sequential semantics: the second write of an id sees the first one's verdict, not the stored one."""
    rows = _Rows({"a": ("t", dict(FLAG))})
    out = carry_judged_batch(rows, ["a", "a"], ["t", "t"], [{"judged_at": "t2"}, {}])
    assert out[0]["judged_at"] == "t2"
    assert out[1]["judged_at"] == "t2" and REJUDGE_KEY not in out[1]

    changed = carry_judged_batch(rows, ["a", "a"], ["t", "u"], [{}, {}])
    assert REJUDGE_KEY not in changed[0]
    assert changed[1][REJUDGE_KEY] == FLAG["judged_at"]


def test_a_repeated_id_whose_first_occurrence_brings_the_flag_keeps_it():
    """Round 1 review: no stored row, ids [a, a], the first write flags it: the second must carry that flag."""
    rows = _Rows({})
    out = carry_judged_batch(rows, ["a", "a"], ["t", "u"], [dict(FLAG), {}])
    assert out[1]["judged_class"] == FLAG["judged_class"]
    assert out[1][REJUDGE_KEY] == FLAG["judged_at"]  # the text changed under the new verdict

    other = _Rows({"b": ("x", dict(FLAG))})  # a stored flag elsewhere does not change it
    out = carry_judged_batch(other, ["a", "a"], ["t", "t"], [dict(FLAG), {}])
    assert out[1]["judged_class"] == FLAG["judged_class"] and REJUDGE_KEY not in out[1]


def test_snapshot_carry_follows_a_repeated_id_absent_from_the_snapshot():
    from mempalace.backends.judged import carry_from_snapshot

    out = carry_from_snapshot({"z": ("q", dict(FLAG))}, ["a", "a"], ["t", "t"], [dict(FLAG), {}])
    assert out[1]["judged_class"] == FLAG["judged_class"]


def test_the_embedding_wrapper_reports_its_inner_collections_carry():
    """The miner asks the wrapped collection; a BaseCollection class attribute must not shadow the inner one."""
    from mempalace.backends.embedding_wrapper import EmbeddingCollection

    class Inner:
        _upsert_carries_judged = True

    assert EmbeddingCollection(Inner())._upsert_carries_judged is True

    class Plain:
        pass

    assert EmbeddingCollection(Plain())._upsert_carries_judged is False
