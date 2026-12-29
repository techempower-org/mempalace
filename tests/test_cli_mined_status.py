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

    @pytest.mark.parametrize(
        "payload",
        [
            None,
            [],
            "text",
            {"error": "busy", "sources_by_wing": {}},
            {"sources_by_wing": {"w": None}},
            {"sources_by_wing": {"w": []}},
            {"sources_by_wing": {"w": {}}},
            {"sources_by_wing": {"w": {"sources": None}}},
            {"sources_by_wing": {"w": {"sources": {}}}},
            {"sources_by_wing": {"w": {"sources": ["a.jsonl"]}}},
            {"sources_by_wing": {"w": {"sources": [{"max_source_mtime": 1.0}]}}},
            {"sources_by_wing": {"w": {"sources": [{"source_file": 7}]}}},
            {
                "sources_by_wing": {
                    "w": {"sources": [{"source_file": "/x", "max_source_mtime": "1"}]}
                }
            },
            {
                "sources_by_wing": {
                    "w": {"sources": [{"source_file": "/x", "max_source_mtime": float("nan")}]}
                }
            },
            {"sources_by_wing": {"w": {"sources": [{"source_file": "/x"}], "total_sources": 0}}},
            {"sources_by_wing": {"w": {"sources": [], "total_sources": "3"}}},
        ],
        ids=repr,
    )
    def test_a_malformed_answer_is_unverified(self, tmp_path, capsys, payload):
        a = _session(tmp_path / "a.jsonl", "A")
        assert self._run(payload, [a], capsys) == (2, {"a": "unverified"})

    def test_an_empty_wing_is_a_valid_answer(self, tmp_path, capsys):
        a = _session(tmp_path / "a.jsonl", "A")
        payload = {"sources_by_wing": {"w": {"sources": []}}}
        assert self._run(payload, [a], capsys) == (1, {"a": "never"})

    def test_a_rewritten_path_that_may_be_the_files_is_unverified(self, tmp_path, capsys):
        """The daemon lists stored paths; one holding a placeholder may stand for this file."""
        a = _session(tmp_path / "PIN 1234 notes" / "a.jsonl", "A")
        b = _session(tmp_path / "plain" / "b.jsonl", "B")
        stored = str(tmp_path.resolve() / "PIN [redacted pin] notes" / "a.jsonl")
        payload = {"sources_by_wing": {"w": {"sources": [{"source_file": stored}]}}}
        code, rows = self._run(payload, [a, b], capsys)
        assert (code, rows) == (2, {"a": "unverified", "b": "never"})

    def test_a_listed_path_of_many_placeholders_is_compared_in_one_pass(self, tmp_path, capsys):
        """A pattern with a wildcard per placeholder tries every split of the path before it says no."""
        a = _session(tmp_path / ("a" * 200) / "a.jsonl", "A")
        stored = str(tmp_path.resolve() / ("[redacted pin]a" * 12) / "other.jsonl")
        payload = {"sources_by_wing": {"w": {"sources": [{"source_file": stored}]}}}
        assert self._run(payload, [a], capsys) == (1, {"a": "never"})

    @pytest.mark.parametrize(
        "stored, path, may",
        [
            ("/p/[redacted pin]/a", "/p/1234/a", True),
            ("/p/[redacted pin]/a", "/p//a", True),  # a placeholder may stand for nothing
            ("/p/[REDACTED PIN]/a", "/p/1234/a", True),
            ("/p/[redacted pi", "/p/1234", True),  # cut inside the placeholder
            ("[redacted x]b[redacted y]", "abc", True),
            ("/p/[redacted pin]/a", "/q/1234/a", False),
            ("/p/[redacted pin]/a", "/p/1234/b", False),
            ("/p/x[redacted pin]x", "/p/x", False),  # the start and the end are not the same letter
            ("a[redacted x]b[redacted y]c[redacted z]d", "a-c-b-d", False),  # out of order
            ("a[redacted x]bc[redacted y]cd", "abcd", False),  # the middle and the end overlap
        ],
    )
    def test_the_paths_a_listed_path_may_stand_for(self, stored, path, may):
        (form,) = cli._mined_status_stored_forms([stored, "/p/plain"])
        assert cli._mined_status_may_be(form, path) is may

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


# --- an incomplete look proves nothing (CodeRabbit on #732) ---

_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
_needs_modes = pytest.mark.skipif(
    _AS_ROOT or os.name == "nt", reason="directory modes do not bind this user"
)


@pytest.fixture
def close_dir():
    """``close_dir(path, mode)`` sets a directory's mode for the test and gives it back afterwards."""
    closed = []

    def close(path, mode):
        closed.append(path)
        path.chmod(mode)

    yield close
    for path in closed:
        path.chmod(0o755)


@_needs_modes
@pytest.mark.parametrize("mode", [0o000, 0o400], ids=["not-listed", "listed-not-readable"])
def test_a_name_is_not_unique_while_a_project_cannot_be_read(share, capsys, close_dir, mode):
    _, projects, root, copy, on_share = share
    hidden = projects / "-proj-hidden"
    hidden.mkdir()
    shutil.copy2(copy, hidden / copy.name)
    moved = root / "host1" / "-renamed" / on_share.name
    moved.parent.mkdir()
    on_share.rename(moved)
    orphan = _session(root / "host1" / "-renamed" / f"{uuid.uuid4()}.jsonl", "ORPHAN")
    if mode == 0o400:  # the names are listed, and one of them could be the orphan's
        shutil.copy2(orphan, hidden / orphan.name)
    close_dir(hidden, mode)
    code, rows, _ = _run_share(share, [moved, orphan], capsys)
    assert code == 2
    for stem in (copy.stem, orphan.stem):  # neither "the only copy" nor "no copy" is proven
        assert rows[stem]["state"] == "unverified"
        assert "projects root could not be read in full" in rows[stem]["reason"]


@_needs_modes
def test_a_named_directory_that_cannot_be_read_is_reported(mined, capsys, close_dir):
    sessions, palace, done = mined
    closed = sessions / "closed"
    _session(closed / f"{uuid.uuid4()}.jsonl", "CLOSED")
    close_dir(closed, 0o000)
    code, rows, _ = _run(palace, [closed], capsys)
    assert (code, rows["closed"]["state"]) == (2, "unverified")
    assert "cannot be read" in rows["closed"]["reason"]
    code, rows, _ = _run(palace, [sessions], capsys)  # and below a directory that can be
    assert (code, rows["closed"]["state"], rows[done.stem]["state"]) == (2, "unverified", "current")


def test_an_error_that_names_no_path_is_reported_under_the_walked_directory(
    mined, capsys, monkeypatch
):
    sessions, palace, done = mined
    walk = os.walk

    def failing(top, onerror=None, **kwargs):
        onerror(OSError(5, "Input/output error"))
        yield from walk(top, onerror=onerror, **kwargs)

    monkeypatch.setattr(os, "walk", failing)
    code, rows, out = _run(palace, [sessions], capsys)
    unread = [row for row in out["files"] if row["state"] == "unverified"]
    assert code == 2 and rows[done.stem]["state"] == "current"
    assert [row["share_path"] for row in unread] == [str(sessions.resolve())]
    assert "Input/output error" in unread[0]["reason"]


def test_a_zst_beside_a_dangling_link_of_its_name_is_listed(share, capsys):
    _, _, root, copy, on_share = share
    z = _compress(on_share)
    on_share.symlink_to(root / "gone.jsonl")
    code, rows, out = _run_share(share, [root], capsys)
    assert [row["share_path"] for row in out["files"]] == [str(z)]
    assert (code, rows[copy.stem]["state"]) == (0, "current")


def test_a_file_named_twice_is_counted_once(mined, share, tmp_path, capsys, monkeypatch):
    sessions, palace, done = mined
    link = tmp_path / "link"
    link.symlink_to(sessions, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    relative = os.path.relpath(done, tmp_path)
    _, _, out = _run(palace, [relative, sessions, link / done.name], capsys)
    assert [row["share_path"] for row in out["files"]] == [relative]  # shown as first named
    _, _, root, _, on_share = share
    _, _, out = _run_share(share, [os.path.relpath(on_share, tmp_path), root], capsys)
    assert len(out["files"]) == 1


def test_a_manifest_that_cannot_be_read_is_unverified(tmp_path):
    """On postgres completeness is in the manifest: without it, neither ``never`` nor ``stale`` is proven."""
    from mempalace.palace import NORMALIZE_VERSION, prefetch_mined_set

    src = str(_session(tmp_path / "a.jsonl", "A").resolve())

    class Manifested:
        supports_source_manifest = True
        fails = False

        def get(self, **kwargs):
            return {"ids": [], "metadatas": []}

        def manifest_get(self, extract_mode, files=None):
            if self.fails:
                raise RuntimeError("connection lost")
            return {
                src: {
                    "source_mtime": os.path.getmtime(src),
                    "normalize_version": NORMALIZE_VERSION,
                    "convo_chunker_version": 10**6,
                }
            }

    col = Manifested()
    assert cli._mined_status_local([src], col, "exchange")[src][0] == "current"
    col.fails = True
    state, reason, _, _ = cli._mined_status_local([src], col, "exchange")[src]
    assert state == "unverified" and "ledger could not be read" in reason
    # the miner's own read keeps falling back to the drawers
    assert prefetch_mined_set(col, extract_mode="exchange", source_files=[src]) == {}


class TestAPathTheWriteBoundaryRewrites:
    """The stored ``source_file`` is not the path then; the row's ``source_key`` still is that path's."""

    @pytest.fixture
    def rewritten(self, tmp_path):
        sessions = tmp_path / "sessions"
        done = _session(sessions / "PIN 1234 notes" / "talk.jsonl", "EPSILON")
        palace = tmp_path / "palace"
        mine_convos(str(sessions), str(palace), wing="w")
        import chromadb

        col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
        metas = col.get(include=["metadatas"])["metadatas"]
        assert metas and all("1234" not in m["source_file"] for m in metas)  # it was rewritten
        return sessions, palace, done, col

    def test_its_complete_mine_is_current(self, rewritten, capsys):
        _, palace, done, _ = rewritten
        code, rows, _ = _run(palace, [done], capsys)
        assert (code, rows["talk"]["state"]) == (0, "current")

    def test_it_is_found_by_the_full_scan_too(self, rewritten, capsys, monkeypatch):
        _, palace, done, _ = rewritten
        monkeypatch.setattr("mempalace.palace._PREFETCH_SCOPE_THRESHOLD", 0)
        code, rows, _ = _run(palace, [done], capsys)
        assert (code, rows["talk"]["state"]) == (0, "current")

    def test_its_partial_pass_is_stale(self, rewritten, capsys):
        _, palace, done, col = rewritten
        got = col.get(include=["metadatas"])
        metas = [dict(m, chunk_total=len(got["ids"]) + 1) for m in got["metadatas"]]
        col.update(ids=got["ids"], metadatas=metas)
        code, rows, _ = _run(palace, [done], capsys)
        assert (code, rows["talk"]["state"]) == (1, "stale")

    def test_another_path_with_the_same_stored_form_is_never(self, rewritten, capsys):
        sessions, palace, done, _ = rewritten
        other = _session(sessions / "PIN 5678 notes" / "talk.jsonl", "ZETA")
        shutil.copystat(done, other)
        code, rows, _ = _run(palace, [other], capsys)
        assert (code, rows["talk"]["state"]) == (1, "never")

    def test_a_path_that_is_anothers_stored_form_is_never(self, rewritten, capsys):
        _, palace, done, col = rewritten
        stored = col.get(limit=1, include=["metadatas"])["metadatas"][0]["source_file"]
        from pathlib import Path

        lookalike = _session(Path(stored), "ETA")
        shutil.copystat(done, lookalike)
        code, rows, _ = _run(palace, [lookalike], capsys)
        assert (code, rows["talk"]["state"]) == (1, "never")


def test_a_corrupt_tail_after_a_mismatch_is_unverified(share, capsys):
    """A stream is judged whole: a difference early on does not hide that the rest cannot be read."""
    _, _, _, copy, on_share = share
    noise = "".join(uuid.uuid4().hex for _ in range(100_000))  # 3 MB: several compare steps
    on_share.write_text(noise, encoding="utf-8")
    whole = _compress(on_share)
    code, rows, _ = _run_share(share, [whole], capsys)
    assert (code, rows[copy.stem]["state"]) == (1, "stale")
    whole.write_bytes(whole.read_bytes()[:-10])
    code, rows, _ = _run_share(share, [whole], capsys)
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")
    assert "read in full" in rows[copy.stem]["reason"]


@pytest.mark.parametrize("change", ["rewritten", "removed"])
def test_a_palace_copy_that_changes_during_the_check_is_unverified(share, capsys, change):
    """The ledger answered for one version and the bytes were compared with another: neither is proven mined."""
    _, _, _, copy, on_share = share
    real = cli._mined_status_prefix

    def prefix(share_path, palace_path):
        if change == "rewritten":
            with copy.open("a", encoding="utf-8") as fh:
                fh.write("{}\n")
            shutil.copyfile(copy, on_share)
            return real(share_path, palace_path)
        answer = real(share_path, palace_path)
        copy.unlink()
        return answer

    with patch.object(sys.modules[real.__module__], "_mined_status_prefix", prefix):
        code, rows, _ = _run_share(share, [on_share], capsys)
    assert (code, rows[copy.stem]["state"]) == (2, "unverified")
    assert "changed during the check" in rows[copy.stem]["reason"]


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
