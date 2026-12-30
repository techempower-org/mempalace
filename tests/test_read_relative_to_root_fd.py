"""The miner's reader opens the file relative to a verified root directory fd.

``miner._read_text_no_follow`` opens the mine root once, then each directory below it from its parent's fd
with ``O_NOFOLLOW | O_DIRECTORY``, then the file from the last one with ``O_NOFOLLOW``. Every name on the
path must be a plain directory or file under the root at the moment it is opened.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mempalace import miner

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or os.open not in os.supports_dir_fd,
    reason="needs open(2) with dir_fd (POSIX)",
)


def _tree(tmp_path: Path):
    root = tmp_path / "root"
    (root / "sub" / "deeper").mkdir(parents=True)
    (root / "sub" / "deeper" / "note.md").write_text("inside the root\n", encoding="utf-8")
    other = tmp_path / "other"
    (other / "deeper").mkdir(parents=True)
    (other / "deeper" / "note.md").write_text("not under the root\n", encoding="utf-8")
    return root, other


def _replace_after_check(monkeypatch, at: Path, target: Path):
    """After the root check answers, ``at`` (a directory under the root) becomes a link to ``target``."""
    real = miner._path_within_root

    def check(path, root):
        ok = real(path, root)
        at.rename(at.with_name(at.name + ".moved"))
        at.symlink_to(target, target_is_directory=True)
        return ok

    monkeypatch.setattr(miner, "_path_within_root", check)


def test_a_file_under_the_root_is_read(tmp_path):
    root, _other = _tree(tmp_path)
    content, mtime = miner._read_text_no_follow(root / "sub" / "deeper" / "note.md", root)
    assert content == "inside the root\n" and mtime > 0


def test_a_directory_that_is_a_link_when_opened_is_not_opened_through(tmp_path, monkeypatch):
    root, other = _tree(tmp_path)
    _replace_after_check(monkeypatch, root / "sub", other)
    assert miner._read_text_no_follow(root / "sub" / "deeper" / "note.md", root) is None


def test_the_deepest_directory_is_held_to_the_same_rule(tmp_path, monkeypatch):
    root, other = _tree(tmp_path)
    _replace_after_check(monkeypatch, root / "sub" / "deeper", other / "deeper")
    assert miner._read_text_no_follow(root / "sub" / "deeper" / "note.md", root) is None


def test_a_file_that_is_a_link_is_not_read(tmp_path):
    root, other = _tree(tmp_path)
    link = root / "sub" / "link.md"
    link.symlink_to(root / "sub" / "deeper" / "note.md")
    assert miner._read_text_no_follow(link, root) is None


def test_a_root_reached_through_a_link_still_reads_its_files(tmp_path):
    root, _other = _tree(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    content, _mtime = miner._read_text_no_follow(alias / "sub" / "deeper" / "note.md", alias)
    assert content == "inside the root\n"
    content, _mtime = miner._read_text_no_follow(root / "sub" / "deeper" / "note.md", alias)
    assert content == "inside the root\n"


def test_a_path_outside_the_root_is_not_read(tmp_path):
    root, other = _tree(tmp_path)
    assert miner._read_text_no_follow(other / "deeper" / "note.md", root) is None
    assert miner._read_text_no_follow(root / ".." / "other" / "deeper" / "note.md", root) is None


def test_no_descriptor_is_left_open(tmp_path, monkeypatch):
    root, other = _tree(tmp_path)
    before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    for _ in range(20):
        miner._read_text_no_follow(root / "sub" / "deeper" / "note.md", root)
        miner._read_text_no_follow(root / "sub" / "missing" / "note.md", root)
    _replace_after_check(monkeypatch, root / "sub", other)
    miner._read_text_no_follow(root / "sub" / "deeper" / "note.md", root)
    if before is not None:
        assert len(os.listdir("/proc/self/fd")) == before


INSIDE = "".join(f"inside line {i} of the project note\n" for i in range(40))
OUTSIDE = "".join(f"outside line {i} not under the root\n" for i in range(40))


@pytest.mark.parametrize("workers", [1, 2])
def test_a_mine_opens_each_file_relative_to_the_root_at_any_worker_count(
    tmp_path, monkeypatch, workers
):
    """``mine`` reads through the same root-fd open with one worker and with two: the parallel prepare
    path relies on it (#839). After the root check answers for the nested note, its directory becomes a
    link to a directory outside the project; the note is then not read, and nothing outside is stored."""
    import chromadb

    root = tmp_path / "proj"
    (root / "sub" / "deeper").mkdir(parents=True)
    (root / "top.md").write_text(INSIDE.replace("inside", "top"), encoding="utf-8")
    note = root / "sub" / "deeper" / "note.md"
    note.write_text(INSIDE, encoding="utf-8")
    other = tmp_path / "other"
    (other / "deeper").mkdir(parents=True)
    (other / "deeper" / "note.md").write_text(OUTSIDE, encoding="utf-8")
    palace = tmp_path / "palace"

    real = miner._path_within_root
    replaced = []

    def check(path, at_root):
        ok = real(path, at_root)
        if not replaced and Path(path).name == "note.md":
            replaced.append(True)
            sub = root / "sub"
            sub.rename(root / "sub.moved")
            sub.symlink_to(other, target_is_directory=True)
        return ok

    monkeypatch.setattr(miner, "_path_within_root", check)
    miner.mine(str(root), str(palace), workers=workers)

    assert replaced, f"workers={workers}: the read of the note never ran the root check"
    got = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers").get()
    text = "\n".join(got["documents"])
    assert "top line 0" in text  # the mine ran
    assert "outside line" not in text
