"""The parallel mine's write half cleans up a failed mine as the sequential one does (row 4edd1f72).

``mine(..., workers > 1)`` writes each prepared file through ``_write_prepared``. A file whose upsert
raised on a later batch left the earlier batches stored, with the source's current mtime and no
``chunk_total``, so ``file_already_mined`` took the incomplete file as mined and the next mine skipped
it. ``process_file`` deletes the ids the run created, then the source's other rows by literal
``source_key``, then its closets, and writes ``chunk_total`` on every drawer. Pre-existing (xreview r3
on #815, finding 2; CodeRabbit 5054363021); red first.
"""

from __future__ import annotations

import os

import pytest

from mempalace import miner
from mempalace.palace import file_already_mined, get_collection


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


def _rows_of(col, src):
    return col.get(where={"source_file": str(src)}, include=[])["ids"]


@pytest.fixture
def two_per_batch(monkeypatch):
    monkeypatch.setattr(miner, "DRAWER_UPSERT_BATCH_SIZE", 2)
    monkeypatch.setattr(miner, "_extract_entities_for_metadata", lambda content: "")


def test_a_failed_prepared_write_removes_every_drawer_it_wrote(tmp_path, two_per_batch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    proxy = FailSecondUpsert(col)
    with pytest.raises(RuntimeError, match="second-batch failure"):
        miner._write_prepared(_prepared(src), proxy, "wing", "agent")
    assert proxy.written, "the first batch should have been written"
    left = col.get(ids=proxy.written, include=[])["ids"]
    assert left == [], f"{len(left)} drawer(s) of the failed mine are still stored"


def test_a_file_whose_prepared_write_failed_is_not_seen_as_mined(tmp_path, two_per_batch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    with pytest.raises(RuntimeError):
        miner._write_prepared(_prepared(src), FailSecondUpsert(col), "wing", "agent")
    assert file_already_mined(col, str(src), check_mtime=True) is False
    drawers, _room = miner._write_prepared(_prepared(src), col, "wing", "agent")
    assert drawers == 3
    assert len(_rows_of(col, src)) == 3


def test_a_failed_prepared_re_mine_leaves_no_mixed_rows(tmp_path, two_per_batch):
    """An earlier run's rows go too, as in process_file: old and new are never left mixed."""
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    assert miner._write_prepared(_prepared(src, 3, "old"), col, "wing", "agent")[0] == 3
    _bump(src)
    with pytest.raises(RuntimeError):
        miner._write_prepared(_prepared(src, 3, "new"), FailSecondUpsert(col), "wing", "agent")
    assert _rows_of(col, src) == []
    assert file_already_mined(col, str(src), check_mtime=True) is False


def test_a_failed_prepared_write_never_reaches_another_files_rows(tmp_path, two_per_batch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    other = _source(tmp_path, "other.md")
    assert miner._write_prepared(_prepared(other), col, "wing", "agent")[0] == 3
    src = _source(tmp_path)
    with pytest.raises(RuntimeError):
        miner._write_prepared(_prepared(src), FailSecondUpsert(col), "wing", "agent")
    assert len(_rows_of(col, other)) == 3


def test_every_prepared_drawer_carries_its_chunk_total(tmp_path, two_per_batch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    miner._write_prepared(_prepared(src, 3), col, "wing", "agent")
    metas = col.get(where={"source_file": str(src)}, include=["metadatas"])["metadatas"]
    assert len(metas) == 3
    assert {m.get("chunk_total") for m in metas} == {3}


def test_an_incomplete_prepared_file_is_not_seen_as_mined(tmp_path, two_per_batch):
    """With chunk_total stored, a file missing a drawer is retried even if the cleanup could not run."""
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    miner._write_prepared(_prepared(src, 3), col, "wing", "agent")
    ids = sorted(_rows_of(col, src))
    col.delete(ids=ids[-1:])
    assert file_already_mined(col, str(src), check_mtime=True) is False


class FailSourceRead(FailSecondUpsert):
    """As above, and once the upsert has failed a read by ``where`` (the source purge's) raises too."""

    def get(self, *args, **kw):
        if kw.get("where") is not None and self.calls >= 2:
            raise RuntimeError("simulated source read failure")
        return self._col.get(*args, **kw)


def test_this_runs_drawers_go_by_id_when_the_source_purge_fails(tmp_path, two_per_batch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    proxy = FailSourceRead(col)
    with pytest.raises(RuntimeError, match="second-batch failure"):
        miner._write_prepared(_prepared(src), proxy, "wing", "agent")
    assert proxy.written
    assert col.get(ids=proxy.written, include=[])["ids"] == []


def test_rows_rewritten_in_place_go_by_the_source_purge(tmp_path, two_per_batch, monkeypatch):
    """A backend that rewrites reused ids in place (postgres; see _purge_for_rebuild) deletes nothing before
    the write, so a failed re-mine's rows were there before it and are no id this run created."""
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    assert miner._write_prepared(_prepared(src, 3, "old"), col, "wing", "agent")[0] == 3
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    _bump(src)
    with pytest.raises(RuntimeError):
        miner._write_prepared(_prepared(src, 3, "new"), FailSecondUpsert(col), "wing", "agent")
    assert _rows_of(col, src) == []


# CodeRabbit 5058461646 on #822: a judgment (judged_class/judged_at/judges) lives only on its drawer. On a backend
# that rewrites reused rows in place (postgres: _purge_for_rebuild keeps them), a failed re-mine must not delete a
# judged row, or the flag is gone for good and a drawer triage hid comes back to search after the retry.
JUDGED = {"judged_class": "chatter", "judged_at": "2026-11-16T03:32:00Z", "judges": "test"}
ROOMS = [{"name": "general", "description": "General"}]


def _judge_last(col, src):
    from mempalace.ids import source_key

    got = col.get(where={"source_key": source_key(str(src))}, include=["metadatas"])
    # the last chunk, by its own index (CodeRabbit 5058812941 on #822): with two per batch it is in the failing
    # batch and never rewritten, so every run tests the untouched row (ids are hashes, so a sort picked by chance)
    at = max(range(len(got["ids"])), key=lambda i: got["metadatas"][i]["chunk_index"])
    rid = got["ids"][at]
    col.update(ids=[rid], metadatas=[{**got["metadatas"][at], **JUDGED}])
    return rid


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_failed_in_place_re_mine_keeps_every_judged_drawer(
    tmp_path, two_per_batch, monkeypatch, path
):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)

    def write(c, tag):
        if path == "prepared":
            return miner._write_prepared(_prepared(src, 3, tag), c, "wing", "agent")
        chunks = _prepared(src, 3, tag).chunks
        monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: chunks)
        return miner.process_file(src, tmp_path, c, "wing", ROOMS, "agent", False)

    write(col, "old")
    rid = _judge_last(col, src)
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    _bump(src)
    with pytest.raises(RuntimeError):
        write(FailSecondUpsert(col), "new")
    got = col.get(ids=[rid], include=["metadatas"])
    assert got["ids"] == [rid], "the failed re-mine deleted a judged drawer"
    assert {k: got["metadatas"][0].get(k) for k in JUDGED} == JUDGED
    assert file_already_mined(col, str(src), check_mtime=True) is False


# CodeRabbit 5058461651 on #822 (pre-existing): a closet's source_file is redacted at the write boundary like a
# drawer's, and it keeps its source_key; a purge by the literal path reached none of a PIN-named file's closets.
def test_a_redacted_paths_closets_are_purged(tmp_path, two_per_batch, monkeypatch):
    from mempalace.palace import get_closets_collection, purge_file_closets

    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    closets = get_closets_collection(palace)
    src = _source(tmp_path, "PIN 1234 notes.md")
    other = _source(tmp_path, "other.md")
    for s in (src, other):
        miner._write_prepared(_prepared(s), col, "wing", "agent", closets_col=closets)
    stored = {m.get("source_file") for m in closets.get(include=["metadatas"])["metadatas"]}
    assert str(src) not in stored, (
        "precondition: the closet's path is rewritten at the write boundary"
    )
    purge_file_closets(closets, str(src))
    left = {m.get("source_file") for m in closets.get(include=["metadatas"])["metadatas"]}
    assert left == {str(other)}, f"closets left after the purge: {len(left)} source(s)"


# Oracle round 1 on #822 (morpheus-raven, comment 8084268764, low 1): no failed prepared write passed closets_col,
# so dropping the closet purge from _purge_failed_write went red nowhere (Sen 20:2x: in-PR, red with it dropped).
@pytest.mark.parametrize(
    "name", ["notes.md", "PIN 1234 notes.md"], ids=["plain-path", "redacted-path"]
)
def test_a_failed_prepared_re_mine_purges_the_files_closets(tmp_path, two_per_batch, name):
    """A failed re-mine purges the file's closets with its drawers (the retry rebuilds them), as process_file does;
    another file's closets stay."""
    from mempalace.palace import get_closets_collection

    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    closets = get_closets_collection(palace)
    src = _source(tmp_path, name)
    other = _source(tmp_path, "other.md")
    for s in (src, other):
        miner._write_prepared(_prepared(s), col, "wing", "agent", closets_col=closets)
    before = closets.get(include=["metadatas"])["metadatas"]
    assert len({m.get("source_file") for m in before}) == 2, "precondition: both files have closets"
    _bump(src)
    with pytest.raises(RuntimeError):
        miner._write_prepared(
            _prepared(src, 3, "new"), FailSecondUpsert(col), "wing", "agent", closets_col=closets
        )
    left = {m.get("source_file") for m in closets.get(include=["metadatas"])["metadatas"]}
    assert left == {str(other)}, f"closets left after the failed re-mine: {len(left)} source(s)"


# CodeRabbit 5058812931 on #822 (Oracle round 1 low 3, row 550b28ca): a judged row the failed batch never rewrote
# stays, and a legacy one has no chunk_total, so file_already_mined (palace/mined.py) trusted it and took the
# incomplete file as mined. Here the freshness check misses (a transient read error; a --force re-mine) and the
# mtime is unchanged. The cleanup sets chunk_total on each row it keeps, judgment untouched, so the retry runs.
@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_kept_judged_legacy_row_leaves_the_file_eligible_for_retry(
    tmp_path, two_per_batch, monkeypatch, path
):
    from mempalace.ids import source_key

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)

    def write(c, tag):
        if path == "prepared":
            return miner._write_prepared(_prepared(src, 3, tag), c, "wing", "agent")
        chunks = _prepared(src, 3, tag).chunks
        monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: chunks)
        return miner.process_file(src, tmp_path, c, "wing", ROOMS, "agent", False)

    write(col, "old")
    # legacy rows: written before chunk_total existed
    got = col.get(where={"source_key": source_key(str(src))}, include=["metadatas", "documents"])
    legacy = [{k: v for k, v in m.items() if k != "chunk_total"} for m in got["metadatas"]]
    col.delete(ids=got["ids"])  # an upsert merges metadata on chroma, so the key would stay
    col.add(ids=got["ids"], documents=got["documents"], metadatas=legacy)
    metas = col.get(ids=got["ids"], include=["metadatas"])["metadatas"]
    assert len(metas) == 3 and all("chunk_total" not in m for m in metas), (
        "precondition: legacy rows"
    )
    rid = _judge_last(col, src)
    assert file_already_mined(col, str(src), check_mtime=True) is True, "precondition: complete"
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **kw: False)
    with pytest.raises(RuntimeError):
        write(FailSecondUpsert(col), "new")
    kept = col.get(ids=[rid], include=["metadatas"])
    assert kept["ids"] == [rid], "the failed re-mine deleted a judged drawer"
    assert {k: kept["metadatas"][0].get(k) for k in JUDGED} == JUDGED
    assert file_already_mined(col, str(src), check_mtime=True) is False, (
        "a kept judged row with no chunk_total made the incomplete file look mined"
    )


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_kept_stamped_judged_row_keeps_its_own_chunk_total(
    tmp_path, two_per_batch, monkeypatch, path
):
    """Spec rule 5 (docs/superpowers/specs/2026-12-25-closet-ownership-design.md; CodeRabbit 6513018820 on #822):
    a kept judged row that already has a chunk_total keeps it. That total belongs to the revision that wrote the
    row; the failed run's count (a shorter revision here) would certify a different revision."""
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)

    def write(c, n, tag):
        if path == "prepared":
            return miner._write_prepared(_prepared(src, n, tag), c, "wing", "agent")
        chunks = _prepared(src, n, tag).chunks
        monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: chunks)
        return miner.process_file(src, tmp_path, c, "wing", ROOMS, "agent", False)

    write(col, 5, "old")
    rid = _judge_last(col, src)
    assert col.get(ids=[rid], include=["metadatas"])["metadatas"][0]["chunk_total"] == 5, (
        "precondition"
    )
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **kw: False)
    with pytest.raises(RuntimeError):
        write(FailSecondUpsert(col), 3, "shorter")
    kept = col.get(ids=[rid], include=["metadatas"])
    assert kept["ids"] == [rid], "the failed re-mine deleted a judged drawer"
    assert kept["metadatas"][0]["chunk_total"] == 5, (
        "the failed revision's count replaced the row's own total"
    )


class FailFirstUpsert:
    """The real collection, with its first upsert raising: nothing of this run is written."""

    def __init__(self, col):
        self._col = col

    def upsert(self, **kw):
        raise RuntimeError("simulated first-batch failure")

    def __getattr__(self, name):
        return getattr(self._col, name)


def _writer(path, src, tmp_path, monkeypatch, clo=None):
    def write(c, n, tag):
        if path == "prepared":
            return miner._write_prepared(
                _prepared(src, n, tag), c, "wing", "agent", closets_col=clo
            )
        chunks = _prepared(src, n, tag).chunks
        monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: chunks)
        return miner.process_file(src, tmp_path, c, "wing", ROOMS, "agent", False, closets_col=clo)

    return write


@pytest.mark.parametrize("old_n", [1, 3])
@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_failed_re_mine_whose_count_matches_the_kept_rows_leaves_the_file_eligible(
    tmp_path, two_per_batch, monkeypatch, path, old_n
):
    """Spec rule 5 (CodeRabbit 6513304984 on #822, finding 2): a kept judged legacy row stamped with the failed
    run's count read as mined whenever the rows kept were as many as that count (a one-chunk re-mine)."""
    from mempalace.ids import source_key

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, old_n, "old")
    got = col.get(where={"source_key": source_key(str(src))}, include=["metadatas", "documents"])
    legacy = [{k: v for k, v in m.items() if k != "chunk_total"} for m in got["metadatas"]]
    col.delete(ids=got["ids"])  # an upsert merges metadata on chroma, so the key would stay
    col.add(ids=got["ids"], documents=got["documents"], metadatas=legacy)
    rid = _judge_last(col, src)
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **kw: False)
    with pytest.raises(RuntimeError):
        write(FailFirstUpsert(col), 1, "new")
    monkeypatch.undo()
    kept = col.get(ids=[rid], include=["metadatas"])
    assert kept["ids"] == [rid], "the failed re-mine deleted a judged drawer"
    assert {k: kept["metadatas"][0].get(k) for k in JUDGED} == JUDGED
    assert file_already_mined(col, str(src), check_mtime=True) is False, (
        "the failed re-mine left the file looking mined"
    )


@pytest.mark.parametrize("fail", ["collision"])
@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_failure_before_any_write_deletes_nothing(
    tmp_path, two_per_batch, monkeypatch, path, fail
):
    """Spec rule 6 (CodeRabbit 6513304984 on #822, finding 3): a read before the first upsert (the collision check)
    raised and the cleanup ran anyway, deleting the file's existing rows when nothing was written. On the prepared
    path main ran no cleanup at all. The new-id read no longer fails the write (case 14)."""
    from mempalace.ids import source_key

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, 3, "old")

    def rows():
        return sorted(col.get(where={"source_key": source_key(str(src))}, include=[])["ids"])

    before = rows()
    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **kw: False)
    assert fail == "collision"

    def boom(*a, **kw):
        raise RuntimeError("simulated collision-check failure")

    monkeypatch.setattr(miner, "assert_no_collisions", boom)
    target = col
    with pytest.raises(RuntimeError):
        write(target, 3, "new")
    monkeypatch.undo()
    assert len(before) == 3 and rows() == before, "a failure before any write deleted existing rows"


def _closets_of(clo, path):
    return [m for m in clo.get(include=["metadatas"])["metadatas"] if m.get("source_file") == path]


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_failing_new_id_read_does_not_cost_the_verdict(
    tmp_path, two_per_batch, monkeypatch, path
):
    """Spec rule 6 (CodeRabbit 6513688413 on #822, major): on a delete-and-reinsert rebuild the verdict lives only
    in the in-memory snapshot between the purge and the first upsert. A failing new-id read there raised and lost
    it; main's prepared write had no such read. The write goes on, every id of the batch counted as this run's."""
    from mempalace.ids import source_key

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch)
    write(col, 3, "old")
    _judge_last(col, src)

    class FailIdRead:
        def get(self, *a, **kw):
            if "ids" in kw and kw.get("include") == []:
                raise RuntimeError("simulated new-id read failure")
            return col.get(*a, **kw)

        def __getattr__(self, name):
            return getattr(col, name)

    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **kw: False)
    write(FailIdRead(), 3, "old")
    monkeypatch.undo()
    metas = col.get(where={"source_key": source_key(str(src))}, include=["metadatas"])["metadatas"]
    assert [m for m in metas if m.get("judged_class")], "the verdict is gone"
    assert file_already_mined(col, str(src), check_mtime=True) is True


class FailClosetReads:
    def __init__(self, clo):
        self._clo = clo

    def get(self, *a, **kw):
        raise RuntimeError("simulated closet read failure")

    def __getattr__(self, name):
        return getattr(self._clo, name)


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_failure_cleanup_spares_the_closets_of_the_file_it_is_named_for(
    tmp_path, two_per_batch, monkeypatch, path
):
    """Spec rule 1 (CodeRabbit 6513688413 on #822, minor; Oracle redesign round 2 low): a file literally named as
    another file's redacted stored path, whose cleanup's closet read fails. The delete by the path fell back onto
    the other file's regex closets; main's prepared write ran no cleanup. A placeholder path has no fallback."""
    from mempalace.palace import get_closets_collection, upsert_closet_lines

    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    clo = get_closets_collection(palace)
    other = str(tmp_path / (("x" * 160) + " PIN 5678 story.md"))
    upsert_closet_lines(
        clo,
        "closet_wing_general_other",
        ["other topic|;|\u2192d0"],
        {"source_file": other, "wing": "wing", "room": "general", "generated_by": "regex"},
    )
    (stored,) = {m["source_file"] for m in clo.get(include=["metadatas"])["metadatas"]}
    assert stored != other, "precondition: the other file is stored under a redacted form"
    src = _source(tmp_path, os.path.basename(stored))
    assert str(src) == stored, "precondition: this file is literally named so"
    write = _writer(path, src, tmp_path, monkeypatch, clo=FailClosetReads(clo))
    monkeypatch.setattr(miner, "file_already_mined", lambda *a, **kw: False)
    with pytest.raises(RuntimeError):
        write(FailFirstUpsert(col), 3, "new")
    monkeypatch.undo()
    assert _closets_of(clo, stored), "the failure cleanup deleted another file's closets"


@pytest.mark.parametrize("path", ["prepared", "process_file"])
def test_a_file_a_failed_write_leaves_looking_mined_keeps_its_closets(
    tmp_path, two_per_batch, monkeypatch, path
):
    """Spec rule 7 (CodeRabbit 6513688413 on #822, minor): in place (postgres reuses rows), a freshness read missed a
    current stamped judged one-chunk drawer and its replacement upsert failed, changing nothing. The cleanup kept the
    drawer and its total, as it must, and purged the closets; once reads recover the drawer alone reads as mined, so
    no retry rebuilds them. Main kept them. A file the cleanup leaves looking mined keeps its closets."""
    from mempalace.palace import get_closets_collection

    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    clo = get_closets_collection(palace)
    src = _source(tmp_path)
    write = _writer(path, src, tmp_path, monkeypatch, clo=clo)
    write(col, 1, "old")
    _judge_last(col, src)
    assert _closets_of(clo, str(src)), "precondition: closets"
    assert file_already_mined(col, str(src), check_mtime=True), "precondition: mined"
    real = miner.file_already_mined
    tried: list = []

    class FailFirstUpsertNoted(FailFirstUpsert):
        def upsert(self, **kw):
            tried.append(1)
            super().upsert(**kw)

    monkeypatch.setattr(miner, "_purge_for_rebuild", lambda *a, **kw: {})
    monkeypatch.setattr(
        miner, "file_already_mined", lambda *a, **kw: real(*a, **kw) if tried else False
    )
    with pytest.raises(RuntimeError):
        write(FailFirstUpsertNoted(col), 1, "old")
    monkeypatch.undo()
    assert file_already_mined(col, str(src), check_mtime=True), "precondition: still mined"
    assert _closets_of(clo, str(src)), "the file looks mined but its closets are gone"
