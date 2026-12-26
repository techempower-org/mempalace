"""The mtime a convo mine records is the one from before the file was read.

A live session keeps appending to its transcript. If the mine stats the file again when it files the drawers, an
append that lands between the read and that stat is stamped as mined: the stored mtime equals the file's, so the next
mine skips it and the appended text never reaches the palace until the file changes again. With the pre-read mtime the
stored value is older than the file, and the next mine reads the appended text. Every case below appends while the
file is being read, on one filing path each. Fake transcripts and palaces only, built at run time.
"""

import json
import os
import uuid

import chromadb
import pytest

import mempalace.convo_miner as convo_miner
from mempalace.convo_miner import mine_convos


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(tmp_path / "config"))


def _exchanges(marker, n=4):
    return "".join(
        f"> Question {i} about {marker}: how does part {i} behave over time?\n"
        f"Part {i} of {marker} keeps its order and its size, and it says so plainly.\n\n"
        for i in range(n)
    )


def _session_lines(marker, turns=4, start=0):
    lines = []
    for i in range(start, start + turns):
        lines.append(
            {
                "type": "user",
                "timestamp": f"2026-12-0{1 + i % 5}T10:0{i % 10}:00Z",
                "message": {"role": "user", "content": f"Question {i} about {marker}: part {i}?"},
            }
        )
        lines.append(
            {
                "type": "assistant",
                "timestamp": f"2026-12-0{1 + i % 5}T10:0{i % 10}:30Z",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": f"Part {i} of {marker} keeps its order."}],
                },
            }
        )
    return "".join(json.dumps(line) + "\n" for line in lines)


def _append_during(monkeypatch, name, path, text, seen):
    """Wrap ``convo_miner.<name>`` so ``text`` is appended to ``path`` right after it reads, with a later mtime.

    ``seen`` gets the mtime the file had before the read. The wrapper fires once, on the read of ``path`` only.
    """
    real = getattr(convo_miner, name)
    fired = []

    def wrapped(*args, **kwargs):
        mine = not fired and str(args[0]) == str(path)
        if mine:
            seen.append(os.path.getmtime(path))
        result = real(*args, **kwargs)
        if mine:
            fired.append(True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(text)
            later = seen[0] + 5
            os.utime(path, (later, later))
        return result

    monkeypatch.setattr(convo_miner, name, wrapped)
    return real


def _restore(monkeypatch, name, real):
    """Put back ``convo_miner.<name>`` alone. Never ``monkeypatch.undo()``: that also undoes conftest's autouse
    embedding stub (same fixture instance), and the next mine loads the real ONNX model, which a cold cache downloads
    (CI test-linux 3.13 at abe1a528: three non-loopback connects refused)."""
    monkeypatch.setattr(convo_miner, name, real)
    _assert_embedding_stub_kept()


def _assert_embedding_stub_kept():
    import mempalace.backends.embedding_wrapper as embedding_wrapper

    assert getattr(embedding_wrapper._embed_texts, "_mempalace_conftest_stub", False), (
        "conftest's embedding stub was undone"
    )


def _metas(palace, source, collection="mempalace_drawers"):
    """The file's rows in ``collection``; [] when the collection was never created (the positive cases assert rows)."""
    client = chromadb.PersistentClient(path=palace)
    try:
        col = client.get_collection(collection)
    except Exception:
        return []
    return col.get(where={"source_file": source}, include=["metadatas"])["metadatas"]


def _stamped(metas, pre_read):
    """Every row carries the pre-read mtime (the append moved the file's by 5 s; the store may round the last bit)."""
    return all(abs(m["source_mtime"] - pre_read) < 0.001 for m in metas)


def _docs(palace, source):
    client = chromadb.PersistentClient(path=palace)
    return client.get_collection("mempalace_drawers").get(
        where={"source_file": source}, include=["documents"]
    )["documents"]


def test_an_append_during_the_read_is_mined_next_run(tmp_path, monkeypatch):
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "chat.txt"
    path.write_text(_exchanges("ALPHA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []
    real = _append_during(
        monkeypatch, "normalize_conversations", path, _exchanges("LATETAIL", 2), seen
    )

    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(path))
    assert metas and _stamped(metas, seen[0]), "stamped with the pre-read mtime"

    _restore(monkeypatch, "normalize_conversations", real)
    mine_convos(str(convos), palace, wing="w")
    assert any("LATETAIL" in d for d in _docs(palace, str(path))), (
        "the appended text is mined next run"
    )


def test_an_append_during_an_incremental_jsonl_read_is_mined_next_run(tmp_path, monkeypatch):
    """The Claude Code path: the checkpointed reader, the case a live session actually hits."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("BETA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []
    real = _append_during(
        monkeypatch, "read_bounded", path, _session_lines("LATETAIL", 2, start=4), seen
    )

    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(path))
    assert metas and _stamped(metas, seen[0])

    _restore(monkeypatch, "read_bounded", real)
    mine_convos(str(convos), palace, wing="w")
    assert any("LATETAIL" in d for d in _docs(palace, str(path)))


def test_a_sentinel_carries_the_pre_read_mtime(tmp_path, monkeypatch):
    """A file too small to chunk is registered by a sentinel; it must not hide what is appended meanwhile."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "tiny.txt"
    path.write_text("hi", encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []
    _append_during(
        monkeypatch, "normalize_conversations", path, "\n" + _exchanges("LATETAIL"), seen
    )
    monkeypatch.setattr(convo_miner, "chunk_exchanges", lambda *a, **k: [])

    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(path))
    assert metas and _stamped(metas, seen[0])


def test_private_drawers_carry_the_pre_read_mtime(tmp_path, monkeypatch):
    """Sensitive chunks are filed into the private collection with the same pre-read mtime."""
    filler = "the private file goes on " * 60
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "session.txt"
    path.write_text(
        "> Now read the budget file.\n"
        f"[Bash] cat ~/private/budget.txt\n→ {filler}\nPRIVATE-LINE appears here\n{filler}\n"
        "[Bash] date\n→ Tue Oct 27\nDone reading.\n\n" + _exchanges("GAMMA"),
        encoding="utf-8",
    )
    palace = str(tmp_path / "palace")
    seen = []
    _append_during(monkeypatch, "normalize_conversations", path, _exchanges("LATETAIL", 1), seen)

    mine_convos(str(convos), palace, wing="w")
    private = _metas(palace, str(path), "mempalace_private_drawers")
    assert private, "the fixture files something privately"
    assert _stamped(private, seen[0])


def test_a_whitespace_only_sentinel_carries_the_pre_read_mtime(tmp_path, monkeypatch):
    """Registered inside the normalize step, when the read gives only whitespace."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "blank.txt"
    path.write_text("   \n\n", encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []
    _append_during(monkeypatch, "normalize_conversations", path, _exchanges("LATETAIL"), seen)

    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(path))
    assert metas and all(m.get("room") == "_registry" for m in metas), "the sentinel path ran"
    assert _stamped(metas, seen[0])


def test_a_duplicate_sentinel_carries_the_pre_read_mtime(tmp_path, monkeypatch):
    """Registered when the whole file duplicates one mined under another path."""
    convos = tmp_path / "convos"
    convos.mkdir()
    first, second = convos / "a.txt", convos / "b.txt"
    first.write_text(_exchanges("DELTA"), encoding="utf-8")
    second.write_text(_exchanges("DELTA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []
    _append_during(monkeypatch, "normalize_conversations", second, _exchanges("LATETAIL"), seen)
    monkeypatch.setattr(convo_miner, "scan_convos", lambda *a, **k: [first, second])

    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(second))
    assert metas and all(m.get("room") == "_registry" for m in metas), "the duplicate path ran"
    assert _stamped(metas, seen[0])


def test_an_unreadable_file_sentinel_carries_the_pre_read_mtime(tmp_path, monkeypatch):
    """Registered when the read fails part-way (an OSError), after the file grew meanwhile."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "broken.txt"
    path.write_text(_exchanges("EPSILON"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    pre_read = os.path.getmtime(path)

    def failing_read(*_a, **_k):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(_exchanges("LATETAIL"))
        os.utime(path, (pre_read + 5, pre_read + 5))
        raise OSError("read failed part-way")

    monkeypatch.setattr(convo_miner, "normalize_conversations", failing_read)
    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(path))
    assert metas and all(m.get("room") == "_registry" for m in metas), "the failed-read path ran"
    assert _stamped(metas, pre_read)


def test_a_file_whose_pre_read_stat_fails_is_left_for_the_next_mine(tmp_path, monkeypatch):
    """No pre-read mtime means no pass: filing would otherwise stat the file after the read."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / "flaky.txt"
    path.write_text(_exchanges("ZETA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    real = convo_miner._source_mtime_now
    monkeypatch.setattr(convo_miner, "_source_mtime_now", lambda _src: None)

    mine_convos(str(convos), palace, wing="w")
    assert _metas(palace, str(path)) == [], "nothing filed or registered for it"

    _restore(monkeypatch, "_source_mtime_now", real)
    mine_convos(str(convos), palace, wing="w")
    assert any("ZETA" in d for d in _docs(palace, str(path))), "the next mine files it"


# ── row 500f0d7a: a Claude Code transcript is stamped from its read's own fstat ──
# The reader stops at the st_size of the fstat it takes on the open file, so that
# fstat's mtime is exact for the bytes read. The pre-read stat is only safe: a change
# between it and the open would be read now and stamped older, then read again.


def _change_before_read(monkeypatch, path, change, seen):
    """Run ``change`` on ``path`` right before the reader opens it, once; ``seen`` gets the mtime before."""
    real = convo_miner.read_bounded
    fired = []

    def wrapped(*args, **kwargs):
        if not fired and str(args[0]) == str(path):
            fired.append(True)
            seen.append(os.path.getmtime(path))
            change()
        return real(*args, **kwargs)

    monkeypatch.setattr(convo_miner, "read_bounded", wrapped)


def test_an_append_before_the_open_is_stamped_with_the_mtime_of_the_read(tmp_path, monkeypatch):
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("GAMMA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []

    def append():
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(_session_lines("EARLYTAIL", 2, start=4))
        later = seen[0] + 5
        os.utime(path, (later, later))

    _change_before_read(monkeypatch, path, append, seen)
    mine_convos(str(convos), palace, wing="w")
    assert any("EARLYTAIL" in d for d in _docs(palace, str(path)))  # the read saw the append
    metas = _metas(palace, str(path))
    # so the stamp is the file's mtime after it, not the pre-read one: nothing left to re-read
    assert metas and _stamped(metas, seen[0] + 5)
    assert abs(os.path.getmtime(path) - (seen[0] + 5)) < 0.001


def test_a_path_replaced_before_the_open_is_stamped_from_the_file_read(tmp_path, monkeypatch):
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("DELTA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    seen = []

    def replace():
        incoming = tmp_path / "incoming.jsonl"  # same filesystem, outside the mined directory
        incoming.write_text(
            _session_lines("DELTA") + _session_lines("SWAPPED", 2, start=4), encoding="utf-8"
        )
        later = seen[0] + 7
        os.utime(incoming, (later, later))
        os.replace(incoming, path)  # a sync tool's atomic replace: a new inode at the same path

    _change_before_read(monkeypatch, path, replace, seen)
    mine_convos(str(convos), palace, wing="w")
    assert any("SWAPPED" in d for d in _docs(palace, str(path)))
    metas = _metas(palace, str(path))
    assert metas and _stamped(metas, seen[0] + 7)  # the inode read, not the one stat'ed first


def test_a_partial_read_that_is_whitespace_so_far_registers_no_sentinel(tmp_path, monkeypatch):
    """xreview r1 on #805: the whitespace-only sentinel in ``_normalize_convo_conversations`` was the one filing path
    without the ``partial`` guard the zero-chunk and duplicate sentinels have. A bounded piece that is whitespace so
    far would be registered with the file's own mtime, and every later mine would skip the file. The reader is
    stubbed for the first call: no real transcript was found that reads non-None yet blank, so the contract ("a
    partial pass registers nothing") is pinned directly."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("OMEGA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    real = convo_miner.read_bounded
    calls = []

    def blank_piece(source_file, max_new_bytes, *args, **kwargs):
        calls.append(source_file)
        if len(calls) == 1:
            return (" \n", None), True
        return real(source_file, max_new_bytes, *args, **kwargs)

    monkeypatch.setattr(convo_miner, "read_bounded", blank_piece)
    mine_convos(str(convos), palace, wing="w", max_new_bytes=2000)
    assert calls, "the bounded reader ran"
    assert _metas(palace, str(path)) == [], "a partial read that is blank so far registers nothing"

    mine_convos(str(convos), palace, wing="w")
    assert any("OMEGA" in d for d in _docs(palace, str(path))), "the next mine files the transcript"


def test_a_partial_read_whose_fallback_read_fails_registers_no_sentinel(tmp_path, monkeypatch):
    """The other sentinel there: the bounded reader gave no transcript yet (None) and the read by path that
    follows fails. On a partial pass that registers nothing either."""
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("SIGMA"), encoding="utf-8")
    palace = str(tmp_path / "palace")
    real_read, real_norm = convo_miner.read_bounded, convo_miner.normalize_conversations
    monkeypatch.setattr(convo_miner, "read_bounded", lambda *a, **k: (None, True))

    def failing(*a, **k):
        raise OSError("the read by path failed")

    monkeypatch.setattr(convo_miner, "normalize_conversations", failing)
    mine_convos(str(convos), palace, wing="w", max_new_bytes=2000)
    assert _metas(palace, str(path)) == [], "a partial pass whose read failed registers nothing"

    monkeypatch.setattr(convo_miner, "read_bounded", real_read)
    monkeypatch.setattr(convo_miner, "normalize_conversations", real_norm)
    mine_convos(str(convos), palace, wing="w")
    assert any("SIGMA" in d for d in _docs(palace, str(path))), "the next mine files the transcript"


class _OsWithFstatHook:
    """``jsonl_checkpoint``'s ``os`` with ``fstat`` wrapped; everything else is the real module."""

    def __init__(self, hook):
        self._hook = hook

    def __getattr__(self, name):
        return getattr(os, name)

    def fstat(self, fd):
        st = os.fstat(fd)
        self._hook(fd, st)
        return st


def _checkpointed(tmp_path, monkeypatch):
    import mempalace.jsonl_checkpoint as jc

    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(tmp_path / "checkpoints"))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 0)
    return jc


def test_an_append_after_the_readers_fstat_is_left_for_the_next_mine(tmp_path, monkeypatch):
    """xreview r1 on #805 #2: the read is bounded at the fstat's st_size, so an append right after that fstat is not
    read now; the stamp is the fstat's mtime, older than the file, and the next mine reads the tail."""
    jc = _checkpointed(tmp_path, monkeypatch)
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("ALPHA"), encoding="utf-8")
    ino = os.stat(path).st_ino
    palace = str(tmp_path / "palace")
    seen = []

    def append_after(fd, st):
        if not seen and st.st_ino == ino:
            seen.append(st.st_mtime)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(_session_lines("LATETAIL", 2, start=4))
            os.utime(path, (st.st_mtime + 5, st.st_mtime + 5))

    monkeypatch.setattr(jc, "os", _OsWithFstatHook(append_after))
    mine_convos(str(convos), palace, wing="w")
    assert seen, "the reader's fstat ran"
    metas = _metas(palace, str(path))
    assert metas and _stamped(metas, seen[0]), "stamped with the reader's fstat mtime"
    assert not any("LATETAIL" in d for d in _docs(palace, str(path))), (
        "the append past st_size was not read"
    )

    monkeypatch.setattr(jc, "os", os)
    mine_convos(str(convos), palace, wing="w")
    assert any("LATETAIL" in d for d in _docs(palace, str(path))), "the next mine reads the tail"


def test_a_partial_checkpointed_read_stamps_nothing_and_the_next_mines_finish_it(
    tmp_path, monkeypatch
):
    """xreview r1 on #805 #1/#2: a bounded read reads a prefix while its fstat describes the whole file. The partial
    pass stamps no source_mtime, so its stamp never says the file is done; later mines resume and file the rest."""
    _checkpointed(tmp_path, monkeypatch)
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(
        _session_lines("HEAD", 6) + _session_lines("ENDMARK", 2, start=6), encoding="utf-8"
    )
    palace = str(tmp_path / "palace")

    mine_convos(str(convos), palace, wing="w", max_new_bytes=600)
    metas = _metas(palace, str(path))
    assert metas, "the first piece was filed"
    assert all(m.get("source_mtime") is None for m in metas), (
        "a partial pass stamps no source_mtime"
    )
    assert not any("ENDMARK" in d for d in _docs(palace, str(path))), (
        "the piece stopped before the end"
    )

    for _ in range(40):  # an unchanged file: bounded passes resume until the read is whole
        mine_convos(str(convos), palace, wing="w", max_new_bytes=600)
        if any("ENDMARK" in d for d in _docs(palace, str(path))):
            break
    assert any("ENDMARK" in d for d in _docs(palace, str(path))), "the resumed reads reach the end"
    mine_convos(str(convos), palace, wing="w")
    metas = _metas(palace, str(path))
    assert metas and _stamped(metas, os.path.getmtime(path)), (
        "the whole read stamps the file's mtime"
    )


def test_a_failed_checkpoint_save_reads_again_and_stamps_the_second_reads_fstat(
    tmp_path, monkeypatch
):
    """xreview r1 on #805 #2/#4: a bounded piece that left no checkpoint is read again whole. The file grows between
    the two reads: the stamp and the content are both the second read's."""
    jc = _checkpointed(tmp_path, monkeypatch)
    convos = tmp_path / "convos"
    convos.mkdir()
    path = convos / f"{uuid.uuid4()}.jsonl"
    path.write_text(_session_lines("FIRST", 6), encoding="utf-8")
    palace = str(tmp_path / "palace")
    real = jc._read
    calls = []

    def unsaved_then_grow(source_file, verbatim, save, max_new_bytes, stat_out=None):
        calls.append(max_new_bytes)
        result, partial, saved = real(source_file, verbatim, save, max_new_bytes, stat_out)
        if len(calls) == 1:
            first = stat_out["mtime"]
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(_session_lines("GROWN", 2, start=6))
            os.utime(path, (first + 5, first + 5))
            return result, True, False  # a piece whose checkpoint was not saved
        return result, partial, saved

    monkeypatch.setattr(jc, "_read", unsaved_then_grow)
    mine_convos(str(convos), palace, wing="w", max_new_bytes=600)
    assert calls == [600, 0], "read again without the bound"
    metas = _metas(palace, str(path))
    assert any("GROWN" in d for d in _docs(palace, str(path))), "the second read's content is filed"
    assert metas and _stamped(metas, os.path.getmtime(path)), (
        "stamped with the second read's fstat mtime"
    )


def test_the_stub_check_refuses_any_lambda_that_is_not_conftests_stub(monkeypatch):
    """The check names conftest's own stub object, not the ``<lambda>`` name any lambda shares."""
    import mempalace.backends.embedding_wrapper as embedding_wrapper

    _assert_embedding_stub_kept()  # the real stub passes
    monkeypatch.setattr(embedding_wrapper, "_embed_texts", lambda texts, **_: [[0.0]] * len(texts))
    with pytest.raises(AssertionError, match="embedding stub was undone"):
        _assert_embedding_stub_kept()
