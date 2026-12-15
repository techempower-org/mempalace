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


# --- xreview round 1 on PR 713 ---------------------------------------------
#
# Every project-file open on the init path goes through fsio.open_regular:
# no-follow and non-blocking, then the descriptor must be a regular file and
# the same inode lstat sees at the name, so a platform without O_NOFOLLOW
# still refuses a link, and a FIFO with a reader already attached is refused
# before anything is written to it.

NAMES = "Zorvath Quillane met Zorvath Quillane. " * 40


class TestOpenRegular:
    def test_refuses_a_link_and_a_fifo(self, tmp_path, victim):
        from mempalace import fsio

        link = tmp_path / "link"
        _symlink(victim, link)
        with pytest.raises(OSError):
            fsio.open_regular(link)
        fifo = tmp_path / "fifo"
        os.mkfifo(str(fifo))
        with pytest.raises(OSError, match="not a regular file"):
            fsio.open_regular(fifo)

    def test_refuses_a_link_without_o_nofollow(self, tmp_path, victim, monkeypatch):
        from mempalace import fsio

        monkeypatch.setattr(fsio, "_O_NOFOLLOW", 0)
        link = tmp_path / "link"
        _symlink(victim, link)
        with pytest.raises(OSError, match="not a regular file"):
            fsio.open_regular(link)
        with pytest.raises(OSError):
            fsio.read_regular_bytes(link)

    def test_opens_a_regular_file(self, tmp_path):
        from mempalace import fsio

        path = tmp_path / "plain"
        path.write_bytes(b"caf\xc3\xa9\r\nx\xff\n")
        assert fsio.read_regular_bytes(path) == b"caf\xc3\xa9\r\nx\xff\n"
        assert fsio.read_regular_text(path) == "café\nx�\n"


class TestGitignoreLateSwap:
    def test_read_goes_through_the_no_follow_reader(self, project, monkeypatch):
        import mempalace.fsio as fsio

        TestGitignore._git_init(project)
        (project / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        seen = []
        real = fsio.read_regular_text

        def spy(path, **kw):
            seen.append(Path(path))
            return real(path, **kw)

        monkeypatch.setattr(fsio, "read_regular_text", spy)
        assert _ensure_mempalace_files_gitignored(str(project)) is True
        assert seen == [project / ".gitignore"]

    def test_append_refuses_a_fifo_with_a_reader(self, project, monkeypatch):
        import mempalace.fsio as fsio

        TestGitignore._git_init(project)
        fifo = project / ".gitignore"
        os.mkfifo(str(fifo))
        reader = os.open(str(fifo), os.O_RDONLY | os.O_NONBLOCK)
        try:
            monkeypatch.setattr(fsio, "is_regular_or_absent", lambda _p: True)
            monkeypatch.setattr(fsio, "read_regular_text", lambda _p, **_kw: "")
            assert _ensure_mempalace_files_gitignored(str(project)) is False
            # No writer left: EOF (b"") or, on some kernels, EAGAIN. Either
            # way no byte of the block reached the reader.
            try:
                data = os.read(reader, 4096)
            except BlockingIOError:
                data = b""
            assert data == b""
        finally:
            os.close(reader)


class TestScannersSkipLinks:
    def test_entity_detection_reads_no_linked_file(self, project, tmp_path):
        from mempalace.entity_detector import detect_entities

        secret = tmp_path / "home" / "notes.txt"
        secret.parent.mkdir(exist_ok=True)
        secret.write_text(NAMES, encoding="utf-8")
        control = project / "control.md"
        control.write_text(NAMES, encoding="utf-8")
        assert "Zorvath" in json.dumps(detect_entities([control]))
        control.unlink()
        _symlink(secret, project / "notes.md")
        assert "Zorvath" not in json.dumps(detect_entities([project / "notes.md"]))

    def test_manifest_scan_reads_no_linked_manifest(self, project, tmp_path):
        from mempalace.project_scanner import _collect_manifest_names

        secret = tmp_path / "home" / "package.json"
        secret.parent.mkdir(exist_ok=True)
        secret.write_text('{"name": "victim-secret"}', encoding="utf-8")
        sub = project / "app"
        sub.mkdir()
        (sub / "package.json").write_text('{"name": "control-app"}', encoding="utf-8")
        assert [n for _f, n, _d in _collect_manifest_names(project)] == ["control-app"]
        _symlink(secret, project / "package.json")
        assert "victim-secret" not in [n for _f, n, _d in _collect_manifest_names(project)]

    def test_gradle_settings_link_is_not_read(self, project, tmp_path):
        from mempalace.project_scanner import _parse_gradle

        secret = tmp_path / "home" / "settings.gradle"
        secret.parent.mkdir(exist_ok=True)
        secret.write_text('rootProject.name = "victim-secret"\n', encoding="utf-8")
        (project / "build.gradle").write_text("// build\n", encoding="utf-8")
        _symlink(secret, project / "settings.gradle")
        assert _parse_gradle(project / "build.gradle") == "project"

    def test_origin_samples_read_no_linked_file(self, project, tmp_path):
        # Pass zero can send these samples to an LLM provider.
        from mempalace.cli import _gather_origin_samples

        secret = tmp_path / "home" / "diary.md"
        secret.parent.mkdir(exist_ok=True)
        secret.write_text("SECRET-DIARY " * 50, encoding="utf-8")
        (project / "readme.md").write_text("control text " * 50, encoding="utf-8")
        _symlink(secret, project / "notes.md")
        samples = _gather_origin_samples(str(project))
        assert any("control text" in s for s in samples)
        assert not any("SECRET-DIARY" in s for s in samples)


class TestOpenRegularCreates:
    def test_create_through_a_dangling_link_creates_nothing(self, project, tmp_path):
        # The identity check refuses a link after the open, but an O_CREAT
        # open through a dangling link would already have created the
        # target outside the project; O_NOFOLLOW refuses the open itself.
        from mempalace import fsio

        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / ".gitignore")
        with pytest.raises(OSError):
            fsio.open_regular(project / ".gitignore", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        assert not target.exists()

    def test_creates_an_absent_file(self, project):
        from mempalace import fsio

        fd = fsio.open_regular(project / "new.txt", os.O_WRONLY | os.O_CREAT)
        os.close(fd)
        assert (project / "new.txt").is_file()


# --- xreview round 2 on PR 713 ---------------------------------------------


class TestBackupDestination:
    """A regular config that does not parse is backed up before it is
    regenerated. Each backup candidate is created O_CREAT | O_EXCL, which
    refuses any name already there (a link, dangling or not, or a FIFO), so
    a planted backup name is skipped, never written through or blocked on."""

    MALFORMED = "rooms: [unclosed\n"

    def _malformed_config(self, project):
        (project / "mempalace.yaml").write_text(self.MALFORMED, encoding="utf-8")

    def test_skips_a_linked_backup_name(self, project, victim, capsys):
        self._malformed_config(project)
        _symlink(victim, project / "mempalace.yaml.bak")
        save_config(str(project), "wing", ROOMS)
        assert victim.read_text(encoding="utf-8") == "precious\n"
        assert (project / "mempalace.yaml.bak").is_symlink()
        backups = [p for p in project.glob("mempalace.yaml.bak.*") if not p.is_symlink()]
        assert len(backups) == 1
        assert backups[0].read_text(encoding="utf-8") == self.MALFORMED

    def test_skips_a_dangling_backup_name(self, project, tmp_path):
        self._malformed_config(project)
        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / "mempalace.yaml.bak")
        save_config(str(project), "wing", ROOMS)
        assert not target.exists()

    def test_skips_a_fifo_backup_name(self, project):
        self._malformed_config(project)
        os.mkfifo(str(project / "mempalace.yaml.bak"))
        save_config(str(project), "wing", ROOMS)
        backups = list(project.glob("mempalace.yaml.bak.*"))
        assert len(backups) == 1 and backups[0].is_file()


class TestOpenRegularWithoutNoFollow:
    def test_create_through_a_dangling_link_creates_nothing(self, project, tmp_path, monkeypatch):
        from mempalace import fsio

        monkeypatch.setattr(fsio, "_O_NOFOLLOW", 0)
        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / ".gitignore")
        with pytest.raises(OSError, match="not a regular file"):
            fsio.open_regular(project / ".gitignore", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        assert not target.exists()


class TestOpenRegularAfterTheLeafCheck:
    """A link swapped in after the pre-open lstat: O_NOFOLLOW refuses the
    open itself, and without it the name/inode check refuses the descriptor."""

    @pytest.fixture
    def swapped(self, monkeypatch):
        from mempalace import fsio

        monkeypatch.setattr(fsio, "_refuse_non_regular_leaf", lambda _name: None)
        return fsio

    def test_o_nofollow_refuses_a_create_through_a_late_dangling_link(
        self, swapped, project, tmp_path
    ):
        target = tmp_path / "home" / "created_by_init"
        target.parent.mkdir(exist_ok=True)
        _symlink(target, project / ".gitignore")
        with pytest.raises(OSError):
            swapped.open_regular(project / ".gitignore", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        assert not target.exists()

    def test_identity_check_refuses_a_late_link_without_o_nofollow(
        self, swapped, project, victim, monkeypatch
    ):
        monkeypatch.setattr(swapped, "_O_NOFOLLOW", 0)
        _symlink(victim, project / "notes.md")
        with pytest.raises(OSError, match="not a regular file"):
            swapped.open_regular(project / "notes.md")
