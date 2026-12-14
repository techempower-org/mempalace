"""Incremental mine of a growing Claude Code transcript (flow row a6cabee8).

A re-mine resumes the .jsonl parse at the last complete line it read and
reads only the bytes after it. Every test here holds the resumed result to
the full read of the same bytes: ``normalize_conversations`` +
``_extract_authored_at`` for the parse, and a full mine into a fresh palace
for the drawers (ids and text).

Fixtures are fake sessions built at run time.
"""

import json
import os
import stat

import chromadb
import pytest

from mempalace import convo_miner
from mempalace import jsonl_checkpoint as jc
from mempalace.convo_miner import _extract_authored_at, mine_convos
from mempalace.normalize import normalize_conversations


def _line(obj) -> bytes:
    return json.dumps(obj).encode("utf-8")


def _ts(i: int) -> str:
    return f"2026-12-01T{i // 3600:02d}:{(i // 60) % 60:02d}:{i % 60:02d}Z"


def _session_lines(n: int = 24, marker: str = "TOPIC") -> list:
    """Raw lines (each ending in a line break) of a fake Claude Code session
    with the shapes a resumed parse has to carry across a cut: a BOM, CRLF and
    lone-CR line ends, invalid UTF-8 in and outside a string, blank and
    non-JSON lines, tool_use ids whose results come lines later, and
    assistant turns that merge across lines."""
    out = []
    t = 0
    for i in range(n):
        t += 7
        out.append(
            _line(
                {
                    "type": "user",
                    "timestamp": _ts(t),
                    "message": {
                        "content": f"Question {i} about {marker}: how does the {marker} "
                        f"part number {i} behave when the session keeps growing?"
                    },
                }
            )
            + (b"\r\n" if i % 5 == 1 else b"\n")
        )
        tool_id = f"toolu_{marker}_{i}"
        out.append(
            _line(
                {
                    "type": "assistant",
                    "timestamp": _ts(t + 1),
                    "message": {
                        "content": [
                            {"type": "text", "text": f"Looking at {marker} {i} first."},
                            {
                                "type": "tool_use",
                                "id": tool_id,
                                "name": "Bash" if i % 2 else "Grep",
                                "input": {"command": f"ls part{i}", "pattern": f"p{i}"},
                            },
                        ]
                    },
                }
            )
            + b"\n"
        )
        if i % 4 == 2:
            out.append(b"\n")
            out.append(b"this line is not json at all\n")
        out.append(
            _line(
                {
                    "type": "user",
                    "timestamp": _ts(t + 2),
                    "message": {
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_id,
                                "content": "\n".join(f"out {i}.{k}" for k in range(30)),
                            }
                        ]
                    },
                }
            )
            + b"\n"
        )
        second = _line(
            {
                "type": "assistant",
                "timestamp": _ts(t + 3),
                "message": {"content": f"Answer {i}: the {marker} detail settles it here."},
            }
        )
        if i % 6 == 3:
            # a lone CR: universal newlines split this into two lines
            third = _line(
                {
                    "type": "assistant",
                    "timestamp": _ts(t + 4),
                    "message": {"content": f"And a follow-up on {marker} {i}."},
                }
            )
            out.append(second + b"\r" + third + b"\n")
        else:
            out.append(second + b"\n")
        if i % 7 == 4:
            # invalid UTF-8 inside a string: 'replace' and 'ignore' both parse it
            out.append(
                b'{"type":"user","timestamp":"'
                + _ts(t + 5).encode()
                + b'","message":{"content":"odd \xff\xfe bytes in '
                + marker.encode()
                + b'"}}\n'
            )
        if i == 9:
            # invalid UTF-8 outside a string: only the 'ignore' decode (the
            # authored_at pass) parses it, and its timestamp is the newest
            out.append(b'\xff{"type":"noise","timestamp":"2026-12-31T23:59:59Z"}\n')
    out[0] = b"\xef\xbb\xbf" + out[0]
    return out


def _full(path):
    convs = normalize_conversations(str(path))
    return (convs[0] if convs else None), _extract_authored_at(str(path))


@pytest.fixture
def cp_dir(tmp_path, monkeypatch):
    d = tmp_path / "checkpoints"
    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(d))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 0)
    return d


@pytest.fixture
def fed(monkeypatch):
    """Count the raw bytes the incremental reader parses."""
    counter = {"bytes": 0}
    inner = jc._feed_line

    def counting(fold, tsfold, raw, at_start):
        counter["bytes"] += len(raw)
        return inner(fold, tsfold, raw, at_start)

    monkeypatch.setattr(jc, "_feed_line", counting)
    return counter


def _checkpoint_offset(path):
    import gzip

    with gzip.open(jc.checkpoint_path(str(path), False), "rt") as fh:
        return json.load(fh)["offset"]


def test_resume_at_every_line_equals_a_full_read(tmp_path, cp_dir, fed):
    lines = _session_lines(10)
    data = b"".join(lines)
    path = tmp_path / "s.jsonl"
    cut = 0
    for k in range(2, len(lines)):
        cut += len(lines[k - 2])
        path.write_bytes(data[:cut])
        jc.drop_checkpoint(str(path))
        first = jc.read_claude_code_jsonl(str(path))
        if first is None:
            continue  # fewer than two messages so far: the full readers decide
        assert first == _full(path)
        assert _checkpoint_offset(path) == cut
        with open(path, "ab") as fh:  # same inode, appended
            fh.write(data[cut:])
        fed["bytes"] = 0
        assert jc.read_claude_code_jsonl(str(path)) == _full(path), f"cut after line {k - 2}"
        assert fed["bytes"] == len(data) - cut, "the resumed read re-parsed earlier bytes"


def test_partial_last_line_is_parsed_but_not_consumed(tmp_path, cp_dir, fed):
    data = b"".join(_session_lines(8))
    path = tmp_path / "s.jsonl"
    # cut inside a line, and inside a multi-byte sequence of the BOM-free middle
    mid = data.index(b"Answer 5")
    last_lf = data.rindex(b"\n", 0, mid) + 1
    path.write_bytes(data[:mid])
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert _checkpoint_offset(path) == last_lf, "a partial line must not be checkpointed"
    with open(path, "ab") as fh:
        fh.write(data[mid:])
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data) - last_lf


def test_a_partial_line_that_is_complete_json_counts_now_and_once(tmp_path, cp_dir):
    lines = _session_lines(6)
    data = b"".join(lines)
    path = tmp_path / "s.jsonl"
    path.write_bytes(data[:-1])  # the last line without its line feed
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    with open(path, "ab") as fh:
        fh.write(b"\n")
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)


def _line_start(data: bytes, needle: bytes) -> int:
    """Offset of the start of the line holding ``needle``."""
    return data.rindex(b"\n", 0, data.index(needle)) + 1


def _prime(path, data, cut):
    path.write_bytes(data[:cut])
    assert jc.read_claude_code_jsonl(str(path)) is not None
    assert os.path.exists(jc.checkpoint_path(str(path), False))


def test_a_file_replaced_by_rename_is_read_in_full(tmp_path, cp_dir, fed):
    data = b"".join(_session_lines(12))
    other = b"".join(_session_lines(12, marker="SCRUBBED"))
    path = tmp_path / "s.jsonl"
    cut = _line_start(data, b"Question 8")
    _prime(path, data, cut)
    # same length prefix, same bytes even, but a new inode (vault_scrub's rename)
    tmp = tmp_path / ".s.jsonl.new"
    tmp.write_bytes(data[:cut] + other[cut:])
    os.replace(tmp, path)
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == path.stat().st_size


def test_a_truncated_file_is_read_in_full(tmp_path, cp_dir, fed):
    data = b"".join(_session_lines(12))
    path = tmp_path / "s.jsonl"
    _prime(path, data, _line_start(data, b"Question 9"))
    with open(path, "r+b") as fh:  # same inode, shorter than the offset
        fh.truncate(data.index(b"Question 4"))
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == path.stat().st_size


@pytest.mark.parametrize("where", ["head", "tail", "middle"])
def test_a_file_rewritten_in_place_is_read_in_full(tmp_path, cp_dir, fed, where):
    data = b"".join(_session_lines(12))
    path = tmp_path / "s.jsonl"
    cut = _line_start(data, b"Question 9")
    _prime(path, data, cut)
    # same inode, same length, one sampled window changed, then appended
    at = {"head": 40, "tail": cut - 30, "middle": cut // 2}[where]
    changed = bytearray(data)
    changed[at : at + 6] = b"XXXXXX" if data[at : at + 6] != b"XXXXXX" else b"YYYYYY"
    with open(path, "r+b") as fh:
        fh.write(bytes(changed[:cut]))
        fh.write(bytes(changed[cut:]))
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data)


def test_a_changed_parser_invalidates_the_checkpoint(tmp_path, cp_dir, fed, monkeypatch):
    data = b"".join(_session_lines(8))
    path = tmp_path / "s.jsonl"
    _prime(path, data, _line_start(data, b"Question 5"))
    monkeypatch.setattr(jc, "_parser_id_cache", "another-parser")
    path.write_bytes(data)
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data)


def test_verbatim_has_its_own_checkpoint(tmp_path, cp_dir):
    data = b"".join(_session_lines(8))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data[: data.index(b"Question 5")])
    jc.read_claude_code_jsonl(str(path), verbatim=False)
    assert not os.path.exists(jc.checkpoint_path(str(path), True))
    with open(path, "ab") as fh:
        fh.write(data[data.index(b"Question 5") :])
    got = jc.read_claude_code_jsonl(str(path), verbatim=True)
    assert got[0] == normalize_conversations(str(path), verbatim=True)[0]


def test_checkpoint_is_private_and_dropped_on_request(tmp_path, cp_dir):
    data = b"".join(_session_lines(6))
    path = tmp_path / "s.jsonl"
    _prime(path, data, len(data))
    cp = jc.checkpoint_path(str(path), False)
    assert stat.S_IMODE(os.stat(cp).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(cp_dir).st_mode) == 0o700
    jc.drop_checkpoint(str(path))
    assert not os.path.exists(cp)
    jc.drop_checkpoint(str(path))  # absent: no error


def test_small_files_get_no_checkpoint(tmp_path, cp_dir, monkeypatch):
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 10**9)
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert not os.path.exists(jc.checkpoint_path(str(path), False))


def test_other_formats_fall_through_to_the_full_readers(tmp_path, cp_dir):
    path = tmp_path / "other.jsonl"
    path.write_text("\n".join(json.dumps({"x": i}) for i in range(50)) + "\n")
    assert jc.read_claude_code_jsonl(str(path)) is None
    txt = tmp_path / "s.txt"
    txt.write_text("> q\nanswer\n\n> q2\nanswer2\n\n> q3\nanswer3\n")
    assert jc.read_claude_code_jsonl(str(txt)) is None


def test_a_corrupt_checkpoint_is_dropped(tmp_path, cp_dir):
    data = b"".join(_session_lines(6))
    path = tmp_path / "s.jsonl"
    _prime(path, data, len(data))
    cp = jc.checkpoint_path(str(path), False)
    with open(cp, "wb") as fh:
        fh.write(b"not gzip")
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)


# ── the drawers ───────────────────────────────────────────────────────────


def _drawers(palace_path):
    col = chromadb.PersistentClient(path=palace_path).get_collection("mempalace_drawers")
    got = col.get(include=["documents", "metadatas"])
    return {
        i: (d, m.get("authored_at"))
        for i, d, m in zip(got["ids"], got["documents"], got["metadatas"])
        if m.get("ingest_mode") == "convos"
    }


def _bump(path, t):
    os.utime(path, (t, t))


def test_mine_prefix_then_append_files_the_drawers_of_a_full_mine(
    tmp_path, cp_dir, fed, monkeypatch
):
    data = b"".join(_session_lines(30))
    cut = _line_start(data, b"Question 17")
    t0 = 1_900_000_000

    # A: one full mine of the whole transcript
    full_dir = tmp_path / "a" / "convos"
    full_dir.mkdir(parents=True)
    (full_dir / "session.jsonl").write_bytes(data)
    _bump(full_dir / "session.jsonl", t0 + 100)
    mine_convos(str(full_dir), str(tmp_path / "a" / "palace"), wing="test")
    jc.drop_checkpoint(str(full_dir / "session.jsonl"))

    # B: the same path name, mined at the cut, then appended (same inode) and re-mined
    inc_dir = tmp_path / "b" / "convos"
    inc_dir.mkdir(parents=True)
    path = inc_dir / "session.jsonl"
    path.write_bytes(data[:cut])
    _bump(path, t0)
    mine_convos(str(inc_dir), str(tmp_path / "b" / "palace"), wing="test")
    assert _checkpoint_offset(path) == cut
    with open(path, "ab") as fh:
        fh.write(data[cut:])
    _bump(path, t0 + 100)

    def no_full_read(*a, **k):
        raise AssertionError("the re-mine read the whole transcript")

    monkeypatch.setattr(convo_miner, "_extract_authored_at", no_full_read)
    monkeypatch.setattr(convo_miner, "normalize_conversations", no_full_read)
    fed["bytes"] = 0
    mine_convos(str(inc_dir), str(tmp_path / "b" / "palace"), wing="test")
    assert fed["bytes"] == len(data) - cut

    full = _drawers(str(tmp_path / "a" / "palace"))
    inc = _drawers(str(tmp_path / "b" / "palace"))
    assert len(full) >= 10
    # drawer ids hash the source path, which differs between a/ and b/: compare
    # by the position in the id (source|mode|chunk_index) and the exact text
    assert sorted(v for v in full.values()) == sorted(v for v in inc.values())
    assert len(full) == len(inc)


def test_mine_resumed_drawer_ids_equal_a_full_mine_of_the_same_path(tmp_path, cp_dir, monkeypatch):
    data = b"".join(_session_lines(30))
    cut = _line_start(data, b"Question 21")
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    path = convo_dir / "session.jsonl"

    path.write_bytes(data[:cut])
    _bump(path, 1_900_000_000)
    mine_convos(str(convo_dir), str(tmp_path / "inc"), wing="test")
    with open(path, "ab") as fh:
        fh.write(data[cut:])
    _bump(path, 1_900_000_100)
    mine_convos(str(convo_dir), str(tmp_path / "inc"), wing="test")
    inc = _drawers(str(tmp_path / "inc"))

    # the same file, same path, mined in full into a fresh palace
    jc.drop_checkpoint(str(path))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 10**12)
    mine_convos(str(convo_dir), str(tmp_path / "full"), wing="test")
    full = _drawers(str(tmp_path / "full"))

    assert len(full) >= 10
    assert inc == full  # same ids, same text, same authored_at


def test_a_checkpoint_untouched_for_30_days_is_pruned(tmp_path, cp_dir):
    old_path = tmp_path / "old.jsonl"
    new_path = tmp_path / "new.jsonl"
    data = b"".join(_session_lines(6))
    _prime(old_path, data, len(data))
    old_cp = jc.checkpoint_path(str(old_path), False)
    stray = cp_dir / "x.json.gz.123.tmp"
    stray.write_bytes(b"")
    long_ago = 1_000_000_000
    os.utime(old_cp, (long_ago, long_ago))
    os.utime(stray, (long_ago, long_ago))
    _prime(new_path, data, len(data))  # any write prunes
    assert not os.path.exists(old_cp)
    assert not stray.exists()
    assert os.path.exists(jc.checkpoint_path(str(new_path), False))
