"""tests/_entry_script.py: a spawned ``mempalace`` must run the checkout under test.

Each case builds its own "interpreter" (a shell wrapper that runs this Python with a fake ``mempalace`` package on
its path) and its own entry script, so no real install is read or changed.
"""

import os
import sys
from pathlib import Path

import pytest

from _entry_script import entry_script_problem

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="#! entry scripts are POSIX")


def _checkout(root: Path) -> Path:
    pkg = root / "mempalace"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    return root


def _interpreter(tmp_path: Path, package_root: Path) -> Path:
    """An interpreter whose ``import mempalace`` finds ``package_root/mempalace``, as an editable install would."""
    wrapper = tmp_path / "bin" / "python"
    wrapper.parent.mkdir(exist_ok=True)
    wrapper.write_text(
        f'#!/bin/sh\nPYTHONPATH="{package_root}" exec "{sys.executable}" "$@"\n', encoding="utf-8"
    )
    os.chmod(wrapper, 0o755)
    return wrapper


def _script(tmp_path: Path, first_line: str) -> Path:
    script = tmp_path / "bin" / "mempalace"
    script.parent.mkdir(exist_ok=True)
    script.write_text(first_line + "\nimport sys\n", encoding="utf-8")
    return script


def test_a_script_that_runs_this_checkout_passes(tmp_path):
    here = _checkout(tmp_path / "here")
    script = _script(tmp_path, f"#!{_interpreter(tmp_path, here)}")
    assert entry_script_problem(script, here) is None


def test_a_script_from_another_checkout_is_named(tmp_path):
    here = _checkout(tmp_path / "here")
    older = _checkout(tmp_path / "older")
    script = _script(tmp_path, f"#!{_interpreter(tmp_path, older)}")
    problem = entry_script_problem(script, here)
    assert problem is not None
    assert str((older / "mempalace").resolve()) in problem
    assert "not this checkout" in problem


def test_a_missing_script_is_named(tmp_path):
    problem = entry_script_problem(tmp_path / "bin" / "mempalace", _checkout(tmp_path / "here"))
    assert problem is not None and "no entry script" in problem


def test_a_script_with_no_shebang_is_named(tmp_path):
    problem = entry_script_problem(_script(tmp_path, "import sys"), _checkout(tmp_path / "here"))
    assert problem is not None and "no #! line" in problem


def test_an_env_shebang_that_finds_nothing_is_named(tmp_path):
    script = _script(tmp_path, "#!/usr/bin/env no-such-python-here")
    problem = entry_script_problem(script, _checkout(tmp_path / "here"))
    assert problem is not None and "finds no interpreter" in problem


def test_an_interpreter_that_cannot_import_the_package_is_named(tmp_path):
    empty = tmp_path / "nothing"
    empty.mkdir()
    script = _script(tmp_path, f"#!{_interpreter(tmp_path, empty)}")
    problem = entry_script_problem(script, _checkout(tmp_path / "here"))
    # this Python may still find an installed mempalace; either way it is not this checkout's
    assert problem is not None
