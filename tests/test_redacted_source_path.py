"""Path operations on a source file whose stored path the write boundary rewrote (row c06dd30a).

The write boundary redacts metadata, ``source_file`` included; a path such as ``.../PIN 1234 notes.md``
is stored with the PIN replaced. Every operation that then selected by the path as the miner knows it
missed those rows: the failed-mine compensation left an incomplete file searchable, a re-mine did not
see the file as mined, and a purge by path deleted nothing. Pre-existing (CodeRabbit on #812, review
6502978925); red first.
"""

from __future__ import annotations

import pytest

from mempalace import miner
from mempalace.palace import get_collection

ROOMS = [{"name": "general", "description": "General"}]


class FailSecondUpsert:
    """The real collection, with its second upsert raising."""

    def __init__(self, col):
        self._col = col
        self.calls = 0
        self.written: list = []

    def upsert(self, *, documents, ids, metadatas):
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError("simulated second-batch failure")
        self.written.extend(ids)
        return self._col.upsert(documents=documents, ids=ids, metadatas=metadatas)

    def __getattr__(self, name):
        return getattr(self._col, name)


def _source(tmp_path):
    src = tmp_path / "PIN 1234 notes.md"
    src.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    return src


def _chunks(monkeypatch, n=3):
    chunks = [{"content": f"garden chunk {i} " * 30, "chunk_index": i} for i in range(n)]
    monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: chunks)


def test_the_stored_path_differs_from_the_mined_one(tmp_path, monkeypatch):
    """The precondition the other tests rest on: this path is rewritten at the write boundary."""
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 1)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    stored = {m["source_file"] for m in col.get(include=["metadatas"])["metadatas"]}
    assert stored and str(src) not in stored


def test_a_failed_mine_removes_every_drawer_it_wrote(tmp_path, monkeypatch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    monkeypatch.setattr(miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
    proxy = FailSecondUpsert(col)
    with pytest.raises(RuntimeError, match="second-batch failure"):
        miner.process_file(src, tmp_path, proxy, "wing", ROOMS, "agent", False)
    assert proxy.written, "the first batch should have been written"
    left = col.get(ids=proxy.written, include=[])["ids"]
    assert left == [], f"{len(left)} drawer(s) of the failed mine are still stored"


def test_a_mined_file_is_seen_as_mined_by_its_own_path(tmp_path, monkeypatch):
    from mempalace.palace import file_already_mined

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 2)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    assert file_already_mined(col, str(src), check_mtime=True) is True


def test_a_purge_by_the_mined_path_reaches_the_stored_rows(tmp_path, monkeypatch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 2)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    assert col.count() == 2
    col.delete(where={"source_file": str(src)})
    assert col.count() == 0


def test_the_where_rewrite_covers_every_operator_and_is_idempotent():
    from mempalace.backends.base import widen_path_where
    from mempalace.redact import stored_identity

    p = "/home/u/PIN 1234 notes.md"
    s = stored_identity("source_file", p)
    assert s != p
    assert widen_path_where({"source_file": p}) == {"source_file": {"$in": [p, s]}}
    assert widen_path_where({"source_file": {"$eq": p}}) == {"source_file": {"$in": [p, s]}}
    assert widen_path_where({"source_file": {"$ne": p}}) == {"source_file": {"$nin": [p, s]}}
    assert widen_path_where({"source_path": {"$in": [p, "/a/b.md"]}}) == {
        "source_path": {"$in": [p, s, "/a/b.md"]}
    }
    nested = {"$and": [{"wing": "w"}, {"$or": [{"source_file": p}, {"room": "r"}]}]}
    assert widen_path_where(nested) == {
        "$and": [{"wing": "w"}, {"$or": [{"source_file": {"$in": [p, s]}}, {"room": "r"}]}]
    }
    once = widen_path_where({"source_file": p})
    assert widen_path_where(once) == once
    plain = {"source_file": "/a/b.md", "wing": "PIN 1234"}
    assert widen_path_where(plain) is not None and widen_path_where(plain) == plain


class PathDeleteFails(FailSecondUpsert):
    """As above, and once the batch has failed a delete by ``where`` raises: only the ids can
    clean up. (Earlier deletes by ``where``, before the batches, go through.)"""

    def delete(self, ids=None, where=None):
        if where is not None and self.calls >= 2:
            raise RuntimeError("delete by where unavailable")
        return self._col.delete(ids=ids, where=where)


def test_the_compensation_deletes_by_id_even_when_the_path_delete_fails(tmp_path, monkeypatch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    monkeypatch.setattr(miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
    proxy = PathDeleteFails(col)
    with pytest.raises(RuntimeError, match="second-batch failure"):
        miner.process_file(src, tmp_path, proxy, "wing", ROOMS, "agent", False)
    assert proxy.written and col.get(ids=proxy.written, include=[])["ids"] == []
