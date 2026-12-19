"""tests/_private_tmp.py: the ancestor rule the test temp root is chosen by (the mine checkpoint store's own), and
the three answers conftest acts on.

Every chain is built under tmp_path and checked up to a base inside it (``top``), so the answers do not depend on
where the tester's TMPDIR sits.
"""

import os

import pytest

from _private_tmp import chain_private, header_line, private_tmp_root

pytestmark = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX ownership and modes only")


def _dir(path, mode):
    path.mkdir()
    os.chmod(path, mode)
    return path


@pytest.fixture
def base(tmp_path):
    return _dir(tmp_path / "base", 0o700)


def test_a_group_writable_directory_is_not_private(base):
    assert chain_private(str(_dir(base / "g", 0o775)), top=str(base)) is False


def test_a_private_directory_under_a_group_writable_one_is_not_private(base):
    inner = _dir(_dir(base / "g", 0o775) / "inner", 0o700)
    assert chain_private(str(inner), top=str(base)) is False


def test_a_sticky_world_writable_directory_is_private(base):
    assert chain_private(str(_dir(base / "s", 0o1777)), top=str(base)) is True


def test_a_0700_chain_is_private(base):
    assert chain_private(str(_dir(_dir(base / "p", 0o700) / "q", 0o700)), top=str(base)) is True


def test_a_path_that_does_not_exist_is_not_private(base):
    assert chain_private(str(base / "missing"), top=str(base)) is False


def test_a_path_through_a_symlink_is_not_private_even_to_a_private_directory(base):
    # The store opens each component with O_NOFOLLOW, so it refuses a root reached through a link. Here the link
    # sits in a private directory and points at a 0700 directory under a group-writable one: neither form passes.
    real = _dir(_dir(base / "g", 0o775) / "real", 0o700)
    os.symlink(real, base / "link")
    assert chain_private(str(base / "link"), top=str(base)) is False
    assert chain_private(str(real), top=str(base)) is False


def test_a_symlinked_ancestor_is_not_private_even_when_its_target_is(base):
    target = _dir(base / "t", 0o700)
    os.symlink(target, base / "cache")
    _dir(target / "mempalace-tests", 0o700)
    assert chain_private(str(base / "cache" / "mempalace-tests"), top=str(base)) is False
    # control: the real path passes
    assert chain_private(str(target / "mempalace-tests"), top=str(base)) is True


def test_a_candidate_through_a_symlink_is_skipped_for_the_next(base):
    tmpdir = _dir(_dir(base / "g", 0o775) / "tmp", 0o700)
    real = _dir(_dir(base / "g2", 0o775) / "cache", 0o700)
    os.symlink(real, base / "cache")
    private = _dir(base / "c2", 0o700)
    got = private_tmp_root(
        str(tmpdir), candidates=[str(base / "cache"), str(private)], top=str(base)
    )
    assert got == (str(private), "relocated")


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a 0500 directory"
)
def test_a_private_candidate_this_session_cannot_write_is_skipped(base):
    tmpdir = _dir(_dir(base / "g", 0o775) / "tmp", 0o700)
    readonly = _dir(base / "ro", 0o500)
    private = _dir(base / "c2", 0o700)
    try:
        # private, so only the access check can refuse it
        assert chain_private(str(readonly), top=str(base)) is True
        got = private_tmp_root(str(tmpdir), candidates=[str(readonly), str(private)], top=str(base))
        assert got == (str(private), "relocated")
    finally:
        os.chmod(readonly, 0o700)


def test_a_private_tmpdir_chain_changes_nothing(base):
    tmpdir = _dir(_dir(base / "p", 0o700) / "tmp", 0o700)
    assert private_tmp_root(str(tmpdir), candidates=[], top=str(base)) == (None, "default")
    assert header_line("default") is None


def test_a_tmpdir_under_a_group_writable_parent_moves_to_the_first_private_candidate(base):
    tmpdir = _dir(_dir(base / "g", 0o775) / "tmp", 0o700)
    shared = _dir(_dir(base / "g2", 0o775) / "c1", 0o700)
    private = _dir(base / "c2", 0o700)
    later = _dir(base / "c3", 0o700)
    cands = [str(base / "absent"), str(shared), str(private), str(later)]
    got = private_tmp_root(str(tmpdir), candidates=cands, top=str(base))
    assert got == (str(private), "relocated")
    assert "use a private temp root instead" in header_line("relocated")


def test_no_private_candidate_is_none_and_warns_not_private(base):
    tmpdir = _dir(_dir(base / "g", 0o775) / "tmp", 0o700)
    cands = [str(_dir(_dir(base / f"g{i}", 0o775) / "c", 0o700)) for i in (1, 2)]
    assert private_tmp_root(str(tmpdir), candidates=cands, top=str(base)) == (None, "none")
    line = header_line("none")
    assert "no private temp root was found" in line and '"not private"' in line
