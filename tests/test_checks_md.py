"""Every timer in this repo has a row in docs/CHECKS.md (row 7957ed97, 2026-12-11).

A timer nobody listed is one whose red state nobody can read: what it does, how often, what failed means and
where to look all live in that row.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "node_modules", "tmp", "scratch", ".claude"}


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


def _repo_timers():
    found = set()
    for p in ROOT.rglob("*.timer"):
        if not SKIP.intersection(p.relative_to(ROOT).parts):
            found.add(p.name)
    return found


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
