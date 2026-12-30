"""The resolution sweep refuses a base that would make its checks blind (#496).

`scripts/sweep-fork-changes.sh` is the lead's last step of every wave. Its
"zero `commit: HEAD` remain" check enumerates entries with
`fork_changes.py --commit-refs --include-head`; on a base without
`--include-head` that enumeration drops every HEAD entry before anything looks
at it, so the check reads zero however many remain. The script must refuse
such a base before it resolves, renders or commits anything.

These tests drive the REAL script over throwaway git repos (a bare `origin`
and a clone) built under the project's own `tmp/`, never /tmp. The repo's
helper scripts are stubs: the stub resolver writes a marker when it runs, so
"refused before anything ran" is observed rather than assumed.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "sweep-fork-changes.sh"

FORK_CHANGES_WITH = "import sys\n# argparse: --commit-refs, --include-head\nsys.exit(0)\n"
FORK_CHANGES_WITHOUT = "import sys\n# argparse: --commit-refs only\nsys.exit(0)\n"
CHECK_DOCS_WITH = "#!/usr/bin/env bash\n# fork_changes.py --commit-refs --include-head\nexit 0\n"
CHECK_DOCS_WITHOUT = "#!/usr/bin/env bash\n# fork_changes.py --commit-refs\nexit 0\n"
# The stub resolver records that it ran, then stops the sweep (exit 1) so a
# positive control never reaches the renderers, check-docs or the suite.
MAINTAIN_WITH = (
    "import pathlib\n"
    "def resolve_head_by_file_add():\n"
    "    pass\n"
    "pathlib.Path('resolver-ran').write_text('1')\n"
    "raise SystemExit(1)\n"
)
MAINTAIN_WITHOUT = MAINTAIN_WITH.replace("def resolve_head_by_file_add", "def resolve_by_subject")


def _env(home):
    return {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
        "GIT_CONFIG_NOSYSTEM": "1",
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
    }


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=_env(cwd)
    )


def _write_scripts(repo, fork_changes, check_docs, maintain):
    scripts = repo / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copy2(SCRIPT, scripts / SCRIPT.name)
    (scripts / "fork_changes.py").write_text(fork_changes)
    (scripts / "check-docs.sh").write_text(check_docs)
    (scripts / "maintain-fork-changes.py").write_text(maintain)


@pytest.fixture
def make_repo(tmp_path_factory):
    """Build ``origin`` (bare) + a clone on branch ``sweep`` from origin/main."""
    made = []

    def build(fork_changes=FORK_CHANGES_WITH, check_docs=CHECK_DOCS_WITH, maintain=MAINTAIN_WITH):
        root = REPO / "tmp"
        root.mkdir(exist_ok=True)
        base = root / Path(tmp_path_factory.mktemp("sweep", numbered=True)).name
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        made.append(base)
        seed = base / "seed"
        seed.mkdir()
        _git(seed, "init", "-q", "-b", "main")
        _write_scripts(seed, fork_changes, check_docs, maintain)
        (seed / ".gitignore").write_text("resolver-ran\n")
        entries = seed / "docs" / "fork-changes"
        entries.mkdir(parents=True)
        (entries / "2026-12-28-landed.yaml").write_text(
            "seq: 1\nid: landed\ndate: '2026-12-28'\nbucket: Fixed\n"
            "commit: HEAD\narea: Docs\nsummary: x\n"
        )
        _git(seed, "add", "-A")
        _git(seed, "commit", "-q", "-m", "seed")
        _git(base, "clone", "-q", "--bare", str(seed), "origin.git")
        _git(base, "clone", "-q", str(base / "origin.git"), "clone")
        clone = base / "clone"
        _git(clone, "switch", "-q", "-c", "sweep")
        return clone

    yield build
    for path in made:
        shutil.rmtree(path, ignore_errors=True)


def _run(repo):
    return subprocess.run(
        ["bash", "scripts/sweep-fork-changes.sh", "--dry-run"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=_env(repo),
    )


def _assert_refused_before_anything_ran(repo, result, head_before):
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert not (repo / "resolver-ran").exists(), "the resolver ran on a refused base"
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before, "a commit was made"
    assert _git(repo, "status", "--porcelain").stdout == "", "the tree was written to"


def _head(repo):
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_refuses_a_base_whose_fork_changes_lacks_include_head(make_repo):
    repo = make_repo(fork_changes=FORK_CHANGES_WITHOUT)
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "--include-head" in r.stderr
    assert "scripts/fork_changes.py" in r.stderr
    assert "blind" in r.stderr


def test_refuses_a_base_whose_check_docs_lacks_include_head(make_repo):
    """check-docs' --strict-resolved enumerates through the same flag."""
    repo = make_repo(check_docs=CHECK_DOCS_WITHOUT)
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "scripts/check-docs.sh" in r.stderr
    assert "--include-head" in r.stderr


def test_a_branch_commit_adding_include_head_does_not_satisfy_the_base_check(make_repo):
    """The base's own blobs are read, not the working tree: the sweep resolves
    against origin/main, so origin/main is what must carry the flag."""
    repo = make_repo(fork_changes=FORK_CHANGES_WITHOUT)
    (repo / "scripts" / "fork_changes.py").write_text(FORK_CHANGES_WITH)
    _git(repo, "commit", "-q", "-am", "local only: add --include-head")
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "--include-head" in r.stderr


def test_refuses_a_base_without_the_file_add_resolver(make_repo):
    repo = make_repo(maintain=MAINTAIN_WITHOUT)
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "file-add resolver" in r.stderr


def test_a_base_with_both_passes_the_base_check_and_reaches_the_resolver(make_repo):
    """Positive control: the base check must be capable of passing."""
    repo = make_repo()
    r = _run(repo)
    out = r.stdout + r.stderr
    assert "file-add resolver and --include-head present" in r.stdout, out
    assert (repo / "resolver-ran").exists(), out
    # The stub resolver exits 1, which the sweep reports as unresolved.
    assert r.returncode == 1
    assert "unresolved" in r.stderr


def test_refuses_a_branch_that_adds_its_own_entry(make_repo):
    repo = make_repo()
    (repo / "docs" / "fork-changes" / "2026-12-28-sweep.yaml").write_text(
        "seq: 2\nid: sweep\ndate: '2026-12-28'\nbucket: Fixed\n"
        "commit: HEAD\narea: Docs\nsummary: x\n"
    )
    _git(repo, "add", "docs/fork-changes/2026-12-28-sweep.yaml")
    _git(repo, "commit", "-q", "-m", "an entry for the sweep itself")
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "adds an entry" in r.stderr


def test_refuses_on_main(make_repo):
    repo = make_repo()
    _git(repo, "switch", "-q", "main")
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "on main" in r.stderr


def test_refuses_a_branch_behind_origin_main(make_repo):
    repo = make_repo()
    # origin/main moves on after the sweep branch was cut.
    other = repo.parent / "other"
    _git(repo.parent, "clone", "-q", str(repo.parent / "origin.git"), "other")
    (other / "later").write_text("x\n")
    _git(other, "add", "later")
    _git(other, "commit", "-q", "-m", "merged after the branch was cut")
    _git(other, "push", "-q", "origin", "main")
    head = _head(repo)
    r = _run(repo)
    _assert_refused_before_anything_ran(repo, r, head)
    assert "does not contain origin/main" in r.stderr
