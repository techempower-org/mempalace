"""GitignoreMatcher: ``**`` matching stays polynomial and keeps its semantics.

A ``.gitignore`` comes from the repository being mined, which the user may
only have cloned, so a pattern must never cost more than the product of its
length and the path's. The recursive matcher it replaces branched on every
``**`` and took minutes on a dozen of them.

Upstream 951b14bf's test, with one change for the fork: the speed tests count
``fnmatch`` calls against a budget instead of timing a wall clock (Sen
2026-12-14 16:19: no new wall-clock bounds; they flake under load). The
counter raises once the budget is spent, so an exponential matcher fails in
milliseconds instead of hanging the suite.
"""

import fnmatch
from pathlib import Path

import pytest

from mempalace import miner
from mempalace.miner import GitignoreMatcher

BASE = Path("/repo") if not str(Path.cwd()).startswith("\\\\") else Path.cwd()


class _BudgetSpent(Exception):
    pass


@pytest.fixture
def fnmatch_budget(monkeypatch):
    """Count ``fnmatch.fnmatch`` calls the miner makes; raise past ``budget``."""
    state = {"calls": 0, "budget": None}
    real = fnmatch.fnmatch

    def counting(name, pat):
        state["calls"] += 1
        if state["budget"] is not None and state["calls"] > state["budget"]:
            raise _BudgetSpent(f"over {state['budget']} fnmatch calls")
        return real(name, pat)

    monkeypatch.setattr(miner.fnmatch, "fnmatch", counting)
    return state


def _polynomial_budget(path_segments: int, pattern_segments: int) -> int:
    # The table makes at most one call per (path, pattern) cell; leave room
    # for the other match forms the matcher tries, not for a power of two.
    return 4 * (path_segments + 1) * (pattern_segments + 1)


def _matcher(*patterns):
    return GitignoreMatcher.from_patterns(BASE, list(patterns))


def _ignored(matcher, relative, is_dir=False):
    return matcher.matches(BASE / relative, is_dir=is_dir)


@pytest.mark.parametrize(
    "pattern, relative, expected",
    [
        ("**/zzz", "a/b/zzz", True),
        ("**/zzz", "zzz", True),
        ("**/zzz", "a/b/zzy", None),
        ("a/**/b", "a/b", True),
        ("a/**/b", "a/x/y/b", True),
        ("a/**/b", "x/a/b", None),
        ("a/**", "a/x/y", True),
        # Trailing ``**`` spans zero segments, as the matcher always did.
        ("a/**", "a", True),
        ("**/**/zzz", "a/b/zzz", True),
        ("**/**/**/zzz", "zzz", True),
        ("build/", "build/out.o", True),
        ("/root.txt", "root.txt", True),
        ("/root.txt", "sub/root.txt", None),
        ("docs/*.md", "docs/a.md", True),
        ("docs/*.md", "docs/sub/a.md", None),
    ],
)
def test_double_star_semantics(pattern, relative, expected):
    assert _ignored(_matcher(pattern), relative) is expected


def test_ignored_directory_covers_everything_under_it():
    matcher = _matcher("a/b")
    assert _ignored(matcher, "a/b/c/d.txt") is True


def test_negation_still_wins_in_order():
    matcher = _matcher("**/*.log", "!keep/**/*.log")
    assert _ignored(matcher, "x/y/a.log") is True
    assert _ignored(matcher, "keep/x/a.log") is False


def test_many_double_stars_stay_polynomial(fnmatch_budget):
    stars = "/".join(["**"] * 40) + "/zzz"
    matcher = _matcher(stars)
    deep = "/".join(f"d{i}" for i in range(60)) + "/file.txt"
    fnmatch_budget["budget"] = 2 * _polynomial_budget(61, 41)
    assert _ignored(matcher, deep) is None
    assert _ignored(matcher, deep.replace("file.txt", "zzz")) is True


def test_alternating_double_stars_stay_polynomial(fnmatch_budget):
    pattern = "/".join(["**", "x"] * 20) + "/zzz"
    matcher = _matcher(pattern)
    deep = "/".join(["x"] * 70) + "/file.txt"
    fnmatch_budget["budget"] = _polynomial_budget(71, 41)
    assert _ignored(matcher, deep) is None


def test_nested_gitignore_file_with_hostile_pattern(tmp_path, fnmatch_budget):
    (tmp_path / ".gitignore").write_text("/".join(["**"] * 30) + "/zzz\n", encoding="utf-8")
    matcher = GitignoreMatcher.from_dir(tmp_path)
    path = tmp_path.joinpath(*[f"d{i}" for i in range(50)], "zzz")
    fnmatch_budget["budget"] = 2 * _polynomial_budget(51, 31)
    assert matcher.matches(path, is_dir=False) is True
    # A path that does not match makes the old recursion try every split.
    assert matcher.matches(path.with_name("file.txt"), is_dir=False) is None


def test_the_budget_counts_the_matchers_calls(fnmatch_budget):
    """Positive control: the counter sees the miner's fnmatch calls at all."""
    assert _ignored(_matcher("a/**/b"), "a/x/y/b") is True
    assert fnmatch_budget["calls"] > 0
