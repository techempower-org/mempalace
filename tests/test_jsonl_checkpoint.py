"""Incremental mine of a growing Claude Code transcript (flow row a6cabee8).

A re-mine resumes the .jsonl parse at the last complete line it read and
reads only the bytes after it. Every test here holds the resumed result to
the full read of the same bytes: ``normalize_conversations`` +
``_extract_authored_at`` for the parse, and a full mine into a fresh palace
for the drawers (ids and text).

Fixtures are fake sessions built at run time.
"""

import gzip
import json
import os
import stat
from pathlib import Path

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


def _split(blob):
    """(header, the pieces' bytes, MAC) of a format-3 record: a magic line, a
    JSON header line, the pieces, a line feed and the MAC."""
    assert blob.startswith(jc._MAGIC)
    nl = blob.index(b"\n", len(jc._MAGIC))
    end = len(blob) - 1 - jc._MAC_HEX
    assert blob[end : end + 1] == b"\n"
    return json.loads(blob[len(jc._MAGIC) : nl]), blob[nl + 1 : end], blob[end + 1 :]


def _record(path, verbatim=False):
    """The stored record's header."""
    return _split(gzip.decompress(Path(jc.checkpoint_path(str(path), verbatim)).read_bytes()))[0]


def _checkpoint_offset(path):
    return _record(path)["offset"]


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


# ── round 2 (xreview r1 on #698): the store is private, authentic, locked, expiring ──


def _forge(path, mutate, *, remac=True, verbatim=False, body=None):
    """Rewrite the stored record's header through ``mutate(rec)`` (and its
    pieces' bytes through ``body(data)``); re-signed with the directory key
    when ``remac``, else keeping the old MAC."""
    import hashlib
    import hmac

    cp = Path(jc.checkpoint_path(str(path), verbatim))
    rec, data, mac = _split(gzip.decompress(cp.read_bytes()))
    mutate(rec)
    if body is not None:
        data = body(data)
    signed = jc._MAGIC + json.dumps(rec, separators=(",", ":")).encode("ascii") + b"\n" + data
    if remac:
        key = (cp.parent / jc._KEY_NAME).read_bytes()
        mac = hmac.new(key, signed + b"\n", hashlib.sha256).hexdigest().encode()
    cp.write_bytes(gzip.compress(signed + b"\n" + mac))  # keeps 0600


def _two_part(tmp_path, n=10, needle=b"Question 6"):
    data = b"".join(_session_lines(n))
    path = tmp_path / "s.jsonl"
    cut = _line_start(data, needle)
    _prime(path, data, cut)
    with open(path, "ab") as fh:
        fh.write(data[cut:])
    return path, data, cut


def test_a_directory_others_can_read_is_not_used(tmp_path, cp_dir, fed):
    cp_dir.mkdir(mode=0o755)
    os.chmod(cp_dir, 0o755)
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(8)))
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert list(cp_dir.iterdir()) == [], "nothing may be written to a directory others can read"


def test_a_symlinked_directory_is_not_used(tmp_path, monkeypatch, fed):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(link))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 0)
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(8)))
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert list(real.iterdir()) == []


def test_a_symlinked_checkpoint_is_not_followed(tmp_path, cp_dir, fed):
    path, data, cut = _two_part(tmp_path)
    cp = Path(jc.checkpoint_path(str(path), False))
    elsewhere = tmp_path / "elsewhere.ckpt"
    os.replace(cp, elsewhere)
    cp.symlink_to(elsewhere)
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data), "a symlinked checkpoint must not be loaded"
    assert elsewhere.exists(), "the link target is never touched"


@pytest.mark.parametrize("how", ["mode", "hardlink"])
def test_a_checkpoint_not_private_is_not_loaded(tmp_path, cp_dir, fed, how):
    path, data, cut = _two_part(tmp_path)
    cp = jc.checkpoint_path(str(path), False)
    if how == "mode":
        os.chmod(cp, 0o644)
    else:
        os.link(cp, tmp_path / "second-name")
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data)


def test_a_temp_name_that_exists_is_never_written_through(tmp_path, cp_dir, monkeypatch):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(8)))
    jc.drop_checkpoint(str(path))  # creates the directory and the lock
    jc.read_claude_code_jsonl(str(path))  # creates the key
    jc.drop_checkpoint(str(path))
    outside = tmp_path / "outside"
    outside.write_bytes(b"keep me")
    monkeypatch.setattr(jc.secrets, "token_hex", lambda n: "fixed")
    os.link(outside, cp_dir / ".fixed.tmp")
    with open(path, "ab") as fh:
        fh.write(_line({"type": "user", "message": {"content": "one more"}}) + b"\n")
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert outside.read_bytes() == b"keep me"
    assert not os.path.exists(jc.checkpoint_path(str(path), False))


def test_threads_reading_one_transcript_leave_one_good_checkpoint(tmp_path, cp_dir):
    import threading

    path, data, cut = _two_part(tmp_path)
    want = _full(path)
    got = []
    threads = [
        threading.Thread(target=lambda: got.append(jc.read_claude_code_jsonl(str(path))))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == [want] * 8
    assert _checkpoint_offset(path) == len(data)
    assert [p.name for p in cp_dir.iterdir() if p.name.endswith(".tmp")] == []


def test_a_record_changed_without_the_key_is_dropped(tmp_path, cp_dir, fed):
    path, data, cut = _two_part(tmp_path)

    def invent(rec):
        rec["open"][0][1] = "INVENTED"
        rec["latest"] = "2099-01-01T00:00:00Z"

    _forge(path, invent, remac=False)
    fed["bytes"] = 0
    got = jc.read_claude_code_jsonl(str(path))
    assert got == _full(path)
    assert "INVENTED" not in got[0]
    assert fed["bytes"] == len(data)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["open"].append([7, "x"]),
        lambda r: r["open"].append(["system", "x"]),
        lambda r: r["open"].append(["user", 3]),
        lambda r: r["open"].extend([["user", "x"], ["assistant", "y"]]),  # three open messages
        lambda r: r["pieces"].append(["x", 0]),
        lambda r: r["pieces"].append(["l", -1]),
        lambda r: r["pieces"].append(["u", 0]),  # an empty user turn
        lambda r: r["pieces"].append(["l", 1.5]),
        lambda r: r["pieces"].append(["h", 0]),  # an empty harness turn
        lambda r: r.pop("open_harness"),
        lambda r: r.__setitem__("open_harness", {}),
        lambda r: r["open_harness"].append(True),
        lambda r: r["open_harness"].append(-1),
        lambda r: r["open_harness"].append(len(r["open"])),
        lambda r: r["pieces"][0].__setitem__(1, r["pieces"][0][1] + 1),  # lengths past the pieces
        lambda r: r.pop("pieces"),
        lambda r: r.__setitem__("latest", 5),
        lambda r: r["tool_use_map"].append([["a"], "Bash"]),
        lambda r: r.__setitem__("offset", "12"),
        lambda r: r.__setitem__("saved_at", "now"),
        lambda r: r.pop("tool_use_map"),
    ],
)
def test_a_signed_record_with_a_bad_schema_is_dropped(tmp_path, cp_dir, fed, mutate):
    path, data, cut = _two_part(tmp_path)
    _forge(path, mutate)
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data)


def test_pieces_changed_without_the_key_are_dropped(tmp_path, cp_dir, fed):
    path, data, cut = _two_part(tmp_path)
    _forge(path, lambda r: None, remac=False, body=lambda b: b.replace(b"Question", b"INVENTED"))
    fed["bytes"] = 0
    got = jc.read_claude_code_jsonl(str(path))
    assert got == _full(path)
    assert "INVENTED" not in got[0]
    assert fed["bytes"] == len(data)


def test_a_signed_piece_that_is_not_utf8_is_dropped(tmp_path, cp_dir, fed):
    path, data, cut = _two_part(tmp_path)

    def bad(rec):
        rec["pieces"].append(["l", 2])

    _forge(path, bad, body=lambda b: b + b"\xff\xfe")
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data)


def test_a_record_over_the_size_bound_is_dropped(tmp_path, cp_dir, fed, monkeypatch):
    path, data, cut = _two_part(tmp_path)
    monkeypatch.setattr(jc, "_decompressed_cap", lambda size: 64)
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data)


def test_no_checkpoint_is_saved_for_an_inode_the_path_no_longer_names(
    tmp_path, cp_dir, monkeypatch
):
    # a miner reading the old file while it is replaced (a scrub's rename) must not publish its text
    data = b"".join(_session_lines(10))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    inner = jc._feed_line
    state = {"done": False}

    def replace_mid_read(fold, tsfold, raw, at_start):
        if not state["done"]:
            state["done"] = True
            fresh = tmp_path / ".fresh"
            fresh.write_bytes(data.replace(b"TOPIC", b"SCRUBD"))
            os.replace(fresh, path)
        return inner(fold, tsfold, raw, at_start)

    monkeypatch.setattr(jc, "_feed_line", replace_mid_read)
    jc.read_claude_code_jsonl(str(path))
    assert not os.path.exists(jc.checkpoint_path(str(path), False))


def test_a_mine_saves_nothing_while_a_rewriter_holds_the_lock(tmp_path, cp_dir, monkeypatch):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(8)))
    monkeypatch.setattr(jc, "MINE_LOCK_TIMEOUT_S", 0.1)
    with jc.checkpoint_dropped(str(path)):
        assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert not os.path.exists(jc.checkpoint_path(str(path), False))


def test_a_failed_drop_is_reported(tmp_path, cp_dir, monkeypatch, caplog):
    path, data, cut = _two_part(tmp_path)

    def fail(dfd, source_file):
        raise PermissionError("no")

    monkeypatch.setattr(jc, "_drop_in", fail)
    with caplog.at_level("WARNING"):
        assert jc.drop_checkpoint(str(path)) is False
    assert "removal failed" in caplog.text
    with pytest.raises(jc.CheckpointDropFailed):
        with jc.checkpoint_dropped(str(path)):
            pass


def test_an_expired_checkpoint_is_dropped_on_load(tmp_path, cp_dir, fed):
    path, data, cut = _two_part(tmp_path)
    _forge(path, lambda r: r.__setitem__("saved_at", r["saved_at"] - jc.STALE_AFTER_S - 1))
    fed["bytes"] = 0
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert fed["bytes"] == len(data), "an expired checkpoint was loaded"


def test_every_mine_prunes_old_checkpoints(tmp_path, cp_dir):
    data = b"".join(_session_lines(6))
    other = tmp_path / "other.jsonl"
    _prime(other, data, len(data))
    old_cp = jc.checkpoint_path(str(other), False)
    os.utime(old_cp, (1_000_000_000, 1_000_000_000))
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    (convo_dir / "notes.txt").write_text(
        "> q\nanswer one\n\n> q2\nanswer two\n\n> q3\nanswer three\n"
    )
    mine_convos(str(convo_dir), str(tmp_path / "palace"), wing="test")
    assert not os.path.exists(old_cp), "a mine that saved nothing must still prune"


# ── round 3 (xreview r2 on #698): lock files are kept and validated; drops are synced ──


def _lock_path(cp_dir, path):
    return cp_dir / (jc._stem(str(path)) + jc._LOCK_SUFFIX)


def test_prune_never_removes_a_lock_file(tmp_path, cp_dir):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    assert jc.drop_checkpoint(str(path))  # creates the directory and the lock file
    lock = _lock_path(cp_dir, path)
    ino = lock.stat().st_ino
    os.utime(lock, (1_000_000_000, 1_000_000_000))
    far = 4_000_000_000
    jc.prune_checkpoints(now=far)
    jc.prune_checkpoints(now=far)
    assert lock.exists() and lock.stat().st_ino == ino, "a lock file was pruned"


def test_two_pruners_a_miner_and_a_scrubber_never_hold_one_lock_together(tmp_path, cp_dir):
    # xreview r2's interleaving: an old lock, pruners around a miner that holds it
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    assert jc.drop_checkpoint(str(path))
    lock = _lock_path(cp_dir, path)
    os.utime(lock, (1_000_000_000, 1_000_000_000))
    far = 4_000_000_000
    jc.prune_checkpoints(now=far)  # pruner A
    with jc._source_lock(str(path), 1.0):  # the miner
        jc.prune_checkpoints(now=far)  # pruner B
        with pytest.raises(jc.CheckpointBusy):  # the scrubber
            with jc.checkpoint_dropped(str(path), timeout=0.1):
                pass
    with jc.checkpoint_dropped(str(path), timeout=0.1):  # free once the miner is done
        pass


def _bad_lock(cp_dir, path, how, tmp_path):
    assert jc.drop_checkpoint(str(path))
    lock = _lock_path(cp_dir, path)
    if how == "mode":
        os.chmod(lock, 0o644)
    elif how == "fifo":
        lock.unlink()
        os.mkfifo(lock, 0o600)
    elif how == "hardlink":
        os.link(lock, tmp_path / "second-name")
    elif how == "symlink":
        lock.unlink()
        target = tmp_path / "target"
        target.write_bytes(b"")
        os.chmod(target, 0o600)
        lock.symlink_to(target)


@pytest.mark.parametrize("how", ["mode", "hardlink", "symlink"])
def test_a_lock_file_that_is_not_private_is_refused(tmp_path, cp_dir, how):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    _bad_lock(cp_dir, path, how, tmp_path)
    with pytest.raises(jc.CheckpointError, match="lock is not private"):
        with jc._source_lock(str(path), 0.1):
            pass
    # the miner still reads the file (in full, one pass) and stores nothing
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert not os.path.exists(jc.checkpoint_path(str(path), False))


def test_a_new_lock_file_is_0600_whatever_the_umask(tmp_path, cp_dir):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    jc.drop_checkpoint(str(path))  # the directory exists first
    _lock_path(cp_dir, path).unlink()
    old = os.umask(0o277)
    try:
        assert jc.drop_checkpoint(str(path))
    finally:
        os.umask(old)
    assert stat.S_IMODE(_lock_path(cp_dir, path).stat().st_mode) == 0o600


def test_a_drop_is_synced_before_the_caller_proceeds(tmp_path, cp_dir, monkeypatch):
    path, data, cut = _two_part(tmp_path)
    events = []
    real = jc._fsync_dir

    def spy(dfd):
        events.append("dir-fsync")
        return real(dfd)

    monkeypatch.setattr(jc, "_fsync_dir", spy)
    with jc.checkpoint_dropped(str(path)):
        events.append("inside")
    assert events == ["dir-fsync", "inside"]


def test_a_failed_sync_of_the_drop_is_a_failed_drop(tmp_path, cp_dir, monkeypatch):
    path, data, cut = _two_part(tmp_path)

    def fail(dfd):
        raise OSError("fsync failed")

    monkeypatch.setattr(jc, "_fsync_dir", fail)
    with pytest.raises(jc.CheckpointDropFailed):
        with jc.checkpoint_dropped(str(path)):
            pytest.fail("the rewrite must not run")
    assert jc.drop_checkpoint(str(path)) is False


# ── round 4 (xreview r3 on #698): a protected ancestry, no chmod by path, a moved store ──

_LOCK_CHILD = """
import sys
from mempalace import jsonl_checkpoint as jc
try:
    with jc._source_lock(sys.argv[1], 0.5):
        sys.exit(3)
except jc.CheckpointError as exc:
    sys.exit(0 if "lock is not private" in str(exc) else 4)
"""


def test_a_fifo_named_like_a_lock_is_refused_without_hanging(tmp_path, cp_dir):
    # in a child with a bounded wait: an opener that blocks on the FIFO fails the test instead of hanging it
    import subprocess
    import sys

    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    _bad_lock(cp_dir, path, "fifo", tmp_path)
    repo = Path(__file__).resolve().parents[1]
    try:
        done = subprocess.run(
            [sys.executable, "-c", _LOCK_CHILD, str(path)],
            cwd=repo,
            env=dict(os.environ),
            timeout=30,
            capture_output=True,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("opening a FIFO named like a lock blocked")
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-2000:]


def _store_under(tmp_path, monkeypatch, parent_mode):
    parent = tmp_path / "parent"
    parent.mkdir()
    os.chmod(parent, parent_mode)
    store = parent / "cp"
    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(store))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 0)
    return store


@pytest.mark.parametrize("mode", [0o777, 0o775, 0o757])
def test_a_store_under_a_parent_others_can_write_is_refused(tmp_path, monkeypatch, fed, mode):
    store = _store_under(tmp_path, monkeypatch, mode)
    path = tmp_path / "s.jsonl"
    data = b"".join(_session_lines(8))
    path.write_bytes(data)
    with pytest.raises(jc.CheckpointDirUnsafe):
        jc._open_private_dir()
    assert not store.exists(), "the store must not even be created there"
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert not store.exists()
    assert jc.drop_checkpoint(str(path)) is False


def test_a_store_under_a_sticky_shared_parent_is_used(tmp_path, monkeypatch):
    store = _store_under(tmp_path, monkeypatch, 0o1777)
    path = tmp_path / "s.jsonl"
    data = b"".join(_session_lines(8))
    path.write_bytes(data)
    jc.read_claude_code_jsonl(str(path))
    assert os.path.exists(jc.checkpoint_path(str(path), False))
    assert stat.S_IMODE(store.stat().st_mode) == 0o700


def test_a_symlink_among_the_ancestors_is_refused(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(real)
    monkeypatch.setenv("MEMPALACE_MINE_CHECKPOINT_DIR", str(tmp_path / "link" / "cp"))
    with pytest.raises(jc.CheckpointDirUnsafe):
        jc._open_private_dir()
    assert list(real.iterdir()) == []


def test_the_store_is_created_with_fchmod_never_chmod_by_path(tmp_path, cp_dir, monkeypatch):
    def no_chmod(*a, **k):
        raise AssertionError("chmod by path")

    monkeypatch.setattr(jc.os, "chmod", no_chmod)
    old = os.umask(0o277)
    try:
        fd = jc._open_private_dir()
        os.close(fd)
    finally:
        os.umask(old)
    st = cp_dir.lstat()
    assert stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o700


def test_a_moved_store_lets_no_scrub_run_beside_a_miner(tmp_path, cp_dir):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(8)))
    assert jc.drop_checkpoint(str(path))  # the store exists
    miner_fd = os.open(path, os.O_RDONLY)
    scrub_fd = os.open(path, os.O_RDONLY)
    try:
        assert jc._flock_wait(miner_fd, 1.0)  # the miner's transcript lock
        with jc._source_lock(str(path), 1.0):  # and its checkpoint lock
            os.rename(cp_dir, tmp_path / "moved-away")  # the store is moved away
            with pytest.raises(jc.CheckpointBusy):  # a scrub on the replacement store
                with jc.checkpoint_dropped(str(path), timeout=0.1, source_fd=scrub_fd):
                    pytest.fail("the scrub ran beside the miner")
    finally:
        os.close(miner_fd)
        os.close(scrub_fd)


def test_no_checkpoint_is_published_into_a_moved_store(tmp_path, cp_dir, monkeypatch):
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(8)))
    assert jc.drop_checkpoint(str(path))
    moved = tmp_path / "moved-away"
    inner = jc._feed_line
    state = {"done": False}

    def move_mid_read(fold, tsfold, raw, at_start):
        if not state["done"]:
            state["done"] = True
            os.rename(cp_dir, moved)
        return inner(fold, tsfold, raw, at_start)

    monkeypatch.setattr(jc, "_feed_line", move_mid_read)
    assert jc.read_claude_code_jsonl(str(path)) == _full(path)
    assert [p.name for p in moved.iterdir() if p.name.endswith(".ckpt")] == []
    assert not os.path.exists(jc.checkpoint_path(str(path), False))


def test_a_rewrite_stops_if_the_store_moved_before_it(tmp_path, cp_dir, monkeypatch):
    path, data, cut = _two_part(tmp_path)
    real = jc._fsync_dir

    def sync_then_move(dfd):
        real(dfd)
        os.rename(cp_dir, tmp_path / "moved-away")

    monkeypatch.setattr(jc, "_fsync_dir", sync_then_move)
    with pytest.raises(jc.CheckpointDirUnsafe, match="moved"):
        with jc.checkpoint_dropped(str(path)):
            pytest.fail("the rewrite ran after the store moved")


def _swap_open_text(rec):
    # same length, valid UTF-8, schema-valid: only the MAC can tell
    role, text = rec["open"][-1]
    rec["open"][-1] = [role, "X" * len(text)]


def test_a_header_changed_without_the_key_is_dropped(tmp_path, cp_dir, fed):
    """Round 1 review: an equal-length, schema-valid header change with the old MAC kept falls back to a full read."""
    path, data, cut = _two_part(tmp_path)
    _forge(path, _swap_open_text, remac=False)
    fed["bytes"] = 0
    got = jc.read_claude_code_jsonl(str(path))
    assert got == _full(path)
    assert fed["bytes"] == len(data)


def test_the_same_header_change_re_signed_is_used_control(tmp_path, cp_dir, fed):
    """Control for the test above: re-signed with the key, the changed header is read, so that test can see a
    reader that skips the header's MAC."""
    path, data, cut = _two_part(tmp_path)
    _forge(path, _swap_open_text, remac=True)
    fed["bytes"] = 0
    got = jc.read_claude_code_jsonl(str(path))
    assert got != _full(path)
    assert fed["bytes"] < len(data)


# ── a preview (mine --dry-run, save=False) writes nothing to the checkpoint store ──


def _tree(d):
    """Every name under ``d`` with its kind, size and mtime (ns); {} when ``d`` is absent."""
    if not d.exists():
        return {}
    out = {}
    for p in sorted(d.rglob("*")):
        st = p.lstat()
        out[str(p.relative_to(d))] = (stat.S_IFMT(st.st_mode), st.st_size, st.st_mtime_ns)
    return out


def test_a_preview_read_creates_no_store_and_no_lock(tmp_path, cp_dir):
    data = b"".join(_session_lines(8))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    assert jc.read_claude_code_jsonl(str(path), save=False) == _full(path)
    assert not cp_dir.exists(), f"a preview created the store: {_tree(cp_dir)}"


def test_a_preview_read_leaves_an_existing_store_byte_for_byte(tmp_path, cp_dir):
    data = b"".join(_session_lines(6))
    other = tmp_path / "other.jsonl"
    _prime(other, data, len(data))
    old_cp = jc.checkpoint_path(str(other), False)
    path, _, _ = _two_part(tmp_path)  # its own priming read prunes: age the other one after it
    os.utime(old_cp, (1_000_000_000, 1_000_000_000))  # stale: a prune would remove it
    before = _tree(cp_dir)
    assert Path(old_cp).name in {Path(k).name for k in before}
    assert jc.read_claude_code_jsonl(str(path), save=False) == _full(path)
    assert _tree(cp_dir) == before, "a preview pruned, locked or saved in the store"


def test_mine_convos_dry_run_writes_nothing_to_the_store(tmp_path, cp_dir):
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    (convo_dir / "session.jsonl").write_bytes(b"".join(_session_lines(8)))
    mine_convos(str(convo_dir), str(tmp_path / "palace"), wing="test", dry_run=True)
    assert not cp_dir.exists(), f"a dry-run mine created the store: {_tree(cp_dir)}"


# ── a bounded mine: --max-new-bytes ──────────────────────────────────────
# A transcript too large to mine in one pass is mined in pieces: each pass
# parses at most about N new bytes, files that prefix and checkpoints at the
# cut; the next pass resumes there. The pieces end where one full mine ends.


def _boundaries(lines) -> set:
    out, at = {0}, 0
    for raw in lines:
        at += len(raw)
        out.add(at)
    return out


def test_a_bounded_read_stops_at_the_first_line_boundary_past_n_and_resumes_there(
    tmp_path, cp_dir, fed
):
    lines = _session_lines(30)
    data = b"".join(lines)
    bounds = _boundaries(lines)
    longest = max(len(raw) for raw in lines)
    n = len(data) // 3
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    offset, reads = 0, 0
    while True:
        fed["bytes"] = 0
        result, partial = jc.read_bounded(str(path), max_new_bytes=n)
        reads += 1
        cut = _checkpoint_offset(path)
        assert cut in bounds, "the checkpoint is not at a line boundary"
        assert fed["bytes"] == cut - offset, "a bounded read parsed bytes outside its piece"
        assert cut - offset >= min(n, len(data) - offset)
        assert cut - offset < n + longest, "the read went past the first line boundary past N"
        # each piece's result is the full read of the transcript up to its cut
        head = tmp_path / f"head{reads}" / "s.jsonl"
        head.parent.mkdir()
        head.write_bytes(data[:cut])
        assert result == _full(head)
        assert partial == (cut < len(data))
        offset = cut
        if not partial:
            break
        assert reads < 10
    assert 3 <= reads <= 4
    assert result == _full(path)


def test_a_bound_of_zero_reads_the_whole_file(tmp_path, cp_dir):
    data = b"".join(_session_lines(12))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    assert jc.read_bounded(str(path), max_new_bytes=0) == (_full(path), False)
    assert _checkpoint_offset(path) == len(data)


def test_a_bounded_read_that_cannot_save_reads_the_whole_file(tmp_path, cp_dir):
    # no checkpoint means no place to resume: a piece would be read again forever
    data = b"".join(_session_lines(12))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    assert jc.read_bounded(str(path), max_new_bytes=len(data) // 4, save=False) == (
        _full(path),
        False,
    )


def test_a_bounded_read_whose_save_publishes_nothing_reads_the_whole_file(
    tmp_path, cp_dir, monkeypatch
):
    # _save returns False without raising when the path no longer names the inode read (or the store
    # moved): no checkpoint, so the cut piece must not come back as a resumable partial (xreview #779 r1).
    data = b"".join(_session_lines(30))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    monkeypatch.setattr(jc, "_save", lambda *a, **k: False)
    assert jc.read_bounded(str(path), max_new_bytes=len(data) // 3) == (_full(path), False)


def _phase_file(tmp_path, monkeypatch):
    p = tmp_path / "phase.json"
    monkeypatch.setenv("MEMPALACE_MINE_PHASE_FILE", str(p))
    return p


def test_bounded_mines_of_an_unchanged_file_reach_the_drawers_of_one_full_mine(
    tmp_path, cp_dir, fed, monkeypatch
):
    data = b"".join(_session_lines(30))
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    path = convo_dir / "session.jsonl"
    path.write_bytes(data)
    _bump(path, 1_900_000_000)  # the file never changes between the passes
    phase = _phase_file(tmp_path, monkeypatch)
    n = len(data) // 3
    passes = 0
    while True:
        mine_convos(str(convo_dir), str(tmp_path / "inc"), wing="test", max_new_bytes=n)
        passes += 1
        done = json.loads(phase.read_text())
        assert done["phase"] == "done"
        if not done["partial_files"]:
            break
        assert done["partial_files"] == 1
        assert passes < 10
    assert 3 <= passes <= 4
    # whole now: the next bounded mine skips the file without reading it
    fed["bytes"] = 0
    mine_convos(str(convo_dir), str(tmp_path / "inc"), wing="test", max_new_bytes=n)
    assert fed["bytes"] == 0
    assert json.loads(phase.read_text())["partial_files"] == 0
    inc = _drawers(str(tmp_path / "inc"))

    jc.drop_checkpoint(str(path))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 10**12)
    mine_convos(str(convo_dir), str(tmp_path / "full"), wing="test")
    full = _drawers(str(tmp_path / "full"))
    assert len(full) >= 10
    assert inc == full  # same ids, same text, same authored_at


def test_a_bounded_mine_never_removes_drawers_past_its_cut(tmp_path, cp_dir, monkeypatch):
    # the checkpoint can be behind the drawers (pruned, refused, an older
    # format): a piece then covers less than the palace already holds
    data = b"".join(_session_lines(30))
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    path = convo_dir / "session.jsonl"
    path.write_bytes(data)
    _bump(path, 1_900_000_000)
    palace = str(tmp_path / "palace")
    mine_convos(str(convo_dir), palace, wing="test")
    before = _drawers(palace)
    assert len(before) >= 10

    jc.drop_checkpoint(str(path))
    _bump(path, 1_900_000_100)
    phase = _phase_file(tmp_path, monkeypatch)
    mine_convos(str(convo_dir), palace, wing="test", max_new_bytes=len(data) // 3)
    assert json.loads(phase.read_text())["partial_files"] == 1
    assert set(before) <= set(_drawers(palace)), "a partial mine removed drawers past its cut"

    mine_convos(str(convo_dir), palace, wing="test")
    assert _drawers(palace) == before


def test_the_cli_passes_max_new_bytes_to_the_convo_miner():
    import argparse
    from unittest.mock import patch

    from mempalace.cli import cmd_mine

    args = argparse.Namespace(
        dir="/chats",
        palace=None,
        mode="convos",
        wing="w",
        agent="me",
        limit=0,
        dry_run=False,
        no_gitignore=False,
        include_ignored=[],
        extract="exchange",
        include_subagents=False,
        max_new_bytes=64 * 1024 * 1024,
    )
    with (
        patch("mempalace.cli.MempalaceConfig") as cfg,
        patch("mempalace.convo_miner.mine_convos") as mock_mine,
    ):
        cfg.return_value.palace_path = "/fake/palace"
        cfg.return_value.daemon_strict = False
        cmd_mine(args)
    assert mock_mine.call_args.kwargs["max_new_bytes"] == 64 * 1024 * 1024


def test_a_bounded_read_of_a_file_too_small_to_checkpoint_reads_it_once_in_full(
    tmp_path, cp_dir, fed, monkeypatch
):
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 10**12)
    data = b"".join(_session_lines(12))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    assert jc.read_bounded(str(path), max_new_bytes=len(data) // 4) == (_full(path), False)
    assert fed["bytes"] == len(data), "the bound applied to a read that could not save"


def test_a_bounded_read_whose_checkpoint_write_fails_reads_the_whole_file(
    tmp_path, cp_dir, monkeypatch
):
    def failing_save(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(jc, "_save", failing_save)
    data = b"".join(_session_lines(12))
    path = tmp_path / "s.jsonl"
    path.write_bytes(data)
    assert jc.read_bounded(str(path), max_new_bytes=len(data) // 4) == (_full(path), False)


def _short_turns(n: int) -> list:
    """Turns too short to make a drawer (under MIN_CHUNK_SIZE)."""
    out = []
    for i in range(n):
        out.append(
            _line({"type": "user", "timestamp": _ts(i * 2), "message": {"content": "hi"}}) + b"\n"
        )
        out.append(
            _line({"type": "assistant", "timestamp": _ts(i * 2 + 1), "message": {"content": "ok"}})
            + b"\n"
        )
    return out


def _bounded_until_whole(convo_dir, palace, n, phase):
    for _ in range(10):
        mine_convos(str(convo_dir), palace, wing="test", max_new_bytes=n)
        if not json.loads(phase.read_text())["partial_files"]:
            return
    raise AssertionError("still partial after 10 bounded mines")


def test_a_partial_piece_with_no_drawers_is_not_taken_as_mined(tmp_path, cp_dir, monkeypatch):
    head = b"".join(_short_turns(1))
    data = head + b"".join(_session_lines(20))
    convo_dir = tmp_path / "convos"
    convo_dir.mkdir()
    path = convo_dir / "session.jsonl"
    path.write_bytes(data)
    _bump(path, 1_900_000_000)
    phase = _phase_file(tmp_path, monkeypatch)
    palace = str(tmp_path / "inc")
    # the first piece is the short exchange alone, and it makes no chunk (the
    # chunker is held to that here: the branch is what is under test)
    chunker = convo_miner.chunk_exchanges

    def no_chunks_without_a_question(content, **kw):
        return chunker(content, **kw) if "Question" in content else []

    monkeypatch.setattr(convo_miner, "chunk_exchanges", no_chunks_without_a_question)
    mine_convos(str(convo_dir), palace, wing="test", max_new_bytes=len(head))
    assert json.loads(phase.read_text())["partial_files"] == 1
    assert _drawers(palace) == {}
    _bounded_until_whole(convo_dir, palace, len(data) // 2, phase)
    inc = _drawers(palace)

    jc.drop_checkpoint(str(path))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 10**12)
    mine_convos(str(convo_dir), str(tmp_path / "full"), wing="test")
    full = _drawers(str(tmp_path / "full"))
    assert len(full) >= 10
    assert inc == full


def _source_drawers(palace_path, source_file):
    col = chromadb.PersistentClient(path=palace_path).get_collection("mempalace_drawers")
    got = col.get(where={"source_file": source_file}, include=["documents", "metadatas"])
    return sorted(
        (m.get("chunk_index"), d, m.get("authored_at"))
        for d, m in zip(got["documents"], got["metadatas"])
        if m.get("ingest_mode") == "convos"
    )


def test_a_partial_piece_that_duplicates_another_file_is_not_taken_as_mined(
    tmp_path, cp_dir, monkeypatch
):
    # b.jsonl begins with a.jsonl's exact bytes (a session copied, then
    # continued): b's first piece is a duplicate of a, its rest is not
    data = b"".join(_session_lines(30))
    cut = _line_start(data, b"Question 10")

    def palace_with_a(name):
        convo_dir = tmp_path / name / "convos"
        convo_dir.mkdir(parents=True)
        (convo_dir / "a.jsonl").write_bytes(data[:cut])
        _bump(convo_dir / "a.jsonl", 1_900_000_000)
        palace = str(tmp_path / name / "palace")
        mine_convos(str(convo_dir), palace, wing="test")
        (convo_dir / "b.jsonl").write_bytes(data)
        _bump(convo_dir / "b.jsonl", 1_900_000_000)
        return convo_dir, palace

    convo_dir, palace = palace_with_a("inc")
    phase = _phase_file(tmp_path, monkeypatch)
    _bounded_until_whole(convo_dir, palace, cut, phase)
    inc = _source_drawers(palace, str(convo_dir / "b.jsonl"))

    ref_dir, ref = palace_with_a("ref")
    jc.drop_checkpoint(str(ref_dir / "b.jsonl"))
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 10**12)
    mine_convos(str(ref_dir), ref, wing="test")
    full = _source_drawers(ref, str(ref_dir / "b.jsonl"))
    assert len(full) >= 10
    assert inc == full, "b.jsonl was taken as mined at its first piece"


def test_read_bounded_reports_the_mtime_of_the_file_it_read(cp_dir, tmp_path):
    """stat_out carries st_mtime from the fstat that bounds the read (row 500f0d7a)."""
    path = tmp_path / "s.jsonl"
    path.write_bytes(b"".join(_session_lines(6)))
    os.utime(path, (1_798_000_000.25, 1_798_000_000.25))
    out = {}
    result, partial = jc.read_bounded(str(path), 0, stat_out=out)
    assert result is not None and not partial
    assert out == {"mtime": os.stat(path).st_mtime}

    out = {}
    jc.read_bounded(str(path), 0, save=False, stat_out=out)  # a preview reads it too
    assert out == {"mtime": os.stat(path).st_mtime}

    notes = tmp_path / "notes.txt"  # not a .jsonl: never opened, nothing reported
    notes.write_text("> a question\nan answer\n", encoding="utf-8")
    out = {}
    assert jc.read_bounded(str(notes), 0, stat_out=out) == (None, False)
    assert out == {}
