"""A fork-change ``seq`` shared by two entries is renumbered after the merge, and refused on main if it survives.

Concurrent pull requests each take ``--next-seq``, so a collision is expected and never blocks a merge (#473): on a
pull request check-docs only warns. After the merge, ``maintain-fork-changes.py`` gives the later entry (by date,
then file name) the next free seq, and the strict check on main refuses a duplicate that is still there. The groups
that were already shared when this check arrived are listed in ``docs/fork-changes-legacy-seqs.txt`` and pass while
they stay exactly as listed; one that grows or changes members is refused like a new one.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fork_changes  # noqa: E402

_spec = importlib.util.spec_from_file_location("mfc_dupseq", SCRIPTS / "maintain-fork-changes.py")
mfc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mfc)

RENUMBERS = "maintain-fork-changes renumbers the later one"


def _entry(id_, seq, date="2026-09-10", commit="HEAD"):
    return {
        "id": id_,
        "seq": seq,
        "date": date,
        "bucket": "Fixed",
        "commit": commit,
        "area": "CLI",
        "summary": f"summary for {id_}",
    }


def _write(d: Path, *entries) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    names = {}
    for e in entries:
        names[e["id"]] = fork_changes.write_entry(e, d).name
    return names


def _baseline(path: Path, lines: list[str]) -> Path:
    path.write_text(
        "# seq groups shared before the duplicate check; each passes only while exactly as listed\n"
        + "".join(line + "\n" for line in lines)
    )
    return path


def _seqs(d: Path) -> dict:
    return {e["id"]: int(e["seq"]) for e in fork_changes.load_entries(d)}


class TestBaselineOnThisRepo:
    def test_the_repo_has_no_duplicate_outside_the_baseline(self):
        entries = fork_changes.load_entries()
        assert fork_changes.seq_problems(entries, fork_changes.load_seq_baseline()) == []

    def test_the_baseline_no_longer_lists_280(self):
        assert 280 not in fork_changes.load_seq_baseline()

    def test_nothing_is_left_to_renumber_here(self):
        entries = fork_changes.load_entries()
        assert fork_changes.renumber_plan(entries, fork_changes.load_seq_baseline()) == []


class TestProblems:
    def test_a_new_duplicate_names_both_files_and_the_fix(self, tmp_path):
        names = _write(
            tmp_path / "e", _entry("a", 5), _entry("b", 5, date="2026-09-11"), _entry("c", 4)
        )
        problems = fork_changes.seq_problems(fork_changes.load_entries(tmp_path / "e"), {})
        assert len(problems) == 1, problems
        assert names["a"] in problems[0] and names["b"] in problems[0] and "seq 5" in problems[0]
        assert RENUMBERS in problems[0]

    def test_a_listed_group_passes(self, tmp_path):
        names = _write(tmp_path / "e", _entry("a", 5), _entry("b", 5))
        base = fork_changes.load_seq_baseline(
            _baseline(tmp_path / "b.txt", [f"5  {names['a']} {names['b']}"])
        )
        assert fork_changes.seq_problems(fork_changes.load_entries(tmp_path / "e"), base) == []

    def test_a_listed_group_that_grows_is_refused(self, tmp_path):
        names = _write(
            tmp_path / "e", _entry("a", 5), _entry("b", 5), _entry("c", 5, date="2026-09-12")
        )
        base = fork_changes.load_seq_baseline(
            _baseline(tmp_path / "b.txt", [f"5  {names['a']} {names['b']}"])
        )
        problems = fork_changes.seq_problems(fork_changes.load_entries(tmp_path / "e"), base)
        assert len(problems) == 1 and names["c"] in problems[0] and RENUMBERS in problems[0], (
            problems
        )

    @pytest.mark.parametrize("now", [("a", "c"), ("a",)])
    def test_a_listed_group_whose_members_changed_is_refused(self, tmp_path, now):
        entries = {"a": _entry("a", 5), "b": _entry("b", 4), "c": _entry("c", 5)}
        names = _write(
            tmp_path / "e", *[entries[k] for k in ("a", "b", "c") if k in now or k == "b"]
        )
        base = fork_changes.load_seq_baseline(
            _baseline(
                tmp_path / "b.txt",
                [f"5  {names['a']} {fork_changes.entry_filename(_entry('b', 5))}"],
            )
        )
        problems = fork_changes.seq_problems(fork_changes.load_entries(tmp_path / "e"), base)
        assert any("fork-changes-legacy-seqs.txt" in p and "seq 5" in p for p in problems), problems

    @pytest.mark.parametrize("line", ["x  a.yaml b.yaml", "5  a.yaml", "5"])
    def test_a_malformed_baseline_line_is_refused(self, tmp_path, line):
        with pytest.raises(fork_changes.ManifestError, match="b.txt:2"):
            fork_changes.load_seq_baseline(_baseline(tmp_path / "b.txt", [line]))

    def test_a_seq_listed_twice_in_the_baseline_is_refused(self, tmp_path):
        with pytest.raises(fork_changes.ManifestError, match="seq 5"):
            fork_changes.load_seq_baseline(
                _baseline(tmp_path / "b.txt", ["5  a.yaml b.yaml", "5  c.yaml d.yaml"])
            )

    def test_a_missing_baseline_is_empty(self, tmp_path):
        assert fork_changes.load_seq_baseline(tmp_path / "none.txt") == {}


class TestRenumber:
    def test_the_later_by_date_takes_the_next_free_seq(self, tmp_path):
        _write(
            tmp_path / "e",
            _entry("early", 5, date="2026-09-10"),
            _entry("late", 5, date="2026-09-11"),
            _entry("top", 7),
        )
        plan = fork_changes.renumber_plan(fork_changes.load_entries(tmp_path / "e"), {})
        assert [(e["id"], n) for e, n in plan] == [("late", 8)]

    def test_the_date_decides_before_the_file_name(self, tmp_path):
        # a file whose name no longer starts with its date (the date was edited): the date inside counts first
        d = tmp_path / "e"
        names = _write(
            d, _entry("early", 5, date="2026-09-10"), _entry("late", 5, date="2026-09-11")
        )
        (d / names["early"]).rename(d / "zz-early.yaml")
        (d / names["late"]).rename(d / "aa-late.yaml")
        plan = fork_changes.renumber_plan(fork_changes.load_entries(d), {})
        assert [(e["id"], n) for e, n in plan] == [("late", 6)]

    def test_on_the_same_date_the_later_file_name_moves(self, tmp_path):
        _write(tmp_path / "e", _entry("zeta", 5), _entry("alpha", 5))
        plan = fork_changes.renumber_plan(fork_changes.load_entries(tmp_path / "e"), {})
        assert [(e["id"], n) for e, n in plan] == [("zeta", 6)]

    def test_three_sharing_a_seq_leave_the_earliest(self, tmp_path):
        _write(
            tmp_path / "e",
            _entry("c", 5, date="2026-09-12"),
            _entry("a", 5, date="2026-09-10"),
            _entry("b", 5, date="2026-09-11"),
        )
        plan = fork_changes.renumber_plan(fork_changes.load_entries(tmp_path / "e"), {})
        assert [(e["id"], n) for e, n in plan] == [("b", 6), ("c", 7)]

    def test_a_grown_listed_group_renumbers_only_the_newcomer(self, tmp_path):
        names = _write(
            tmp_path / "e",
            _entry("a", 5, date="2026-09-12"),
            _entry("b", 5, date="2026-09-13"),
            _entry("new", 5, date="2026-09-01"),
        )
        base = fork_changes.load_seq_baseline(
            _baseline(tmp_path / "b.txt", [f"5  {names['a']} {names['b']}"])
        )
        plan = fork_changes.renumber_plan(fork_changes.load_entries(tmp_path / "e"), base)
        assert [(e["id"], n) for e, n in plan] == [("new", 6)]

    def test_maintain_writes_the_seq_and_a_second_run_changes_nothing(self, tmp_path):
        d = tmp_path / "e"
        _write(
            d,
            _entry("early", 5, commit="abc1234"),
            _entry("late", 5, date="2026-09-11", commit="abc1234"),
        )
        args = [
            "--dir",
            str(d),
            "--no-resolve-head",
            "--no-repair",
            "--legacy-file",
            str(tmp_path / "n.txt"),
            "--seq-baseline",
            str(tmp_path / "none.txt"),
        ]
        assert mfc.main(args) == 0
        assert _seqs(d) == {"early": 5, "late": 6}
        late = yaml.safe_load(
            (d / fork_changes.entry_filename(_entry("late", 5, date="2026-09-11"))).read_text()
        )
        assert late["summary"] == "summary for late" and late["commit"] == "abc1234"
        before = {p.name: p.read_bytes() for p in d.iterdir()}
        assert mfc.main(args) == 0
        assert {p.name: p.read_bytes() for p in d.iterdir()} == before

    def test_check_mode_reports_a_pending_renumber_and_writes_nothing(self, tmp_path, capsys):
        d = tmp_path / "e"
        _write(
            d,
            _entry("early", 5, commit="abc1234"),
            _entry("late", 5, date="2026-09-11", commit="abc1234"),
        )
        before = {p.name: p.read_bytes() for p in d.iterdir()}
        rc = mfc.main(
            [
                "--check",
                "--dir",
                str(d),
                "--no-resolve-head",
                "--no-repair",
                "--legacy-file",
                str(tmp_path / "n.txt"),
                "--seq-baseline",
                str(tmp_path / "none.txt"),
            ]
        )
        assert rc == 1
        assert "late" in capsys.readouterr().out
        assert {p.name: p.read_bytes() for p in d.iterdir()} == before


def _check_docs_repo(tmp_path: Path, entries, baseline_lines=()) -> Path:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / ".github" / "workflows").mkdir(parents=True)
    shutil.copy(SCRIPTS / "check-docs.sh", root / "scripts" / "check-docs.sh")
    shutil.copy(SCRIPTS / "fork_changes.py", root / "scripts" / "fork_changes.py")
    (root / "scripts" / "failure_shape_recall.py").write_text("import sys\nsys.exit(0)\n")
    (root / ".github" / "workflows" / "lint-docs.yml").write_text("jobs: {}\n")
    for name in ("README.md", "CLAUDE.md", "FORK_CHANGELOG.md"):
        (root / name).write_text("# placeholder\n")
    _write(root / "docs" / "fork-changes", *entries)
    if baseline_lines:
        _baseline(root / "docs" / "fork-changes-legacy-seqs.txt", list(baseline_lines))
    (root / "bin" / "gh").write_text("#!/usr/bin/env bash\nexit 0\n")
    (root / "bin" / "pytest").write_text("#!/usr/bin/env bash\necho '0 tests collected'\n")
    for stub in ("gh", "pytest"):
        (root / "bin" / stub).chmod(0o755)
    # a wrapper, not a symlink: a venv's python found through a link elsewhere loses the venv
    (root / "bin" / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (root / "bin" / "python3").chmod(0o755)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


def _check_docs(root: Path, **env) -> "tuple[int, str]":
    e = dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}", HOME=str(root), **env)
    e.pop("FORK_DOCS_RENDER_AFTER_MERGE", None)
    e.update(env)
    proc = subprocess.run(
        ["bash", "scripts/check-docs.sh"],
        cwd=root,
        env=e,
        capture_output=True,
        text=True,
        timeout=180,
    )
    return proc.returncode, proc.stdout + proc.stderr


class TestCheckDocsStep:
    DUP = (_entry("a", 5), _entry("b", 5, date="2026-09-11"))

    def test_strict_refuses_a_duplicate_and_names_both_files(self, tmp_path):
        rc, out = _check_docs(_check_docs_repo(tmp_path, self.DUP))
        assert rc == 1, out
        line = next(ln for ln in out.splitlines() if "seq 5" in ln)
        assert "✗" in line and RENUMBERS in line
        for e in self.DUP:
            assert fork_changes.entry_filename(e) in line

    def test_a_pull_request_only_warns(self, tmp_path):
        rc, out = _check_docs(
            _check_docs_repo(tmp_path, self.DUP), FORK_DOCS_RENDER_AFTER_MERGE="1"
        )
        line = next(ln for ln in out.splitlines() if "seq 5" in ln)
        assert "!" in line and "✗" not in line and RENUMBERS in line
        assert rc == 0, out

    def test_distinct_seqs_pass_strict(self, tmp_path):
        rc, out = _check_docs(_check_docs_repo(tmp_path, (_entry("a", 5), _entry("b", 6))))
        assert "no fork-change seq is shared" in out, out
        assert rc == 0, out

    def test_a_listed_group_passes_strict(self, tmp_path):
        names = [fork_changes.entry_filename(e) for e in self.DUP]
        rc, out = _check_docs(_check_docs_repo(tmp_path, self.DUP, [f"5  {names[0]} {names[1]}"]))
        assert rc == 0, out
