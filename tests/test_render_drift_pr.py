"""scripts/render-drift-pr.sh: a CHECK line that says whether main's rendered docs are behind, and in pr mode one
docs(generated) PR when they are.

``origin`` is a real bare repository, so leases and shas behave as they do on GitHub. ``git`` on PATH is a wrapper that
logs its arguments and runs the real one; ``gh`` is a fake that keeps its pull requests in a file. The fixture's render
scripts are stubs: an entry that says ``commit: HEAD`` is the drift. They try ``gh`` too, as the real ones do.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "render-drift-pr.sh"
INSTALL = ROOT / "scripts" / "install-render-drift-timer.sh"
UNITS = ROOT / "deploy" / "systemd"
HELPER = ROOT / "scripts" / "render_drift_gh.py"
BRANCH = "docs/generated-refresh"
TOKEN = "fixture_token_0"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("flock") or not os.path.isdir("/dev/shm"),
    reason="a Linux shell script",
)

MAINTAIN = """
import pathlib, subprocess
subprocess.run(["gh", "auth", "status"])
import os
with open(os.environ["FIX"] + "/env.log", "a") as f:
    f.write("".join(k + "\\n" for k in os.environ if k in ("GH_TOKEN", "GITHUB_TOKEN")))
with open(os.environ["FIX"] + "/home.log", "a") as f:
    f.write(" ".join(["render", *(os.environ.get(k, "-") for k in ("HOME", "XDG_CONFIG_HOME", "RENDER_DRIFT_TOKEN_FILE"))]) + "\\n")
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
API = """
import pathlib
page = pathlib.Path("website/reference/python-api/mod.md")
page.parent.mkdir(parents=True, exist_ok=True)
page.write_text(pathlib.Path("mod.txt").read_text())
pathlib.Path("website/.vitepress/api-sidebar.json").write_text(pathlib.Path("modules.txt").read_text())
"""
CHECK = """#!/bin/bash
echo "strict=$STRICT_RESOLVED" >> "$FIX/check.log"
echo "check $HOME ${XDG_CONFIG_HOME:--} ${RENDER_DRIFT_TOKEN_FILE:--}" >> "$FIX/home.log"
gh auth status
[ -z "${DURING_CHECK:-}" ] || bash -c "$DURING_CHECK"
! grep -rqs 'commit: HEAD' docs/fork-changes && cmp -s mod.txt website/reference/python-api/mod.md
"""
FAKE_GH = """#!{py}
import json, os, pathlib, sys
fix = pathlib.Path(os.environ["FIX"]); db = fix / "prs.json"
prs = json.loads(db.read_text()) if db.exists() else []
a = sys.argv[1:]
with (fix / "gh.log").open("a") as f: f.write(json.dumps(a) + "\\n")
if a[:2] == ["auth", "status"]: sys.exit(0)
assert os.environ.get("GH_TOKEN") == "{token}", "not the token of the file"
assert "GITHUB_TOKEN" not in os.environ and not os.listdir(os.environ["GH_CONFIG_DIR"]), "an ambient login"
assert "GH_DEBUG" not in os.environ and "GH_HOST" not in os.environ
if a[:2] == ["auth", "git-credential"]: print("username=x\\npassword=" + os.environ["GH_TOKEN"]); sys.exit(0)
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
    def __init__(self, tmp, home, template=None):
        self.tmp, self.bin, self.home = tmp, tmp / "bin", home
        self.origin, self.work, self.clone = (
            tmp / "origin.git",
            tmp / "work",
            home / ".cache/render/repo",
        )
        self.bin.mkdir()
        _exe(
            self.bin / "git",
            f'#!/bin/bash\nprintf "%s\\n" "$*" >> "$FIX/git.log"\nexec {shutil.which("git")} "$@"\n',
        )
        _exe(self.bin / "gh", FAKE_GH.format(py=sys.executable, token=TOKEN))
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
        if template:
            shutil.copytree(template.origin, self.origin)
            shutil.copytree(template.work, self.work)
            config = self.work / ".git/config"
            config.write_text(config.read_text().replace(str(template.origin), str(self.origin)))
            return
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
        (w / "scripts/render-api-docs.py").write_text(API)
        (w / "website/reference/python-api").mkdir(parents=True)
        (w / "website/.vitepress").mkdir()
        _exe(w / "scripts/check-docs.sh", CHECK)
        for f in (
            "README.md",
            "FORK_CHANGELOG.md",
            "docs/fork-changes/.gitkeep",
            "website/public/llms-full.txt",
            "website/reference/python-api/mod.md",
            "website/.vitepress/api-sidebar.json",
            "mod.txt",
            "modules.txt",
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

    def pr(self, *args, **env):
        if not self.token.exists():
            self.write_token()
        return self.run(*args, **{"RENDER_DRIFT_MODE": "pr", **env})

    @property
    def token(self):
        return self.home / ".config/mempalace-render/gh-token"

    def write_token(self, text=TOKEN + "\n", mode=0o600):
        self.token.parent.mkdir(parents=True, exist_ok=True)
        self.token.write_bytes(text if isinstance(text, bytes) else text.encode())
        self.token.chmod(mode)

    @property
    def gh_calls(self):
        log = self.tmp / "gh.log"
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    @property
    def line(self):
        p = self.home / ".local/state/checks/mempalace-render-drift.line"
        return p.read_text() if p.exists() else None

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


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("template")
    return Fixture(tmp, tmp / "home")


@pytest.fixture
def fx(tmp_path, template):
    """The home is not under the temp directory: a token there is refused, and its parents may be group-writable."""
    old, home = os.umask(0o077), Path(tempfile.mkdtemp(prefix="render-drift-", dir="/dev/shm"))
    try:
        yield Fixture(tmp_path, home, template)
    finally:
        os.umask(old)
        shutil.rmtree(home, ignore_errors=True)


# --- report, the default ---


def _ambient_login(fx):
    """Everything an account that is logged in has lying about."""
    hosts = fx.home / ".config/gh/hosts.yml"
    hosts.parent.mkdir(parents=True, exist_ok=True)
    hosts.write_text("github.com:\n    user: someone\n")
    fx.env.update(GH_TOKEN="ambient", GITHUB_TOKEN="ambient", GH_CONFIG_DIR=str(hosts.parent))


def test_report_on_a_clean_main_writes_an_ok_line(fx):
    main = fx.ref("main")
    assert fx.run() == 0, fx.out
    assert fx.line.startswith(f"CHECK mempalace-render-drift ok · no drift at {main[:12]} · ")
    assert fx.line.count("\n") == 1 and fx.line.strip() in fx.out


def test_report_on_drift_writes_a_warn_line_and_touches_nothing_else(fx):
    main = fx.main("merge a", a="id: a\ncommit: HEAD\n")
    _ambient_login(fx)
    assert fx.run() == 0, fx.out
    assert fx.line.startswith(
        f"CHECK mempalace-render-drift warn · main {main[:12]} drifted: 3 files · "
    )
    assert fx.gh_calls == [] and fx.pushes == [] and fx.prs == [] and fx.ref(BRANCH) is None
    assert (fx.tmp / "env.log").read_text() == ""
    assert not (fx.tmp / "check.log").exists()  # the slow check is for a push


def _read_since(path):
    """Whether the file was read since _unread(): a read moves an access time that is older than the change time."""
    return path.stat().st_atime_ns != 0


def _unread(path):
    os.utime(path, ns=(0, path.stat().st_mtime_ns))


def test_stale_api_pages_are_drift_too(fx):
    """A docstring that changed without them fails the strict check: a pull request without them could never open."""
    (fx.work / "mod.txt").write_text("a new docstring")
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0 and " drifted: 4 files " in fx.line
    assert fx.pr() == 0, fx.out
    shown = _sh(
        "git", "-C", str(fx.origin), "show", f"{BRANCH}:website/reference/python-api/mod.md"
    )
    assert shown == "a new docstring" and len(fx.prs) == 1


def test_a_module_that_came_or_went_is_drift_in_the_sidebar_too(fx):
    (fx.work / "modules.txt").write_text("[1]")
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0 and " drifted: 4 files " in fx.line, fx.out
    assert fx.pr() == 0, fx.out
    shown = _sh(
        "git", "-C", str(fx.origin), "show", f"{BRANCH}:website/.vitepress/api-sidebar.json"
    )
    assert shown == "[1]" and len(fx.prs) == 1


def test_report_does_not_touch_a_token_file(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.write_token()
    _unread(fx.token)
    assert fx.run() == 0, fx.out
    assert fx.gh_calls == [] and fx.pushes == [] and not _read_since(fx.token)
    assert fx.pr() == 0, fx.out
    assert _read_since(fx.token)  # the control: this is what a read looks like


@pytest.mark.parametrize("token", ["absent", "unreadable"])
def test_report_does_not_care_what_the_token_file_is(fx, token):
    if token == "unreadable":
        fx.write_token(mode=0)
    assert fx.run() == 0 and " ok " in fx.line


def test_the_line_follows_main_back_to_ok(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0 and " warn " in fx.line
    fx.main("by hand", a="id: a\ncommit: 1234567\n")
    for target in ("FORK_CHANGELOG.md", "website/public/llms-full.txt"):
        (fx.work / target).write_text("id: a\ncommit: 1234567\n")
    fx.main("rendered")
    assert fx.run() == 0 and " ok " in fx.line


@pytest.mark.parametrize("how", ["no remote", "a renderer fails", "a stray file"])
def test_a_report_that_cannot_be_made_is_a_fail_line(fx, how):
    """An old ok line must not stand for a run that saw nothing."""
    assert fx.run() == 0 and " ok " in fx.line
    if how == "no remote":
        fx.origin.rename(fx.tmp / "gone.git")
    else:
        text = (
            "raise SystemExit(1)" if how == "a renderer fails" else "open('stray', 'w').write('x')"
        )
        (fx.work / "scripts/render-docs.py").write_text(text)
        fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 1
    assert fx.line.startswith("CHECK mempalace-render-drift fail · ") and fx.line.count("\n") == 1
    assert str(fx.tmp) not in fx.line


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_a_run_that_is_stopped_is_a_fail_line(fx, sig):
    """systemd stops a run that takes too long: the ok line of the hour before must not stand."""
    assert fx.run() == 0 and " ok " in fx.line
    (fx.work / "scripts/render-docs.py").write_text(
        "import os, time\nopen(os.environ['FIX'] + '/started', 'w').close()\ntime.sleep(2)\n"
    )
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    run = subprocess.Popen(
        ["bash", str(SCRIPT)], env=fx.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    until = time.monotonic() + 30
    while not (fx.tmp / "started").exists() and time.monotonic() < until:
        time.sleep(0.02)
    run.send_signal(getattr(signal, sig))
    out = run.communicate(timeout=30)[0].decode()
    assert run.returncode == 1, out
    assert fx.line.startswith("CHECK mempalace-render-drift fail · it was stopped · "), out


def test_report_builds_no_environment(fx):
    """It needs a python with yaml, not the dev extra."""
    _exe(fx.bin / "uv", '#!/bin/bash\ntouch "$FIX/uv.ran"\n')
    _exe(fx.bin / "python3", f'#!/bin/bash\nexec {sys.executable} "$@"\n')
    del fx.env["RENDER_DRIFT_BIN"]
    assert fx.run() == 0, fx.out
    assert " ok " in fx.line and not (fx.tmp / "uv.ran").exists()


def test_report_dry_run_prints_the_line_and_writes_none(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run("--dry-run") == 0, fx.out
    assert "CHECK mempalace-render-drift warn" in fx.out and fx.line is None


def test_the_accounts_git_settings_do_not_reach_the_remote(fx):
    """An insteadOf to ssh, or a stored credential, would be an ambient login by another name."""
    main = fx.main("merge a", a="id: a\ncommit: HEAD\n")
    (fx.home / ".gitconfig").write_text(f'[url "/nowhere/"]\n\tinsteadOf = {fx.tmp}/\n')
    assert fx.run() == 0, fx.out
    assert fx.pr() == 0, fx.out
    assert fx.ref(f"{BRANCH}^") == main


@pytest.mark.parametrize("mode", ["PR", "push", "report "])
def test_an_unknown_mode_is_a_fail_line(fx, mode):
    """A typo in the unit's drop-in: no run looks at main any more, and the last ok line must not say otherwise."""
    fx.write_token()
    assert fx.run() == 0 and " ok " in fx.line
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run(RENDER_DRIFT_MODE=mode) == 1
    assert fx.line.startswith("CHECK mempalace-render-drift fail · "), fx.out
    assert "RENDER_DRIFT_MODE" in fx.line
    assert fx.gh_calls == [] and fx.pushes == []


# --- pr mode: only with a token file of its own ---


def test_pr_mode_without_a_token_file_refuses_and_never_asks_gh(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    _ambient_login(fx)
    assert fx.run(RENDER_DRIFT_MODE="pr") == 1
    assert "token file" in fx.out and " fail " in fx.line
    assert fx.gh_calls == [] and fx.pushes == [] and not fx.clone.exists()


# The token is a secret at rest. Another uid is the boundary; a process of the same uid is not one.


def _refused(fx, why="", **env):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run(**{"RENDER_DRIFT_MODE": "pr", **env}) == 1, fx.out
    assert (
        f"the token file is refused: {why}" in fx.out
        and " fail " in fx.line
        and TOKEN not in fx.out + fx.line
    )
    assert fx.gh_calls == [] and fx.pushes == [] and fx.ref(BRANCH) is None


# 1. the file


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o602, 0o610, 0o601, 0o700, 0o400])
def test_a_token_file_whose_mode_is_not_0600_is_refused_and_left_as_it_is(fx, mode):
    fx.write_token(mode=mode)
    _refused(fx)
    assert stat.S_IMODE(fx.token.stat().st_mode) == mode


@pytest.mark.parametrize("what", ["a link", "a second name", "a directory", "a fifo"])
def test_a_token_file_that_is_no_plain_file_is_refused(fx, what):
    fx.write_token()
    other = fx.token.with_name("other")
    if what == "a second name":
        os.link(fx.token, other)
    else:
        fx.token.rename(other)
        if what == "a link":
            fx.token.symlink_to(other)
        elif what == "a directory":
            fx.token.mkdir(mode=0o600)
        else:
            os.mkfifo(fx.token, 0o600)
    _refused(fx, "there is none" if what == "a link" else "it is no regular file")


def _helper():
    spec = importlib.util.spec_from_file_location("render_drift_gh", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_token_file_of_another_account_is_refused(fx, monkeypatch):
    mod = _helper()
    fx.write_token()
    monkeypatch.setenv("HOME", str(fx.home))
    assert mod.read_token(str(fx.token)) == TOKEN.encode()
    real = os.fstat

    def theirs(fd):
        st = list(real(fd))
        if stat.S_ISREG(st[0]):
            st[4] = os.getuid() + 1
        return os.stat_result(st)

    monkeypatch.setattr(mod.os, "fstat", theirs)
    with pytest.raises(mod.Refused, match="not ours"):
        mod.read_token(str(fx.token))


# 2. the whole path


@pytest.mark.parametrize("up", [0, 1, 2], ids=["its directory", "the one above", "the home"])
@pytest.mark.parametrize("mode", [0o770, 0o707])
def test_a_directory_others_can_write_is_refused(fx, up, mode):
    fx.write_token()
    fx.token.parents[up].chmod(mode)
    _refused(fx)


def test_a_sticky_directory_is_enough_above_but_not_as_the_files_own(fx):
    fx.write_token()
    fx.token.parents[1].chmod(0o1777)
    assert fx.pr() == 0, fx.out
    fx.token.parents[1].chmod(0o700)
    fx.token.parent.chmod(0o1777)
    _refused(fx)


def test_a_directory_of_another_account_is_refused(fx, monkeypatch):
    mod = _helper()
    fx.write_token()
    monkeypatch.setenv("HOME", str(fx.home))
    real, above = os.fstat, fx.token.parents[1].stat().st_ino

    def theirs(fd):
        st = list(real(fd))
        if st[1] == above:
            st[4] = os.getuid() + 1
        return os.stat_result(st)

    monkeypatch.setattr(mod.os, "fstat", theirs)
    with pytest.raises(mod.Refused, match="another account"):
        mod.read_token(str(fx.token))


# 3. one canonical path


@pytest.mark.parametrize("how", ["a linked directory", "dots", "relative", "a double slash"])
def test_a_token_path_that_is_not_the_canonical_one_is_refused(fx, how):
    fx.write_token()
    d = fx.token.parent
    (fx.home / "linked").symlink_to(d)
    path = {
        "a linked directory": f"{fx.home}/linked/gh-token",
        "dots": f"{d}/../{d.name}/gh-token",
        "relative": os.path.relpath(fx.token, os.getcwd()),
        "a double slash": f"{d}//gh-token",
    }[how]
    _refused(fx, RENDER_DRIFT_TOKEN_FILE=path)


# 4. the content, and where the token goes


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "two words\n",
        f"{TOKEN}\ntwo\n",
        f"{TOKEN}\n\n",
        f"{TOKEN}\r\n",
        f" {TOKEN}\n",
        b"fixture_token_0\0\n",
        b"\xc3\xa9\n",
        "a" * 300,
    ],
    ids=[
        "empty",
        "newline",
        "blank",
        "two lines",
        "empty line",
        "cr",
        "leading blank",
        "nul",
        "no ascii",
        "too long",
    ],
)
def test_a_token_file_that_is_not_one_token_is_refused(fx, text):
    fx.write_token(text)
    _refused(fx)


def test_a_token_without_a_newline_is_fine(fx):
    fx.write_token(TOKEN)
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    assert len(fx.prs) == 1


def test_only_the_files_token_is_used_and_only_for_the_pull_request(fx):
    """The fake gh asserts the token; main's own scripts, which also try gh, are not given it."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    _ambient_login(fx)
    fx.env.update(GH_DEBUG="api", GH_HOST="elsewhere.invalid", GIT_TRACE="1", GIT_TRACE_CURL="1")
    assert fx.pr() == 0, fx.out
    assert len(fx.prs) == 1 and {c[0] for c in fx.gh_calls} == {"api"}
    assert "trace:" not in fx.out and (fx.tmp / "env.log").read_text() == ""
    assert " warn " in fx.line


def test_git_gets_the_token_from_the_same_reader(fx):
    """A local remote asks for no credential, so the helper the push names is asked here."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    [push] = fx.pushes
    config = push.split(" push ")[0].split("-c ")[1:]
    assert config[0].strip() == "credential.helper=" and len(config) == 2
    empty = fx.home / "empty"
    empty.mkdir()
    env = {
        **fx.env,
        "GH_CONFIG_DIR": str(empty),
        "RENDER_DRIFT_HELPER": str(HELPER),
        "RENDER_DRIFT_TOKEN_FILE": str(fx.token),
    }
    args = ["git", "-c", "credential.helper=", "-c", config[1].strip(), "credential", "fill"]
    ask = "protocol=https\nhost=github.com\n\n"
    r = subprocess.run(args, env=env, input=ask, capture_output=True, text=True)
    assert f"password={TOKEN}\n" in r.stdout
    fx.token.chmod(0o640)
    r = subprocess.run(
        args, env={**env, "GIT_TERMINAL_PROMPT": "0"}, input=ask, capture_output=True, text=True
    )
    assert r.returncode != 0 and TOKEN not in r.stdout + r.stderr


# 5. nothing writes it


def test_the_program_never_writes_the_token_or_beside_it(fx):
    fx.write_token()
    before = fx.token.stat()
    fx.token.parent.chmod(0o500)
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    after = fx.token.stat()
    assert (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) == (
        after.st_ino,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )
    assert os.listdir(fx.token.parent) == ["gh-token"] and fx.token.read_text() == TOKEN + "\n"


# 6. every file beside it


@pytest.mark.parametrize("run", ["report", "pr"])
@pytest.mark.parametrize("mode", [0o770, 0o707])
def test_a_work_directory_others_can_write_is_refused(fx, mode, run):
    """Before anything in it is opened: a lock file planted there can be a link to a file of ours."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.clone.parent.mkdir(parents=True)
    fx.clone.parent.chmod(mode)
    ours = fx.home / "ours"
    ours.write_text("kept")
    Path(f"{fx.clone}.lock").symlink_to(ours)
    assert (fx.pr() if run == "pr" else fx.run()) == 1
    assert "work directory" in fx.out and fx.gh_calls == [] and fx.pushes == []
    assert ours.read_text() == "kept" and not fx.clone.exists()
    assert fx.line.startswith("CHECK mempalace-render-drift fail · ")


FAKE_UV = """#!/bin/bash
echo "uv $HOME ${XDG_CONFIG_HOME:--} ${RENDER_DRIFT_TOKEN_FILE:--}" >> "$FIX/home.log"
[ "$1" = venv ] || exit 0
mkdir -p "${@: -1}/bin" && ln -s "$(command -v python3)" "${@: -1}/bin/python"
"""


@pytest.mark.parametrize("run", ["report", "pr"])
def test_mains_own_code_runs_without_the_accounts_home(fx, run):
    """A gh or git called by its full path finds no login there, and nothing says where the token file is."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    _exe(fx.bin / "uv", FAKE_UV)
    # the system's python may have no yaml
    _exe(fx.bin / "python3", f'#!/bin/bash\nexec {sys.executable} "$@"\n')
    del fx.env["RENDER_DRIFT_BIN"]
    fx.env.update(XDG_CONFIG_HOME=str(fx.home / ".config"), RENDER_DRIFT_TOKEN_FILE=str(fx.token))
    assert (fx.pr() if run == "pr" else fx.run()) == 0, fx.out
    seen = [x.split() for x in (fx.tmp / "home.log").read_text().splitlines()]
    assert [x[0] for x in seen] == (
        ["render"] if run == "report" else ["uv", "uv", "render", "check"]
    )
    private = f"{fx.clone}.run/home"
    assert all(x[1:] == [private, private, "-"] for x in seen), seen


def test_what_it_makes_is_private_whatever_the_umask(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.write_token()
    os.umask(0o002)
    assert fx.pr() == 0, fx.out
    os.umask(0o077)
    made = [fx.clone.parent, *fx.clone.parent.rglob("*")]
    assert len(made) > 10
    assert [p for p in made if not p.is_symlink() and p.stat().st_mode & 0o077] == []


def test_the_token_is_in_no_file_log_or_pull_request(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    fx.main("merge b", b="id: b\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    seen = [p for root in (fx.home, fx.tmp) for p in root.rglob("*") if p.is_file()]
    holding = [p for p in seen if TOKEN.encode() in p.read_bytes()]
    assert holding == [fx.bin / "gh", fx.token] or holding == [fx.token, fx.bin / "gh"]
    assert TOKEN not in fx.out + json.dumps(fx.prs)


def test_a_commit_that_would_carry_the_token_is_not_pushed(fx):
    fx.main("merge a", a=f"id: a\ncommit: HEAD\nbody: x{TOKEN}x\n")
    assert fx.pr() == 1
    assert "contains the token" in fx.out and TOKEN not in fx.out + fx.line
    assert fx.pushes == [] and fx.prs == [] and fx.ref(BRANCH) is None


# 8. never in a synced tree or a temp directory


@pytest.mark.parametrize("where", [".claude", "Projects", "Projects/a/b"])
def test_a_token_in_a_synced_tree_is_refused(fx, where):
    d = fx.home / where
    d.mkdir(parents=True)
    fx.write_token()
    fx.token.rename(d / "gh-token")
    _refused(fx, RENDER_DRIFT_TOKEN_FILE=str(d / "gh-token"))
    assert _install(fx, RENDER_DRIFT_TOKEN_FILE=str(d / "gh-token")).returncode == 1
    assert _tree(fx.home / ".config/systemd") == []


def test_a_synced_tree_under_another_name_is_the_same_tree(fx):
    """~/Projects can be a link to the disk the tree is on."""
    disk = fx.home / "disk"
    disk.mkdir()
    (fx.home / "Projects").symlink_to(disk)
    fx.write_token()
    fx.token.rename(disk / "gh-token")
    _refused(fx, RENDER_DRIFT_TOKEN_FILE=str(disk / "gh-token"))
    assert _install(fx, RENDER_DRIFT_TOKEN_FILE=str(disk / "gh-token")).returncode == 1


def test_install_refuses_a_synced_tree_that_is_not_there_yet(fx):
    r = _install(fx, RENDER_DRIFT_TOKEN_FILE=str(fx.home / "Projects/gh-token"))
    assert r.returncode == 1 and "synced tree" in r.stderr


@pytest.mark.parametrize("base", ["/tmp", "/var/tmp"])
def test_a_token_in_a_temp_directory_is_refused(fx, base):
    with tempfile.TemporaryDirectory(dir=base) as d:
        fx.write_token()
        shutil.copy2(fx.token, f"{d}/gh-token")
        _refused(fx, RENDER_DRIFT_TOKEN_FILE=f"{d}/gh-token")
        assert _install(fx, RENDER_DRIFT_TOKEN_FILE=f"{d}/gh-token").returncode == 1


@pytest.mark.parametrize("kind", ["SYNCED", "TEMPORARY"])
def test_a_forbidden_directory_that_is_not_there_yet_is_refused_by_name(fx, monkeypatch, kind):
    """Nothing to compare by inode: only the name says what it will be."""
    helper, absent = _helper(), fx.home / "absent"
    monkeypatch.setenv("HOME", str(fx.home))
    helper.may_be_at(str(absent / "gh-token"))
    monkeypatch.setattr(helper, kind, ("absent",) if kind == "SYNCED" else (str(absent),))
    with pytest.raises(helper.Refused):
        helper.may_be_at(str(absent / "gh-token"))


def test_the_token_file_can_be_elsewhere(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.write_token()
    (fx.home / "keys").mkdir()
    fx.token.rename(fx.home / "keys/t")
    assert fx.run(RENDER_DRIFT_MODE="pr", RENDER_DRIFT_TOKEN_FILE=str(fx.home / "keys/t")) == 0, (
        fx.out
    )
    assert len(fx.prs) == 1


# --- pr mode: the pull request ---


def test_pr_mode_on_a_clean_main_does_nothing(fx):
    assert fx.pr() == 0, fx.out
    assert fx.prs == [] and fx.pushes == [] and fx.ref(BRANCH) is None


def test_drift_opens_one_pr_from_the_literal_main_sha(fx):
    main = fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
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
    assert (fx.tmp / "check.log").read_text() == "strict=1\n"
    assert fx.ref("main") == main


def test_a_second_run_changes_nothing(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    head = fx.ref(BRANCH)
    assert fx.pr() == 0, fx.out
    assert len(fx.prs) == 1 and len(fx.pushes) == 1 and fx.ref(BRANCH) == head


def test_a_main_that_moved_without_new_drift_leaves_the_branch_alone(fx):
    """A push would void the reviews of the open PR for nothing."""
    fx.main("merge a", a="id: a\ncommit: 1234567\n")
    assert fx.pr() == 0, fx.out
    head = fx.ref(BRANCH)
    assert head
    fx.main("unrelated")
    assert fx.pr() == 0, fx.out
    assert fx.ref(BRANCH) == head and len(fx.pushes) == 1


def test_new_drift_updates_the_same_pr_with_a_lease_on_its_head(fx):
    """Also the stale clone: the second run must fetch, and render the new main."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    old = fx.ref(BRANCH)
    main = fx.main("merge b", b="id: b\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    assert len(fx.prs) == 1
    assert fx.ref(f"{BRANCH}^") == main and fx.ref(BRANCH) != old
    assert f"--force-with-lease=refs/heads/{BRANCH}:{old} " in fx.pushes[-1]


@pytest.mark.parametrize("deleted", [False, True], ids=["branch kept", "branch deleted"])
def test_after_a_merge_the_next_drift_gets_a_new_pr(fx, deleted):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    fx.git("fetch", "-q", "origin", BRANCH)
    fx.git("merge", "-q", "--ff-only", "FETCH_HEAD")
    fx.git("push", "-q", "origin", "main")
    fx.set_prs([{**fx.prs[0], "state": "closed"}])
    assert fx.pr() == 0, fx.out  # an hourly run sees the branch before it is deleted
    if deleted:
        fx.git("push", "-q", "origin", f":refs/heads/{BRANCH}")
    assert fx.pr() == 0, fx.out
    assert len(fx.prs) == 1  # main is clean now
    fx.main("merge b", b="id: b\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    assert [p["state"] for p in fx.prs] == ["closed", "open"]


def test_a_merged_branch_that_was_kept_is_no_render_to_reuse(fx):
    """Main took the render back, sources untouched: the kept branch has it, but nothing more to merge."""
    fx.main("merge a", a="id: a\ncommit: 1234567\n")
    assert fx.pr() == 0, fx.out
    fx.git("fetch", "-q", "origin", BRANCH)
    fx.git("merge", "-q", "--ff-only", "FETCH_HEAD")
    fx.set_prs([{**fx.prs[0], "state": "closed"}])
    old = fx.ref(BRANCH)
    (fx.work / "FORK_CHANGELOG.md").write_text("")
    main = fx.main("take the render back")
    assert fx.pr() == 0, fx.out
    assert fx.ref(f"{BRANCH}^") == main and len(fx.pushes) == 2
    assert f"--force-with-lease=refs/heads/{BRANCH}:{old} " in fx.pushes[-1]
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
    assert fx.pr() == 0, fx.out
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
    assert fx.pr() == 0, fx.out
    assert len(fx.prs) == 2 and fx.ref(f"{BRANCH}^") == main


@pytest.mark.parametrize("how", ["list", "garbage"])
def test_a_failed_pr_listing_pushes_nothing(fx, how):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr(GH_FAIL=how) == 1
    assert fx.pushes == [] and fx.prs == []


def test_a_pr_that_could_not_be_opened_is_opened_by_the_next_run(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr(GH_FAIL="create") == 1
    assert len(fx.pushes) == 1 and fx.prs == []
    assert fx.pr() == 0, fx.out
    assert len(fx.pushes) == 1 and len(fx.prs) == 1


@pytest.mark.parametrize(
    "script, text",
    [
        ("check-docs.sh", "#!/bin/bash\nexit 1\n"),
        ("maintain-fork-changes.py", "raise SystemExit(2)"),
        ("render-docs.py", "raise SystemExit(1)"),
        ("render-api-docs.py", "raise SystemExit(1)"),
        ("render-llms-full.py", "raise SystemExit(1)"),
        ("render-docs.py", "open('setup.cfg', 'w').write('x')"),
        ("render-docs.py", "open('pyproject.toml', 'w').write('x')"),
    ],
    ids=[
        "strict check red",
        "resolve fails",
        "render fails",
        "api pages fail",
        "llms fails",
        "a new stray file",
        "a stray edit",
    ],
)
def test_a_render_that_is_not_right_is_never_pushed(fx, script, text):
    (fx.work / "scripts" / script).write_text(text)
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 1, fx.out
    assert fx.pushes == [] and fx.prs == []


def test_what_a_failed_run_left_behind_does_not_stop_the_next(fx):
    script = fx.work / "scripts/render-docs.py"
    good = script.read_text()
    script.write_text("open('stray', 'w').write('x'); open('README.md', 'w').write('x')")
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 1
    script.write_text(good)
    main = fx.main("fix the renderer")
    assert fx.pr() == 0, fx.out
    assert fx.ref(f"{BRANCH}^") == main
    assert _sh("git", "-C", str(fx.origin), "show", f"{BRANCH}:README.md") == ""


@pytest.mark.parametrize("lock", ["index.lock", "refs/remotes/origin/main.lock"])
def test_a_lock_a_killed_git_left_does_not_stop_the_next(fx, lock):
    assert fx.run() == 0, fx.out
    left = fx.clone / ".git" / lock
    left.touch()
    main = fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.run() == 0, fx.out
    assert f"main {main[:12]} drifted" in fx.line and not left.exists()


@pytest.mark.parametrize("at", ["after git init", "before the mark", "inside git init"])
def test_a_run_killed_while_it_makes_the_clone_does_not_stop_the_next(fx, at):
    """What is there then must not read as someone else's checkout for ever."""
    wrapper = fx.bin / "git"
    good = wrapper.read_text()
    if at == "before the mark":
        _exe(fx.bin / "touch", '#!/bin/bash\nkill -KILL "$PPID"\n')
    else:
        _exe(
            wrapper,
            f'#!/bin/bash\n{shutil.which("git")} "$@"\n[ "$1" != init ] || kill -KILL "$PPID"\n',
        )
    assert fx.run() == -signal.SIGKILL
    if at == "inside git init":  # git writes its settings through a lock file
        (made,) = fx.clone.parent.glob("repo*/.git")
        (made / "config.lock").touch()
    _exe(wrapper, good)
    (fx.bin / "touch").unlink(missing_ok=True)
    assert fx.run() == 0, fx.out
    assert " ok " in fx.line


@pytest.mark.parametrize(
    "tool, word, why",
    [
        ("find", "", "the locks of a killed run could not be removed"),
        ("git", "checkout", "main could not be checked out"),
    ],
)
def test_a_step_that_fails_is_named_in_the_line(fx, tool, word, why):
    _exe(
        fx.bin / tool,
        f'#!/bin/bash\ncase " $* " in *" {word}"*) exit 1 ;; esac\nexec {shutil.which(tool)} "$@"\n',
    )
    assert fx.run() == 1
    assert f" fail · {why} · " in fx.line, fx.out


def test_a_branch_that_moved_meanwhile_is_not_overwritten(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    main = fx.main("merge b", b="id: b\ncommit: HEAD\n")
    move = f"/usr/bin/git -C {fx.origin} update-ref refs/heads/{BRANCH} {main}"
    assert fx.pr(DURING_CHECK=move) == 1
    assert fx.ref(BRANCH) == main


def test_a_branch_someone_else_committed_to_is_not_overwritten(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.git("checkout", "-q", "-b", "mine")
    fx.git("commit", "-q", "--allow-empty", "-m", "fix: by hand")
    fx.git("push", "-q", "origin", f"mine:{BRANCH}")
    theirs = fx.ref(BRANCH)
    assert fx.pr() == 1
    assert fx.ref(BRANCH) == theirs and fx.pushes == []


@pytest.mark.parametrize("render", ["the same render", "another render"])
def test_a_title_does_not_make_it_our_commit(fx, render):
    """Their commit on the open branch, with the title this script uses: neither replaced nor offered as a render."""
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr() == 0, fx.out
    fx.git("fetch", "-q", "origin", BRANCH)
    fx.git("checkout", "-q", "-b", "mine", "FETCH_HEAD")
    (fx.work / "more.txt").write_text("by hand")
    fx.git("add", "more.txt")
    fx.git("commit", "-q", "-m", "docs(generated): and a file by hand")
    fx.git("push", "-q", "origin", f"mine:{BRANCH}")
    theirs = fx.ref(BRANCH)
    fx.git("checkout", "-q", "main")
    if render == "another render":
        fx.main("merge b", b="id: b\ncommit: HEAD\n")
    fx.set_prs([])
    assert fx.pr() == 1, fx.out
    assert "did not make" in fx.line
    assert fx.ref(BRANCH) == theirs and len(fx.pushes) == 1 and fx.prs == []


def test_a_dry_run_does_not_make_a_commit_ours(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr("--dry-run") == 0, fx.out
    made = [p.name for p in fx.clone.parent.iterdir()]
    assert f"{fx.clone.name}.pushed" not in made and fx.clone.name in made


def _no_identity(fx):
    """git then makes one up from the account and the host name, and the commit is public."""
    for who in ("AUTHOR", "COMMITTER"):
        del fx.env[f"GIT_{who}_NAME"]
        del fx.env[f"GIT_{who}_EMAIL"]
    fx.env["EMAIL"] = "made-up@host.example.invalid"


def test_pr_mode_without_a_git_identity_pushes_nothing(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    _no_identity(fx)
    assert fx.pr() != 0
    assert fx.pushes == [] and fx.prs == []


def test_dry_run_says_what_it_would_do_and_does_none_of_it(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    assert fx.pr("--dry-run") == 0, fx.out
    assert "would push" in fx.out and "would open" in fx.out
    assert fx.pushes == [] and fx.prs == [] and fx.ref(BRANCH) is None


def test_a_checkout_it_did_not_make_is_refused_untouched(fx):
    """It resets its clone hard: that must never be someone's work tree. Its directory is private, so only the mark is left to tell."""
    fx.clone.parent.mkdir(parents=True)
    fx.work = Path(shutil.move(fx.work, fx.clone))
    (fx.work / "notes.txt").write_text("mine")
    (fx.work / "README.md").write_text("edited")
    (fx.work / ".git/index.lock").touch()
    assert fx.run() == 1
    assert "not one this script made" in fx.out
    assert (fx.work / "notes.txt").read_text() == "mine" and (
        fx.work / "README.md"
    ).read_text() == "edited"
    assert (fx.work / ".git/index.lock").exists()


@pytest.mark.parametrize("run", ["run", "pr"])
def test_git_variables_cannot_lead_it_to_another_checkout(fx, run):
    assert fx.run() == 0, fx.out  # its clone is there, and marked
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    (fx.work / "README.md").write_text("edited")
    (fx.work / "notes.txt").write_text("mine")
    staged = (fx.work / ".git/index").read_bytes()
    there = {
        "GIT_DIR": f"{fx.work}/.git",
        "GIT_WORK_TREE": str(fx.work),
        "GIT_INDEX_FILE": f"{fx.work}/.git/index",
        "GIT_COMMON_DIR": f"{fx.work}/.git",
        "GIT_OBJECT_DIRECTORY": f"{fx.work}/.git/objects",
    }
    for names in [["GIT_DIR", "GIT_WORK_TREE"], *([k] for k in there)]:
        assert getattr(fx, run)(**{k: there[k] for k in names}) == 0, (names, fx.out)
        assert (fx.work / "README.md").read_text() == "edited", names
        assert (fx.work / "notes.txt").read_text() == "mine", names
        assert (fx.work / ".git/index").read_bytes() == staged, names
    assert fx.git("rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_two_runs_at_once_are_one(fx):
    fx.main("merge a", a="id: a\ncommit: HEAD\n")
    fx.clone.parent.mkdir(parents=True)
    with open(f"{fx.clone}.lock", "w") as lock:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_EX)
        assert fx.pr() == 0
    assert "another run" in fx.out and fx.pushes == [] and fx.prs == []


def test_an_unknown_argument_is_refused(fx):
    assert fx.pr("--dryrun") == 2
    assert not fx.clone.exists()


# --- the units and their installer ---


def _palace_host(fx):
    _py = fx.home / ".local/share/palace-daemon/venv/bin/python"
    _py.parent.mkdir(parents=True, exist_ok=True)
    _py.write_text("")


def _install(fx, *args, palace=True, **env):
    if palace:
        _palace_host(fx)
    python = fx.home / ".local/bin/python3"  # first on the unit's PATH
    if not python.exists():
        python.parent.mkdir(parents=True, exist_ok=True)
        _exe(python, f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    _exe(fx.bin / "systemctl", '#!/bin/bash\nprintf "%s\\n" "$*" >> "$FIX/systemctl.log"\n')
    return subprocess.run(
        ["bash", str(INSTALL), *args],
        env={**fx.env, **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def _tree(path):
    found = sorted(str(p.relative_to(path)) for p in path.rglob("*") if p.is_file())
    given = (".local/share/palace-daemon/", ".local/bin/python3")
    return [p for p in found if not p.startswith(given)]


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
        ".local/share/mempalace-render-drift/render_drift_gh.py",
    ]
    helper = fx.home / ".local/share/mempalace-render-drift/render_drift_gh.py"
    assert helper.read_bytes() == HELPER.read_bytes()
    installed = fx.home / ".local/share/mempalace-render-drift/render-drift-pr.sh"
    assert installed.read_bytes() == SCRIPT.read_bytes() and os.access(installed, os.X_OK)
    calls = (fx.tmp / "systemctl.log").read_text().splitlines()
    assert calls[:2] == ["--user daemon-reload", "--user enable --now mempalace-render-drift.timer"]


def test_install_needs_no_login_and_reads_none(fx):
    (fx.bin / "gh").unlink()
    _no_identity(fx)
    assert _install(fx).returncode == 0


def test_install_refuses_a_host_without_the_palace(fx):
    r = _install(fx, palace=False)
    assert r.returncode == 1 and "palace" in r.stderr
    assert _tree(fx.home) == [] and not (fx.tmp / "systemctl.log").exists()


@pytest.mark.parametrize(
    "named, rc", [("edge-1", 1), ("EDGE-1", 1), ("edge-10", 0), ("# edge-1", 0)]
)
def test_install_refuses_a_host_it_is_told_to_keep_off(fx, named, rc):
    """The names are in a local file: this repository is public."""
    _exe(fx.bin / "hostname", "#!/bin/bash\necho edge-1\n")
    keep_off = fx.home / ".config/mempalace-render/not-on-hosts"
    keep_off.parent.mkdir(parents=True, exist_ok=True)
    keep_off.write_text(f"other\n{named}\n")
    assert _install(fx).returncode == rc
    assert (fx.tmp / "systemctl.log").exists() == (rc == 0)


@pytest.mark.parametrize(
    "what", ["mode 000", "a directory", "a dangling link", "closed above", "a dangling link above"]
)
def test_install_refuses_a_list_of_hosts_it_cannot_read(fx, what):
    """A list that is there and says nothing is not the same as no list."""
    keep_off = fx.home / ".config/mempalace-render/not-on-hosts"
    keep_off.parent.parent.mkdir(parents=True, exist_ok=True)
    if what == "a dangling link above":
        keep_off.parent.symlink_to(fx.home / "nowhere")
    else:
        keep_off.parent.mkdir()
        if what == "a directory":
            keep_off.mkdir()
        elif what == "a dangling link":
            keep_off.symlink_to(fx.home / "nowhere")
        else:
            keep_off.write_text("other\n")
            (keep_off if what == "mode 000" else keep_off.parent).chmod(0)
    try:
        r = _install(fx)
    finally:
        if what == "closed above":
            keep_off.parent.chmod(0o700)
    assert r.returncode == 1 and "not-on-hosts cannot be read" in r.stderr
    assert not (fx.tmp / "systemctl.log").exists() and _tree(fx.home / ".config/systemd") == []


def test_install_needs_no_list_of_hosts(fx):
    (fx.home / ".config/mempalace-render").mkdir(parents=True)
    assert _install(fx).returncode == 0
    assert (fx.tmp / "systemctl.log").exists()


@pytest.mark.parametrize("has", ["no yaml", "a yaml in the account's home"])
def test_install_refuses_a_python_that_cannot_render(fx, has):
    """Every report would fail: the unit has its own PATH, and the render an empty home."""
    python = fx.home / ".local/bin/python3"
    python.parent.mkdir(parents=True)
    ok = f'[ "$HOME" = "{fx.home}" ]' if has != "no yaml" else "false"
    _exe(
        python,
        f'#!/bin/sh\ncase "$*" in *yaml*) {ok} || exit 1; exit 0 ;; esac\nexec {sys.executable} "$@"\n',
    )
    r = _install(fx)
    assert r.returncode == 1 and "yaml" in r.stderr
    assert _tree(fx.home) == [] and not (fx.tmp / "systemctl.log").exists()


def test_the_installer_looks_for_python_where_the_unit_does():
    unit = (UNITS / "mempalace-render-drift.service").read_text()
    path = unit.split("Environment=PATH=")[1].split("\n")[0].replace("%h", "$HOME")
    assert f'PATH="{path}" python3 -c ' in INSTALL.read_text()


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
    assert "Environment=RENDER_DRIFT_MODE=report\n" in service
    assert "IOSchedulingClass=idle\n" in service and "Nice=15\n" in service
    assert "ConditionPathExists=%h/.local/share/palace-daemon/venv/bin/python\n" in service
