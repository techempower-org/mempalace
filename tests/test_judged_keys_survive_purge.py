"""A project re-mine keeps a drawer's judged-class flag across the stale-drawer purge (#639).

The project miner re-files a changed source by deleting every drawer of that source and inserting
the fresh chunks (``process_file`` and ``_write_prepared``). The carry in the backends' upsert
cannot help there: after the purge the upsert sees no stored row. The miner reads the judged keys
of the source's drawers before the purge and applies the same rule (``carry_judged``) to every
fresh chunk whose drawer id comes back. A chunk that is gone keeps nothing.
"""

import os

from mempalace import miner
from mempalace.backends.judged import REJUDGE_KEY, needs_rejudge

FLAG = {
    "judged_class": "chatter",
    "judged_at": "2026-11-16T03:32:00Z",
    "judges": ["j1", "j2"],
}
ROOMS = [{"name": "general", "description": "General"}]


def _matches(meta, where):
    if not where:
        return True
    if "$and" in where:
        return all(_matches(meta, clause) for clause in where["$and"])
    for key, want in where.items():
        if isinstance(want, dict) and "$in" in want:
            if meta.get(key) not in want["$in"]:
                return False
        elif meta.get(key) != want:
            return False
    return True


class _StoreCollection:
    """A collection with real storage: delete removes rows, upsert replaces a row's metadata."""

    def __init__(self):
        self.rows = {}

    def get(self, ids=None, where=None, include=None, limit=None, offset=0, **_kwargs):
        picked = [
            (rid, doc, meta)
            for rid, (doc, meta) in self.rows.items()
            if (ids is None or rid in ids) and _matches(meta, where)
        ]
        picked = picked[offset or 0 :]
        if limit is not None:
            picked = picked[:limit]
        return {
            "ids": [rid for rid, _d, _m in picked],
            "documents": [doc for _r, doc, _m in picked],
            "metadatas": [dict(meta) for _r, _d, meta in picked],
        }

    def upsert(self, *, documents, ids, metadatas, **_kwargs):
        for rid, doc, meta in zip(ids, documents, metadatas):
            self.rows[rid] = (doc, dict(meta))

    def update(self, *, ids, metadatas, **_kwargs):
        for rid, meta in zip(ids, metadatas):
            doc, old = self.rows[rid]
            self.rows[rid] = (doc, {**old, **meta})

    def delete(self, ids=None, where=None, **_kwargs):
        for rid in [r for r, (_d, m) in self.rows.items() if (ids is None or r in ids)]:
            if where is None or _matches(self.rows[rid][1], where):
                del self.rows[rid]

    def count(self):
        return len(self.rows)


def _chunks(texts):
    return [{"content": text, "chunk_index": i} for i, text in enumerate(texts)]


def _mine(source, root, col, monkeypatch, texts):
    monkeypatch.setattr(miner, "chunk_text", lambda content, source_file, **kw: _chunks(texts))
    monkeypatch.setattr(miner, "detect_hall", lambda content: "code")
    monkeypatch.setattr(miner, "_extract_entities_for_metadata", lambda content: "")
    drawers, _room, skip = miner.process_file(source, root, col, "wing", ROOMS, "agent", False)
    assert skip is None and drawers == len(texts)


def _bump(source):
    stat = os.stat(source)
    os.utime(source, (stat.st_atime, stat.st_mtime + 100))


def _flag_first(col):
    first = next(rid for rid, (_d, m) in col.rows.items() if m.get("chunk_index") == 0)
    col.update(ids=[first], metadatas=[dict(FLAG)])
    return first


A = [f"chunk {i} says the same thing every time " * 8 for i in range(3)]


def test_a_project_re_mine_keeps_the_flag_on_an_unchanged_chunk(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _StoreCollection()
    _mine(source, tmp_path, col, monkeypatch, A)
    first = _flag_first(col)

    _bump(source)
    _mine(source, tmp_path, col, monkeypatch, A)

    meta = col.rows[first][1]
    assert {k: meta.get(k) for k in FLAG} == FLAG
    assert REJUDGE_KEY not in meta
    assert not needs_rejudge(meta)


def test_a_project_re_mine_marks_a_flagged_chunk_whose_text_changed(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _StoreCollection()
    _mine(source, tmp_path, col, monkeypatch, A)
    first = _flag_first(col)

    _bump(source)
    _mine(source, tmp_path, col, monkeypatch, ["new words for the first chunk " * 8] + A[1:])

    meta = col.rows[first][1]
    assert meta["judged_class"] == "chatter"
    assert meta[REJUDGE_KEY] == FLAG["judged_at"]
    assert needs_rejudge(meta)


def test_a_project_re_mine_carries_nothing_to_unflagged_chunks_or_gone_ones(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _StoreCollection()
    _mine(source, tmp_path, col, monkeypatch, A)
    first = _flag_first(col)

    _bump(source)
    _mine(source, tmp_path, col, monkeypatch, A[1:])  # chunk 0's id now belongs to old chunk 1

    for rid, (_doc, meta) in col.rows.items():
        if rid != first:
            assert "judged_class" not in meta
    assert len(col.rows) == 2


def _write(source, col, texts, monkeypatch):
    monkeypatch.setattr(miner, "detect_hall", lambda content: "code")
    monkeypatch.setattr(miner, "_extract_entities_for_metadata", lambda content: "")
    prepared = miner._PreparedFile(
        source, "x" * 400, "general", _chunks(texts), os.path.getmtime(source), None
    )
    return miner._write_prepared(prepared, col, "wing", "agent")


def test_the_prepared_file_path_keeps_the_flag_too(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _StoreCollection()
    assert _write(source, col, A, monkeypatch)[0] == 3
    first = _flag_first(col)

    _bump(source)
    assert _write(source, col, ["new words for the first chunk " * 8] + A[1:], monkeypatch)[0] == 3

    meta = col.rows[first][1]
    assert meta["judged_class"] == "chatter"
    assert needs_rejudge(meta)


def _arm_snapshot_failure(col, monkeypatch):
    def failing(collection, where, page=1000):
        raise RuntimeError("simulated read failure")

    monkeypatch.setattr(miner, "snapshot_judged", failing)


def test_a_failed_judged_read_never_purges_in_process_file(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _StoreCollection()
    _mine(source, tmp_path, col, monkeypatch, A)
    first = _flag_first(col)
    before = {rid: (doc, dict(meta)) for rid, (doc, meta) in col.rows.items()}

    _bump(source)
    _arm_snapshot_failure(col, monkeypatch)
    drawers, _room, skip = miner.process_file(source, tmp_path, col, "wing", ROOMS, "agent", False)

    assert (drawers, skip) == (0, "purge_failed")
    assert col.rows == before
    assert col.rows[first][1]["judged_class"] == "chatter"


def test_a_failed_judged_read_never_purges_in_the_prepared_path(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _StoreCollection()
    _write(source, col, A, monkeypatch)
    _flag_first(col)
    before = {rid: (doc, dict(meta)) for rid, (doc, meta) in col.rows.items()}

    _bump(source)
    _arm_snapshot_failure(col, monkeypatch)
    assert _write(source, col, A, monkeypatch)[0] == 0
    assert col.rows == before


def test_the_snapshot_reads_every_page():
    from mempalace.backends.judged import snapshot_judged

    col = _StoreCollection()
    for i in range(5):
        meta = {"source_file": "/s", "chunk_index": i}
        if i == 4:
            meta.update(FLAG)
        col.rows[f"d{i}"] = (f"text {i}", meta)
    col.rows["other"] = ("elsewhere", {"source_file": "/t", **FLAG})

    snap = snapshot_judged(col, {"source_file": "/s"}, page=2)

    assert list(snap) == ["d4"]
    assert snap["d4"][0] == "text 4"


class _ShortReads(_StoreCollection):
    """Answers metadata reads with fewer entries than ids, or leaves a flagged row out of the document read."""

    def __init__(self, mode):
        super().__init__()
        self.mode = mode

    def get(self, ids=None, where=None, include=None, limit=None, offset=0, **kw):
        got = super().get(ids=ids, where=where, include=include, limit=limit, offset=offset, **kw)
        if (
            self.mode == "short_metas"
            and where is not None
            and include == ["metadatas"]
            and got["ids"]
        ):
            got["metadatas"] = got["metadatas"][:-1]
        if (
            self.mode == "missing_flagged"
            and ids is not None
            and include == ["documents", "metadatas"]
        ):
            got = {k: v[1:] for k, v in got.items()}
        return got


def test_an_incomplete_snapshot_read_purges_nothing():
    from mempalace.backends.judged import snapshot_judged

    for mode in ("short_metas", "missing_flagged"):
        col = _ShortReads(mode)
        for i in range(3):
            col.rows[f"d{i}"] = (f"t{i}", {"source_file": "/s", **FLAG})
        try:
            snapshot_judged(col, {"source_file": "/s"})
        except Exception:
            continue
        raise AssertionError(f"{mode}: an incomplete read was taken as a snapshot")


class _AtomicCarryStore(_StoreCollection):
    """A store whose upsert carries the judged keys stored at write time, as postgres's statement does; a triage
    write can be made to land right before the first upsert (after the miner's reads)."""

    _upsert_carries_judged = True

    def __init__(self):
        super().__init__()
        self.before_first_upsert = None

    def update(self, *, ids, metadatas, **_kwargs):
        for rid, meta in zip(ids, metadatas):
            if rid in self.rows:  # a row that is gone takes no update, as in SQL
                doc, old = self.rows[rid]
                self.rows[rid] = (doc, {**old, **meta})

    def upsert(self, *, documents, ids, metadatas, **_kwargs):
        from mempalace.backends.judged import carry_judged

        hook, self.before_first_upsert = self.before_first_upsert, None
        if hook:
            hook()
        for rid, doc, meta in zip(ids, documents, metadatas):
            if rid in self.rows:
                old_doc, old_meta = self.rows[rid]
                meta = carry_judged(old_meta, old_doc, meta, doc)
            self.rows[rid] = (doc, dict(meta))


def test_a_verdict_written_while_the_mine_runs_is_kept_on_an_atomic_carry_backend(
    tmp_path, monkeypatch
):
    """Round 1 review: snapshot -> purge -> insert restored the snapshot's verdict over a newer one."""
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _AtomicCarryStore()
    _mine(source, tmp_path, col, monkeypatch, A)
    first = _flag_first(col)  # chatter at FLAG's judged_at

    newer = {"judged_class": "keep", "judged_at": "2026-11-17T09:00:00Z", "judges": ["j3"]}
    col.before_first_upsert = lambda: col.update(ids=[first], metadatas=[dict(newer)])
    _bump(source)
    _mine(source, tmp_path, col, monkeypatch, A)

    meta = col.rows[first][1]
    assert (meta["judged_class"], meta["judged_at"]) == ("keep", newer["judged_at"])


def test_an_atomic_carry_backend_deletes_only_the_chunks_that_are_gone(tmp_path, monkeypatch):
    source = tmp_path / "notes.md"
    source.write_text("x" * 400, encoding="utf-8")
    col = _AtomicCarryStore()
    _mine(source, tmp_path, col, monkeypatch, A)
    assert len(col.rows) == 3
    _bump(source)
    _mine(source, tmp_path, col, monkeypatch, A[:2])
    assert len(col.rows) == 2 and all(m["chunk_index"] in (0, 1) for _d, m in col.rows.values())
