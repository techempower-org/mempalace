"""``mempalace mined-status``: per session transcript, is the palace's mine of it complete and current?

A transcript retention job compresses or deletes a share copy of a session only on a ``current`` answer, so every
answer that is not proven reads as not current. Fake sessions, shares and palaces are built at run time in temp
directories.
"""

import argparse
import json
import os
import shutil
import sys
import uuid
from unittest.mock import patch

import pytest

from mempalace import cli
from mempalace.convo_miner import mine_convos


def _session(path, marker):
    lines = []
    for i in range(4):
        lines.append(
            {
                "type": "user",
                "timestamp": f"2026-12-01T10:0{i}:00Z",
                "message": {"content": f"Question {i} about {marker}: how does part {i} behave?"},
            }
        )
        lines.append(
            {
                "type": "assistant",
                "timestamp": f"2026-12-01T10:0{i}:30Z",
                "message": {
                    "content": [
                        {
                            "type": "text",
                            "text": f"Part {i} of {marker} behaves well; it keeps its order and its size.",
                        }
                    ]
                },
            }
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _local_only(monkeypatch):
    monkeypatch.delenv("PALACE_DAEMON_URL", raising=False)
    monkeypatch.delenv("MEMPALACE_BACKEND", raising=False)
    with patch("mempalace.cli._daemon_strict", return_value=False):
        yield


@pytest.fixture
def mined(tmp_path):
    """A sessions dir with one mined session, and its palace."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    done = _session(sessions / f"{uuid.uuid4()}.jsonl", "ALPHA")
    palace = tmp_path / "palace"
    mine_convos(str(sessions), str(palace), wing="w")
    return sessions, palace, done


def _run(palace, paths, capsys, extract_mode="exchange", share_root=None, projects_root=None):
    args = argparse.Namespace(
        palace=str(palace),
        paths=[str(p) for p in paths],
        extract_mode=extract_mode,
        share_root=str(share_root) if share_root else None,
        projects_root=str(projects_root) if projects_root else None,
        json=True,
        quiet=False,
        backend=None,
    )
    code = 0
    try:
        cli.cmd_mined_status(args)
    except SystemExit as exc:
        code = exc.code
    out = json.loads(capsys.readouterr().out)
    return code, {row["session_id"]: row for row in out["files"]}, out


def test_a_mined_session_is_current(mined, capsys):
    sessions, palace, done = mined
    code, rows, out = _run(palace, [done], capsys)
    row = rows[done.stem]
    assert (code, row["state"]) == (0, "current")
    assert row["share_path"] == str(done) and row["palace_path"] == str(done.resolve())
    assert out["counts"]["current"] == 1


def test_a_session_never_mined_is_never(mined, capsys):
    sessions, palace, done = mined
    new = _session(sessions / f"{uuid.uuid4()}.jsonl", "BETA")
    code, rows, _ = _run(palace, [sessions], capsys)  # a directory is walked
    assert code == 1
    assert rows[done.stem]["state"] == "current"
    assert (rows[new.stem]["state"], rows[new.stem]["reason"]) == (
        "never",
        "no drawers, no ledger row",
    )


def test_drawers_of_another_producer_read_never_with_their_own_reason(mined, capsys):
    # e.g. a live sweeper's rows, or rows written before the mined ledger existed
    import chromadb

    sessions, palace, done = mined
    swept = _session(sessions / f"{uuid.uuid4()}.jsonl", "SWEPT")
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    dim = len(col.get(limit=1, include=["embeddings"])["embeddings"][0])
    col.add(
        ids=["drawer_w_swept"],
        documents=["swept exchange"],
        embeddings=[[0.0] * dim],
        metadatas=[{"source_file": str(swept.resolve()), "ingest_mode": "sweep", "wing": "w"}],
    )
    code, rows, _ = _run(palace, [swept], capsys)
    assert (code, rows[swept.stem]["state"]) == (1, "never")
    assert rows[swept.stem]["reason"] == "drawers present, no ledger row"


def test_a_session_changed_after_its_mine_is_stale(mined, capsys):
    sessions, palace, done = mined
    later = os.path.getmtime(done) + 60
    os.utime(done, (later, later))
    code, rows, _ = _run(palace, [done], capsys)
    assert (code, rows[done.stem]["state"]) == (1, "stale")
    assert "mtime" in rows[done.stem]["reason"]


def test_a_partial_pass_is_stale_not_current_or_never(mined, capsys):
    # chunk_total says more drawers than the palace holds: a mine that stopped between batches
    import chromadb

    sessions, palace, done = mined
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    got = col.get(where={"source_file": str(done)}, include=["metadatas"])
    assert got["ids"]
    metas = [dict(m, chunk_total=len(got["ids"]) + 5) for m in got["metadatas"]]
    col.update(ids=got["ids"], metadatas=metas)
    code, rows, _ = _run(palace, [done], capsys)
    assert (code, rows[done.stem]["state"]) == (1, "stale")
    assert "complete pass" in rows[done.stem]["reason"]


def test_a_mine_by_an_older_normalize_version_is_stale(mined, capsys):
    import chromadb

    from mempalace.palace import NORMALIZE_VERSION

    sessions, palace, done = mined
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    got = col.get(where={"source_file": str(done)}, include=["metadatas"])
    metas = [dict(m, normalize_version=NORMALIZE_VERSION - 1) for m in got["metadatas"]]
    col.update(ids=got["ids"], metadatas=metas)
    code, rows, _ = _run(palace, [done], capsys)
    assert (code, rows[done.stem]["state"]) == (1, "stale")


def test_an_unreadable_ledger_is_unverified_never_current(mined, capsys):
    from mempalace.palace import MinedSetUnavailable

    sessions, palace, done = mined
    with patch(
        "mempalace.palace.prefetch_mined_set", side_effect=MinedSetUnavailable("read failed")
    ):
        code, rows, _ = _run(palace, [done], capsys)
    assert (code, rows[done.stem]["state"]) == (2, "unverified")


def test_a_missing_file_is_unverified(mined, capsys):
    sessions, palace, done = mined
    gone = sessions / f"{uuid.uuid4()}.jsonl"
    code, rows, _ = _run(palace, [done, gone], capsys)
    assert code == 2
    assert rows[gone.stem]["state"] == "unverified" and rows[done.stem]["state"] == "current"


def test_the_other_extract_mode_is_never(mined, capsys):
    sessions, palace, done = mined
    code, rows, _ = _run(palace, [done], capsys, extract_mode="general")
    assert (code, rows[done.stem]["state"]) == (1, "never")


def test_a_path_through_a_symlinked_dir_is_judged_by_the_miners_identity(mined, tmp_path, capsys):
    sessions, palace, done = mined
    link = tmp_path / "link"
    link.symlink_to(sessions, target_is_directory=True)
    code, rows, _ = _run(palace, [link / done.name], capsys)
    assert (code, rows[done.stem]["state"]) == (0, "current")
    assert rows[done.stem]["palace_path"] == str(done.resolve())


# --- share mode: SHARE_ROOT/HOST/PROJECT/SESSION.jsonl[.zst] against PROJECTS_ROOT/PROJECT/SESSION.jsonl ---


@pytest.fixture
def share(tmp_path):
    """The palace's copies under projects/, mined; the share holds a host's copy of each, byte for byte."""
    projects = tmp_path / "projects"
    copy = _session(projects / "-proj-a" / f"{uuid.uuid4()}.jsonl", "GAMMA")
    palace = tmp_path / "palace"
    mine_convos(str(projects), str(palace), wing="w")
    root = tmp_path / "share"
    on_share = root / "host1" / "-proj-a" / copy.name
    on_share.parent.mkdir(parents=True)
    shutil.copy2(copy, on_share)
    return palace, projects, root, copy, on_share


def _run_share(share, paths, capsys):
    palace, projects, root, _, _ = share
    return _run(palace, paths, capsys, share_root=root, projects_root=projects)


def _compress(path, cut=None):
    """``path`` as ``path.zst`` the way a retention job writes it (one frame, level 19, checksum), original removed."""
    zstandard = pytest.importorskip("zstandard")
    data = path.read_bytes()
    cctx = zstandard.ZstdCompressor(level=19, write_checksum=True, write_content_size=True)
    blob = cctx.compress(data)
    dst = path.with_name(path.name + ".zst")
    dst.write_bytes(blob[:cut] if cut else blob)
    path.unlink()
    return dst


def test_share_positive_control_an_unchanged_copy_of_a_mined_session_is_current(share, capsys):
    _, _, _, copy, on_share = share
    code, rows, out = _run_share(share, [on_share], capsys)
    row = rows[copy.stem]
    assert (code, row["state"]) == (0, "current")
    assert row["share_path"] == str(on_share) and row["palace_path"] == str(copy.resolve())
    assert out["share_root"] and out["projects_root"]


def test_share_negative_control_one_appended_line_is_stale(share, capsys):
    _, _, _, copy, on_share = share
    with on_share.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "message": {"content": "one more"}}) + "\n")
    code, rows, _ = _run_share(share, [on_share], capsys)
    assert (code, rows[copy.stem]["state"]) == (1, "stale")
    assert rows[copy.stem]["reason"] == "the share copy has bytes the palace copy lacks"


def test_a_share_copy_that_is_a_prefix_of_the_palace_copy_is_current(share, capsys):
    # the share was copied while the session still ran; the palace's copy holds all of it and more
    _, _, _, copy, on_share = share
    lines = copy.read_bytes().splitlines(keepends=True)
    on_share.write_bytes(b"".join(lines[:3]))
    code, rows, _ = _run_share(share, [on_share], capsys)
    assert (code, rows[copy.stem]["state"]) == (0, "current")


def test_a_share_copy_with_different_bytes_is_stale(share, capsys):
    _, _, _, copy, on_share = share
    data = bytearray(on_share.read_bytes())
    data[10] ^= 0x01
    on_share.write_bytes(bytes(data))
    code, rows, _ = _run_share(share, [on_share], capsys)
    assert (code, rows[copy.stem]["state"]) == (1, "stale")
    assert "differ" in rows[copy.stem]["reason"]


def test_a_share_copy_is_current_only_while_the_palace_copy_is(share, capsys):
    _, _, _, copy, on_share = share
    later = os.path.getmtime(copy) + 60
    os.utime(copy, (later, later))
    code, rows, _ = _run_share(share, [on_share], capsys)
    assert (code, rows[copy.stem]["state"]) == (1, "stale")


def test_a_compressed_share_copy_is_compared_decompressed(share, capsys):
    _, _, _, copy, on_share = share
    z = _compress(on_share)
    code, rows, _ = _run_share(share, [z], capsys)
    assert (code, rows[copy.stem]["state"]) == (0, "current")
    assert rows[copy.stem]["share_path"] == str(z)


def test_a_compressed_share_copy_with_an_appended_line_is_stale(share, capsys):
    _, _, _, copy, on_share = share
    with on_share.open("a", encoding="utf-8") as fh:
        fh.write("{}\n")
    z = _compress(on_share)
    code, rows, _ = _run_share(share, [z], capsys)
    assert (code, rows[copy.stem]["state"]) == (1, "stale")


def test_a_truncated_compressed_share_copy_is_unverified(share, capsys):
    _, _, _, copy, on_share = share
    z = _compress(on_share, cut=-10)
    code, rows, _ = _run_share(share, [z], capsys)
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")
    assert "read in full" in rows[copy.stem]["reason"]


def test_without_zstandard_a_compressed_share_copy_is_unverified(share, capsys, monkeypatch):
    _, _, _, copy, on_share = share
    z = _compress(on_share)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    code, rows, _ = _run_share(share, [z], capsys)
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")
    assert "mempalace[zstd]" in rows[copy.stem]["reason"]


def test_a_share_dir_is_walked_and_a_jsonl_beside_its_zst_is_one_transcript(share, capsys):
    pytest.importorskip("zstandard")
    _, _, root, copy, on_share = share
    keep = on_share.read_bytes()
    _compress(on_share)
    on_share.write_bytes(keep)  # both x.jsonl and x.jsonl.zst: the .jsonl is the live one
    code, rows, out = _run_share(share, [root], capsys)
    assert len(out["files"]) == 1 and rows[copy.stem]["share_path"] == str(on_share)
    assert code == 0


def test_a_copy_filed_under_another_project_is_found_by_its_unique_name(share, capsys):
    _, _, root, copy, on_share = share
    moved = root / "host1" / "-renamed" / on_share.name
    moved.parent.mkdir()
    on_share.rename(moved)
    code, rows, _ = _run_share(share, [moved], capsys)
    assert (code, rows[copy.stem]["state"]) == (0, "current")
    assert rows[copy.stem]["palace_path"] == str(copy.resolve())


def test_two_palace_copies_of_one_name_are_ambiguous(share, capsys):
    _, projects, root, copy, on_share = share
    (projects / "-proj-b").mkdir()
    shutil.copy2(copy, projects / "-proj-b" / copy.name)
    moved = root / "host1" / "-renamed" / on_share.name
    moved.parent.mkdir()
    on_share.rename(moved)
    code, rows, _ = _run_share(share, [moved], capsys)
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")
    assert "ambiguous" in rows[copy.stem]["reason"]


def test_the_copy_at_the_mapped_path_wins_over_a_same_named_one(share, capsys):
    # HOST/PROJECT/SESSION maps to PROJECT/SESSION; the name fallback is only for a copy not there
    _, projects, _, copy, on_share = share
    (projects / "-proj-b").mkdir()
    shutil.copy2(copy, projects / "-proj-b" / copy.name)
    code, rows, _ = _run_share(share, [on_share], capsys)
    assert (code, rows[copy.stem]["state"]) == (0, "current")
    assert rows[copy.stem]["palace_path"] == str(copy.resolve())


def test_a_share_copy_with_no_palace_copy_is_never(share, capsys):
    _, _, root, _, _ = share
    orphan = _session(root / "host1" / "-proj-a" / f"{uuid.uuid4()}.jsonl", "DELTA")
    code, rows, _ = _run_share(share, [orphan], capsys)
    assert (code, rows[orphan.stem]["state"]) == (1, "never")
    assert rows[orphan.stem]["reason"] == "no palace copy under the projects root"


@pytest.mark.parametrize(
    "where, reason",
    [("outside", "not under the share root"), ("shallow", "not HOST/PROJECT/SESSION")],
)
def test_a_path_that_does_not_fit_the_share_layout_is_unverified(
    share, tmp_path, capsys, where, reason
):
    _, _, root, copy, _ = share
    stray = tmp_path / "elsewhere" / copy.name if where == "outside" else root / "host1" / copy.name
    stray.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(copy, stray)
    code, rows, _ = _run_share(share, [stray], capsys)
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")
    assert reason in rows[copy.stem]["reason"]


def test_a_missing_projects_root_is_unverified(share, tmp_path, capsys):
    palace, _, root, copy, on_share = share
    code, rows, _ = _run(
        palace, [on_share], capsys, share_root=root, projects_root=tmp_path / "absent"
    )
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")


def test_a_compressed_file_without_share_mode_is_unverified(mined, capsys):
    pytest.importorskip("zstandard")
    sessions, palace, done = mined
    z = _compress(done)
    code, rows, _ = _run(palace, [z], capsys)
    assert (code, rows[done.stem]["state"]) == (2, "unverified")


class TestTheDaemonRouteNeverSaysCurrent:
    """``mempalace_mined`` reports the newest mtime per source, not completeness."""

    def _args(self, paths):
        return argparse.Namespace(
            palace=None,
            paths=[str(p) for p in paths],
            extract_mode="exchange",
            share_root=None,
            projects_root=None,
            json=True,
            quiet=False,
        )

    def _run(self, payload, paths, capsys):
        with (
            patch("mempalace.cli._daemon_strict", return_value=True),
            patch("mempalace.cli._call_daemon_tool", return_value=payload),
        ):
            try:
                cli.cmd_mined_status(self._args(paths))
                code = 0
            except SystemExit as exc:
                code = exc.code
        out = json.loads(capsys.readouterr().out)
        return code, {row["session_id"]: row["state"] for row in out["files"]}

    def test_daemon_verdicts(self, tmp_path, capsys):
        a = _session(tmp_path / "a.jsonl", "A")
        b = _session(tmp_path / "b.jsonl", "B")
        c = _session(tmp_path / "c.jsonl", "C")
        payload = {
            "sources_by_wing": {
                "w": {
                    "sources": [
                        {"source_file": str(a.resolve()), "max_source_mtime": os.path.getmtime(a)},
                        {
                            "source_file": str(b.resolve()),
                            "max_source_mtime": os.path.getmtime(b) - 60,
                        },
                    ]
                }
            }
        }
        code, rows = self._run(payload, [a, b, c], capsys)
        assert rows == {"a": "unverified", "b": "stale", "c": "never"}
        assert code == 2

    @pytest.mark.parametrize(
        "cut",
        [
            {"sources": [], "total_sources": 3, "truncated": True},
            {"sources": [], "truncated": True},  # the flag alone
            {"sources": [], "total_sources": 3},  # the count alone
        ],
    )
    def test_a_wing_over_the_daemons_cap_proves_nothing_absent(self, tmp_path, capsys, cut):
        """A cut wing may hold the file, or a newer mine of it: neither ``never`` nor ``stale`` is proven."""
        absent, old = (
            _session(tmp_path / "absent.jsonl", "A"),
            _session(tmp_path / "old.jsonl", "B"),
        )
        row = {"source_file": str(old.resolve()), "max_source_mtime": os.path.getmtime(old) - 60}
        whole = {"sources": [row], "total_sources": 1, "truncated": False}
        for wings in ({"whole": whole, "cut": cut}, {"cut": cut, "whole": whole}):
            code, rows = self._run({"sources_by_wing": wings}, [absent, old], capsys)
            assert rows == {"absent": "unverified", "old": "unverified"} and code == 2
        code, rows = self._run({"sources_by_wing": {"whole": whole}}, [absent, old], capsys)
        assert rows == {"absent": "never", "old": "stale"} and code == 1

    def test_an_answer_without_its_sources_is_unverified(self, tmp_path, capsys):
        a = _session(tmp_path / "a.jsonl", "A")
        for payload in ({}, {"sources_by_wing": None}):
            assert self._run(payload, [a], capsys) == (2, {"a": "unverified"})
        assert self._run({"sources_by_wing": {}}, [a], capsys) == (
            1,
            {"a": "never"},
        )  # an empty palace

    def test_a_daemon_refusal_is_unverified(self, tmp_path, capsys):
        a = _session(tmp_path / "a.jsonl", "A")
        refused = cli.DaemonRequestError("refused credential", status=403)
        with (
            patch("mempalace.cli._daemon_strict", return_value=True),
            patch("mempalace.cli._call_daemon_tool", side_effect=refused),
            pytest.raises(SystemExit) as exc,
        ):
            cli.cmd_mined_status(self._args([a]))
        assert exc.value.code == 2
        assert json.loads(capsys.readouterr().out)["files"][0]["state"] == "unverified"

    def test_an_unreachable_daemon_is_unverified(self, tmp_path, capsys):
        a = _session(tmp_path / "a.jsonl", "A")
        with (
            patch("mempalace.cli._daemon_strict", return_value=True),
            patch("mempalace.cli._call_daemon_tool", side_effect=cli.DaemonError("refused")),
            pytest.raises(SystemExit) as exc,
        ):
            cli.cmd_mined_status(self._args([a]))
        assert exc.value.code == 2
        assert json.loads(capsys.readouterr().out)["files"][0]["state"] == "unverified"


def test_the_subcommand_is_wired(capsys):
    with patch("sys.argv", ["mempalace", "mined-status", "--help"]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
    assert exc.value.code == 0 and "--share-root" in capsys.readouterr().out
    assert '"mined-status": cmd_mined_status,' in __import__("inspect").getsource(cli._main)


@pytest.mark.parametrize(
    "argv",
    [
        ["mined-status"],  # no paths
        ["mined-status", "x.jsonl", "--bogus"],  # an unknown flag
        ["mined-status", "x.jsonl", "--extract-mode", "nope"],  # a bad choice
    ],
)
def test_a_usage_error_exits_2_and_fails_closed(argv, capsys):
    """The repo contract's 2: the verb could not run, so nothing reads current (0) or merely negative (1)."""
    with patch("sys.argv", ["mempalace", *argv]):
        with pytest.raises(SystemExit) as exc:
            cli.main()
    assert exc.value.code == 2
    assert "error" in capsys.readouterr().err
