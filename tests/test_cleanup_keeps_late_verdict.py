"""A triage verdict written after a cleanup reads a drawer's judgment, but before it deletes the drawer, is kept.

The failed-write cleanup and the rebuild purge read which drawers hold a judgment, then delete the others by id.
A verdict committed between that read and the delete was deleted with its drawer, and a retry cannot recreate it:
the verdict lives only on the drawer. Each delete that spares judged drawers now asks the collection to delete an
id only while it still holds none of the judgment keys (``delete_where_keys_absent``), which on postgres is one
conditional DELETE. Red first, against main.

``TriageBeforeDelete`` writes the verdict at the last moment before any delete runs: after every read the cleanup
made, so what the cleanup read says the drawer is unjudged.
"""

from __future__ import annotations

import os

import pytest

from mempalace import miner
from mempalace.backends.judged import JUDGED_KEYS
from mempalace.ids import source_key
from mempalace.palace import get_collection

JUDGED = {"judged_class": "chatter", "judged_at": "2026-11-16T03:32:00Z", "judges": "test"}


class TriageBeforeDelete:
    """The real collection; the first delete that could reach ``rid`` first writes a verdict on it (a triage run
    committing in the window), then runs. ``fail_upsert`` makes that upsert call raise (1-based)."""

    def __init__(self, col, rid=None, fail_upsert=None):
        self._col = col
        self.rid = rid
        self.fail_upsert = fail_upsert
        self.upserts = 0
        self.fired = False

    def _triage(self, ids):
        if self.fired or self.rid is None or (ids is not None and self.rid not in ids):
            return
        got = self._col.get(ids=[self.rid], include=["metadatas"])
        if got["ids"]:
            self._col.update(ids=[self.rid], metadatas=[{**got["metadatas"][0], **JUDGED}])
            self.fired = True

    def upsert(self, *, documents, ids, metadatas):
        self.upserts += 1
        if self.upserts == self.fail_upsert:
            raise RuntimeError("simulated upsert failure")
        return self._col.upsert(documents=documents, ids=ids, metadatas=metadatas)

    def delete(self, *, ids=None, where=None):
        self._triage(ids)
        return self._col.delete(ids=ids, where=where)

    def delete_where_keys_absent(self, ids, keys):
        self._triage(ids)
        return self._col.delete_where_keys_absent(ids, keys)

    def __getattr__(self, name):
        return getattr(self._col, name)


def _source(tmp_path, name="notes.md"):
    src = tmp_path / name
    src.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    return src


def _prepared(src, n=3, tag="garden"):
    chunks = [{"content": f"{tag} chunk {i} " * 30, "chunk_index": i} for i in range(n)]
    return miner._PreparedFile(
        src, src.read_text(encoding="utf-8"), "general", chunks, os.path.getmtime(src), None
    )


def _bump(src):
    st = os.stat(src)
    os.utime(src, (st.st_atime, st.st_mtime + 10))


def _id_of(col, src, index):
    got = col.get(where={"source_key": source_key(str(src))}, include=["metadatas"])
    return next(i for i, m in zip(got["ids"], got["metadatas"]) if m["chunk_index"] == index)


def _verdict_kept(col, rid, wrapper):
    assert wrapper.fired, (
        "the triage write never ran: the test saw no delete that could reach the drawer"
    )
    got = col.get(ids=[rid], include=["metadatas"])
    assert got["ids"] == [rid], "the cleanup deleted a drawer triage had just judged"
    assert {k: got["metadatas"][0].get(k) for k in JUDGED} == JUDGED


@pytest.fixture
def two_per_batch(monkeypatch):
    monkeypatch.setattr(miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
    monkeypatch.setattr(miner, "_extract_entities_for_metadata", lambda content: "")


def test_a_verdict_on_a_drawer_this_run_wrote_survives_the_failed_write_cleanup(
    tmp_path, two_per_batch
):
    # a first mine whose second batch fails: the first batch's drawers are this run's, deleted by id
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    prepared = _prepared(src, 3, "new")
    rid = miner.make_drawer_id_from_chunk("wing", "general", str(src), 0)
    with pytest.raises(RuntimeError):
        miner._write_prepared(
            prepared, w := TriageBeforeDelete(col, rid, fail_upsert=2), "wing", "agent"
        )
    _verdict_kept(col, rid, w)


def test_a_verdict_on_an_older_drawer_survives_the_failed_write_source_purge(
    tmp_path, two_per_batch, monkeypatch
):
    # a re-mine that fails: the last chunk is in the failing batch, untouched, and goes in the source purge
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    miner._write_prepared(_prepared(src, 3, "old"), col, "wing", "agent")
    rid = _id_of(col, src, 2)
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    _bump(src)
    with pytest.raises(RuntimeError):
        w = TriageBeforeDelete(col, rid, fail_upsert=2)
        miner._write_prepared(_prepared(src, 3, "new"), w, "wing", "agent")
    _verdict_kept(col, rid, w)


def test_a_verdict_written_after_the_rebuilds_snapshot_survives_its_purge(tmp_path, two_per_batch):
    # a changed source re-mined with fewer chunks on a backend that does not carry verdicts in its upsert: the
    # snapshot read says chunk 2 is unjudged; triage judges it before the purge deletes it
    col = get_collection(str(tmp_path / "palace"), create=True)
    assert not getattr(col, "_upsert_carries_judged", False), (
        "this test needs the snapshot-and-purge rebuild"
    )
    src = _source(tmp_path)
    miner._write_prepared(_prepared(src, 3, "old"), col, "wing", "agent")
    rid = _id_of(col, src, 2)
    _bump(src)
    miner._write_prepared(
        _prepared(src, 2, "new"), w := TriageBeforeDelete(col, rid), "wing", "agent"
    )
    _verdict_kept(col, rid, w)


def test_the_rebuild_still_deletes_a_drawer_judged_before_its_snapshot_whose_chunk_is_gone(
    tmp_path, two_per_batch
):
    # control: a verdict the snapshot read on a drawer whose chunk is gone goes, as before
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    miner._write_prepared(_prepared(src, 3, "old"), col, "wing", "agent")
    rid = _id_of(col, src, 2)
    got = col.get(ids=[rid], include=["metadatas"])
    col.update(ids=[rid], metadatas=[{**got["metadatas"][0], **JUDGED}])
    _bump(src)
    miner._write_prepared(_prepared(src, 2, "new"), col, "wing", "agent")
    assert col.get(ids=[rid], include=[])["ids"] == []


def test_delete_where_keys_absent_spares_a_row_holding_any_key(tmp_path):
    col = get_collection(str(tmp_path / "palace"), create=True)
    col.upsert(
        ids=["a", "b", "c"],
        documents=["x", "y", "z"],
        metadatas=[{"wing": "w"}, {"wing": "w", "judged_at": "t"}, {"wing": "w", "judges": "j"}],
    )
    col.delete_where_keys_absent(["a", "b", "c", "gone"], JUDGED_KEYS)
    assert sorted(col.get(ids=["a", "b", "c"], include=[])["ids"]) == ["b", "c"]
    col.delete_where_keys_absent([], JUDGED_KEYS)  # nothing to do is no call


def test_the_default_raises_and_deletes_nothing_when_its_read_does_not_line_up():
    from mempalace.backends.base import BaseCollection

    class ShortRead:
        deleted = None

        def get(self, ids, include):
            return {"ids": ["a", "b"], "metadatas": [{"wing": "w"}]}  # one metadata for two ids

        def delete(self, ids):
            self.deleted = ids

    col = ShortRead()
    with pytest.raises(ValueError, match="does not line up"):
        BaseCollection.delete_where_keys_absent(col, ["a", "b"], JUDGED_KEYS)
    assert col.deleted is None


class ConditionalDeleteFails:
    """The real collection, but its conditional delete fails the way the base default does when its metadata
    read fails: it raises before it deletes anything."""

    def __init__(self, col):
        self._col = col

    def delete_where_keys_absent(self, ids, keys):
        raise RuntimeError("metadata read failed")

    def __getattr__(self, name):
        return getattr(self._col, name)


def test_a_failed_conditional_delete_in_the_rebuild_purge_deletes_nothing(tmp_path, two_per_batch):
    # the purge deletes the judged rows by id and the unjudged ones conditionally; the conditional delete goes
    # first, so when it fails no row of the source is gone yet and the rebuild can be retried whole
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    miner._write_prepared(_prepared(src, 3, "old"), col, "wing", "agent")
    rid = _id_of(col, src, 0)
    got = col.get(ids=[rid], include=["documents", "metadatas"])
    col.update(ids=[rid], metadatas=[{**got["metadatas"][0], **JUDGED}])
    judged = {rid: (got["documents"][0], {**got["metadatas"][0], **JUDGED})}
    key = {"source_key": source_key(str(src))}
    before = sorted(col.get(where=key, include=[])["ids"])
    assert len(before) == 3 and rid in before
    with pytest.raises(RuntimeError, match="metadata read failed"):
        miner._purge_source(ConditionalDeleteFails(col), str(src), judged=judged)
    assert sorted(col.get(where=key, include=[])["ids"]) == before, (
        "a judged drawer was deleted before the conditional delete failed"
    )
