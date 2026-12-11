"""No file under scratch/ is tracked (Flow 6da06b27, 2026-12-10).

scratch/ is gitignored, but a file added there with --force stays tracked. On a host that links a scratch
dir to a shared location, a checkout that writes a tracked path under it replaces the link with a real
directory. Anything worth keeping goes in deploy/, docs/ or scripts/.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_nothing_under_scratch_is_tracked():
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    r = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", "scratch/"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert r.stdout.split() == []
