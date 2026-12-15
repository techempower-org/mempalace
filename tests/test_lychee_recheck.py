"""lint-docs' lychee job rechecks only the URLs its first run failed, once, and fails only if they fail again (#547).

A third-party 5xx or timeout on a link nobody touched turned unrelated PRs and main red (8 of 33 main runs from 11-17
to 12-11, 6 of them transient). The tests drive the REAL scripts/lychee-recheck.sh over fabricated lychee JSON
reports (built here, no network), and pin the workflow's three steps so the recheck cannot be dropped silently.
"""

import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "lychee-recheck.sh"
WORKFLOW = REPO / ".github" / "workflows" / "lint-docs.yml"


def _run(tmp_path: Path, code: str, report) -> tuple[subprocess.CompletedProcess, list[str]]:
    rep = tmp_path / "out.json"
    if report is not None:
        rep.write_text(report if isinstance(report, str) else json.dumps(report))
    out = tmp_path / "recheck.txt"
    out.write_text("stale line from an earlier run\n")
    proc = subprocess.run(
        ["bash", str(SCRIPT), code, str(rep), str(out), "0"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    lines = out.read_text().splitlines() if out.exists() else []
    return proc, lines


def _entry(url: str, code: int) -> dict:
    return {"url": url, "status": {"text": f"Rejected status code: {code}", "code": code}}


def test_failed_urls_listed_once_each(tmp_path):
    report = {
        "error_map": {
            "README.md": [_entry("https://a.example.test/x", 500), _entry("https://b.example.test/y", 404)],
            "docs/z.md": [_entry("https://a.example.test/x", 500)],
        }
    }
    proc, lines = _run(tmp_path, "2", report)
    assert proc.returncode == 0, proc.stderr
    assert lines == ["https://a.example.test/x", "https://b.example.test/y"]


def test_older_fail_map_key_is_read(tmp_path):
    proc, lines = _run(tmp_path, "2", {"fail_map": {"README.md": [_entry("https://c.example.test/", 502)]}})
    assert proc.returncode == 0, proc.stderr
    assert lines == ["https://c.example.test/"]


def test_first_run_passed_means_nothing_to_recheck(tmp_path):
    proc, lines = _run(tmp_path, "0", None)
    assert proc.returncode == 0, proc.stderr
    assert lines == []


@pytest.mark.parametrize("code", ["1", "3", ""])
def test_a_lychee_error_that_is_not_a_link_failure_fails(tmp_path, code):
    proc, lines = _run(tmp_path, code, {"error_map": {"README.md": [_entry("https://d.example.test/", 500)]}})
    assert proc.returncode != 0
    assert lines == []


@pytest.mark.parametrize(
    "report",
    [None, "not json", {"error_map": {}}, {"error_map": {"README.md": []}}, {"total": 3}, {"error_map": []}],
    ids=["missing", "garbage", "empty-map", "empty-list", "no-map", "map-not-object"],
)
def test_link_failures_without_a_readable_list_fail_closed(tmp_path, report):
    proc, lines = _run(tmp_path, "2", report)
    assert proc.returncode != 0
    assert lines == []


def test_workflow_runs_first_pass_soft_then_rechecks_hard():
    text = WORKFLOW.read_text()
    job = text.split("\n  lychee:\n", 1)[1].split("\n  # ── Prose linting", 1)[0]
    first, rest = job.split("- name: List the failed URLs and wait", 1)
    listing, recheck = rest.split("- name: Recheck the failed URLs once", 1)
    assert "id: lychee" in first and "fail: false" in first and "fail: true" not in first
    assert "output: lychee/out.json" in first and "format: json" in first
    assert "steps.lychee.outputs.exit_code" in listing
    assert "scripts/lychee-recheck.sh" in listing and "lychee/recheck.txt" in listing
    assert "if: steps.failed.outputs.count != '0'" in recheck
    assert "lychee/recheck.txt" in recheck and "fail: true" in recheck
    assert "--config lychee.toml" in recheck
