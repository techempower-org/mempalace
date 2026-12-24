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

    assert embedding_wrapper._embed_texts.__name__ == "<lambda>", (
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
