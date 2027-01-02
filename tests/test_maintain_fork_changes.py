"""#476: entry commit shas are resolved AFTER the merge, by the merge
step — not written by the lane.

The previous resolver scanned the 12 lines after a ``commit:`` line for
any ``#NN`` and mapped that number to a recent commit. Measured on the 12
entries this repo actually needed fixed, it resolved 3 and got all three
wrong — one matched against an **upstream** issue number — and silently
left 9 unresolved while reporting success.

So the tests here mostly pin the *refusals*. Leaving an entry unresolved
is harmless and visible; a confident wrong sha is neither, and
``check-docs`` cannot catch it, because asserting a sha *resolves* is
satisfied by any real commit.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import fork_changes  # noqa: E402

_spec = importlib.util.spec_from_file_location("mfc", SCRIPTS / "maintain-fork-changes.py")
mfc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mfc)


def _entry(**kw):
    e = {
        "seq": 1,
        "id": "an-entry",
        "date": "2026-09-11",
        "bucket": "Fixed",
        "commit": "HEAD",
        "area": "CLI",
        "summary": "a thing changed",
    }
    e.update(kw)
    return e


class TestResolveHeadFromForkPr:
    def test_uses_the_merge_commit_sha_from_the_api(self):
        e = _entry(fork_pr=475)

        changes, unresolved = mfc.resolve_head_entries([e], fetch=lambda pr: "abcdef1")

        assert unresolved == []
        assert changes == [(e, "abcdef1")]

    def test_an_unmerged_pr_is_left_alone(self):
        """The sha does not exist yet — that is not a defect."""
        changes, unresolved = mfc.resolve_head_entries([_entry(fork_pr=999)], fetch=lambda pr: None)

        assert changes == []
        assert "not merged" in unresolved[0][1]

    def test_without_fork_pr_it_refuses_rather_than_inferring(self):
        """The old resolver inferred here, from prose, and was wrong."""
        changes, unresolved = mfc.resolve_head_entries(
            [_entry(body="fixes the thing from #433 and upstream #1829")],
            fetch=lambda pr: "should-not-be-called",
        )

        assert changes == []
        assert "no fork_pr" in unresolved[0][1]

    def test_a_non_numeric_fork_pr_is_reported_not_crashed_on(self):
        changes, unresolved = mfc.resolve_head_entries(
            [_entry(fork_pr="not-a-number")], fetch=lambda pr: "x"
        )

        assert changes == []
        assert "not a number" in unresolved[0][1]

    def test_entries_with_a_concrete_sha_are_untouched(self):
        changes, unresolved = mfc.resolve_head_entries(
            [_entry(commit="1234567")], fetch=lambda pr: "nope"
        )

        assert (changes, unresolved) == ([], [])


class TestSquashSubjectMatch:
    SUBJECTS = [
        ("aaaaaaa1", "fix(cli): do the thing (#418) (#457)"),
        ("bbbbbbb2", "fix(cli): do the thing"),
        ("ccccccc3", "feat(cli): something else (#460)"),
    ]

    def test_matches_the_squash_subject_not_the_branch_commit_itself(self):
        hits = mfc.squash_subject_match("fix(cli): do the thing", self.SUBJECTS)

        assert hits == ["aaaaaaa1"], "the identical bare subject must not match"

    def test_no_match_returns_empty_rather_than_a_near_miss(self):
        assert mfc.squash_subject_match("fix(cli): do the THING differently", self.SUBJECTS) == []


class TestRepairDangling:
    def test_repoints_a_non_ancestor_to_its_squash_commit(self):
        e = _entry(commit="dead123")
        subjects = [("5555555", "fix(cli): do the thing (#457)")]

        changes, unresolved = mfc.repair_dangling(
            [e],
            "origin/main",
            is_ancestor=lambda sha, branch: False,
            subject_of=lambda sha: "fix(cli): do the thing",
            branch_subjects=subjects,
        )

        assert unresolved == []
        assert changes == [(e, "5555555")]

    def test_an_ancestor_is_left_alone(self):
        changes, unresolved = mfc.repair_dangling(
            [_entry(commit="abc1234")],
            "origin/main",
            is_ancestor=lambda sha, branch: True,
            subject_of=lambda sha: pytest.fail("must not need a subject"),
            branch_subjects=[],
        )

        assert (changes, unresolved) == ([], [])

    def test_ambiguity_refuses_instead_of_picking(self):
        subjects = [
            ("1111111", "fix(cli): do the thing (#1)"),
            ("2222222", "fix(cli): do the thing (#2)"),
        ]

        changes, unresolved = mfc.repair_dangling(
            [_entry(commit="dead123")],
            "origin/main",
            is_ancestor=lambda sha, branch: False,
            subject_of=lambda sha: "fix(cli): do the thing",
            branch_subjects=subjects,
        )

        assert changes == []
        assert "2 subject matches" in unresolved[0][1]

    def test_a_vanished_object_is_reported_not_guessed(self):
        changes, unresolved = mfc.repair_dangling(
            [_entry(commit="dead123")],
            "origin/main",
            is_ancestor=lambda sha, branch: False,
            subject_of=lambda sha: None,
            branch_subjects=[],
        )

        assert changes == []
        assert "object is gone" in unresolved[0][1]

    def test_an_allowlisted_id_with_the_matching_sha_is_skipped(self):
        """Documented-unrecoverable entries must not re-report forever."""
        changes, unresolved = mfc.repair_dangling(
            [_entry(id="old-thing", commit="dead123")],
            "origin/main",
            is_ancestor=lambda sha, branch: False,
            subject_of=lambda sha: pytest.fail("must not be consulted"),
            branch_subjects=[],
            legacy_ids={"old-thing": "dead123"},
        )

        assert (changes, unresolved) == ([], [])

    def test_an_allowlisted_id_whose_sha_CHANGED_is_no_longer_skipped(self):
        """The exemption covers one known-bad sha, not the entry forever.

        Otherwise an allowlisted entry could be edited to any sha at all
        — including a plausible wrong one, which would be an ancestor and
        pass every check — and never be looked at again.
        """
        changes, unresolved = mfc.repair_dangling(
            [_entry(id="old-thing", commit="beef999")],
            "origin/main",
            is_ancestor=lambda sha, branch: False,
            subject_of=lambda sha: "some subject",
            branch_subjects=[],
            legacy_ids={"old-thing": "dead123"},
        )

        assert changes == []
        assert "not an ancestor" in unresolved[0][1], "must be reported, not skipped"


class TestLegacyFile:
    """The allowlist is keyed on ``(id, sha)``, never on id alone.

    Keyed on the id only, an allowlisted entry's ``commit:`` could later
    be changed to anything at all and stay skipped forever — the file
    would grant a permanent exemption to the entry rather than recording
    one known-bad sha. Pinning the sha means a resolved (or corrupted)
    entry starts failing the check until its line is removed, which is
    exactly the prompt we want.
    """

    def test_parses_id_and_sha_pairs(self, tmp_path):
        p = tmp_path / "legacy.txt"
        p.write_text("# a comment\n\nfirst-id  abc1234   # note\nsecond-id\tdef5678\n")

        assert mfc.load_legacy_ids(p) == {"first-id": "abc1234", "second-id": "def5678"}

    def test_an_id_without_a_sha_is_rejected_not_silently_exempted(self, tmp_path):
        p = tmp_path / "legacy.txt"
        p.write_text("lonely-id\n")

        with pytest.raises(ValueError, match="needs '<id> <sha>'"):
            mfc.load_legacy_ids(p)

    def test_absent_file_is_empty_not_an_error(self, tmp_path):
        assert mfc.load_legacy_ids(tmp_path / "nope.txt") == {}


class TestWriteBack:
    def test_applying_a_change_rewrites_only_the_commit_field(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mfc, "gh_merge_commit_sha", lambda pr, repo=None: "fedcba9")
        e = _entry(commit="HEAD", fork_pr=475, body="keep\nthis\n")
        path = fork_changes.write_entry(e, tmp_path)

        rc = mfc.main(
            [
                "--dir",
                str(tmp_path),
                "--no-repair",
                "--legacy-file",
                str(tmp_path / "none.txt"),
            ]
        )

        after = yaml.safe_load(path.read_text())
        assert rc == 0
        assert after["body"] == "keep\nthis\n"
        assert after["summary"] == e["summary"]
        assert after["commit"] == "fedcba9"


def test_check_mode_fails_when_an_entry_is_unresolved(tmp_path, capsys):
    fork_changes.write_entry(_entry(commit="HEAD"), tmp_path)

    rc = mfc.main(
        ["--check", "--dir", str(tmp_path), "--no-repair", "--legacy-file", str(tmp_path / "n.txt")]
    )

    assert rc == 1, "an unresolved HEAD must not read as success"
    assert "no fork_pr" in capsys.readouterr().err


class TestResolveHeadByFileAdd:
    """#476: `commit: HEAD` resolves from the commit that ADDED the entry
    file — the squash commit by construction, since the file arrives with
    the PR. Deterministic, offline, and needs nothing from the author,
    who cannot know the PR number when writing the entry.
    """

    def test_resolves_from_the_adding_commit(self, tmp_path):
        e = _entry(commit="HEAD")
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: "cafe123",
            is_ancestor=lambda sha, ref: True,
        )

        assert unresolved == []
        assert changes == [(e, "cafe123")]

    def test_NEVER_touches_an_entry_that_already_has_a_sha(self, tmp_path):
        """The boundary that makes this mechanism safe.

        Every entry file that predates the one-file-per-entry split was
        created by the SPLIT's own commit. So asking "what added this
        file" about an already-resolved entry returns the migration
        commit — which would rewrite 137 correct historical shas to one
        wrong value, and that value is an ancestor of main, so it would
        pass the ancestry check forever and look right.
        """
        e = _entry(commit="9060e09")
        e["_path"] = str(tmp_path / "old.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: pytest.fail(
                "must not ask about an entry that already has a sha"
            ),
        )

        assert (changes, unresolved) == ([], [])

    def test_disagreement_with_the_api_refuses_rather_than_choosing(self, tmp_path):
        e = _entry(commit="HEAD", fork_pr=480)
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: "aaaaaaa",
            fetch=lambda pr: "bbbbbbb",
            is_ancestor=lambda sha, ref: True,
        )

        assert changes == []
        assert "refusing to choose" in unresolved[0][1]

    def test_agreement_with_the_api_resolves(self, tmp_path):
        e = _entry(commit="HEAD", fork_pr=480)
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: "aaaaaaa",
            fetch=lambda pr: "aaaaaaa",
            is_ancestor=lambda sha, ref: True,
        )

        assert unresolved == []
        assert changes == [(e, "aaaaaaa")]

    def test_a_missing_adding_commit_is_reported_not_guessed(self, tmp_path):
        e = _entry(commit="HEAD")
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e], "HEAD", adding_commit=lambda path, branch: None
        )

        assert changes == []
        assert "could not find the commit" in unresolved[0][1]

    def test_an_unverifiable_fork_pr_is_a_NOTE_not_a_refusal(self, tmp_path):
        """A guessed number cannot corrupt the result, but it is still
        wrong documentation — so it is surfaced, not ignored.

        lucid wrote `fork_pr: 483` before `gh pr create` returned and the
        PR came back 490; 483 does not exist (404), so the API answer is
        None, file-add stands alone and is already right. Advisory rather
        than blocking, because an advisory that fails --check is an
        advisory someone deletes.
        """
        e = _entry(commit="HEAD", fork_pr=483)
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: "e4d52a3",
            fetch=lambda pr: None,
            is_ancestor=lambda sha, ref: True,
        )

        assert changes == [(e, "e4d52a3")], "file-add still resolves correctly"
        assert unresolved == [], "a guessed number must not block resolution"
        assert "unverifiable" in notes[0][1]


class TestFileAddAgainstRealGit:
    """The #480 case, end to end against a real repository.

    #480's own entry has `commit: HEAD` and **no** `fork_pr`, because the
    entry was written before the PR existed and a guessed number would
    have been worse than none. That is precisely the case file-add
    resolution exists for, and the tests above stub `adding_commit`, so
    they prove the wiring but not the git invocation. These drive real
    `git log`.
    """

    @staticmethod
    def _repo(tmp_path, monkeypatch):
        import subprocess as sp

        sp.run(["git", "init", "-q", str(tmp_path)], check=True)
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            sp.run(["git", "-C", str(tmp_path), "config", k, v], check=True)
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def _commit(self, tmp_path, path, body, msg):
        import subprocess as sp

        full = tmp_path / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(body)
        sp.run(["git", "-C", str(tmp_path), "add", path], check=True)
        sp.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", msg], check=True)
        return sp.run(
            ["git", "-C", str(tmp_path), "rev-parse", "--short=7", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_no_fork_pr_resolves_to_the_commit_that_added_the_file(self, tmp_path, monkeypatch):
        repo = self._repo(tmp_path, monkeypatch)
        self._commit(repo, "README.md", "unrelated\n", "chore: unrelated first commit")
        rel = "docs/fork-changes/2026-09-11-fork-changes-per-entry-pipeline.yaml"
        adding = self._commit(
            repo, rel, "id: x\ncommit: HEAD\n", "refactor(docs): the change (#480)"
        )
        self._commit(repo, "other.txt", "later\n", "chore: a later commit")

        e = _entry(commit="HEAD")
        e.pop("fork_pr", None)
        e["_path"] = rel
        assert "fork_pr" not in e, "this is the no-fork_pr case"

        # verify_ref="HEAD": the temp repo has no origin/main, and this test
        # is about file-add, not the ancestry gate (covered separately). The
        # REAL git_is_ancestor still runs — against this repo's HEAD.
        changes, unresolved, notes = mfc.resolve_head_by_file_add([e], "HEAD", verify_ref="HEAD")

        assert unresolved == [], unresolved
        assert notes == [], "no fork_pr means nothing to cross-check or warn about"
        assert changes == [(e, adding)], "must be the ADDING commit, not the tip"

    def test_a_later_edit_does_not_move_the_answer(self, tmp_path, monkeypatch):
        """`--diff-filter=A` means the ADD, so editing an entry later
        (a typo fix, a reworded body) must not re-point its sha."""
        repo = self._repo(tmp_path, monkeypatch)
        rel = "docs/fork-changes/e.yaml"
        adding = self._commit(repo, rel, "id: e\ncommit: HEAD\n", "feat: add entry (#1)")
        self._commit(repo, rel, "id: e\ncommit: HEAD\nsummary: fixed typo\n", "docs: typo (#2)")

        assert mfc.git_file_add_commit(rel) == adding

    def test_a_renamed_entry_file_still_resolves_to_its_original_add(self, tmp_path, monkeypatch):
        """Entry filenames embed the date, so correcting a date renames
        the file. `--follow` keeps the original add as the answer."""
        import subprocess as sp

        repo = self._repo(tmp_path, monkeypatch)
        old_rel = "docs/fork-changes/2026-09-10-e.yaml"
        adding = self._commit(repo, old_rel, "id: e\ncommit: HEAD\n" + "x" * 200, "feat: add (#1)")
        new_rel = "docs/fork-changes/2026-09-11-e.yaml"
        sp.run(["git", "-C", str(repo), "mv", old_rel, new_rel], check=True)
        sp.run(
            ["git", "-C", str(repo), "commit", "-q", "-m", "docs: fix the date (#2)"], check=True
        )

        assert mfc.git_file_add_commit(new_rel) == adding

    def test_an_untracked_path_is_reported_not_guessed(self, tmp_path, monkeypatch):
        repo = self._repo(tmp_path, monkeypatch)
        self._commit(repo, "README.md", "x\n", "chore: init")

        assert mfc.git_file_add_commit("docs/fork-changes/never-committed.yaml") is None

    def test_an_unmerged_entry_is_NOT_resolved_to_its_branch_commit(self, tmp_path, monkeypatch):
        """The property that stops #472 from recurring through this door.

        Run against `origin/main` (the sweep's default), an entry whose
        file has not merged yet finds NO add — so it stays `HEAD` instead
        of being written with the branch commit, which the squash would
        orphan moments later. That is exactly the failure this whole
        mechanism replaced, and file-add could otherwise reintroduce it:
        asked about `HEAD` on a feature branch it happily returns the
        branch commit.
        """
        import subprocess as sp

        repo = self._repo(tmp_path, monkeypatch)
        self._commit(repo, "README.md", "x\n", "chore: init")
        sp.run(["git", "-C", str(repo), "branch", "-M", "main"], check=True)
        sp.run(["git", "-C", str(repo), "checkout", "-q", "-b", "feature"], check=True)
        rel = "docs/fork-changes/unmerged.yaml"
        branch_sha = self._commit(repo, rel, "id: u\ncommit: HEAD\n", "feat: not merged yet (#9)")

        # Asked about the branch, file-add finds the branch commit...
        assert mfc.git_file_add_commit(rel, "feature") == branch_sha
        # ...but asked about main — which is what the sweep uses — it finds nothing.
        assert mfc.git_file_add_commit(rel, "main") is None

        e = _entry(commit="HEAD")
        e["_path"] = rel
        changes, unresolved, _notes = mfc.resolve_head_by_file_add([e], "main", verify_ref="main")

        assert changes == [], "an unmerged entry must not be resolved"
        assert "could not find the commit" in unresolved[0][1]


class TestAncestryGateBeforeWrite:
    """Oracle's rider on #492: a candidate sha is checked against
    `origin/main` BEFORE it can be written, and refused otherwise.

    The `--branch=origin/main` default already made a branch commit hard
    to write, but a default is one argument away from being wrong. The
    question the caller actually needs answered is not "which ref did you
    ask about" but "is this commit on main" — so that is what gets
    asserted, which makes the hazard impossible rather than unlikely.
    """

    def test_a_branch_only_sha_is_refused_not_written(self, tmp_path):
        e = _entry(commit="HEAD")
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "some-feature-branch",
            adding_commit=lambda path, branch: "b4a9c11",
            is_ancestor=lambda sha, ref: False,  # not on origin/main
        )

        assert changes == [], "a sha that is not on main must never be written"
        assert "not an ancestor of origin/main" in unresolved[0][1]
        assert "refusing to write it" in unresolved[0][1]

    def test_the_gate_verifies_against_origin_main_regardless_of_branch(self, tmp_path):
        """Even asked about a branch, the VERIFY ref stays origin/main."""
        seen = []
        e = _entry(commit="HEAD")
        e["_path"] = str(tmp_path / "x.yaml")

        mfc.resolve_head_by_file_add(
            [e],
            "a-feature-branch",
            adding_commit=lambda path, branch: "abc1234",
            is_ancestor=lambda sha, ref: seen.append((sha, ref)) or True,
        )

        assert seen == [("abc1234", "origin/main")]

    def test_an_ancestor_sha_still_resolves(self, tmp_path):
        e = _entry(commit="HEAD")
        e["_path"] = str(tmp_path / "x.yaml")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: "abc1234",
            is_ancestor=lambda sha, ref: True,
        )

        assert (changes, unresolved) == ([(e, "abc1234")], [])


class TestARefusalStopsTheRun:
    """A refusal from the file-add resolver is an answer, not a gap: main() must not hand the entry to the fork_pr
    fallback, which would write the API's sha without the cross-check or the ancestry gate that refused it.

    The fallback is for entries file-add could not answer at all (no commit added the file); that case still
    resolves through fork_pr, as documented beside it in main(). Driven end to end against a real temporary
    repository, with the API stubbed: nothing here touches the network.
    """

    @staticmethod
    def _git(repo, *args):
        import subprocess as sp

        return sp.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def _repo(self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        self._git(repo, "init", "-q")
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            self._git(repo, "config", k, v)
        (repo / "README.md").write_text("x\n")
        self._git(repo, "add", "README.md")
        self._git(repo, "commit", "-q", "-m", "chore: init")
        monkeypatch.chdir(repo)
        return repo

    def _add_entry(self, repo, **kw):
        path = fork_changes.write_entry(_entry(**kw), repo / "entries")
        self._git(repo, "add", str(path.relative_to(repo)))
        self._git(repo, "commit", "-q", "-m", "feat: the change")
        return path, self._git(repo, "rev-parse", "--short=7", "HEAD")

    def _main(self, repo, monkeypatch, api_sha, commits=()):
        """main() with the API stubbed: ``api_sha`` is every PR's merge sha, ``commits`` its own commits (None: the
        list could not be read)."""
        monkeypatch.setattr(mfc, "gh_merge_commit_sha", lambda pr, repo=None: api_sha)
        listed = None if commits is None else [self._git(repo, "rev-parse", c) for c in commits]
        monkeypatch.setattr(mfc, "gh_pr_commits", lambda pr, repo=None: listed, raising=False)
        return mfc.main(
            [
                "--dir",
                str(repo / "entries"),
                "--no-repair",
                "--branch",
                "HEAD",
                "--legacy-file",
                str(repo / "none.txt"),
            ]
        )

    def test_a_refusal_to_choose_stops_and_writes_nothing(self, tmp_path, monkeypatch, capsys):
        repo = self._repo(tmp_path, monkeypatch)
        path, _adding = self._add_entry(repo, fork_pr=900)
        # the adding commit is on "main"
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, "b0b0b0b")  # the PR's merge sha disagrees with file-add

        assert rc != 0, "a refusal to choose must not read as success"
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "the fork_pr fallback wrote its sha"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_a_sha_refused_as_off_main_is_not_written_through_fork_pr(
        self, tmp_path, monkeypatch, capsys
    ):
        repo = self._repo(tmp_path, monkeypatch)
        # "main" stops before the entry's commit
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        path, adding = self._add_entry(repo, fork_pr=901)

        # the PR's merge sha AGREES with file-add, so the cross-check passes and the ancestry gate is what refuses;
        # handed to the fallback, the branch commit itself would be written
        rc = self._main(repo, monkeypatch, adding)

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "the fork_pr fallback wrote its sha"
        )
        assert "refusing to write it" in capsys.readouterr().err

    def _merge(self, repo, branch, subject):
        """A commit on main, then ``branch`` merged with a merge commit (two parents); returns the merge's short sha."""
        self._git(repo, "checkout", "-q", "main")
        (repo / f"{branch}.txt").write_text("main moved on\n")
        self._git(repo, "add", f"{branch}.txt")
        self._git(repo, "commit", "-q", "-m", f"chore: main before {branch}")
        self._git(repo, "merge", "-q", "--no-ff", branch, "-m", subject)
        return self._git(repo, "rev-parse", "--short=7", "HEAD")

    def test_a_merge_commit_that_holds_the_adding_commit_is_written(self, tmp_path, monkeypatch):
        # the shape of a PR merged with a merge commit: file-add finds the branch commit (on main through the
        # merge's second parent), the API gives the merge commit. Both are on main; the merge commit is written.
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "feature")
        path, adding = self._add_entry(repo, fork_pr=904)
        merge = self._merge(repo, "feature", "perf: the change (#904)")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        assert merge != adding

        rc = self._main(repo, monkeypatch, merge, commits=[adding])

        assert rc == 0
        assert yaml.safe_load(path.read_text())["commit"] == merge

    def test_a_merge_commit_not_on_main_is_refused(self, tmp_path, monkeypatch, capsys):
        # the merge-commit shape, but "main" stops before the merge: the merge commit is not on main
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "feature")
        path, adding = self._add_entry(repo, fork_pr=910)
        self._git(repo, "update-ref", "refs/remotes/origin/main", "main")
        merge = self._merge(repo, "feature", "perf: the change (#910)")

        rc = self._main(repo, monkeypatch, merge, commits=[adding])

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "a merge commit off main was written"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_another_prs_merge_commit_is_a_real_disagreement(self, tmp_path, monkeypatch, capsys):
        # the API's sha is a merge commit on main, but not one that holds the commit that added the entry
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "other")
        (repo / "other-change.txt").write_text("y\n")
        self._git(repo, "add", "other-change.txt")
        self._git(repo, "commit", "-q", "-m", "feat: another change")
        other_merge = self._merge(repo, "other", "feat: another change (#905)")
        self._git(repo, "checkout", "-q", "-b", "feature")
        path, adding = self._add_entry(repo, fork_pr=906)
        self._merge(repo, "feature", "feat: the change (#906)")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(
            repo, monkeypatch, other_merge, commits=[adding]
        )  # even if its list held the commit

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "another PR's merge sha was written"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_a_later_prs_merge_commit_is_a_real_disagreement(self, tmp_path, monkeypatch, capsys):
        # a wrong fork_pr naming a LATER PR merged with a merge commit: that merge holds every earlier commit on
        # main, the adding one too, but it did not bring it in (its first parent already had it)
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "feature")
        path, adding = self._add_entry(repo, fork_pr=908)
        self._merge(repo, "feature", "feat: the change (#908)")
        self._git(repo, "checkout", "-q", "-b", "later")
        (repo / "later-change.txt").write_text("w\n")
        self._git(repo, "add", "later-change.txt")
        self._git(repo, "commit", "-q", "-m", "feat: a later change")
        later_merge = self._merge(repo, "later", "feat: a later change (#909)")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, later_merge, commits=[adding])

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "a later PR's merge sha was written"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_a_later_single_parent_commit_is_a_real_disagreement(
        self, tmp_path, monkeypatch, capsys
    ):
        # the API's sha holds the adding commit and is on main, but it is no merge commit: nothing says it is
        # this PR's merge, so the two answers disagree
        repo = self._repo(tmp_path, monkeypatch)
        path, adding = self._add_entry(repo, fork_pr=907)
        (repo / "later.txt").write_text("z\n")
        self._git(repo, "add", "later.txt")
        self._git(repo, "commit", "-q", "-m", "chore: a later commit")
        later = self._git(repo, "rev-parse", "--short=7", "HEAD")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, later, commits=[adding])

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "a later commit's sha was written"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_one_agreeing_candidate_resolves(self, tmp_path, monkeypatch):
        repo = self._repo(tmp_path, monkeypatch)
        path, adding = self._add_entry(repo, fork_pr=902)
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, adding)

        assert rc == 0
        assert yaml.safe_load(path.read_text())["commit"] == adding

    def test_no_file_add_answer_still_falls_back_to_fork_pr(self, tmp_path, monkeypatch):
        repo = self._repo(tmp_path, monkeypatch)
        # never committed: no commit added the file, so file-add has no answer
        path = fork_changes.write_entry(_entry(fork_pr=903), repo / "entries")

        rc = self._main(repo, monkeypatch, "fedcba9")

        assert rc == 0
        assert yaml.safe_load(path.read_text())["commit"] == "fedcba9"

    def test_a_merge_pr_whose_own_commits_hold_the_adding_commit_writes_the_merge(
        self, tmp_path, monkeypatch
    ):
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "feature")
        (repo / "first.txt").write_text("a first step\n")
        self._git(repo, "add", "first.txt")
        self._git(repo, "commit", "-q", "-m", "feat: a first step")
        first = self._git(repo, "rev-parse", "--short=7", "HEAD")
        path, adding = self._add_entry(repo, fork_pr=911)
        merge = self._merge(repo, "feature", "feat: the change (#911)")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, merge, commits=[first, adding])

        assert rc == 0
        assert yaml.safe_load(path.read_text())["commit"] == merge

    def test_a_merge_of_main_into_another_branch_fast_forwarded_is_refused(
        self, tmp_path, monkeypatch, capsys
    ):
        # main holds A (it adds the entry). A branch forked before A merges main into itself (M: its first parent
        # the branch tip, its second main with A); main fast-forwards to M. A wrong fork_pr names that branch's
        # PR, whose merge sha is M. A is on main through M and not through M^1, but it is none of that PR's own
        # commits: the PR did not bring it in.
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "other")
        (repo / "other.txt").write_text("b\n")
        self._git(repo, "add", "other.txt")
        self._git(repo, "commit", "-q", "-m", "feat: another change")
        other = self._git(repo, "rev-parse", "--short=7", "HEAD")
        self._git(repo, "checkout", "-q", "main")
        path, _adding = self._add_entry(repo, fork_pr=912)
        self._git(repo, "checkout", "-q", "other")
        self._git(repo, "merge", "-q", "--no-ff", "main", "-m", "Merge main into other")
        m = self._git(repo, "rev-parse", "--short=7", "HEAD")
        self._git(repo, "checkout", "-q", "main")
        self._git(repo, "merge", "-q", "--ff-only", "other")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, m, commits=[other, m])

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "a merge that did not bring the entry in was written"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_a_merge_pr_whose_commits_cannot_be_read_is_refused(
        self, tmp_path, monkeypatch, capsys
    ):
        repo = self._repo(tmp_path, monkeypatch)
        self._git(repo, "branch", "-M", "main")
        self._git(repo, "checkout", "-q", "-b", "feature")
        path, _adding = self._add_entry(repo, fork_pr=913)
        merge = self._merge(repo, "feature", "feat: the change (#913)")
        self._git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        rc = self._main(repo, monkeypatch, merge, commits=None)

        assert rc != 0
        assert yaml.safe_load(path.read_text())["commit"] == "HEAD", (
            "written without the PR's own commits"
        )
        assert "refusing to choose" in capsys.readouterr().err

    def test_git_is_ancestor_fails_loudly_on_a_bad_rev(self, tmp_path, monkeypatch):
        # only exit 1 means "not an ancestor"; a rev git cannot read (exit 128) is no answer at all
        repo = self._repo(tmp_path, monkeypatch)
        head = self._git(repo, "rev-parse", "HEAD")
        assert mfc.git_is_ancestor(head, "HEAD") is True
        with pytest.raises(RuntimeError, match="is-ancestor"):
            mfc.git_is_ancestor(head, "0000000deadbeef^1")

    def test_a_git_error_in_the_merge_check_stops_the_entry(self):
        # a "no" from a git that could not answer would lean toward writing (the ^1 check): it must stop instead
        e = _entry(fork_pr=914)
        e["_path"] = "entries/x.yaml"
        git_error = getattr(mfc, "GitError", RuntimeError)

        def is_ancestor(a, b):
            if b.endswith("^1"):
                raise git_error("git merge-base --is-ancestor exited 128")
            return True

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e],
            "HEAD",
            adding_commit=lambda path, branch: "abc1234",
            fetch=lambda pr: "def5678",
            is_ancestor=is_ancestor,
            pr_commits=lambda pr: ["abc1234" + "0" * 33],
        )

        assert changes == []
        assert len(unresolved) == 1 and "exited 128" in unresolved[0][1]

    def test_an_entry_with_no_file_path_stops_and_is_never_handed_to_fork_pr(
        self, tmp_path, monkeypatch, capsys
    ):
        repo = self._repo(tmp_path, monkeypatch)
        e = _entry(fork_pr=915)  # loaded without a path: nothing to write it back to
        monkeypatch.setattr(mfc.fork_changes, "load_entries", lambda d: [e])

        rc = self._main(repo, monkeypatch, "fedcba9")

        assert rc != 0
        assert "no file path" in capsys.readouterr().err

    def test_a_git_error_in_the_ancestry_gate_stops_the_entry(self):
        e = _entry(fork_pr=916)
        e["_path"] = "entries/x.yaml"
        git_error = getattr(mfc, "GitError", RuntimeError)

        def is_ancestor(a, b):
            raise git_error("git merge-base --is-ancestor exited 128")

        changes, unresolved, _notes = mfc.resolve_head_by_file_add(
            [e], "HEAD", adding_commit=lambda path, branch: "abc1234", is_ancestor=is_ancestor
        )

        assert changes == []
        assert len(unresolved) == 1 and "exited 128" in unresolved[0][1]

    def test_a_git_error_in_the_repair_pass_is_not_read_as_dangling(self):
        # a subject that matches one squash would otherwise re-point the entry on a "no" git never gave
        git_error = getattr(mfc, "GitError", RuntimeError)

        def is_ancestor(a, b):
            raise git_error("git merge-base --is-ancestor exited 128")

        e = _entry(commit="abc1234")
        changes, unresolved = mfc.repair_dangling(
            [e],
            "origin/main",
            is_ancestor=is_ancestor,
            subject_of=lambda sha: "feat: the change",
            branch_subjects=[("def5678" + "0" * 33, "feat: the change (#917)")],
        )

        assert changes == []
        assert len(unresolved) == 1 and "exited 128" in unresolved[0][1]
