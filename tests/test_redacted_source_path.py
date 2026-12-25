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


# xreview r1 on #815 (Critical) and Sen 00:15: two paths can share one stored form ("PIN 1234 notes.md" and
# "PIN 5678 notes.md"), so a redacted path is no identity to delete by. Deletes stay literal: a delete by A never
# reaches B's rows (reads may widen; deletes never)
def test_a_delete_by_one_path_never_reaches_another_with_the_same_stored_form(
    tmp_path, monkeypatch
):
    from mempalace.redact import stored_identity

    col = get_collection(str(tmp_path / "palace"), create=True)
    a = tmp_path / "PIN 1234 notes.md"
    b = tmp_path / "PIN 5678 notes.md"
    assert stored_identity("source_file", str(a)) == stored_identity("source_file", str(b))
    b.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 2)
    miner.process_file(b, tmp_path, col, "wing", ROOMS, "agent", False)
    assert col.count() == 2
    col.delete(where={"source_file": str(a)})
    col.delete(where={"source_file": {"$eq": str(a)}})
    col.delete(where={"source_file": {"$in": [str(a)]}})
    col.delete(where={"$and": [{"wing": "wing"}, {"source_file": str(a)}]})
    assert col.count() == 2


# with deletes literal, a re-mine of a PIN-named file meets the rows it stored before under their stored path:
# the collision guard compares stored forms, so that is the same chunk, not a collision
def test_a_changed_file_whose_path_was_rewritten_mines_again(tmp_path, monkeypatch):
    import os

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 2)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    assert col.count() == 2


# Sen 00:15 (xreview r1 on #815, finding 2): the by-id compensation removes only the ids that were absent before
# their batch, so an upsert that raised before writing never deletes a row an earlier run stored under one of its
# ids. Isolated here: the rebuild keeps the reused ids (as on postgres), and the source's own cleanup, which runs
# after the compensation and removes every row of the source as for any path, is unavailable
def test_the_compensation_keeps_a_row_that_was_stored_before_its_batch(tmp_path, monkeypatch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    before = sorted(col.get(include=[])["ids"])
    assert len(before) == 3
    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **k: False, raising=False)
    real = miner.owned_source_ids
    calls = []

    def owned_then_unavailable(collection, source_file, *a, **k):
        calls.append(source_file)
        if len(calls) > 1:
            raise RuntimeError("source cleanup unavailable")
        return real(collection, source_file, *a, **k)

    monkeypatch.setattr(miner, "owned_source_ids", owned_then_unavailable)

    class FailFirstUpsert(CarriesJudged):
        def upsert(self, *, documents, ids, metadatas):
            raise RuntimeError("simulated first-batch failure, nothing written")

    with pytest.raises(RuntimeError, match="first-batch failure"):
        miner.process_file(src, tmp_path, FailFirstUpsert(col), "wing", ROOMS, "agent", False)
    assert len(calls) == 2, "the source cleanup did not run after the compensation"
    assert sorted(col.get(include=[])["ids"]) == before, (
        "the compensation deleted a row stored before its batch"
    )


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


# CodeRabbit on 7fad8e4d (Sen 01:12: any read whose result feeds a delete stays literal). Reads by a path are
# literal unless a caller widens them on purpose: a purge's preview counted another file's rows that its literal
# delete then kept, and every other read that collects ids to delete would reach them too
def test_a_read_by_one_path_does_not_find_another_with_the_same_stored_form(tmp_path, monkeypatch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    a = tmp_path / "PIN 1234 notes.md"
    b = tmp_path / "PIN 5678 notes.md"
    b.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 2)
    miner.process_file(b, tmp_path, col, "wing", ROOMS, "agent", False)
    assert col.get(where={"source_file": str(a)}, include=[])["ids"] == []
    assert col.get(where={"source_file": {"$in": [str(a)]}}, include=[])["ids"] == []


class CarriesJudged:
    """The real collection, as a backend whose upsert carries judged keys (postgres): the rebuild deletes only the
    source's ids the fresh chunks do not reuse."""

    _upsert_carries_judged = True

    def __init__(self, col):
        self._col = col

    def __getattr__(self, name):
        return getattr(self._col, name)


# CodeRabbit 5053879687: on postgres the rebuild collected the source's ids through a widened read, so mining
# "PIN 1234 notes.md" deleted the drawers of "PIN 5678 notes.md"
def test_a_rebuild_never_deletes_another_files_rows_with_the_same_stored_form(
    tmp_path, monkeypatch
):
    col = get_collection(str(tmp_path / "palace"), create=True)
    a = tmp_path / "PIN 1234 notes.md"
    b = tmp_path / "PIN 5678 notes.md"
    for f in (a, b):
        f.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 2)
    miner.process_file(b, tmp_path, col, "wing", ROOMS, "agent", False)
    b_ids = sorted(col.get(include=[])["ids"])
    miner.process_file(a, tmp_path, CarriesJudged(col), "wing", ROOMS, "agent", False)
    assert sorted(col.get(ids=b_ids, include=[])["ids"]) == b_ids, "B's drawers were deleted"
    assert col.count() == 4


# CodeRabbit 5053879689: a PIN-named file that shrinks kept its obsolete tail, since the literal purge missed its
# stored rows; the stale rows go by the ids this source's path gives them
@pytest.mark.parametrize("judged", [False, True])
def test_a_shrunk_file_whose_path_was_rewritten_loses_its_obsolete_tail(
    tmp_path, monkeypatch, judged
):
    import os

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    assert col.count() == 3
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    _chunks(monkeypatch, 2)
    target = CarriesJudged(col) if judged else col
    miner.process_file(src, tmp_path, target, "wing", ROOMS, "agent", False)
    assert col.count() == 2, "the obsolete chunk is still stored"


# CodeRabbit 5053879692: a failed re-mine of a PIN-named file left old and new rows mixed (the literal path
# delete missed its stored rows). It now removes the source's own rows, as it does for any other path
def test_a_failed_re_mine_whose_path_was_rewritten_leaves_no_mixed_rows(tmp_path, monkeypatch):
    import os

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    monkeypatch.setattr(miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
    proxy = FailSecondUpsert(CarriesJudged(col))
    with pytest.raises(RuntimeError, match="second-batch failure"):
        miner.process_file(src, tmp_path, proxy, "wing", ROOMS, "agent", False)
    assert col.count() == 0, f"{col.count()} row(s) of the failed re-mine are still stored"


# a widened read that decides a skip is owned too: another file with the same stored form and the same mtime does
# not make this one look mined
def test_another_file_with_the_same_stored_form_does_not_make_this_one_mined(tmp_path, monkeypatch):
    import os

    from mempalace.palace import file_already_mined

    col = get_collection(str(tmp_path / "palace"), create=True)
    a = tmp_path / "PIN 1234 notes.md"
    b = tmp_path / "PIN 5678 notes.md"
    for f in (a, b):
        f.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 2)
    miner.process_file(b, tmp_path, col, "wing", ROOMS, "agent", False)
    st = os.stat(b)
    os.utime(a, (st.st_atime, st.st_mtime))
    assert file_already_mined(col, str(b), check_mtime=True) is True
    assert file_already_mined(col, str(a), check_mtime=True) is False


# stored_form_only names only the rows not stored under the path itself: the purge deletes those literally first,
# and the id delete after it must not count on them (perturbation on the 01:5x fix)
def test_stored_form_only_leaves_out_rows_stored_under_the_path(tmp_path, monkeypatch):
    from mempalace.backends.judged import owned_source_ids

    col = get_collection(str(tmp_path / "palace"), create=True)
    plain = tmp_path / "notes.md"
    plain.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 2)
    miner.process_file(plain, tmp_path, col, "wing", ROOMS, "agent", False)
    ids = sorted(col.get(include=[])["ids"])
    assert len(ids) == 2
    assert sorted(owned_source_ids(col, str(plain))) == ids
    assert owned_source_ids(col, str(plain), stored_form_only=True) == []
    src = _source(tmp_path)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    rewritten = sorted(set(col.get(include=[])["ids"]) - set(ids))
    assert sorted(owned_source_ids(col, str(src), stored_form_only=True)) == rewritten
