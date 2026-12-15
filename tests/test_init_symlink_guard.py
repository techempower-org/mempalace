"""``mempalace init`` never writes through a link planted in the project.

The project is a checkout the user may not control. ``mempalace.yaml``,
``entities.json`` and ``.gitignore`` shipped as symbolic links would, with
``exists()``/``is_file()`` guards, be written through to wherever they point
(a dangling link even creates the target). The writers decide by ``lstat``
and refuse anything that is not a regular file or absent.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from mempalace.cli import _ensure_mempalace_files_gitignored, _save_project_entities
from mempalace.fsio import is_regular_or_absent
from mempalace.room_detector_local import save_config

ROOMS = [{"name": "docs", "description": "d", "keywords": ["doc"], "folders": ["docs"]}]


def _symlink(target: Path, link: Path) -> None:
    try:
        os.symlink(str(target), str(link))
    except (OSError, NotImplementedError) as exc:  # Windows without the privilege
        pytest.skip(f"cannot create symlinks here: {exc}")


@pytest.fixture
def victim(tmp_path):
    """A file outside the project standing in for ``~/.bashrc``."""
    path = tmp_path / "home" / "victim.txt"
    path.parent.mkdir()
    path.write_text("precious\n", encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    (path / "docs").mkdir()
    return path


def test_is_regular_or_absent(tmp_path, victim):
    assert is_regular_or_absent(tmp_path / "absent") is True
    assert is_regular_or_absent(victim) is True
    assert is_regular_or_absent(tmp_path) is False
    link = tmp_path / "link"
    _symlink(victim, link)
    assert is_regular_or_absent(link) is False
    dangling = tmp_path / "dangling"
    _symlink(tmp_path / "nowhere", dangling)
    assert is_regular_or_absent(dangling) is False


class TestSaveConfig:
    def test_refuses_a_linked_config(self, project, victim):
        _symlink(victim, project / "mempalace.yaml")
        with pytest.raises(OSError, match="not a regular file"):
            save_config(str(project), "wing", ROOMS)
        assert victim.read_text(encoding="utf-8") == "precious\n"

    def test_refuses_a_dangling_link(self, project, tmp_path):
        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / "mempalace.yaml")
        with pytest.raises(OSError, match="not a regular file"):
            save_config(str(project), "wing", ROOMS)
        assert not target.exists()

    def test_still_writes_a_regular_config(self, project):
        save_config(str(project), "wing", ROOMS)
        text = (project / "mempalace.yaml").read_text(encoding="utf-8")
        assert "wing: wing" in text
        assert not (project / "mempalace.yaml").is_symlink()


class TestSaveProjectEntities:
    def test_refuses_a_linked_entities_file(self, project, victim, capsys):
        _symlink(victim, project / "entities.json")
        _save_project_entities(project / "entities.json", {"people": ["Ann"], "projects": []})
        assert victim.read_text(encoding="utf-8") == "precious\n"
        assert "not a regular file" in capsys.readouterr().err

    def test_refuses_a_dangling_link(self, project, tmp_path, capsys):
        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / "entities.json")
        _save_project_entities(project / "entities.json", {"people": ["Ann"], "projects": []})
        assert not target.exists()

    def test_still_writes_a_regular_file(self, project, capsys):
        path = project / "entities.json"
        _save_project_entities(path, {"people": ["Ann"], "projects": ["X"]})
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "people": ["Ann"],
            "projects": ["X"],
        }
        assert "Entities saved" in capsys.readouterr().out


class TestGitignore:
    @staticmethod
    def _git_init(path: Path) -> None:
        subprocess.run(["git", "init", "-q", str(path)], check=True)

    def test_leaves_a_linked_gitignore_alone(self, project, victim):
        self._git_init(project)
        _symlink(victim, project / ".gitignore")
        assert _ensure_mempalace_files_gitignored(str(project)) is False
        assert victim.read_text(encoding="utf-8") == "precious\n"

    def test_leaves_a_dangling_link_alone(self, project, tmp_path):
        self._git_init(project)
        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / ".gitignore")
        assert _ensure_mempalace_files_gitignored(str(project)) is False
        assert not target.exists()

    def test_still_appends_to_a_regular_gitignore(self, project):
        self._git_init(project)
        (project / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        assert _ensure_mempalace_files_gitignored(str(project)) is True
        text = (project / ".gitignore").read_text(encoding="utf-8")
        assert "node_modules/" in text and "entities.json" in text


# --- Fork additions (techempower-org/mempalace, S2d) ----------------------
#
# 1dc2ce4a: a non-private publish keeps the replaced file's mode, as the
# ``open(path, "w")`` it replaced did; a new file still follows the umask.
# And the guard is a check before a write, so the write itself must not
# follow a link that appears after the check: the publish replaces a link
# rather than writing through it, and the ``.gitignore`` append opens with
# ``O_NOFOLLOW``.


def _mode(path: Path) -> int:
    return os.lstat(str(path)).st_mode & 0o777


@pytest.fixture
def umask_022():
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


class TestPublishKeepsMode:
    def test_config_keeps_a_private_mode(self, project, umask_022):
        config = project / "mempalace.yaml"
        config.write_text("wing: old\n", encoding="utf-8")
        os.chmod(str(config), 0o600)
        save_config(str(project), "wing", ROOMS)
        assert _mode(config) == 0o600
        assert "wing: wing" in config.read_text(encoding="utf-8")

    def test_new_config_follows_the_umask(self, project, umask_022):
        save_config(str(project), "wing", ROOMS)
        assert _mode(project / "mempalace.yaml") == 0o644

    def test_entities_keep_a_private_mode(self, project, umask_022, capsys):
        path = project / "entities.json"
        path.write_text("{}", encoding="utf-8")
        os.chmod(str(path), 0o600)
        _save_project_entities(path, {"people": ["Ann"], "projects": []})
        assert _mode(path) == 0o600
        assert json.loads(path.read_text(encoding="utf-8"))["people"] == ["Ann"]


class TestNoFollowAfterTheCheck:
    def test_publish_replaces_a_link_instead_of_writing_through(self, project, victim):
        from mempalace.fsio import atomic_write_text

        link = project / "mempalace.yaml"
        _symlink(victim, link)
        atomic_write_text(link, "wing: x\n", private=False, follow_symlinks=False)
        assert victim.read_text(encoding="utf-8") == "precious\n"
        assert not link.is_symlink()
        assert link.read_text(encoding="utf-8") == "wing: x\n"

    def test_gitignore_append_does_not_follow_a_late_link(self, project, victim, monkeypatch):
        # A link that appears after the lstat check (or a check that missed
        # it) still is not appended through.
        import mempalace.fsio as fsio

        TestGitignore._git_init(project)
        _symlink(victim, project / ".gitignore")
        monkeypatch.setattr(fsio, "is_regular_or_absent", lambda _p: True)
        assert _ensure_mempalace_files_gitignored(str(project)) is False
        assert victim.read_text(encoding="utf-8") == "precious\n"


class TestLinkedConfigIsNotRead:
    """A linked config is refused before it is read, so nothing it points at
    is parsed or copied into the project as a ``.bak`` (the backup path runs
    when the existing config does not parse as a mapping)."""

    def test_no_backup_of_a_linked_config(self, project, victim):
        _symlink(victim, project / "mempalace.yaml")
        with pytest.raises(OSError, match="not a regular file"):
            save_config(str(project), "wing", ROOMS)
        assert sorted(p.name for p in project.iterdir()) == ["docs", "mempalace.yaml"]
        assert victim.read_text(encoding="utf-8") == "precious\n"

    def test_no_backup_of_a_linked_legacy_config(self, project, victim):
        _symlink(victim, project / "mempalace.yml")
        with pytest.raises(OSError, match="not a regular file"):
            save_config(str(project), "wing", ROOMS)
        assert sorted(p.name for p in project.iterdir()) == ["docs", "mempalace.yml"]

    def test_read_refuses_a_link_swapped_in_after_the_check(self, project, victim):
        from mempalace.fsio import read_regular_bytes

        _symlink(victim, project / "mempalace.yaml")
        with pytest.raises(OSError):
            read_regular_bytes(project / "mempalace.yaml")
        fifo = project / "pipe"
        os.mkfifo(str(fifo))
        with pytest.raises(OSError, match="not a regular file"):
            read_regular_bytes(fifo)
        (project / "plain").write_bytes(b"a: 1\n")
        assert read_regular_bytes(project / "plain") == b"a: 1\n"
