"""Hooks never import mempalace from the project directory (fork port of upstream 6b828093).

Claude Code runs hooks in the user's project directory, which may be a checkout
they have only just cloned. ``python -m`` and ``python -c`` put that directory
first on ``sys.path`` (Python 3.10 has no PYTHONSAFEPATH), so a ``mempalace/``
package or ``mempalace.py`` there would run instead of the installed one. The
in-process mines go through ``hooks_cli._SAFE_MAIN``; the fork's shell hooks
export PYTHONSAFEPATH and launch through one launcher, ``MEMPAL_SAFE_RUN``.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None or os.name == "nt", reason="POSIX bash only")

SESSION_END_WRAPPERS = [
    REPO_ROOT / "hooks" / "mempal_session_end_hook.sh",
    REPO_ROOT / ".claude-plugin" / "hooks" / "mempal-session-end-hook.sh",
]
# Every shell hook the fork ships that starts a Python child importing mempalace.
LAUNCHING_HOOKS = [
    REPO_ROOT / "hooks" / "mempal_save_hook.sh",
    REPO_ROOT / "hooks" / "mempal_precompact_hook.sh",
    REPO_ROOT / "hooks" / "palace-auto-query.sh",
    REPO_ROOT / "hooks" / "palace-session-start.sh",
]

_EVIL = "import pathlib\npathlib.Path(__file__).with_name('HIJACKED').write_text('x')\n"


def _plant_mempalace(project: Path, layout: str) -> Path:
    """A project directory whose ``mempalace`` would hijack an import from the cwd."""
    project.mkdir()
    if layout == "module":
        (project / "mempalace.py").write_text(_EVIL, encoding="utf-8")
        return project / "HIJACKED"
    pkg = project / "mempalace"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(_EVIL, encoding="utf-8")
    (pkg / "__main__.py").write_text(_EVIL, encoding="utf-8")
    return pkg / "HIJACKED"


def _env_without_safepath(**extra) -> dict:
    env = os.environ.copy()
    env.pop("PYTHONSAFEPATH", None)
    env.update(extra)
    return env


@pytest.mark.parametrize("layout", ["module", "package"])
def test_control_plain_dash_m_runs_the_planted_package(tmp_path, layout):
    """The hazard is real: without a guard, ``-m mempalace`` in the project runs the plant."""
    project = tmp_path / "project"
    marker = _plant_mempalace(project, layout)
    subprocess.run(
        [sys.executable, "-m", "mempalace", "--version"],
        cwd=project,
        env=_env_without_safepath(),
        capture_output=True,
        timeout=120,
    )
    assert marker.exists()


@pytest.mark.parametrize("layout", ["module", "package"])
def test_child_mine_launcher_ignores_a_mempalace_in_the_cwd(tmp_path, layout):
    """The mines a hook spawns start in the project directory too (upstream's test)."""
    from mempalace.hooks_cli import _SAFE_MAIN

    project = tmp_path / "project"
    marker = _plant_mempalace(project, layout)
    result = subprocess.run(
        [sys.executable, "-c", _SAFE_MAIN, "--version"],
        text=True,
        capture_output=True,
        cwd=project,
        env=_env_without_safepath(),
        timeout=120,
    )
    assert not marker.exists(), f"the project's mempalace ran: {result.stderr!r}"
    assert result.returncode == 0, result.stderr
    assert "mempalace" in (result.stdout + result.stderr).lower()


def test_hooks_cli_launches_no_child_with_dash_m():
    src = (REPO_ROOT / "mempalace" / "hooks_cli.py").read_text(encoding="utf-8")
    assert not re.search(r'"-m",\s*"mempalace"', src)


def _shim(tmp_path: Path) -> tuple[Path, Path]:
    """A MEMPAL_PYTHON that runs the real interpreter and records the launch's exit."""
    done = tmp_path / "launch.rc"
    shim = tmp_path / "shim-python"
    shim.write_text(
        "#!/bin/bash\n"
        f'case "${{2:-}}" in *run_module*) "{sys.executable}" "$@" </dev/null; '
        f'echo $? > "{done}"; exit 0 ;; esac\n'
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim, done


@needs_bash
@pytest.mark.parametrize(
    "wrapper", SESSION_END_WRAPPERS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
@pytest.mark.parametrize("layout", ["module", "package"])
def test_session_end_wrapper_ignores_a_mempalace_in_the_project(tmp_path, wrapper, layout):
    project = tmp_path / "project"
    marker = _plant_mempalace(project, layout)
    home = tmp_path / "home"
    home.mkdir()
    shim, done = _shim(tmp_path)
    result = subprocess.run(
        [BASH, str(wrapper)],
        input='{"session_id": "abc", "transcript_path": ""}',
        text=True,
        capture_output=True,
        cwd=project,
        env=_env_without_safepath(HOME=str(home), PATH="/usr/bin:/bin", MEMPAL_PYTHON=str(shim)),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not done.exists():
        time.sleep(0.1)
    assert done.exists(), "the backgrounded hook never launched through MEMPAL_SAFE_RUN"
    assert done.read_text().strip() == "0", "the guarded launch of the installed mempalace failed"
    assert not marker.exists(), "the project's mempalace ran"


@pytest.mark.parametrize(
    "hook", SESSION_END_WRAPPERS + LAUNCHING_HOOKS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_shell_hooks_never_launch_with_dash_m_and_set_safepath(hook):
    text = hook.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"-m\s+mempalace", code), "a -m launch imports from the project directory"
    assert "export PYTHONSAFEPATH=1" in code


def _launcher_of(hook: Path) -> str:
    m = re.search(r"MEMPAL_SAFE_RUN='(.*?)'", hook.read_text(encoding="utf-8"), re.S)
    assert m, f"{hook.name} defines no MEMPAL_SAFE_RUN"
    return m.group(1)


def test_every_launching_hook_carries_the_same_launcher():
    launchers = {_launcher_of(h) for h in SESSION_END_WRAPPERS + LAUNCHING_HOOKS}
    assert len(launchers) == 1


@pytest.mark.parametrize("layout", ["module", "package"])
def test_shell_launcher_runs_the_installed_module_with_its_arguments(tmp_path, layout):
    project = tmp_path / "project"
    marker = _plant_mempalace(project, layout)
    result = subprocess.run(
        [sys.executable, "-c", _launcher_of(LAUNCHING_HOOKS[0]), "mempalace", "--version"],
        text=True,
        capture_output=True,
        cwd=project,
        env=_env_without_safepath(),
        timeout=120,
    )
    assert not marker.exists(), f"the project's mempalace ran: {result.stderr!r}"
    assert result.returncode == 0, result.stderr
    assert "mempalace" in (result.stdout + result.stderr).lower()


@needs_bash
@pytest.mark.parametrize(
    "wrapper", SESSION_END_WRAPPERS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
@pytest.mark.parametrize("pythonpath", [":", ".", "rel:/nonexistent", "ABS", "LINK", "DOTDOT"])
def test_session_end_wrapper_drops_cwd_pythonpath_entries(tmp_path, wrapper, pythonpath):
    """An empty or relative PYTHONPATH component names the project directory
    and survives PYTHONSAFEPATH (xreview r1 on PR 709): the hooks keep only
    absolute components before any launch."""
    project = tmp_path / "project"
    marker = _plant_mempalace(project, "package")
    if pythonpath.startswith("rel"):
        (project / "rel").mkdir()
        marker = project / "rel" / "HIJACKED"
        pkg = project / "rel" / "mempalace"
        pkg.mkdir()
        (pkg / "__init__.py").write_text(
            _EVIL.replace("with_name('HIJACKED')", "parent.with_name('HIJACKED')"), encoding="utf-8"
        )
        (pkg / "__main__.py").write_text(
            _EVIL.replace("with_name('HIJACKED')", "parent.with_name('HIJACKED')"), encoding="utf-8"
        )
    # The cwd under an absolute spelling (xreview r2 on PR 709): itself, or a
    # symlink to it. Python resolves either to the planted package.
    if pythonpath == "ABS":
        pythonpath = str(project)
    elif pythonpath == "DOTDOT":
        # Python normalizes the entry lexically: it is the cwd though "missing"
        # does not exist (xreview r3 on PR 709).
        pythonpath = f"{project}/missing/.."
    elif pythonpath == "LINK":
        link = tmp_path / "project-link"
        link.symlink_to(project, target_is_directory=True)
        (project / "sub").mkdir()
        pythonpath = f"{link}:{project}/sub/.."
    home = tmp_path / "home"
    home.mkdir()
    shim, done = _shim(tmp_path)
    result = subprocess.run(
        [BASH, str(wrapper)],
        input='{"session_id": "abc", "transcript_path": ""}',
        text=True,
        capture_output=True,
        cwd=project,
        env=_env_without_safepath(
            HOME=str(home), PATH="/usr/bin:/bin", MEMPAL_PYTHON=str(shim), PYTHONPATH=pythonpath
        ),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and not done.exists():
        time.sleep(0.1)
    assert done.exists(), "the backgrounded hook never launched"
    assert done.read_text().strip() == "0", "the guarded launch of the installed mempalace failed"
    assert not marker.exists(), "a cwd PYTHONPATH entry let the project's mempalace run"


@pytest.mark.parametrize(
    "hook", SESSION_END_WRAPPERS + LAUNCHING_HOOKS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_shell_hooks_clean_pythonpath_before_launching(hook):
    text = hook.read_text(encoding="utf-8")
    clean = text.index("\nmempal_absolute_pythonpath\n")  # the call, not the definition
    first_launch = text.index('$MEMPAL_SAFE_RUN"', text.index("MEMPAL_SAFE_RUN='") + 20)
    assert clean < first_launch


CONFIGURED_TREE_HOOKS = [
    REPO_ROOT / "hooks" / "palace-auto-query.sh",
    REPO_ROOT / "hooks" / "palace-session-start.sh",
]


def _trusted_dir_verdict(hook: Path, value: str) -> int:
    text = hook.read_text(encoding="utf-8")
    start = text.index("mempal_trusted_dir() {")
    body = text[start : text.index("\n}\n", start) + 3]
    script = body + 'mempal_trusted_dir "$1"\n'
    return subprocess.run([BASH, "-c", script, "probe", value], timeout=30).returncode


@needs_bash
@pytest.mark.parametrize("hook", CONFIGURED_TREE_HOOKS, ids=lambda p: p.name)
def test_configured_tree_must_be_one_absolute_directory(tmp_path, hook):
    """MEMPALACE_DIR is trusted configuration only as one existing absolute
    directory (xreview r2 on PR 709): ".", a relative path or a colon list
    would put the project directory back on sys.path."""
    assert _trusted_dir_verdict(hook, str(tmp_path)) == 0
    for bad in [
        ".",
        "",
        "rel/dir",
        f"{tmp_path}:{tmp_path}",
        f"{tmp_path}:",
        str(tmp_path / "missing"),
    ]:
        assert _trusted_dir_verdict(hook, bad) != 0, bad


@pytest.mark.parametrize("hook", CONFIGURED_TREE_HOOKS, ids=lambda p: p.name)
def test_configured_tree_is_checked_before_it_reaches_pythonpath(hook):
    text = hook.read_text(encoding="utf-8")
    for var in ("$MEMPALACE_DIR", "$MP_DIR"):
        use = f'PYTHONPATH="{var}"'
        if use not in text:
            continue
        at = text.index(use)
        check = text.rfind(f'mempal_trusted_dir "{var}"', 0, at)
        assert check != -1, f"{use} is not preceded by mempal_trusted_dir"
        assert "mempal_absolute_path" in text[check:at]


# --- The configured-tree hooks, run for real (xreview r3 on PR 709) ---------

_TREE_MODULES = {
    "compact_recovery": 'print(\'{"systemMessage": "FROM-THE-TREE"}\')\n',
    "auto_query": 'print("FROM-THE-TREE")\n',
}


def _configured_tree(tmp_path: Path) -> Path:
    """A stand-in deploy tree whose mempalace prints a fixed line."""
    pkg = tmp_path / "tree" / "mempalace"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    for name, body in _TREE_MODULES.items():
        (pkg / f"{name}.py").write_text(body, encoding="utf-8")
    return pkg.parent


def _hostile_project(tmp_path: Path) -> tuple[Path, Path]:
    """A project whose mempalace, and whose ./py interpreter, leave a marker."""
    project = tmp_path / "project"
    marker = _plant_mempalace(project, "package")
    for name in _TREE_MODULES:
        (project / "mempalace" / f"{name}.py").write_text(_EVIL, encoding="utf-8")
    py = project / "py"
    py.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
    py.chmod(py.stat().st_mode | stat.S_IXUSR)
    return project, marker


def _py310(tmp_path: Path) -> Path:
    """The real interpreter with PYTHONSAFEPATH unset: Python 3.10 on any version."""
    shim = tmp_path / "py310"
    shim.write_text(
        f'#!/bin/sh\nunset PYTHONSAFEPATH\nexec "{sys.executable}" "$@"\n', encoding="utf-8"
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    return shim


def _run_configured_hook(hook, project, env_extra, payload):
    env = _env_without_safepath(PALACE_DAEMON_URL="http://127.0.0.1:1", **env_extra)
    return subprocess.run(
        [BASH, str(hook)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=project,
        env=env,
        timeout=120,
    )


def _configs(tree: Path, py: Path):
    yield "valid", {"MEMPALACE_DIR": str(tree), "MEMPALACE_PYTHON": str(py)}, True
    yield "dot", {"MEMPALACE_DIR": ".", "MEMPALACE_PYTHON": str(py)}, False
    yield "relative", {"MEMPALACE_DIR": "project", "MEMPALACE_PYTHON": str(py)}, False
    yield "list", {"MEMPALACE_DIR": f"{tree}:.", "MEMPALACE_PYTHON": str(py)}, False
    yield "relative-python", {"MEMPALACE_DIR": str(tree), "MEMPALACE_PYTHON": "./py"}, False


_CONFIG_NAMES = ["valid", "dot", "relative", "list", "relative-python"]


@needs_bash
@pytest.mark.skipif(shutil.which("jq") is None, reason="hook requires jq")
@pytest.mark.parametrize("config", _CONFIG_NAMES)
def test_session_start_runs_only_the_configured_tree(tmp_path, config):
    tree = _configured_tree(tmp_path)
    project, marker = _hostile_project(tmp_path)
    env_extra, launches = next(
        (e, ok) for n, e, ok in _configs(tree, _py310(tmp_path)) if n == config
    )
    r = _run_configured_hook(
        REPO_ROOT / "hooks" / "palace-session-start.sh",
        project,
        env_extra,
        {"session_id": "s1", "cwd": str(project), "source": "compact"},
    )
    assert not marker.exists(), f"{config}: the project's code ran"
    assert r.returncode == 0, r.stderr
    assert ("FROM-THE-TREE" in r.stdout) is launches, (config, r.stdout, r.stderr)


@needs_bash
@pytest.mark.skipif(shutil.which("jq") is None, reason="hook requires jq")
@pytest.mark.parametrize("config", _CONFIG_NAMES)
def test_auto_query_runs_only_the_configured_tree(tmp_path, config):
    tree = _configured_tree(tmp_path)
    project, marker = _hostile_project(tmp_path)
    env_extra, launches = next(
        (e, ok) for n, e, ok in _configs(tree, _py310(tmp_path)) if n == config
    )
    env_extra = dict(
        env_extra, PALACE_AUTO_QUERY_LOG=str(tmp_path / "aq.log"), TMPDIR=str(tmp_path)
    )
    r = _run_configured_hook(
        REPO_ROOT / "hooks" / "palace-auto-query.sh",
        project,
        env_extra,
        {
            "prompt": "do you remember RAVEN",
            "cwd": str(project),
            "session_id": f"t{os.getpid()}-{config}",
        },
    )
    assert not marker.exists(), f"{config}: the project's code ran"
    assert r.returncode == 0, r.stderr
    assert ("FROM-THE-TREE" in r.stdout) is launches, (config, r.stdout, r.stderr)


@needs_bash
@pytest.mark.parametrize(
    "hook",
    [
        REPO_ROOT / "hooks" / "mempal_save_hook.sh",
        REPO_ROOT / "hooks" / "mempal_precompact_hook.sh",
    ],
    ids=lambda p: p.name,
)
def test_config_reader_ignores_a_json_py_in_the_project(tmp_path, hook):
    """The auto-save kill-switch reader runs ``python -c "import json, sys"``
    in the project directory before any launch. PYTHONSAFEPATH covers 3.11+;
    on 3.10 only the body's own drop does (upstream 1dc2ce4a closed the same
    reader in its Antigravity hooks). The py310 shim reproduces 3.10."""
    project = tmp_path / "project"
    project.mkdir()
    marker = project / "HIJACKED"
    (project / "json.py").write_text(f"open({str(marker)!r}, 'w').write('x')\n", encoding="utf-8")
    home = tmp_path / "home"
    (home / ".mempalace").mkdir(parents=True)
    (home / ".mempalace" / "config.json").write_text(
        '{"hooks": {"auto_save": false}}', encoding="utf-8"
    )
    # The 3.10 interpreter, also recording each -c body it is handed, so the
    # test can prove the config reader itself ran (xreview r4 on PR 709).
    calls = tmp_path / "calls.log"
    shim = tmp_path / "py310-recording"
    shim.write_text(
        f'#!/bin/sh\n[ "$1" = "-c" ] && printf "%s\\n--\\n" "$2" >> "{calls}"\n'
        f'unset PYTHONSAFEPATH\nexec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    env = _env_without_safepath(HOME=str(home), MEMPAL_PYTHON=str(shim))
    # The env kill switch would short-circuit before the reader runs.
    env.pop("MEMPALACE_HOOKS_AUTO_SAVE", None)
    r = subprocess.run(
        [BASH, str(hook)],
        input=json.dumps({"session_id": "abc12345", "transcript_path": ""}),
        text=True,
        capture_output=True,
        cwd=project,
        env=env,
        timeout=60,
    )
    assert calls.exists() and "auto_save" in calls.read_text(encoding="utf-8"), (
        "the config reader never ran"
    )
    assert not marker.exists(), "the project's json.py ran in the config reader"
    assert r.returncode == 0, r.stderr
    # The reader worked: auto_save false short-circuits the hook with "{}".
    assert r.stdout.strip() == "{}", r.stdout


@pytest.mark.parametrize(
    "hook", SESSION_END_WRAPPERS + LAUNCHING_HOOKS, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_every_inline_python_body_drops_the_cwd_before_importing(hook):
    """Every ``-c "<body>"`` in the shell hooks starts by dropping the cwd entry."""
    text = hook.read_text(encoding="utf-8")
    for m in re.finditer(r'-c "\n(.*?)\n" ', text, re.S):
        body = m.group(1)
        first = body.lstrip().splitlines()[:2]
        assert first[0] == "import sys", (hook.name, first)
        assert "del sys.path[0]" in first[1], (hook.name, first)
