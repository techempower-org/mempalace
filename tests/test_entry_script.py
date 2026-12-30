"""tests/_entry_script.py: a spawned ``mempalace`` must run the checkout under test.

Each case builds its own "interpreter" (a shell wrapper that runs this Python with a fake ``mempalace`` package on
its path) and its own entry script, so no real install is read or changed.
"""

import os
import sys
from pathlib import Path

import pytest

from _entry_script import entry_script_problem, require_entry_script

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="#! entry scripts are POSIX")


def _checkout(root: Path) -> Path:
    pkg = root / "mempalace"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    return root


def _wrapper(tmp_path: Path, body: str, name: str = "python") -> Path:
    wrapper = tmp_path / "bin" / name
    wrapper.parent.mkdir(exist_ok=True)
    wrapper.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    os.chmod(wrapper, 0o755)
    return wrapper


def _interpreter(tmp_path: Path, package_root: Path) -> Path:
    """An interpreter whose ``import mempalace`` finds ``package_root/mempalace``, as an editable install would."""
    return _wrapper(tmp_path, f'PYTHONPATH="{package_root}" exec "{sys.executable}" "$@"')


def _script(tmp_path: Path, text: str) -> Path:
    script = tmp_path / "bin" / "mempalace"
    script.parent.mkdir(exist_ok=True)
    script.write_text(text + "\nimport sys\n", encoding="utf-8")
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
    # -I -S: no PYTHONPATH, no site-packages (so no installed mempalace either), cwd an empty directory
    python = _wrapper(tmp_path, f'exec "{sys.executable}" -I -S "$@"')
    script = _script(tmp_path, f"#!{python}")
    problem = entry_script_problem(script, _checkout(tmp_path / "here"))
    assert problem is not None and "cannot import mempalace" in problem


def test_an_interpreter_steered_by_the_environment_is_checked_in_the_childs(tmp_path, monkeypatch):
    """A shim that picks its package from a variable (pyenv-style): set in the test's environment, not in the
    child's, the check must see what the child sees."""
    here = _checkout(tmp_path / "here")
    older = _checkout(tmp_path / "older")
    shim = _wrapper(tmp_path, f'PYTHONPATH="${{PICK_ROOT:-{older}}}" exec "{sys.executable}" "$@"')
    script = _script(tmp_path, f"#!{shim}")
    monkeypatch.setenv("PICK_ROOT", str(here))
    child_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}
    assert (
        entry_script_problem(script, here) is None
    )  # the test's own environment picks this checkout
    problem = entry_script_problem(script, here, env=child_env)
    assert problem is not None and str((older / "mempalace").resolve()) in problem


def test_a_pythonpath_in_the_tests_environment_does_not_pass_the_check(tmp_path, monkeypatch):
    """With no child environment given, PYTHONPATH is dropped: a child started with a plain environment
    does not have it."""
    here = _checkout(tmp_path / "here")
    python = _wrapper(
        tmp_path, f'exec "{sys.executable}" -S "$@"'
    )  # takes PYTHONPATH from its environment
    script = _script(tmp_path, f"#!{python}")
    monkeypatch.setenv("PYTHONPATH", str(here))
    problem = entry_script_problem(script, here)
    assert problem is not None and "cannot import mempalace" in problem


def test_pips_long_path_form_is_read_from_its_exec_line(tmp_path):
    """pip's script when the interpreter path is too long for a #! line or holds a space."""
    here = _checkout(tmp_path / "here")
    python = _interpreter(tmp_path, here)
    script = _script(tmp_path, f"#!/bin/sh\n'''exec' \"{python}\" \"$0\" \"$@\"\n' '''")
    assert entry_script_problem(script, here) is None
    older = _checkout(tmp_path / "older")
    _interpreter(tmp_path, older)  # the same wrapper path now finds the other checkout
    problem = entry_script_problem(script, here)
    assert problem is not None and "not this checkout" in problem


def test_a_bad_script_fails_the_test_and_never_skips_it(tmp_path):
    """The headline rule. pytest.raises(pytest.fail.Exception) would let a skip escape as a skip, so both
    outcomes are caught here and only the failure passes."""
    outcome = "returned"
    try:
        require_entry_script(
            script=tmp_path / "bin" / "mempalace", checkout=_checkout(tmp_path / "here")
        )
    except pytest.fail.Exception as exc:
        outcome = "failed"
        assert "entry script check" in str(exc)
    except pytest.skip.Exception:
        outcome = "skipped"
    assert outcome == "failed"


def test_a_good_script_is_returned(tmp_path):
    here = _checkout(tmp_path / "here")
    script = _script(tmp_path, f"#!{_interpreter(tmp_path, here)}")
    assert require_entry_script(script=script, checkout=here) == str(script)
