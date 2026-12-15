"""A child's PYTHONPATH names no working directory (fork, xreview round 1 on PR 709).

PYTHONSAFEPATH and the launchers' ``del sys.path[0]`` remove only the entry
Python adds for ``-m``/``-c``/``-``. An empty PYTHONPATH component is resolved
to the absolute cwd and survives both (``PYTHONPATH=$PYTHONPATH:/x`` with
PYTHONPATH unset gives ``:/x``), and a relative one is resolved against the cwd.
``_proc.safe_child_env`` keeps only absolute components, and every Python child
the package starts gets that env.
"""

import json
import os
import subprocess
import sys

import pytest

from mempalace import _proc

HIJACK = 'raise SystemExit("HIJACKED")\n'


def _plant(tmp_path):
    pkg = tmp_path / "mempalace"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(HIJACK, encoding="utf-8")
    (pkg / "__main__.py").write_text(HIJACK, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    "given, kept",
    [
        (":/a", "/a"),
        ("/a:", "/a"),
        ("/a::/b", "/a:/b"),
        (".:/a", "/a"),
        ("rel/dir:/a:./x", "/a"),
        (":", None),
        ("", None),
        ("/a:/b", "/a:/b"),
    ],
)
def test_safe_child_env_keeps_only_absolute_pythonpath_entries(given, kept):
    env = _proc.safe_child_env({"PYTHONPATH": given, "A": "1"})
    assert env.get("PYTHONPATH") == kept
    assert env["A"] == "1" and env["PYTHONSAFEPATH"] == "1"


def test_control_an_empty_pythonpath_component_defeats_safepath(tmp_path):
    """The hazard: PYTHONSAFEPATH plus the launcher's drop are not enough."""
    cwd = _plant(tmp_path)
    env = dict(os.environ, PYTHONSAFEPATH="1", PYTHONPATH=":")
    out = subprocess.run(
        _proc.safe_module_argv("mempalace", "--version"),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "HIJACKED" in out.stdout + out.stderr


@pytest.mark.parametrize("pythonpath", [":", ".", "./", "mempalace/.."])
def test_safe_child_env_stops_a_cwd_pythonpath_entry(tmp_path, pythonpath):
    cwd = _plant(tmp_path)
    out = subprocess.run(
        _proc.safe_module_argv("mempalace", "--version"),
        cwd=cwd,
        env=_proc.safe_child_env(dict(os.environ, PYTHONPATH=pythonpath)),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "HIJACKED" not in out.stdout + out.stderr
    assert out.returncode == 0, out.stderr


def test_hook_mines_get_the_safe_env(tmp_path, monkeypatch):
    from mempalace import hooks_cli

    monkeypatch.setattr(hooks_cli, "STATE_DIR", tmp_path)
    monkeypatch.setenv("PYTHONPATH", ":/a")
    seen = {}

    class _P:
        pid = 4242

    def fake_popen(cmd, env=None, **kw):
        seen["env"] = env
        return _P()

    monkeypatch.setattr(hooks_cli.subprocess, "Popen", fake_popen)
    hooks_cli._spawn_mine(hooks_cli._mempalace_command("mine", str(tmp_path), "--mode", "projects"))
    assert seen["env"]["PYTHONPATH"] == "/a"
    assert seen["env"]["PYTHONSAFEPATH"] == "1"


def test_sync_hook_mine_gets_the_safe_env(tmp_path, monkeypatch):
    """Run ``_mine_sync`` down its direct path and look at the env it hands the
    child (xreview r3 on PR 709: behaviour, not a source search)."""
    from types import SimpleNamespace

    from mempalace import hooks_cli

    monkeypatch.setattr(hooks_cli, "STATE_DIR", tmp_path)
    monkeypatch.setattr(hooks_cli, "_get_mine_targets", lambda: [(str(tmp_path), "projects")])
    monkeypatch.setattr(hooks_cli, "_daemon_strict", lambda: False)
    monkeypatch.setattr(
        hooks_cli,
        "_current_hook_write_routing",
        lambda: SimpleNamespace(blocked=False, use_daemon=False),
    )
    monkeypatch.setenv("PYTHONPATH", f":/a:{tmp_path}/missing/..")
    seen = []

    def fake_run(cmd, env=None, **kw):
        seen.append(env)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(hooks_cli.subprocess, "run", fake_run)
    hooks_cli._mine_sync()
    assert len(seen) == 1, "the direct mine path did not run"
    assert seen[0] is not None, "the sync mine inherited the raw environment"
    assert seen[0]["PYTHONPATH"] == "/a"
    assert seen[0]["PYTHONSAFEPATH"] == "1"


def test_safe_child_env_drops_dot_segment_spellings(tmp_path, monkeypatch):
    """Python normalizes PYTHONPATH entries lexically, so ``cwd/missing/..`` is
    the cwd though ``missing`` does not exist and no identity check can see it
    (xreview r3 on PR 709). Any ``.`` or ``..`` segment is dropped."""
    monkeypatch.chdir(tmp_path)
    given = os.pathsep.join(
        [f"{tmp_path}/missing/..", f"{tmp_path}/./", "/x/../a", "/a/.", "/keep", "/keep/sub"]
    )
    assert _proc.safe_child_env({"PYTHONPATH": given})["PYTHONPATH"] == os.pathsep.join(
        ["/keep", "/keep/sub"]
    )


def test_safe_child_env_stops_a_missing_dir_dotdot_entry_end_to_end(tmp_path, monkeypatch):
    cwd = _plant(tmp_path)
    monkeypatch.chdir(cwd)
    hostile = f"{cwd}/missing/.."
    raw = subprocess.run(
        _proc.safe_module_argv("mempalace", "--version"),
        cwd=cwd,
        env=dict(os.environ, PYTHONSAFEPATH="1", PYTHONPATH=hostile),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "HIJACKED" in raw.stdout + raw.stderr, "control: the entry is the cwd to Python"
    out = subprocess.run(
        _proc.safe_module_argv("mempalace", "--version"),
        cwd=cwd,
        env=_proc.safe_child_env(dict(os.environ, PYTHONPATH=hostile)),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "HIJACKED" not in out.stdout + out.stderr
    assert out.returncode == 0, out.stderr


def test_lock_holder_gets_the_safe_env(tmp_path, monkeypatch):
    from mempalace.backends import _inproc_sqlite

    monkeypatch.setenv("PYTHONPATH", ":/a")
    seen = {}

    def fake_popen(cmd, env=None, **kw):
        seen["env"] = env
        raise OSError("stop")

    monkeypatch.setattr(_inproc_sqlite.subprocess, "Popen", fake_popen)
    _inproc_sqlite._start_holder(str(tmp_path / "x.sqlite3"), (0, 0))
    assert seen["env"] is not None, "the holder inherited the raw environment"
    assert seen["env"]["PYTHONPATH"] == "/a"


def _plant_json(where):
    marker = where / "HIJACKED"
    (where / "json.py").write_text(
        f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit('HIJACKED')\n", encoding="utf-8"
    )
    return marker


def _scan_argv(host):
    """The argv ``vault_scrub._run_scan`` builds for ``host``."""
    from mempalace import vault_scrub as S

    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        raise OSError("stop")

    import unittest.mock as mock

    with mock.patch.object(S.subprocess, "run", fake_run):
        with pytest.raises(OSError):
            S._run_scan(host)
    return seen["cmd"]


def test_vault_scrub_scans_in_isolated_mode_locally_and_remotely():
    """``-I`` keeps both the cwd and PYTHONPATH off sys.path, and the remote
    interpreter gets it on its own command line: ssh carries no env of ours
    (xreview r2 on PR 709)."""
    assert _scan_argv(None) == [sys.executable, "-I", "-"]
    assert _scan_argv("h1")[-3:] == ["python3", "-I", "-"]


@pytest.mark.parametrize("pythonpath", [None, ":", ".", "rel"])
def test_vault_scrub_remote_launch_mode_drops_the_cwd(tmp_path, pythonpath):
    """The remote scan's own argv, run here from a hostile cwd with an inherited
    PYTHONPATH that names it and PYTHONSAFEPATH unset."""
    from mempalace import vault_scrub as S

    marker = _plant_json(tmp_path)
    (tmp_path / "rel").mkdir()
    _plant_json(tmp_path / "rel")
    env = dict(os.environ)
    env.pop("PYTHONSAFEPATH", None)
    env.pop("PYTHONPATH", None)
    if pythonpath is not None:
        env["PYTHONPATH"] = pythonpath
    argv = [sys.executable] + _scan_argv("h1")[-2:]
    out = subprocess.run(
        argv, input=S.SCAN_SOURCE, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert not marker.exists() and not (tmp_path / "rel" / "HIJACKED").exists(), out.stderr
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["read"] > 0


def test_vault_scrub_local_scan_ignores_an_inherited_cwd_pythonpath(tmp_path, monkeypatch):
    from mempalace import vault_scrub as S

    marker = _plant_json(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    monkeypatch.setenv("PYTHONPATH", ":")
    got = json.loads(S._run_scan(None))
    assert not marker.exists()
    assert got["read"] > 0


def test_safe_child_env_drops_the_cwd_under_another_spelling(tmp_path, monkeypatch):
    """An absolute entry that is the cwd itself, spelled out, through ``..`` or
    through a symlink (xreview r2 on PR 709)."""
    (tmp_path / "sub").mkdir()
    link = tmp_path.parent / f"{tmp_path.name}-link"
    link.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    given = os.pathsep.join([str(tmp_path), f"{tmp_path}/sub/..", str(link), "/a", "/missing/dir"])
    env = _proc.safe_child_env({"PYTHONPATH": given})
    assert env["PYTHONPATH"] == os.pathsep.join(["/a", "/missing/dir"])


def test_safe_child_env_stops_an_absolute_cwd_entry_end_to_end(tmp_path, monkeypatch):
    cwd = _plant(tmp_path)
    monkeypatch.chdir(cwd)
    out = subprocess.run(
        _proc.safe_module_argv("mempalace", "--version"),
        cwd=cwd,
        env=_proc.safe_child_env(dict(os.environ, PYTHONPATH=str(cwd))),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "HIJACKED" not in out.stdout + out.stderr
    assert out.returncode == 0, out.stderr
