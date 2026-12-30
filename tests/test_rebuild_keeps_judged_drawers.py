"""A failed rebuild on a backend without in-place carry keeps the judged drawer, not only its snapshot (Flow 57ff65be).

On chroma (no ``_upsert_carries_judged``) ``_purge_for_rebuild`` read the source's judged rows into memory and
then deleted every drawer of the source; the verdict came back only when the upsert rewrote that drawer's id.
A write that raised before that batch lost the verdict for good: the failed-write cleanup spares judged rows,
but there was none left to spare, and the retry's snapshot found nothing to carry. CodeRabbit 6512372623 on
#822 (architecture, major) named the retry chain: a first failure whose early batch restored the verdict, then
a retry that fails before it. Pre-existing on main; red first.
"""

from __future__ import annotations

import os

import pytest

from mempalace import miner
from mempalace.palace import get_collection

JUDGED = {"judged_class": "chatter", "judged_at": "2026-11-16T03:32:00Z", "judges": "test"}
ROOMS = [{"name": "general", "description": "General"}]


class FailUpsert:
    """The real collection, with upsert number ``n`` (1-based) raising."""

    def __init__(self, col, n):
        self._col = col
        self._n = n
        self.calls = 0

    def upsert(self, **kw):
        self.calls += 1
        if self.calls == self._n:
            raise RuntimeError(f"simulated failure of upsert {self._n}")
        return self._col.upsert(**kw)

    def __getattr__(self, name):
        return getattr(self._col, name)


@pytest.fixture
def two_per_batch(monkeypatch):
    monkeypatch.setattr(miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
    monkeypatch.setattr(miner, "_extract_entities_for_metadata", lambda content: "")


def _source(tmp_path):
    src = tmp_path / "notes.md"
    src.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    return src


def _bump(src):
    st = os.stat(src)
    os.utime(src, (st.st_atime, st.st_mtime + 10))


def _writer(path, src, tmp_path, monkeypatch):
    def write(c, tag, n=3, line_start=None):
        _bump(src)
        chunks = [{"content": f"{tag} chunk {i} " * 30, "chunk_index": i} for i in range(n)]
        if line_start is not None:
            for i, chunk in enumerate(chunks):
                chunk["line_start"] = line_start + i
        if path == "prepared":
            prepared = miner._PreparedFile(
                src, src.read_text(encoding="utf-8"), "general", chunks, os.path.getmtime(src), None
            )
            return miner._write_prepared(prepared, c, "wing", "agent")
        monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: chunks)
        return miner.process_file(src, tmp_path, c, "wing", ROOMS, "agent", False)

    return write


def _judge_chunk(col, src, index):
    """Judge the drawer of chunk ``index``, found by its own ``chunk_index`` (ids are hashes)."""
    from mempalace.ids import source_key

    got = col.get(where={"source_key": source_key(str(src))}, include=["metadatas"])
    at = [i for i, m in enumerate(got["metadatas"]) if m["chunk_index"] == index]
    assert len(at) == 1, f"precondition: one drawer for chunk {index}"
    rid = got["ids"][at[0]]
    col.update(ids=[rid], metadatas=[{**got["metadatas"][at[0]], **JUDGED}])
    return rid


def _verdict(col, rid):
    got = col.get(ids=[rid], include=["metadatas"])
    if got["ids"] != [rid]:
        return None
    return {k: got["metadatas"][0].get(k) for k in JUDGED}


def _palace(tmp_path):
    col = get_collection(str(tmp_path / "palace"), create=True)
    assert not getattr(col, "_upsert_carries_judged", False), (
        "precondition: a backend without in-place carry (the purge deletes before the insert)"
    )
    return col


@pytest.mark.parametrize("fail_at", [1, 2], ids=["first-batch", "second-batch"])
@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_rebuild_that_fails_before_the_judged_batch_keeps_its_verdict(
    tmp_path, two_per_batch, monkeypatch, path, fail_at
):
    """Chunk 2 is judged; with two per batch it is in the second batch, so either failure comes first."""
    col = _palace(tmp_path)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, "old")
    rid = _judge_chunk(col, src, 2)
    with pytest.raises(RuntimeError, match="simulated failure"):
        write(FailUpsert(col, fail_at), "new")
    assert _verdict(col, rid) == JUDGED, "the failed rebuild lost the judged drawer's verdict"
    # and the retry that succeeds carries it onto the fresh chunk
    write(col, "new")
    assert _verdict(col, rid) == JUDGED, "the retry did not carry the verdict"


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_retry_that_fails_before_the_restoring_batch_keeps_the_verdict(
    tmp_path, two_per_batch, monkeypatch, path
):
    """CodeRabbit 6512372623's chain: chunk 0 is judged; the first rebuild's first batch restores its verdict and
    the second batch fails, so the cleanup keeps it; the retry then fails on its first batch."""
    col = _palace(tmp_path)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, "old")
    rid = _judge_chunk(col, src, 0)
    with pytest.raises(RuntimeError, match="simulated failure"):
        write(FailUpsert(col, 2), "new")
    assert _verdict(col, rid) == JUDGED, "precondition: the first failure kept the restored verdict"
    with pytest.raises(RuntimeError, match="simulated failure"):
        write(FailUpsert(col, 1), "new")
    assert _verdict(col, rid) == JUDGED, "the failed retry lost the judged drawer's verdict"
    write(col, "new")
    assert _verdict(col, rid) == JUDGED, "the successful mine did not carry the verdict"


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_judged_drawer_whose_chunk_is_gone_still_goes(tmp_path, two_per_batch, monkeypatch, path):
    """Only a judged drawer the fresh chunks reuse is kept: a chunk that is gone keeps nothing (#639), and a
    shorter revision leaves no stale judged row behind."""
    col = _palace(tmp_path)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, "old", 3)
    rid = _judge_chunk(col, src, 2)
    write(col, "shorter", 2)
    assert col.get(ids=[rid], include=[])["ids"] == [], (
        "a judged drawer of a chunk that is gone stayed"
    )


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_the_rebuilt_judged_drawer_holds_no_key_of_the_old_row(
    tmp_path, two_per_batch, monkeypatch, path
):
    """The kept drawer is replaced, not merged into (an upsert merges metadata on chroma): a key only the old
    revision had (here line_start) is gone, and the fresh text is stored, verdict carried."""
    col = _palace(tmp_path)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, "old")
    rid = _judge_chunk(col, src, 2)
    meta = col.get(ids=[rid], include=["metadatas"])["metadatas"][0]
    col.update(ids=[rid], metadatas=[{**meta, "line_start": 7}])
    write(col, "new")
    got = col.get(ids=[rid], include=["metadatas", "documents"])
    assert got["documents"][0].startswith("new chunk 2"), "the fresh text was not stored"
    assert {k: got["metadatas"][0].get(k) for k in JUDGED} == JUDGED
    assert "line_start" not in got["metadatas"][0], "a key of the old row survived the rebuild"


class WritesThenRaises:
    """The real collection, with upsert number ``n`` writing its whole batch and then raising: a backend or wrapper
    that is not atomic per call (nebula on #858, mutant E5)."""

    def __init__(self, col, n):
        self._col = col
        self._n = n
        self.calls = 0

    def upsert(self, **kw):
        self.calls += 1
        self._col.upsert(**kw)
        if self.calls == self._n:
            raise RuntimeError(f"simulated failure after upsert {self._n} wrote")

    def __getattr__(self, name):
        return getattr(self._col, name)


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_put_back_after_a_batch_that_wrote_restores_the_old_row_whole(
    tmp_path, two_per_batch, monkeypatch, path
):
    """nebula on #858 (E5): the failed batch did write the fresh row (a line_start the old revision had none of);
    the put-back deletes it before restoring, so the restored row is the old one whole, verdict kept, and no key of
    the fresh revision survives chroma's merging upsert."""
    col = _palace(tmp_path)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, "old")
    rid = _judge_chunk(col, src, 2)
    assert "line_start" not in col.get(ids=[rid], include=["metadatas"])["metadatas"][0], (
        "precondition"
    )
    with pytest.raises(RuntimeError, match="simulated failure"):
        write(WritesThenRaises(col, 2), "new", line_start=100)
    got = col.get(ids=[rid], include=["metadatas", "documents"])
    assert got["ids"] == [rid], "the put-back lost the judged drawer"
    assert got["documents"][0].startswith("old chunk 2"), (
        "the put-back did not restore the old text"
    )
    assert {k: got["metadatas"][0].get(k) for k in JUDGED} == JUDGED
    assert "line_start" not in got["metadatas"][0], (
        "a key of the failed fresh row survived the put-back"
    )


_SOURCE_LOCK_PROBE = """
import fcntl, sys
with open(sys.argv[1], "a+b") as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("acquired")
    except BlockingIOError:
        print("refused")
"""


@pytest.mark.skipif(
    os.name == "nt", reason="the probe uses fcntl.flock, as mine_lock does on POSIX"
)
@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_the_rebuild_purge_runs_under_the_sources_mine_lock(
    tmp_path, two_per_batch, monkeypatch, path
):
    """nebula nit 1 on #858: with drawers spared the purge deletes by the ids it read, so a row another writer added
    between that read and the delete would stay. What covers it is the per-source mine_lock both write paths hold
    around the purge and the write: no other miner of the source can add a row in that window. Pinned from another
    process, as such a writer would be."""
    import subprocess
    import sys

    from mempalace import palace

    col = _palace(tmp_path)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, "old")
    _judge_chunk(col, src, 2)
    lock_path = palace._mine_lock_path(str(src))
    real = miner._purge_for_rebuild
    probes = []

    def probing(*a, **kw):
        out = subprocess.run(
            [sys.executable, "-c", _SOURCE_LOCK_PROBE, lock_path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        probes.append(out.stdout.strip() or out.stderr[-500:])
        return real(*a, **kw)

    monkeypatch.setattr(miner, "_purge_for_rebuild", probing)
    write(col, "new")
    assert probes == ["refused"], (
        f"another process took the source's lock during the purge: {probes}"
    )
