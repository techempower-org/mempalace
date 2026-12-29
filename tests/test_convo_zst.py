"""Session transcripts compressed to ``<session>.jsonl.zst`` (``mempalace.compressed_source``).

A retention job compresses a fully mined transcript and deletes the original. The miner must read the ``.zst`` under
the original's identity, so moving to ``.zst`` neither mines it again nor duplicates a drawer, and a ``.zst`` it cannot
read in full must not be recorded as mined. Fake sessions, palaces and compressed files are built at run time.
"""

import json
import os
import shutil
import sys
import uuid

import chromadb
import pytest

zstandard = pytest.importorskip("zstandard")

from mempalace.compressed_source import CompressedSourceError  # noqa: E402
from mempalace.convo_miner import mine_convos, scan_convos  # noqa: E402
from mempalace.palace import MineFileErrors, prefetch_mined_set  # noqa: E402

_VARY = ("filed_at", "last_modified")  # stamped with the time of the mine


def _session(path, marker, turns=6):
    lines = []
    for i in range(turns):
        lines.append(
            {
                "type": "user",
                "timestamp": f"2026-12-0{1 + i % 5}T10:0{i % 10}:00Z",
                "message": {
                    "role": "user",
                    "content": f"Question {i} about {marker}: how does part {i} behave?",
                },
            }
        )
        lines.append(
            {
                "type": "assistant",
                "timestamp": f"2026-12-0{1 + i % 5}T10:0{i % 10}:30Z",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "text",
                            "text": f"Part {i} of {marker} keeps its order and its size.",
                        }
                    ],
                },
            }
        )
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def _compress(src, keep_mtime=True, frames=1):
    """``src`` written as ``src.zst`` (in ``frames`` frames), the original deleted, as a retention job would."""
    data = src.read_bytes()
    # The frames a retention job writes: zstd -19, content size in the header, checksum on, no dictionary.
    cctx = zstandard.ZstdCompressor(level=19, write_checksum=True, write_content_size=True)
    cut = [len(data) * k // frames for k in range(frames + 1)]
    blob = b"".join(cctx.compress(data[cut[k] : cut[k + 1]]) for k in range(frames))
    dst = src.with_name(src.name + ".zst")
    dst.write_bytes(blob)
    if keep_mtime:
        st = src.stat()
        os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
    src.unlink()
    return dst


def _drawers(palace):
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    got = col.get(include=["documents", "metadatas"])
    return {
        i: (doc, {k: v for k, v in meta.items() if k not in _VARY})
        for i, doc, meta in zip(got["ids"], got["documents"], got["metadatas"])
    }


@pytest.fixture
def sessions(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    return d


def test_a_zst_mines_to_the_drawers_its_jsonl_gives(sessions, tmp_path):
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "ALPHA")
    mine_convos(str(sessions), str(tmp_path / "plain"), wing="w")
    plain = _drawers(tmp_path / "plain")
    _compress(s)
    mine_convos(str(sessions), str(tmp_path / "zst"), wing="w")
    assert plain and _drawers(tmp_path / "zst") == plain
    assert {meta["source_file"] for _, meta in plain.values()} == {str(s)}


def test_moving_a_mined_jsonl_to_zst_is_not_mined_again(sessions, tmp_path, capsys, monkeypatch):
    import mempalace.convo_miner as convo_miner

    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "BETA")
    palace = tmp_path / "palace"
    mine_convos(str(sessions), str(palace), wing="w")
    before = _drawers(palace)
    _compress(s)
    capsys.readouterr()

    def not_read(*args, **kwargs):
        raise AssertionError("an unchanged transcript was read again")

    # skipped on the cheap mtime test, before the file is decompressed
    monkeypatch.setattr(convo_miner, "_normalize_convo_conversations", not_read)
    mine_convos(str(sessions), str(palace), wing="w")
    assert "Files skipped (already filed): 1" in capsys.readouterr().out
    assert _drawers(palace) == before


def test_a_zst_with_a_new_mtime_is_one_pass_with_no_duplicate(sessions, tmp_path):
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "GAMMA")
    palace = tmp_path / "palace"
    mine_convos(str(sessions), str(palace), wing="w")
    before = _drawers(palace)
    z = _compress(s, keep_mtime=False)
    later = os.path.getmtime(z) + 120
    os.utime(z, (later, later))
    mine_convos(str(sessions), str(palace), wing="w")
    after = _drawers(palace)
    assert set(after) == set(before)  # the same ids: nothing duplicated
    mined = prefetch_mined_set(
        chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers"),
        extract_mode="exchange",
    )
    assert abs(mined[str(s)] - later) < 0.001  # the recorded mtime is the .zst's


@pytest.mark.parametrize("damage", ["truncated", "garbage tail", "empty", "flipped byte"])
def test_a_zst_not_read_in_full_is_not_recorded_as_mined(sessions, tmp_path, damage, capsys):
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "DELTA")
    z = _compress(s)
    blob = z.read_bytes()
    damaged = {
        "truncated": blob[: len(blob) // 2],
        "garbage tail": blob + b"\x00junk",
        "empty": b"",
        # inside the last block, before the 4-byte checksum: caught by the checksum or the decoder
        "flipped byte": blob[:-6] + bytes([blob[-6] ^ 0xFF]) + blob[-5:],
    }
    z.write_bytes(damaged[damage])
    palace = tmp_path / "palace"
    with pytest.raises(MineFileErrors):
        mine_convos(str(sessions), str(palace), wing="w")
    assert "not read" in capsys.readouterr().err
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    assert col.get(where={"source_file": str(s)})["ids"] == []  # no drawer, no sentinel
    assert str(s) not in prefetch_mined_set(col, extract_mode="exchange")


def test_without_zstandard_a_zst_is_reported_and_not_recorded(
    sessions, tmp_path, monkeypatch, capsys
):
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "EPSILON")
    _compress(s)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    palace = tmp_path / "palace"
    with pytest.raises(MineFileErrors):
        mine_convos(str(sessions), str(palace), wing="w")
    assert "mempalace[zstd]" in capsys.readouterr().err
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    assert col.get(where={"source_file": str(s)})["ids"] == []


def test_a_multi_frame_zst_is_read_to_its_last_frame(sessions, tmp_path):
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "ZETA")
    mine_convos(str(sessions), str(tmp_path / "plain"), wing="w")
    plain = _drawers(tmp_path / "plain")
    _compress(s, frames=3)
    mine_convos(str(sessions), str(tmp_path / "zst"), wing="w")
    assert _drawers(tmp_path / "zst") == plain


def test_a_zst_beside_its_live_jsonl_is_not_scanned(sessions):
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "ETA")
    copy = sessions / "copy.jsonl"
    shutil.copy2(s, copy)
    z = _compress(copy)
    z.rename(s.with_name(s.name + ".zst"))
    assert [p.name for p in scan_convos(str(sessions))] == [s.name]


def test_the_decompressed_size_bound_holds(tmp_path):
    from mempalace.normalize import _open_transcript_file

    z = tmp_path / "big.jsonl.zst"
    z.write_bytes(zstandard.ZstdCompressor().compress(b"\n" * (1024 * 1024)))
    with pytest.raises(CompressedSourceError, match="when decompressed"):
        with _open_transcript_file(str(z), 64 * 1024, binary=True) as fh:
            fh.read()


def test_sync_keeps_the_drawers_of_a_jsonl_moved_to_zst(sessions, tmp_path):
    from mempalace.sync import sync_palace

    a = _session(sessions / f"{uuid.uuid4()}.jsonl", "THETA")
    b = _session(sessions / f"{uuid.uuid4()}.jsonl", "IOTA")
    palace = tmp_path / "palace"
    mine_convos(str(sessions), str(palace), wing="w")
    _compress(a)
    report = sync_palace(str(palace), project_dirs=[str(sessions)], wing="w", dry_run=True)
    assert report["missing"] == 0, report
    # control: the same deletion without the compressed copy is a removal
    (sessions / (a.name + ".zst")).unlink()
    report = sync_palace(str(palace), project_dirs=[str(sessions)], wing="w", dry_run=True)
    assert report["missing"] > 0, report
    assert b.exists()


def test_a_mined_jsonl_moved_to_zst_is_already_mined_under_the_lock(sessions, tmp_path):
    """The recheck under the mine lock reads the mtime of the file that holds the transcript now."""
    from mempalace.palace import file_already_mined

    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "KAPPA")
    palace = tmp_path / "palace"
    mine_convos(str(sessions), str(palace), wing="w")
    _compress(s)
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    assert file_already_mined(col, str(s), check_mtime=True)


def test_mine_sessions_writes_the_same_manifest_for_a_zst(sessions, tmp_path, monkeypatch):
    import mempalace.mcp_server as mcp_server
    from mempalace.convo_miner import mine_sessions

    class Capture:
        def __init__(self):
            self.rows = []

        def upsert(self, ids, documents, metadatas):
            self.rows.extend(zip(ids, documents, metadatas))

    def run():
        col = Capture()
        monkeypatch.setattr(mcp_server, "_get_collection", lambda create=False: col)
        mine_sessions(str(sessions), str(tmp_path / "palace"), wing="w")
        return col.rows

    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "LAMBDA")
    plain = run()
    _compress(s)
    assert plain and run() == plain
    assert plain[0][2]["session_id"] == s.stem and plain[0][2]["source_file"] == str(s)


def test_a_compressed_neighbour_corroborates_a_deletion(sessions, tmp_path):
    """Two transcripts compressed in one directory, one then deleted: the other's .zst is the witness."""
    from mempalace.sync import sync_palace

    a = _session(sessions / f"{uuid.uuid4()}.jsonl", "MU")
    b = _session(sessions / f"{uuid.uuid4()}.jsonl", "NU")
    palace = tmp_path / "palace"
    mine_convos(str(sessions), str(palace), wing="w")
    _compress(a).unlink()  # compressed, then deleted
    _compress(b)
    report = sync_palace(str(palace), project_dirs=[str(sessions)], wing="w", dry_run=True)
    assert report["missing"] > 0 and report["unresolved"] == 0, report
    assert set(report["by_source"]) == {str(a)}, report


def test_an_uppercase_zst_suffix_is_not_taken_for_a_transcript(sessions):
    """is_compressed matches exactly what physical_source probes, so no name is accepted and then lost."""
    s = _session(sessions / f"{uuid.uuid4()}.jsonl", "XI")
    z = _compress(s)
    z.rename(z.with_name(s.name + ".ZST"))
    assert scan_convos(str(sessions)) == []


def test_a_read_error_inside_a_zst_is_not_an_oserror():
    """An OSError would let the miner record the file as filed; a mid-stream read failure must fail closed."""
    import errno
    import io

    from mempalace.compressed_source import open_decompressed

    class Failing(io.RawIOBase):
        def readable(self):
            return True

        def readinto(self, buffer):
            raise OSError(errno.EIO, "I/O error")

    with pytest.raises(CompressedSourceError, match="read failed"):
        open_decompressed(Failing(), "x.jsonl.zst", 1 << 20, binary=True).read()


def test_mine_sessions_says_why_it_skipped_a_zst(sessions, tmp_path, monkeypatch, capsys):
    from mempalace.convo_miner import mine_sessions

    _compress(_session(sessions / f"{uuid.uuid4()}.jsonl", "OMICRON"))
    monkeypatch.setitem(sys.modules, "zstandard", None)
    mine_sessions(str(sessions), str(tmp_path / "palace"), wing="w", dry_run=True)
    captured = capsys.readouterr()
    assert "skipped 1" in captured.out and "mempalace[zstd]" in captured.err


def test_a_zst_lists_the_rule_candidates_its_jsonl_gives(sessions, tmp_path, monkeypatch):
    """The user's messages are collected on the full read of a .zst as on the bounded read of its .jsonl, so a rule on
    a later line of a message is listed from both, and an assistant line that reads like one from neither."""
    turns = [
        ("user", "Look at the invoice export.\nNever send an invoice without the tax line."),
        ("assistant", "The export has nine columns.\n\nAlways check the totals before sending."),
        ("user", "What does the second column of the export hold?"),
        ("assistant", "The second column holds the customer number."),
    ]
    s = sessions / f"{uuid.uuid4()}.jsonl"
    s.write_text(
        "".join(
            json.dumps({"type": role, "message": {"role": role, "content": text}}) + "\n"
            for role, text in turns
        ),
        encoding="utf-8",
    )

    def listed(name):
        out = tmp_path / f"rules-{name}"
        monkeypatch.setenv("MEMPALACE_RULE_CANDIDATES_DIR", str(out))
        monkeypatch.setenv("MEMPALACE_RULE_MEMORY_GLOB", str(tmp_path / "none" / "*.md"))
        mine_convos(str(sessions), str(tmp_path / name), wing="w")
        return "".join(p.read_text(encoding="utf-8") for p in sorted(out.glob("*.md")))

    plain = listed("plain")
    _compress(s)
    assert "Never send an invoice without the tax line." in plain
    assert "Always check the totals" not in plain
    assert listed("zst") == plain
