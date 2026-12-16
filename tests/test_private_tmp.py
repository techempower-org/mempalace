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
