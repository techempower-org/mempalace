"""Every timer in this repo has a row in docs/CHECKS.md (row 7957ed97, 2026-12-11).

A timer nobody listed is one whose red state nobody can read: what it does, how often, what failed means and
where to look all live in that row.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _rows():
    text = (ROOT / "docs" / "CHECKS.md").read_text(encoding="utf-8")
    lines = text.splitlines()
    start = next(i for i, r in enumerate(lines) if r.startswith("| timer |"))
    header = [c.strip() for c in lines[start].strip("|").split("|")]
    rows = []
    for r in lines[start + 2 :]:
        if not r.startswith("|"):
            break
        rows.append(dict(zip(header, (c.strip() for c in r.strip("|").split("|")))))
    return header, rows


def _tracked_timers():
    """Every tracked *.timer, wherever it sits (xreview r1 on #679: no directory is skipped)."""
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", "*.timer"],
        capture_output=True,
        check=True,
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def _repo_timers():
    return {Path(p).name for p in _tracked_timers()}


def test_timer_file_names_are_unique():
    # rows are keyed by file name: two tracked timers with one name would share a row
    names = [Path(p).name for p in _tracked_timers()]
    assert len(names) == len(set(names)), sorted(n for n in names if names.count(n) > 1)


def test_the_table_has_its_columns():
    header, rows = _rows()
    for need in ("timer", "host", "unit kind", "cadence", "does", "red means", "where to look"):
        assert need in header, need
    assert rows


def test_every_timer_in_the_repo_has_a_row():
    _header, rows = _rows()
    listed = {r["timer"] for r in rows}
    missing = sorted(_repo_timers() - listed)
    assert not missing, f"timers with no docs/CHECKS.md row: {missing}"
