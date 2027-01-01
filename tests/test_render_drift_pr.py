"""scripts/render-drift-pr.sh: one docs(generated) PR when main's rendered docs are behind, nothing when they are not.

``origin`` is a real bare repository, so leases and shas behave as they do on GitHub. ``git`` on PATH is a wrapper that
logs its arguments and runs the real one; ``gh`` is a fake that keeps its pull requests in a file. The fixture's render
scripts are stubs: an entry that says ``commit: HEAD`` is the drift.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "render-drift-pr.sh"
INSTALL = ROOT / "scripts" / "install-render-drift-timer.sh"
UNITS = ROOT / "deploy" / "systemd"
BRANCH = "docs/generated-refresh"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("flock"), reason="a Linux shell script"
)

MAINTAIN = """
import pathlib, subprocess
sha = subprocess.check_output(["git", "rev-parse", "--short=7", "origin/main"], text=True).strip()
for p in pathlib.Path("docs/fork-changes").glob("*.yaml"):
    s = p.read_text()
    if "commit: HEAD" in s:
        p.write_text(s.replace("commit: HEAD", "commit: " + sha))
"""
RENDER = """
import pathlib
out = "".join(p.read_text() for p in sorted(pathlib.Path("docs/fork-changes").glob("*.yaml")))
pathlib.Path({target!r}).write_text(out)
"""
CHECK = """#!/bin/bash
echo "strict=$STRICT_RESOLVED" >> "$FIX/check.log"
[ -z "${DURING_CHECK:-}" ] || bash -c "$DURING_CHECK"
! grep -rqs 'commit: HEAD' docs/fork-changes
"""
FAKE_GH = """#!{py}
import json, os, pathlib, sys
fix = pathlib.Path(os.environ["FIX"]); db = fix / "prs.json"
prs = json.loads(db.read_text()) if db.exists() else []
a = sys.argv[1:]
with (fix / "gh.log").open("a") as f: f.write(json.dumps(a) + "\\n")
if a[:2] == ["auth", "status"]: sys.exit(0)
assert a[0] == "api", a
post = "POST" in a or any(x in ("-f", "-F") for x in a)
if os.environ.get("GH_FAIL") == "garbage" and not post: print("<html>"); sys.exit(0)
if os.environ.get("GH_FAIL") == ("create" if post else "list"): sys.exit("gh: HTTP 502")
if post:
    kv = dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x in ("-f", "-F"))
    kv = {{k: (pathlib.Path(v[1:]).read_text() if v.startswith("@") else v) for k, v in kv.items()}}
    assert not [p for p in prs if p["state"] == "open" and p["head"] == {{"ref": kv["head"], "repo": {{"full_name": "o/r"}}}}], "GitHub: a pull request already exists"
    prs.append({{"number": len(prs) + 1, "state": "open", "title": kv["title"], "body": kv["body"],
                "head": {{"ref": kv["head"], "repo": {{"full_name": "o/r"}}}}, "base": {{"ref": kv["base"]}}}})
    db.write_text(json.dumps(prs)); print(json.dumps(prs[-1]))
else:
    print(json.dumps([p for p in prs if p["state"] == "open"]))
"""


def _sh(*args, cwd=None, env=None):
    r = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
    assert r.returncode == 0, (args, r.stdout, r.stderr)
    return r.stdout.strip()


def _exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Fixture:
    def __init__(self, tmp):
        self.tmp, self.bin, self.home = tmp, tmp / "bin", tmp / "home"
        self.origin, self.work, self.clone = tmp / "origin.git", tmp / "work", tmp / "clone"
        self.bin.mkdir()
        self.home.mkdir()
        _exe(
            self.bin / "git",
            f'#!/bin/bash\nprintf "%s\\n" "$*" >> "$FIX/git.log"\nexec {shutil.which("git")} "$@"\n',
        )
        _exe(self.bin / "gh", FAKE_GH.format(py=sys.executable))
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "FIX": str(tmp),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "RENDER_DRIFT_REPO": "o/r",
            "RENDER_DRIFT_REMOTE": str(self.origin),
            "RENDER_DRIFT_CLONE": str(self.clone),
            "RENDER_DRIFT_BIN": str(Path(sys.executable).parent),
        }
        _sh("git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        _sh("git", "init", "-q", "-b", "main", str(self.work))
        self.git("remote", "add", "origin", str(self.origin))
        (self.work / "scripts").mkdir()
        (self.work / "docs/fork-changes").mkdir(parents=True)
        (self.work / "website/public").mkdir(parents=True)
        w = self.work
        (w / "scripts/maintain-fork-changes.py").write_text(MAINTAIN)
        (w / "scripts/render-docs.py").write_text(RENDER.format(target="FORK_CHANGELOG.md"))
        (w / "scripts/render-llms-full.py").write_text(
            RENDER.format(target="website/public/llms-full.txt")
        )
        _exe(w / "scripts/check-docs.sh", CHECK)
        for f in (
            "README.md",
            "FORK_CHANGELOG.md",
            "website/public/llms-full.txt",
            "pyproject.toml",
        ):
            (w / f).write_text("")
        self.main("start")

    def git(self, *args):
        return _sh("git", *args, cwd=self.work, env={**self.env, "PATH": "/usr/bin:/bin"})

    def main(self, message, **files):
        for name, text in files.items():
            (self.work / f"docs/fork-changes/{name}.yaml").write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        self.git("push", "-q", "origin", "main")
        return self.git("rev-parse", "main")

    def run(self, *args, **env):
        r = subprocess.run(
            ["bash", str(SCRIPT), *args],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.out = r.stdout + r.stderr
        return r.returncode

    def ref(self, name):
        r = subprocess.run(
            ["git", "-C", str(self.origin), "rev-parse", "-q", "--verify", name],
            capture_output=True,
            text=True,
        )
        return r.stdout.strip() or None

    @property
    def prs(self):
        db = self.tmp / "prs.json"
        return json.loads(db.read_text()) if db.exists() else []

    def set_prs(self, prs):
        (self.tmp / "prs.json").write_text(json.dumps(prs))

    @property
    def pushes(self):
        log = (
            (self.tmp / "git.log").read_text().splitlines()
            if (self.tmp / "git.log").exists()
            else []
        )
        return [line for line in log if " push " in f" {line} "]


@pytest.fixture
def fx(tmp_path):
    return Fixture(tmp_path)


def test_a_clean_main_does_nothing(fx):
    assert fx.run() == 0, fx.out
    assert fx.prs == [] and fx.pushes == [] and fx.ref(BRANCH) is None


def test_drift_opens_one_pr_from_the_literal_main_sha(fx):
    main = fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    [pr] = fx.prs
    assert pr["title"].startswith("docs(generated): ")
    assert pr["head"]["ref"] == BRANCH and pr["base"]["ref"] == "main"
    assert main in pr["body"]
    head = fx.ref(BRANCH)
    assert fx.ref(f"{BRANCH}^") == main
    changed = _sh("git", "-C", str(fx.origin), "diff", "--name-only", main, head).splitlines()
    assert changed == [
        "FORK_CHANGELOG.md",
        "docs/fork-changes/a.yaml",
        "website/public/llms-full.txt",
    ]
    [push] = fx.pushes
    assert f"{head}:refs/heads/{BRANCH}" in push
    assert f"--force-with-lease=refs/heads/{BRANCH}:" in push
    assert "credential.helper=!gh auth git-credential" in push
    assert (fx.tmp / "check.log").read_text() == "strict=1\n"
    assert fx.ref("main") == main


def test_a_second_run_changes_nothing(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    head = fx.ref(BRANCH)
    assert fx.run() == 0, fx.out
    assert len(fx.prs) == 1 and len(fx.pushes) == 1 and fx.ref(BRANCH) == head


def test_a_main_that_moved_without_new_drift_leaves_the_branch_alone(fx):
    """A push would void the reviews of the open PR for nothing."""
    fx.main("merge a", a="id: a\ncommit: 1234567\n")
    assert fx.run() == 0, fx.out
    head = fx.ref(BRANCH)
    assert head
    fx.main("unrelated")
    assert fx.run() == 0, fx.out
    assert fx.ref(BRANCH) == head and len(fx.pushes) == 1


def test_new_drift_updates_the_same_pr_with_a_lease_on_its_head(fx):
    """Also the stale clone: the second run must fetch, and render the new main."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    old = fx.ref(BRANCH)
    main = fx.main("merge b", b="id: b\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    assert len(fx.prs) == 1
    assert fx.ref(f"{BRANCH}^") == main and fx.ref(BRANCH) != old
    assert f"--force-with-lease=refs/heads/{BRANCH}:{old} " in fx.pushes[-1]


@pytest.mark.parametrize("deleted", [False, True], ids=["branch kept", "branch deleted"])
def test_after_a_merge_the_next_drift_gets_a_new_pr(fx, deleted):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    fx.git("fetch", "-q", "origin", BRANCH)
    fx.git("merge", "-q", "--ff-only", "FETCH_HEAD")
    fx.git("push", "-q", "origin", "main")
    fx.set_prs([{**fx.prs[0], "state": "closed"}])
    if deleted:
        fx.git("push", "-q", "origin", f":refs/heads/{BRANCH}")
    assert fx.run() == 0, fx.out
    assert len(fx.prs) == 1  # main is clean now
    fx.main("merge b", b="id: b\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    assert [p["state"] for p in fx.prs] == ["closed", "open"]


def test_an_open_generated_pr_from_another_branch_is_left_to_finish(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    by_hand = {
        "number": 9,
        "state": "open",
        "title": "docs(generated): by hand",
        "body": "",
        "head": {"ref": "docs/by-hand", "repo": {"full_name": "o/r"}},
        "base": {"ref": "main"},
    }
    fx.set_prs([by_hand])
    assert fx.run() == 0, fx.out
    assert "#9" in fx.out
    assert fx.prs == [by_hand] and fx.pushes == []


@pytest.mark.parametrize(
    "repo", [{"full_name": "someone/r"}, None], ids=["a fork", "a deleted fork"]
)
def test_a_pr_from_a_fork_cannot_hold_it_up(fx, repo):
    """Anyone can open a pull request with that title and that branch name."""
    main = fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fork = {
        "number": 9,
        "state": "open",
        "title": "docs(generated): x",
        "body": "",
        "head": {"ref": BRANCH, "repo": repo},
        "base": {"ref": "main"},
    }
    fx.set_prs([fork])
    assert fx.run() == 0, fx.out
    assert len(fx.prs) == 2 and fx.ref(f"{BRANCH}^") == main


@pytest.mark.parametrize("how", ["list", "garbage"])
def test_a_failed_pr_listing_pushes_nothing(fx, how):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run(GH_FAIL=how) == 1
    assert fx.pushes == [] and fx.prs == []


def test_a_pr_that_could_not_be_opened_is_opened_by_the_next_run(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run(GH_FAIL="create") == 1
    assert len(fx.pushes) == 1 and fx.prs == []
    assert fx.run() == 0, fx.out
    assert len(fx.pushes) == 1 and len(fx.prs) == 1


@pytest.mark.parametrize(
    "script, text",
    [
        ("check-docs.sh", "#!/bin/bash\nexit 1\n"),
        ("maintain-fork-changes.py", "raise SystemExit(2)"),
        ("render-docs.py", "raise SystemExit(1)"),
        ("render-llms-full.py", "raise SystemExit(1)"),
        ("render-docs.py", "open('setup.cfg', 'w').write('x')"),
        ("render-docs.py", "open('pyproject.toml', 'w').write('x')"),
    ],
    ids=[
        "strict check red",
        "resolve fails",
        "render fails",
        "llms fails",
        "a new stray file",
        "a stray edit",
    ],
)
def test_a_render_that_is_not_right_is_never_pushed(fx, script, text):
    (fx.work / "scripts" / script).write_text(text)
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 1, fx.out
    assert fx.pushes == [] and fx.prs == []


def test_what_a_failed_run_left_behind_does_not_stop_the_next(fx):
    script = fx.work / "scripts/render-docs.py"
    good = script.read_text()
    script.write_text("open('stray', 'w').write('x'); open('README.md', 'w').write('x')")
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 1
    script.write_text(good)
    main = fx.main("fix the renderer")
    assert fx.run() == 0, fx.out
    assert fx.ref(f"{BRANCH}^") == main
    assert _sh("git", "-C", str(fx.origin), "show", f"{BRANCH}:README.md") == ""


def test_a_branch_that_moved_meanwhile_is_not_overwritten(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    main = fx.main("merge b", b="id: b\ncommit: HEAD\n")
    move = f"/usr/bin/git -C {fx.origin} update-ref refs/heads/{BRANCH} {main}"
    assert fx.run(DURING_CHECK=move) == 1
    assert fx.ref(BRANCH) == main


def test_a_branch_someone_else_committed_to_is_not_overwritten(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.git("checkout", "-q", "-b", "mine")
    fx.git("commit", "-q", "--allow-empty", "-m", "fix: by hand")
    fx.git("push", "-q", "origin", f"mine:{BRANCH}")
    theirs = fx.ref(BRANCH)
    assert fx.run() == 1
    assert fx.ref(BRANCH) == theirs and fx.pushes == []


def _no_identity(fx):
    """git then makes one up from the account and the host name, and the commit is public."""
    for who in ("AUTHOR", "COMMITTER"):
        del fx.env[f"GIT_{who}_NAME"]
        del fx.env[f"GIT_{who}_EMAIL"]
    fx.env["EMAIL"] = "made-up@host.example.invalid"


def test_without_a_git_identity_nothing_is_pushed(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    _no_identity(fx)
    assert fx.run() != 0
    assert fx.pushes == [] and fx.prs == []


def test_dry_run_says_what_it_would_do_and_does_none_of_it(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run("--dry-run") == 0, fx.out
    assert "would push" in fx.out and "would open" in fx.out
    assert fx.pushes == [] and fx.prs == [] and fx.ref(BRANCH) is None


def test_a_checkout_it_did_not_make_is_refused_untouched(fx):
    """It resets its clone hard: that must never be someone's work tree."""
    (fx.work / "notes.txt").write_text("mine")
    (fx.work / "README.md").write_text("edited")
    assert fx.run(RENDER_DRIFT_CLONE=str(fx.work)) == 1
    assert (fx.work / "notes.txt").read_text() == "mine" and (
        fx.work / "README.md"
    ).read_text() == "edited"


def test_two_runs_at_once_are_one(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    with open(f"{fx.clone}.lock", "w") as lock:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_EX)
        assert fx.run() == 0
    assert "another run" in fx.out and fx.pushes == [] and fx.prs == []


def test_an_unknown_argument_is_refused(fx):
    assert fx.run("--dryrun") == 2
    assert not fx.clone.exists()


# --- the units and their installer ---


def _install(fx, *args):
    _exe(fx.bin / "systemctl", '#!/bin/bash\nprintf "%s\\n" "$*" >> "$FIX/systemctl.log"\n')
    _exe(fx.bin / "uv", "#!/bin/bash\n")
    return subprocess.run(
        ["bash", str(INSTALL), *args], env=fx.env, capture_output=True, text=True, timeout=30
    )


def _tree(path):
    return sorted(str(p.relative_to(path)) for p in path.rglob("*") if p.is_file())


def test_install_dry_run_writes_nothing(fx):
    r = _install(fx, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert _tree(fx.home) == [] and not (fx.tmp / "systemctl.log").exists()
    for what in (
        "render-drift-pr.sh",
        "mempalace-render-drift.service",
        "mempalace-render-drift.timer",
        "enable --now",
    ):
        assert what in r.stdout


def test_install_copies_the_script_and_units_and_starts_the_timer(fx):
    for _ in range(2):  # a second install is an update
        r = _install(fx)
        assert r.returncode == 0, r.stderr
    assert _tree(fx.home) == [
        ".config/systemd/user/mempalace-render-drift.service",
        ".config/systemd/user/mempalace-render-drift.timer",
        ".local/share/mempalace-render-drift/render-drift-pr.sh",
    ]
    installed = fx.home / ".local/share/mempalace-render-drift/render-drift-pr.sh"
    assert installed.read_bytes() == SCRIPT.read_bytes() and os.access(installed, os.X_OK)
    calls = (fx.tmp / "systemctl.log").read_text().splitlines()
    assert calls[:2] == ["--user daemon-reload", "--user enable --now mempalace-render-drift.timer"]


def test_install_refuses_an_account_without_a_git_identity(fx):
    _no_identity(fx)
    r = _install(fx)
    assert r.returncode == 1 and "user.name" in r.stderr
    assert _tree(fx.home) == []


def test_install_refuses_an_unknown_argument(fx):
    assert _install(fx, "--dryrun").returncode == 2
    assert _tree(fx.home) == []


def test_the_units_say_what_the_installer_installs():
    service = (UNITS / "mempalace-render-drift.service").read_text()
    timer = (UNITS / "mempalace-render-drift.timer").read_text()
    assert "ExecStart=%h/.local/share/mempalace-render-drift/render-drift-pr.sh\n" in service
    assert "Type=oneshot\n" in service and "TimeoutStartSec=" in service
    assert "OnCalendar=hourly\n" in timer and "Persistent=true\n" in timer
    assert "WantedBy=timers.target\n" in timer
