"""scripts/kg-backfill-dash.sh finds its DSN without a vault item that never existed.

The script's last step execs ``python3 <renderer>``; a fake ``python3`` first on PATH reports only whether the
DSN it was handed equals the expected fake one, so no renderer or database is needed and no value is printed.
"""

from __future__ import annotations

import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "kg-backfill-dash.sh"
FAKE_DSN = "postgresql://fake-user:fake-pass@127.0.0.1:1/fake"  # built here, reaches nothing

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _run(
    tmp_path: Path,
    env_file_text: str | None,
    extra: dict | None = None,
    home_files: dict | None = None,
):
    home = tmp_path / "home"
    home.mkdir()
    for rel, text in (home_files or {}).items():
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text(text)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$MEMPALACE_POSTGRES_DSN" = "$EXPECT_DSN" ]; then echo dsn-ok; else echo dsn-other; fi\n'
        'if [ -n "$SOURCED_MARK" ]; then echo sourced; fi\n'
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin", "EXPECT_DSN": FAKE_DSN}
    if env_file_text is not None:
        f = tmp_path / "daemon.env"
        f.write_text(env_file_text)
        env["PALACE_DAEMON_ENV"] = str(f)
    else:
        env["PALACE_DAEMON_ENV"] = str(tmp_path / "missing.env")
    env.update(extra or {})
    return subprocess.run(
        ["bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=30
    )


@pytest.mark.parametrize(
    "line",
    [
        f"MEMPALACE_POSTGRES_DSN={FAKE_DSN}",
        f'export MEMPALACE_POSTGRES_DSN="{FAKE_DSN}"',
        f"MEMPALACE_POSTGRES_DSN='{FAKE_DSN}'",
    ],
)
def test_reads_only_the_dsn_line_of_the_daemon_env_file(tmp_path, line):
    text = f"SOME_OTHER=1\nexport SOURCED_MARK=1\n{line}\nPALACE_API_KEY=fake-not-read\n"
    r = _run(tmp_path, text)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["dsn-ok"], "the DSN is read, and the file is not sourced"


def test_a_dsn_in_the_callers_shell_wins(tmp_path):
    r = _run(
        tmp_path,
        "MEMPALACE_POSTGRES_DSN=postgresql://other/x\n",
        {"MEMPALACE_POSTGRES_DSN": FAKE_DSN},
    )
    assert r.stdout.split() == ["dsn-ok"]


def test_no_source_fails_with_a_message_and_names_no_vault_item(tmp_path):
    r = _run(tmp_path, None)
    assert r.returncode == 1
    assert "MEMPALACE_POSTGRES_DSN not set" in r.stderr
    assert "kg-backfill-dsn" not in r.stderr and "Vaultwarden" not in r.stderr
    assert "kg-backfill-dsn" not in SCRIPT.read_text(), (
        "the script names no vault item that does not exist"
    )


def test_the_operator_env_file_still_comes_first(tmp_path):
    r = _run(
        tmp_path,
        "MEMPALACE_POSTGRES_DSN=postgresql://other/x\n",
        home_files={".mempalace/dsn.env": f"MEMPALACE_POSTGRES_DSN={FAKE_DSN}\n"},
    )
    assert r.stdout.split() == ["dsn-ok"], "the operator file wins over the daemon env file"


def test_the_last_assignment_wins_as_when_sourced(tmp_path):
    r = _run(
        tmp_path, f"MEMPALACE_POSTGRES_DSN=postgresql://old/x\nMEMPALACE_POSTGRES_DSN={FAKE_DSN}\n"
    )
    assert r.stdout.split() == ["dsn-ok"], "a later assignment replaces an earlier one"


@pytest.mark.parametrize(
    "line",
    [
        f'  MEMPALACE_POSTGRES_DSN="{FAKE_DSN}"   ',
        f"\texport MEMPALACE_POSTGRES_DSN={FAKE_DSN}  ",
        f"MEMPALACE_POSTGRES_DSN='{FAKE_DSN}'\t",
    ],
)
def test_indentation_and_trailing_blanks_are_allowed(tmp_path, line):
    r = _run(tmp_path, f"{line}\n")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["dsn-ok"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "MEMPALACE_POSTGRES_DSN=\"host=127.0.0.1 port=1 dbname='fake'\"",
            "host=127.0.0.1 port=1 dbname='fake'",
        ),
        (
            "MEMPALACE_POSTGRES_DSN='host=127.0.0.1 options=\"-c x\"'",
            'host=127.0.0.1 options="-c x"',
        ),
    ],
)
def test_only_one_matching_outer_quote_pair_is_removed(tmp_path, line, expected):
    r = _run(tmp_path, f"{line}\n", {"EXPECT_DSN": expected})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["dsn-ok"], "quotes inside the DSN are kept"
