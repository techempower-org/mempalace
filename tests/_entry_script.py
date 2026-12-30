"""Does the ``mempalace`` entry script beside this interpreter run this checkout?

A test that spawns ``mempalace ...`` as a child process tests whatever package that script imports, not the
checkout pytest collected. In an environment where the script came from an editable install of another checkout
(an older clone, another branch), the child runs that code: the in-process tests pass or fail on this checkout,
and the spawned ones on the other, with nothing to say so. ``entry_script_problem`` names that case; the
``mempalace_entry_script`` fixture in conftest.py turns it into a failure, never a skip.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

CHECKOUT = Path(__file__).resolve().parents[1]


def entry_script() -> Path:
    """The ``mempalace`` script an install puts beside ``sys.executable``."""
    return Path(sys.executable).with_name("mempalace")


def _interpreter(script: Path) -> tuple[Optional[str], Optional[str]]:
    """(interpreter path, problem) from the script's first line."""
    try:
        with open(script, "rb") as f:
            first = f.readline(4096).decode("utf-8", "replace").strip()
    except OSError as exc:
        return None, f"no entry script at {script} ({type(exc).__name__})"
    if not first.startswith("#!"):
        return None, f"{script} has no #! line"
    words = first[2:].split()
    if not words:
        return None, f"{script} has an empty #! line"
    if os.path.basename(words[0]) == "env":
        named = [w for w in words[1:] if not w.startswith("-")]
        found = shutil.which(named[0]) if named else None
        if found is None:
            return None, f"{script}: #! names {' '.join(words)}, which finds no interpreter"
        return found, None
    return words[0], None


def entry_script_problem(script: Optional[Path] = None, checkout: Path = CHECKOUT) -> Optional[str]:
    """Why ``script`` would not run ``checkout``'s ``mempalace`` package, or None when it does.

    The script's own interpreter imports ``mempalace`` from an empty directory with no PYTHONPATH, as a child
    started with a plain environment would, and the package it finds must be ``checkout/mempalace``."""
    script = entry_script() if script is None else Path(script)
    interp, problem = _interpreter(script)
    if problem:
        return problem
    want = (checkout / "mempalace").resolve()
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")
    }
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


def require_entry_script() -> str:
    """The entry script's path, once it is shown to run this checkout; otherwise the calling test FAILS (never
    skips): a spawned test against another checkout's code proves nothing about this one. Checked once per run."""
    import pytest

    if "problem" not in _checked:
        _checked["problem"] = entry_script_problem()
    if _checked["problem"]:
        pytest.fail(f"entry script check: {_checked['problem']}", pytrace=False)
    return str(entry_script())
