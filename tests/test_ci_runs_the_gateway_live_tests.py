"""CI's test-postgres job really runs tests/test_kg_gateway_runner_live.py (Flow 2657190f; review finding Low 1 on #813).

Those tests want a database with no palace tables and no graph, and skip on any other. The job's other files make
both, in the same database, so the live file must come first there, and a skip in that job must be a failure.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import test_kg_gateway_runner_live as live

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
LIVE = "tests/test_kg_gateway_runner_live.py"


def _postgres_step():
    """The step of the test-postgres job that runs pytest."""
    steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["test-postgres"]["steps"]
    (step,) = [s for s in steps if "pytest" in s.get("run", "")]
    return step


def test_the_live_file_is_the_first_one_the_job_runs():
    files = [w for w in _postgres_step()["run"].split() if w.startswith("tests/")]
    assert files[0] == LIVE
    assert files.count(LIVE) == 1


def test_the_job_requires_the_live_tests_to_run():
    assert _postgres_step()["env"].get(live.REQUIRE_ENV) == "1"


def test_a_used_database_fails_when_required_and_skips_otherwise(monkeypatch):
    # Catch both outcomes and then name the one expected: a skip escaping a raises(fail) block would
    # report this whole row as skipped, not failed (mp#861 r1).
    outcomes = (pytest.fail.Exception, pytest.skip.Exception)
    monkeypatch.setenv(live.REQUIRE_ENV, "1")
    with pytest.raises(outcomes, match="graph=True") as required:
        live.not_scratch(graph=1, tables=[])
    assert required.type is pytest.fail.Exception
    monkeypatch.delenv(live.REQUIRE_ENV)
    with pytest.raises(outcomes, match="graph=True") as optional:
        live.not_scratch(graph=1, tables=[])
    assert optional.type is pytest.skip.Exception


def test_the_job_gives_the_live_tests_a_database():
    assert "TEST_POSTGRES_DSN" in _postgres_step()["env"]


def _run_live_file(require, dsn=None):
    """Run the live file in a child pytest with no usable TEST_POSTGRES_DSN; return (rc, output).

    libpq's PG* variables are dropped and PGHOST names a directory that does not exist, so an
    empty DSN that slipped through could reach no server, local or otherwise."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("TEST_POSTGRES_DSN", live.REQUIRE_ENV) and not k.startswith("PG")
    }
    env["PGHOST"] = "/nonexistent-mempalace-test-socket-dir"
    env["PGPORT"] = "1"
    if dsn is not None:
        env["TEST_POSTGRES_DSN"] = dsn
    if require:
        env[live.REQUIRE_ENV] = "1"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", LIVE, "-q", "-p", "no:cacheprovider"],
        cwd=CI.parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return done.returncode, done.stdout + done.stderr


@pytest.mark.parametrize("dsn", [None, ""], ids=["unset", "empty"])
def test_a_missing_dsn_fails_when_required(dsn):
    rc, out = _run_live_file(require=True, dsn=dsn)
    assert rc == 1, out
    # pytest.fail in the autouse fixture reports each test as an error: a failure all the same.
    assert "TEST_POSTGRES_DSN is not set" in out and "5 errors" in out, out
    assert "skipped" not in out and "passed" not in out, out


@pytest.mark.parametrize("dsn", [None, ""], ids=["unset", "empty"])
def test_a_missing_dsn_skips_when_not_required(dsn):
    rc, out = _run_live_file(require=False, dsn=dsn)
    assert rc == 0, out
    assert "5 skipped" in out and "failed" not in out and "error" not in out, out
