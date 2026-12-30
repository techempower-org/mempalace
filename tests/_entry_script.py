"""Does the ``mempalace`` entry script beside this interpreter run this checkout?

A test that spawns ``mempalace ...`` as a child process tests whatever package that script imports, not the
checkout pytest collected. In an environment where the script came from an editable install of another checkout
(an older clone, another branch), the child runs that code: the in-process tests pass or fail on this checkout,
and the spawned ones on the other, with nothing to say so. ``entry_script_problem`` names that case and
``require_entry_script`` turns it into a failure, never a skip. A test that spawns the script passes it the
environment the child will get, so the check and the child see one environment (an interpreter shim steered by
an environment variable picks its Python from it).
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Mapping, Optional

CHECKOUT = Path(__file__).resolve().parents[1]

# With no child environment given, the probe runs as a child started with a plain environment would: the test
# process's own variables, less these, which point an interpreter at other code.
_PLAIN_DROP = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")


def entry_script() -> Path:
    """The ``mempalace`` script an install puts beside ``sys.executable``."""
    return Path(sys.executable).with_name("mempalace")


def _interpreter(script: Path, env: Mapping[str, str]) -> tuple[Optional[str], Optional[str]]:
    """(interpreter path, problem) from the script's #! line, or from the exec line of pip's long-path form."""
    try:
        with open(script, "rb") as f:
            first = f.readline(4096).decode("utf-8", "replace").strip()
            second = f.readline(4096).decode("utf-8", "replace").strip()
    except OSError as exc:
        return None, f"no entry script at {script} ({type(exc).__name__})"
    if not first.startswith("#!"):
        return None, f"{script} has no #! line"
    words = first[2:].split()
    if not words:
        return None, f"{script} has an empty #! line"
    if words == ["/bin/sh"] and second.startswith("'''exec'"):
        # pip writes this when the interpreter path is too long for a #! line or holds a space:
        #   #!/bin/sh
        #   '''exec' "<python>" "$0" "$@"
        try:
            parts = shlex.split(second)
        except ValueError:
            parts = []
        if len(parts) >= 2 and parts[0] == "exec":
            return parts[1], None
        return None, f"{script}: a /bin/sh exec line names no interpreter"
    if os.path.basename(words[0]) == "env":
        named = [w for w in words[1:] if not w.startswith("-")]
        found = shutil.which(named[0], path=env.get("PATH")) if named else None
        if found is None:
            return None, f"{script}: #! names {' '.join(words)}, which finds no interpreter"
        return found, None
    return words[0], None


def entry_script_problem(
    script: Optional[Path] = None,
    checkout: Path = CHECKOUT,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Why ``script`` would not run ``checkout``'s ``mempalace`` package, or None when it does.

    The script's own interpreter imports ``mempalace`` from an empty directory under ``env``, the environment the
    child gets (by default the test's own, less PYTHONPATH, PYTHONHOME and PYTHONSTARTUP), and the package it finds
    must be ``checkout/mempalace``."""
    script = entry_script() if script is None else Path(script)
    if env is None:
        env = {k: v for k, v in os.environ.items() if k not in _PLAIN_DROP}
    env = dict(env)
    interp, problem = _interpreter(script, env)
    if problem:
        return problem
    want = (checkout / "mempalace").resolve()
    with tempfile.TemporaryDirectory() as empty:
        try:
            done = subprocess.run(
                [
                    interp,
                    "-c",
                    "import mempalace, os, sys; sys.stdout.write(os.path.dirname(mempalace.__file__))",
                ],
                cwd=empty,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return f"{script}: its interpreter {interp} did not run ({type(exc).__name__})"
    if done.returncode != 0:
        return f"{script}: its interpreter {interp} cannot import mempalace (rc {done.returncode})"
    got = Path(done.stdout.strip()).resolve()
    if got != want:
        return f"{script} runs the mempalace package at {got}, not this checkout's {want}"
    return None


_checked: dict = {}


def require_entry_script(
    env: Optional[Mapping[str, str]] = None,
    script: Optional[Path] = None,
    checkout: Path = CHECKOUT,
) -> str:
    """The entry script's path, once it is shown to run ``checkout`` under ``env`` (the child's environment);
    otherwise the calling test FAILS, never skips: a spawned test against other code proves nothing about this
    checkout. Each (script, checkout, environment) is checked once per run."""
    import pytest

    script = entry_script() if script is None else Path(script)
    key = (str(script), str(checkout), None if env is None else tuple(sorted(env.items())))
    if key not in _checked:
        _checked[key] = entry_script_problem(script, checkout, env)
    if _checked[key]:
        pytest.fail(f"entry script check: {_checked[key]}", pytrace=False)
    return str(script)
