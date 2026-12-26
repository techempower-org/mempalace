"""Path operations on a source file whose stored path the write boundary rewrote (row c06dd30a).

The write boundary redacts metadata, ``source_file`` included; a path such as ``.../PIN 1234 notes.md``
is stored with the PIN replaced. Every operation that then selected by the path as the miner knows it
missed those rows: the failed-mine compensation left an incomplete file searchable, a re-mine did not
see the file as mined, and a purge by path deleted nothing. Pre-existing (CodeRabbit on #812, review
6502978925); red first.

The model (Sen 02:41, after xreview r2 on #815): every drawer stores ``source_key``, the sha256 of the path as
the miner knew it, which the write boundary keeps verbatim; every rebuild, purge and failure delete and the mined
check go by literal ``source_key`` equality. A row without one (written before it existed) is found by its literal
``source_file`` only, as main does. A legacy row stored under a redacted form with no key could be any file's
whose path redacts the same: it is counted and reported, never deleted by guess.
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


def _far_dir(tmp_path):
    """A directory 180 letters deep under ``tmp_path``. A PIN word takes every digit group within 160 characters of
    content on each side of it (#812), and pytest's own path holds digits ("pytest-1036", "..._0"): here they are out
    of its reach, so a file named as another's stored form stores as itself. Each test asserts that precondition."""
    d = tmp_path / ("garden" * 30)
    d.mkdir()
    return d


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
    calls = []

    def cleanup_unavailable(collection, source_file):
        calls.append(source_file)
        raise RuntimeError("source cleanup unavailable")

    # the failed write's source step (it spares judged rows, Sen 19:1x on #822)
    monkeypatch.setattr(miner, "_purge_unjudged_source", cleanup_unavailable)

    class FailFirstUpsert(CarriesJudged):
        def upsert(self, *, documents, ids, metadatas):
            raise RuntimeError("simulated first-batch failure, nothing written")

    with pytest.raises(RuntimeError, match="first-batch failure"):
        miner.process_file(src, tmp_path, FailFirstUpsert(col), "wing", ROOMS, "agent", False)
    assert len(calls) == 1, "the source cleanup did not run after the compensation"
    assert sorted(col.get(include=[])["ids"]) == before, (
        "the compensation deleted a row stored before its batch"
    )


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


def _key(path) -> str:
    import hashlib

    return hashlib.sha256(str(path).encode("utf-8")).hexdigest()


# Sen 02:41 (model A): every drawer carries the key of the path the miner knew, and the write boundary keeps it
def test_every_drawer_stores_the_key_of_its_path(tmp_path, monkeypatch):
    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    plain = tmp_path / "notes.md"
    plain.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 2)
    for f in (src, plain):
        miner.process_file(f, tmp_path, col, "wing", ROOMS, "agent", False)
    got = col.get(include=["metadatas"])
    keys = {m["source_key"] for m in got["metadatas"]}
    assert keys == {_key(src), _key(plain)}


def test_the_write_boundary_keys_a_row_from_the_path_it_is_given(tmp_path):
    """The key is the boundary's, from source_file before redaction: a caller's own value is replaced."""
    col = get_collection(str(tmp_path / "palace"), create=True)
    p = "/x/PIN 1234 notes.md"
    col.upsert(
        documents=["a garden note"],
        ids=["d1"],
        metadatas=[{"source_file": p, "wing": "w", "room": "r", "source_key": "0" * 64}],
    )
    assert col.get(ids=["d1"], include=["metadatas"])["metadatas"][0]["source_key"] == _key(p)


def test_redaction_keeps_a_source_key_and_only_a_source_key():
    from mempalace.redact import redact_metadatas

    k = _key("/x/PIN 1234 notes.md")
    assert redact_metadatas([{"source_key": k}])[0]["source_key"] == k
    assert redact_metadatas([{"note": k}])[0]["note"] != k
    assert redact_metadatas([{"source_key": "PIN 1234"}])[0]["source_key"] != "PIN 1234"


# xreview r2 on #815 (finding 2): a real file named as another's redacted form ("PIN [redacted code] notes.md") is a
# different source: neither one's rebuild deletes the other's rows, and neither is mined by the other's
@pytest.mark.parametrize("judged", [False, True])
def test_a_file_named_as_anothers_stored_form_is_another_source(tmp_path, monkeypatch, judged):
    import os

    from mempalace.palace import file_already_mined
    from mempalace.redact import stored_identity

    col = get_collection(str(tmp_path / "palace"), create=True)
    a = _source(_far_dir(tmp_path))
    b = a.parent / os.path.basename(stored_identity("source_file", str(a)))
    assert b != a and stored_identity("source_file", str(b)) == str(b)
    b.write_text("Other notes.\n" * 40, encoding="utf-8")
    st = os.stat(a)
    os.utime(b, (st.st_atime, st.st_mtime))
    _chunks(monkeypatch, 2)
    target = CarriesJudged(col) if judged else col
    miner.process_file(a, tmp_path, target, "wing", ROOMS, "agent", False)
    a_ids = sorted(col.get(include=[])["ids"])
    assert file_already_mined(col, str(b), check_mtime=True) is False
    miner.process_file(b, tmp_path, target, "wing", ROOMS, "agent", False)
    assert sorted(col.get(ids=a_ids, include=[])["ids"]) == a_ids, "B's rebuild deleted A's rows"
    b_ids = sorted(set(col.get(include=[])["ids"]) - set(a_ids))
    os.utime(a, (st.st_atime + 60, st.st_mtime + 60))
    miner.process_file(a, tmp_path, target, "wing", ROOMS, "agent", False)
    assert sorted(col.get(ids=b_ids, include=[])["ids"]) == b_ids, "A's rebuild deleted B's rows"
    assert col.count() == 4


# xreview r2 on #815 (finding 3): a redacted wing makes the id un-rebuildable from metadata; the key does not care
@pytest.mark.parametrize("judged", [False, True])
def test_a_shrunk_file_in_a_redacted_wing_loses_its_tail(tmp_path, monkeypatch, judged):
    import os

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    miner.process_file(src, tmp_path, col, "PIN 2468", ROOMS, "agent", False)
    assert col.count() == 3
    assert {m["wing"] for m in col.get(include=["metadatas"])["metadatas"]} != {"PIN 2468"}
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    _chunks(monkeypatch, 2)
    target = CarriesJudged(col) if judged else col
    miner.process_file(src, tmp_path, target, "PIN 2468", ROOMS, "agent", False)
    assert col.count() == 2, "the obsolete chunk is still stored"


# xreview r2 on #815 (finding 4): a row of the source without chunk_index still goes with its source
@pytest.mark.parametrize("judged", [False, True])
def test_a_row_without_chunk_index_goes_with_its_source(tmp_path, monkeypatch, judged):
    import os

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 2)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    col.upsert(
        documents=["an old summary of the garden notes"],
        ids=["legacy-summary"],
        metadatas=[{"source_file": str(src), "wing": "wing", "room": "general"}],
    )
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    target = CarriesJudged(col) if judged else col
    miner.process_file(src, tmp_path, target, "wing", ROOMS, "agent", False)
    assert col.get(ids=["legacy-summary"], include=[])["ids"] == []
    assert col.count() == 2


# Sen 02:41: a legacy row under a redacted form with no key could be any file's; it is counted and reported, and
# never deleted by guess. Rows written before source_key are simulated by writing with the keying turned off
@pytest.mark.parametrize("judged", [False, True])
def test_legacy_rows_under_a_redacted_form_are_counted_never_deleted(
    tmp_path, monkeypatch, judged, caplog
):
    import logging
    import os

    from mempalace.backends import base

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    # scoped: undo() would also drop conftest's autouse stubs (CodeRabbit 5055533814)
    with monkeypatch.context() as legacy_write:
        legacy_write.setattr(base, "_with_source_keys", lambda metadatas, *a, **k: metadatas)
        miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    legacy = sorted(col.get(include=[])["ids"])
    assert len(legacy) == 3
    assert not any("source_key" in m for m in col.get(include=["metadatas"])["metadatas"])
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    _chunks(monkeypatch, 2)
    target = CarriesJudged(col) if judged else col
    with caplog.at_level(logging.WARNING):
        miner.process_file(src, tmp_path, target, "wing", ROOMS, "agent", False)
    assert sorted(col.get(ids=legacy, include=[])["ids"]) == legacy, (
        "a legacy row was deleted by guess"
    )
    reports = [r.getMessage() for r in caplog.records if "legacy row(s)" in r.getMessage()]
    assert any("3 legacy row(s)" in m for m in reports), [r.getMessage() for r in caplog.records]
    # the report names the key's prefix, never the path (main's room-taxonomy warning logs the path on its own)
    assert not any(str(src) in m or src.name in m for m in reports), "the report names the path"


@pytest.mark.parametrize("judged", [False, True])
def test_keyless_rows_under_the_literal_path_go_on_a_re_mine_as_main(tmp_path, monkeypatch, judged):
    """Rows written before source keys, under a path the boundary leaves as it is: their file is known from the
    literal path, so a re-mine replaces them as main does (Sen 02:41: rows without a key, literal source_file)."""
    import os

    from mempalace.backends import base

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = tmp_path / "garden notes.md"
    src.write_text("Notes on the garden.\n" * 40, encoding="utf-8")
    _chunks(monkeypatch, 3)
    # scoped: undo() would also drop conftest's autouse stubs (CodeRabbit 5055533814)
    with monkeypatch.context() as legacy_write:
        legacy_write.setattr(base, "_with_source_keys", lambda metadatas, *a, **k: metadatas)
        miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    old = col.get(include=["metadatas"])
    assert len(old["ids"]) == 3 and not any("source_key" in m for m in old["metadatas"])
    assert {m["source_file"] for m in old["metadatas"]} == {str(src)}, (
        "precondition: the path is stored as it is"
    )
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    _chunks(monkeypatch, 2)
    miner.process_file(
        src, tmp_path, CarriesJudged(col) if judged else col, "wing", ROOMS, "agent", False
    )
    now = col.get(include=["metadatas"])
    assert len(now["ids"]) == 2, "a keyless row of this file outlived its re-mine"
    assert all(m.get("source_key") for m in now["metadatas"])


# xreview r3 on #815 (finding 1): a row's owner is the key the store holds for it. A metadata round-trip (an update
# or upsert of rows read back, as rename_wing does) carries the stored, redacted path, and a caller's own key is no
# proof either: neither may move the row to another file.
@pytest.mark.parametrize("how", ["update", "upsert", "rename_wing", "forged_key"])
def test_a_metadata_round_trip_keeps_the_rows_owner(tmp_path, monkeypatch, how):
    col = get_collection(str(tmp_path / "palace"), create=True)
    a = _source(tmp_path)
    _chunks(monkeypatch, 2)
    miner.process_file(a, tmp_path, col, "wing", ROOMS, "agent", False)
    got = col.get(include=["metadatas", "documents"])
    assert len(got["ids"]) == 2 and all(m["source_key"] == _key(str(a)) for m in got["metadatas"])
    assert all(m["source_file"] != str(a) for m in got["metadatas"]), (
        "precondition: the path is stored rewritten"
    )
    metas = [dict(m) for m in got["metadatas"]]
    if how == "update":
        col.update(ids=got["ids"], metadatas=[{**m, "wing": "wing2"} for m in metas])
    elif how == "upsert":
        col.upsert(ids=got["ids"], documents=got["documents"], metadatas=metas)
    elif how == "rename_wing":
        col.rename_wing(from_wing="wing", to_wing="wing2")
    else:
        col.update(
            ids=got["ids"],
            metadatas=[{**m, "source_key": _key("/elsewhere/other.md")} for m in metas],
        )
    after = col.get(ids=got["ids"], include=["metadatas"])["metadatas"]
    assert [m["source_key"] for m in after] == [_key(str(a))] * 2, (
        f"{how} moved the rows to another owner"
    )


class _NestingStore:
    """A store whose upsert, while it runs, makes one unrelated write through the same boundary."""

    def __init__(self, nested=None):
        self.rows = {}
        self.nested = nested

    def get(self, ids=None, include=None, **_kw):
        found = [i for i in (ids or []) if i in self.rows]
        return {"ids": found, "metadatas": [self.rows[i] for i in found]}

    def _put(self, ids, metadatas):
        for i, m in zip(ids, metadatas or [{}] * len(ids)):
            self.rows[i] = m

    def upsert(self, *, documents, ids, metadatas=None):
        self._put(ids, metadatas)
        if self.nested:
            nested_id, nested_meta = self.nested
            self.nested = None
            self.add(documents=["another note"], ids=[nested_id], metadatas=[nested_meta])

    def add(self, *, documents, ids, metadatas=None):
        self._put(ids, metadatas)


# xreview r3 on #815 (finding 4): the boundary inside an outer write keeps the outer one's key only for the rows the
# outer one keyed; an unrelated write made meanwhile is keyed from its own path, whatever key it carries
def test_an_unrelated_write_inside_an_outer_write_is_keyed_from_its_own_path():
    from mempalace.backends.base import _redacting_write

    class Store(_NestingStore):
        upsert = _redacting_write(_NestingStore.upsert)
        add = _redacting_write(_NestingStore.add)

    a, other = "/x/PIN 1234 notes.md", "/p/other notes.md"
    store = Store(nested=("x1", {"source_file": other, "source_key": _key(a)}))
    store.upsert(documents=["a garden note"], ids=["a1"], metadatas=[{"source_file": a}])
    assert store.rows["a1"]["source_key"] == _key(a)
    assert store.rows["x1"]["source_key"] == _key(other), "a nested write took another file's key"


# xreview r3 on #815 (finding 3): the project miner's prefetch shortcut proves "mined" by the same ownership as the
# per-file check: rows under a stored form that another file's key owns do not make this path mined
def test_the_prefetch_shortcut_does_not_count_another_files_rows_under_its_path(
    tmp_path, monkeypatch
):
    import os

    from mempalace.palace import prefetch_complete_mtimes
    from mempalace.redact import stored_identity

    col = get_collection(str(tmp_path / "palace"), create=True)
    a = _source(_far_dir(tmp_path))
    b = a.parent / os.path.basename(stored_identity("source_file", str(a)))
    b.write_text("Other notes.\n" * 40, encoding="utf-8")
    st = os.stat(a)
    os.utime(b, (st.st_atime, st.st_mtime))
    _chunks(monkeypatch, 2)
    miner.process_file(a, tmp_path, col, "wing", ROOMS, "agent", False)
    assert {m["source_file"] for m in col.get(include=["metadatas"])["metadatas"]} == {str(b)}, (
        "precondition"
    )
    got = prefetch_complete_mtimes(col, [str(b), str(a)])
    assert got is not None, "precondition: this backend streams metadata"
    assert str(b) not in got, "another file's rows proved this path mined"


# xreview r3 on #815 (finding 5): every read a purge needs runs before its first delete, so a failed read leaves the
# file's drawers as they were, as the error says
@pytest.mark.parametrize("judged", [False, True])
@pytest.mark.parametrize("read", ["source_row_ids", "legacy_stored_form_count"])
def test_a_failed_purge_read_deletes_nothing(tmp_path, monkeypatch, judged, read):
    import os

    col = get_collection(str(tmp_path / "palace"), create=True)
    src = _source(tmp_path)
    _chunks(monkeypatch, 3)
    miner.process_file(src, tmp_path, col, "wing", ROOMS, "agent", False)
    before = sorted(col.get(include=[])["ids"])
    assert len(before) == 3
    st = os.stat(src)
    os.utime(src, (st.st_atime + 60, st.st_mtime + 60))
    _chunks(monkeypatch, 2)

    def unavailable(*a, **k):
        raise RuntimeError("read unavailable")

    monkeypatch.setattr(miner, read, unavailable)
    miner.process_file(
        src, tmp_path, CarriesJudged(col) if judged else col, "wing", ROOMS, "agent", False
    )
    assert sorted(col.get(include=[])["ids"]) == before, f"a failed {read} read came after a delete"


# xreview r4 on #815 (finding 1): a row the store holds keeps its stored key whatever path a later write gives it,
# plain or not: a row's id comes from its file's path, and so does its owner
@pytest.mark.parametrize("how", ["update", "upsert"])
def test_a_later_write_with_another_plain_path_keeps_the_rows_owner(tmp_path, how):
    col = get_collection(str(tmp_path / "palace"), create=True)
    a, b = "/x/garden notes.md", "/x/other notes.md"
    col.upsert(
        documents=["a garden note"],
        ids=["r1"],
        metadatas=[{"source_file": a, "wing": "w", "room": "r"}],
    )
    assert col.get(ids=["r1"], include=["metadatas"])["metadatas"][0]["source_key"] == _key(a)
    meta = {"source_file": b, "wing": "w", "room": "r", "source_key": _key(b)}
    if how == "update":
        col.update(ids=["r1"], metadatas=[meta])
    else:
        col.upsert(documents=["a garden note"], ids=["r1"], metadatas=[meta])
    assert col.get(ids=["r1"], include=["metadatas"])["metadatas"][0]["source_key"] == _key(a), (
        f"an {how} with another path moved the row to that path's owner"
    )


# xreview r4 on #815 (finding 2): what an enclosing write keyed is inherited only by the row it passes down, as it
# passed it; a row with the same id written meanwhile to another store, for another path, is keyed from its own path
def test_the_same_id_in_another_store_is_keyed_from_its_own_path():
    from mempalace.backends.base import _redacting_write

    class Store(_NestingStore):
        upsert = _redacting_write(_NestingStore.upsert)
        add = _redacting_write(_NestingStore.add)

    a, other = "/x/PIN 1234 notes.md", "/p/other notes.md"
    second = Store()

    class First(Store):
        def upsert(self, *, documents, ids, metadatas=None):
            self._put(ids, metadatas)
            second.add(
                documents=["another note"], ids=list(ids), metadatas=[{"source_file": other}]
            )

    First.upsert = _redacting_write(First.upsert)
    first = First()
    first.upsert(documents=["a garden note"], ids=["r1"], metadatas=[{"source_file": a}])
    assert first.rows["r1"]["source_key"] == _key(a)
    assert second.rows["r1"]["source_key"] == _key(other), (
        "a write to another store took the enclosing row's key"
    )


def test_postgres_indexes_the_source_key():
    from mempalace.backends import postgres

    assert "source_key" in postgres.LOOKUP_INDEX_KEYS


class _ReplacingStore(_NestingStore):
    """A store whose add and update replace a row's metadata whole, as a replacing backend's do."""

    def update(self, *, ids, documents=None, metadatas=None):
        self._put(ids, metadatas)


def _boundary_store():
    from mempalace.backends.base import _redacting_write

    class Store(_ReplacingStore):
        upsert = _redacting_write(_ReplacingStore.upsert)
        add = _redacting_write(_ReplacingStore.add)
        update = _redacting_write(_ReplacingStore.update)

    return Store


# xreview r5 on #815 (finding 1): a key is inherited only by the write an enclosing write delegates to (itself or
# the collection it wraps), never by another store, even one sent the very (key, stored path) pair the enclosing
# write holds for that id
@pytest.mark.parametrize("holds", [True, False])
def test_another_store_sent_the_same_pair_does_not_inherit_the_key(holds):
    from mempalace.backends.base import _redacting_write

    Store = _boundary_store()
    a, c = "/x/PIN 1234 notes.md", "/c/garden notes.md"
    second = Store()
    if holds:
        second.upsert(documents=["c note"], ids=["r1"], metadatas=[{"source_file": c}])
        assert second.rows["r1"]["source_key"] == _key(c)

    class First(Store):
        def upsert(self, *, documents, ids, metadatas=None):
            self._put(ids, metadatas)
            # forwards the rows exactly as this write's boundary sent them: same id, key and stored path
            second.upsert(
                documents=documents, ids=list(ids), metadatas=[dict(m) for m in metadatas]
            )

    First.upsert = _redacting_write(First.upsert)
    first = First()
    first.upsert(documents=["a garden note"], ids=["r1"], metadatas=[{"source_file": a}])
    stored_path = first.rows["r1"]["source_file"]
    assert first.rows["r1"]["source_key"] == _key(a) and stored_path != a, "precondition"
    want = _key(c) if holds else _key(stored_path)
    assert second.rows["r1"]["source_key"] == want, (
        "another store inherited the enclosing write's key"
    )


# Control for the finding above: a backend whose write calls its own upsert (pgvector's add, qdrant's add, the base
# update) passes the key down, so a row first written under a PIN path keeps its own path's key
def test_a_write_calling_its_own_upsert_passes_the_key_down():
    from mempalace.backends.base import _redacting_write

    Store = _boundary_store()

    class SelfCalling(Store):
        def add(self, *, documents, ids, metadatas=None):
            self.upsert(documents=documents, ids=ids, metadatas=metadatas)

    SelfCalling.add = _redacting_write(SelfCalling.add)
    a = "/x/PIN 1234 notes.md"
    store = SelfCalling()
    store.add(documents=["a garden note"], ids=["r1"], metadatas=[{"source_file": a}])
    assert store.rows["r1"]["source_file"] != a, "precondition: the path is stored redacted"
    assert store.rows["r1"]["source_key"] == _key(a), (
        "the self call keyed the row from its redacted path"
    )


# xreview r5 on #815 (finding 3): every write shape keeps the owner of a row the store holds
def test_an_add_over_a_held_row_keeps_its_owner():
    # pgvector's and qdrant's add call their own upsert, which replaces a held row
    from mempalace.backends.base import _redacting_write

    class Store(_boundary_store()):
        def add(self, *, documents, ids, metadatas=None):
            self.upsert(documents=documents, ids=ids, metadatas=metadatas)

    Store.add = _redacting_write(Store.add)
    a, b = "/x/garden notes.md", "/x/other notes.md"
    store = Store()
    store.upsert(documents=["a"], ids=["r1"], metadatas=[{"source_file": a}])
    store.add(documents=["b"], ids=["r1"], metadatas=[{"source_file": b}])
    assert store.rows["r1"]["source_key"] == _key(a), "an add moved a held row to another owner"


# An update naming no source reads nothing (the embedding wrapper's metadata-only update stays read-free): the
# backend merges, so the stored key stays and the caller's is dropped
def test_an_update_without_a_source_file_keeps_the_key(tmp_path):
    col = get_collection(str(tmp_path / "palace"), create=True)
    a = "/x/garden notes.md"
    col.upsert(
        documents=["a"], ids=["r1"], metadatas=[{"source_file": a, "wing": "w", "room": "r"}]
    )
    col.update(ids=["r1"], metadatas=[{"wing": "w2", "source_key": _key("/y/forged.md")}])
    meta = col.get(ids=["r1"], include=["metadatas"])["metadatas"][0]
    assert (meta["wing"], meta.get("source_key")) == ("w2", _key(a))


@pytest.mark.parametrize("how", ["add", "upsert", "update"])
def test_metadatas_that_do_not_line_up_with_ids_fail_the_write(how):
    Store = _boundary_store()
    store = Store()
    kwargs = {"ids": ["r1", "r2"], "metadatas": [{"source_file": "/x/garden notes.md"}]}
    if how != "update":
        kwargs["documents"] = ["a", "b"]
    with pytest.raises(ValueError):
        getattr(store, how)(**kwargs)
    assert store.rows == {}, "a write whose metadatas do not line up with its ids ran"


# xreview r5 on #815 (finding 2): a keyless row under a path holding a redaction placeholder is a legacy row of an
# unknown file, even when a real file is named as that path: it is counted and kept, and it proves nothing mined
def _legacy_rows_and_a_file_named_as_their_path(tmp_path, monkeypatch, same_mtime):
    import os

    from mempalace.backends import base
    from mempalace.redact import stored_identity

    col = get_collection(str(tmp_path / "palace"), create=True)
    a = _source(_far_dir(tmp_path))
    _chunks(monkeypatch, 3)
    # scoped: undo() would also drop conftest's autouse stubs (CodeRabbit 5055533814)
    with monkeypatch.context() as legacy_write:
        legacy_write.setattr(base, "_with_source_keys", lambda metadatas, *a, **k: metadatas)
        miner.process_file(a, tmp_path, col, "wing", ROOMS, "agent", False)
    legacy = sorted(col.get(include=[])["ids"])
    assert len(legacy) == 3
    b = a.parent / os.path.basename(stored_identity("source_file", str(a)))
    assert b != a and stored_identity("source_file", str(b)) == str(b)
    assert {m["source_file"] for m in col.get(include=["metadatas"])["metadatas"]} == {str(b)}
    b.write_text("Other notes.\n" * 40, encoding="utf-8")
    st = os.stat(a)
    shift = 0 if same_mtime else 60
    os.utime(b, (st.st_atime + shift, st.st_mtime + shift))
    _chunks(monkeypatch, 2)
    return col, b, legacy


@pytest.mark.parametrize("judged", [False, True])
def test_legacy_rows_under_a_placeholder_path_survive_a_file_named_as_it(
    tmp_path, monkeypatch, judged, caplog
):
    import logging

    col, b, legacy = _legacy_rows_and_a_file_named_as_their_path(tmp_path, monkeypatch, False)
    with caplog.at_level(logging.WARNING):
        miner.process_file(
            b, tmp_path, CarriesJudged(col) if judged else col, "wing", ROOMS, "agent", False
        )
    assert sorted(col.get(ids=legacy, include=[])["ids"]) == legacy, (
        "a legacy row was deleted by a file named as its stored path"
    )
    assert any("3 legacy row(s)" in r.getMessage() for r in caplog.records)
    assert col.count() == 5, "the file named as the legacy path was not mined"


def test_legacy_rows_under_a_placeholder_path_do_not_make_a_file_named_as_it_mined(
    tmp_path, monkeypatch
):
    from mempalace.palace import file_already_mined, prefetch_complete_mtimes

    col, b, _legacy = _legacy_rows_and_a_file_named_as_their_path(tmp_path, monkeypatch, True)
    assert file_already_mined(col, str(b), check_mtime=True) is False
    got = prefetch_complete_mtimes(col, [str(b)])
    assert got is not None and str(b) not in got, "legacy rows proved the file mined"


# xreview r6 on #815 (finding 1): a legacy row read back and written again with its stored placeholder path stays an
# unknown file's row: the write gives it no key from that path, so a file literally named so neither purges it nor
# is taken as mined by it
@pytest.mark.parametrize("how", ["update", "upsert"])
def test_a_rewritten_legacy_row_under_a_placeholder_path_stays_unowned(tmp_path, monkeypatch, how):
    from mempalace.palace import file_already_mined

    col, b, legacy = _legacy_rows_and_a_file_named_as_their_path(tmp_path, monkeypatch, True)
    got = col.get(ids=legacy, include=["documents", "metadatas"])
    metas = [{**m, "wing": "w2"} for m in got["metadatas"]]
    if how == "update":
        col.update(ids=got["ids"], metadatas=metas)
    else:
        col.upsert(ids=got["ids"], documents=got["documents"], metadatas=metas)
    after = col.get(ids=legacy, include=["metadatas"])["metadatas"]
    assert all(m["wing"] == "w2" and "source_key" not in m for m in after), (
        f"the {how} keyed a legacy row from its placeholder path"
    )
    assert file_already_mined(col, str(b), check_mtime=True) is False
    import os

    st = os.stat(b)
    os.utime(b, (st.st_atime + 60, st.st_mtime + 60))
    miner.process_file(b, tmp_path, col, "wing", ROOMS, "agent", False)
    assert sorted(col.get(ids=legacy, include=[])["ids"]) == legacy, (
        "a file named as the placeholder path purged a rewritten legacy row"
    )


# CodeRabbit 5055533808: a partial update on a backend whose update reads, merges and calls its own upsert (milvus,
# qdrant, pgvector, BaseCollection.update) keeps the stored key; the update's missing key is no override
def test_a_partial_update_through_a_merging_self_upsert_keeps_the_key():
    from mempalace.backends.base import _redacting_write

    class Merging(_boundary_store()):
        def update(self, *, ids, documents=None, metadatas=None):
            merged = [{**self.rows.get(i, {}), **(m or {})} for i, m in zip(ids, metadatas)]
            self.upsert(documents=[""] * len(ids), ids=ids, metadatas=merged)

    Merging.update = _redacting_write(Merging.update)
    a = "/x/PIN 1234 notes.md"
    store = Merging()
    store.upsert(documents=["a"], ids=["r1"], metadatas=[{"source_file": a, "wing": "w"}])
    store.update(ids=["r1"], metadatas=[{"wing": "w2"}])
    assert (store.rows["r1"]["wing"], store.rows["r1"].get("source_key")) == ("w2", _key(a))


# CodeRabbit on 18074227 (5055843965): a one-shot iterator of metadatas is consumed once to read the rows' owners;
# the rows written are those same rows, keyed, never the spent iterator (which wrote none)
@pytest.mark.parametrize("how", ["add", "upsert", "update"])
def test_metadatas_given_as_an_iterator_are_keyed_and_written(how):
    Store = _boundary_store()
    store = Store()
    a = "/x/garden notes.md"
    kwargs = {"ids": ["r1"], "metadatas": iter([{"source_file": a, "wing": "w"}])}
    if how != "update":
        kwargs["documents"] = ["a"]
    getattr(store, how)(**kwargs)
    row = store.rows.get("r1") or {}
    assert (row.get("wing"), row.get("source_key")) == ("w", _key(a))


# CodeRabbit on 7a063871 (5056172720): repair writes every row again into a new collection, which holds no keys; a
# row first mined under a path the boundary rewrote must come back with the key of that path, from its snapshot,
# not one made from the stored (redacted) form, or the file's purges and mined check no longer find it
_PIN_PATH = "/x/PIN 1234 notes.md"


def _palace_with_a_redacted_path_row(tmp_path):
    from mempalace.backends.judged import source_row_ids

    palace = str(tmp_path / "palace")
    col = get_collection(palace, create=True)
    col.upsert(
        documents=["a garden note", "a plain note"],
        ids=["r1", "r2"],
        metadatas=[
            {"source_file": _PIN_PATH, "wing": "w", "room": "r"},
            {"source_file": "/x/garden notes.md", "wing": "w", "room": "r"},
        ],
    )
    got = col.get(ids=["r1", "r2"], include=["documents", "metadatas"])
    assert got["metadatas"][0]["source_file"] != _PIN_PATH, "precondition: the path was rewritten"
    assert source_row_ids(col, _PIN_PATH) == ["r1"], "precondition"
    return palace, got


def _found_after(palace):
    from mempalace.backends.judged import source_row_ids

    col = get_collection(palace)
    return source_row_ids(col, _PIN_PATH), source_row_ids(col, "/x/garden notes.md")


def test_a_rebuild_via_temp_keeps_the_key_of_a_rewritten_path(tmp_path):
    from mempalace import repair
    from mempalace.backends.chroma import ChromaBackend

    palace, got = _palace_with_a_redacted_path_row(tmp_path)
    repair._rebuild_collection_via_temp(
        ChromaBackend(),
        palace,
        got["ids"],
        got["documents"],
        got["metadatas"],
        batch_size=10,
        progress=lambda *_a: None,
    )
    assert _found_after(palace) == (["r1"], ["r2"])


def test_promoting_the_temp_copy_keeps_the_key_of_a_rewritten_path(tmp_path):
    from mempalace import repair
    from mempalace.backends.chroma import ChromaBackend

    palace, got = _palace_with_a_redacted_path_row(tmp_path)
    backend = ChromaBackend()
    name = repair._drawers_collection_name()
    temp = backend.create_collection(palace, f"{name}__repair_tmp")
    # the verified temp copy as a rebuild stages it, each row with its snapshot key: written to chroma directly,
    # below the write boundary, so only the promotion's own writes are under test
    raw = getattr(temp, "_collection", temp)
    raw = getattr(raw, "_collection", raw)
    raw.upsert(documents=got["documents"], ids=got["ids"], metadatas=got["metadatas"])
    held = temp.get(ids=["r1"], include=["metadatas"])["metadatas"][0]["source_key"]
    assert held == got["metadatas"][0]["source_key"] == _key(_PIN_PATH), "precondition"
    repair._promote_temp_collection(
        backend,
        palace,
        f"{name}__repair_tmp",
        name,
        expected=2,
        batch_size=10,
        progress=lambda *_a: None,
    )
    assert _found_after(palace) == (["r1"], ["r2"])


def test_a_rebuild_from_sqlite_keeps_the_key_of_a_rewritten_path(tmp_path):
    from mempalace import repair

    palace, _got = _palace_with_a_redacted_path_row(tmp_path)
    dest = str(tmp_path / "rebuilt")
    repair.rebuild_from_sqlite(palace, dest)
    assert _found_after(dest) == (["r1"], ["r2"])


# The same route leaves a legacy row alone: a row under a path holding a redaction placeholder with no key in its
# snapshot is an unknown file's, and a rebuild gives it no key made from that placeholder path
def test_a_rebuild_leaves_a_keyless_placeholder_row_unkeyed(tmp_path):
    from mempalace import repair
    from mempalace.backends.chroma import ChromaBackend

    palace, got = _palace_with_a_redacted_path_row(tmp_path)
    stored_form = got["metadatas"][0]["source_file"]
    legacy = {k: v for k, v in got["metadatas"][0].items() if k != "source_key"}
    assert legacy["source_file"] == stored_form, "precondition"
    repair._rebuild_collection_via_temp(
        ChromaBackend(),
        palace,
        ["r9"],
        ["an old note"],
        [legacy],
        batch_size=10,
        progress=lambda *_a: None,
    )
    meta = get_collection(palace).get(ids=["r9"], include=["metadatas"])["metadatas"][0]
    assert meta["source_file"] == stored_form and "source_key" not in meta
