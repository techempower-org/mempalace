"""CI's test-postgres job really runs tests/test_kg_gateway_runner_live.py (Flow 2657190f; Oracle Low 1 on #813).

Those tests want a database with no palace tables and no graph, and skip on any other. The job's other files make
both, in the same database, so the live file must come first there, and a skip in that job must be a failure.
"""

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
    monkeypatch.setenv(live.REQUIRE_ENV, "1")
    with pytest.raises(pytest.fail.Exception, match="graph=True"):
        live.not_scratch(graph=1, tables=[])
    monkeypatch.delenv(live.REQUIRE_ENV)
    with pytest.raises(pytest.skip.Exception, match="graph=True"):
        live.not_scratch(graph=1, tables=[])
