"""lint-docs' lychee job rechecks only the URLs its first run failed, once, and fails unless each answers (#547).

A third-party 5xx or timeout on a link nobody touched turned unrelated PRs and main red (8 of 33 main runs from 11-17
to 12-11, 6 of them transient). The tests drive the REAL scripts/lychee-recheck.sh over reports built here in the
shape lychee 0.24.2 writes with --format json --verbose (lychee-bin/src/formatters/stats/json.rs: error_map,
timeout_map and success_map keyed by input, each a list of {url, status, span, duration}); no network. They also pin
the workflow's steps and triggers so the recheck cannot be dropped silently.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "lychee-recheck.sh"
WORKFLOW = REPO / ".github" / "workflows" / "lint-docs.yml"


def _body(url, code=None, text="Rejected status code"):
    status = (
        {"text": text, "code": code}
        if code is not None
        else {"text": "Timeout", "details": "Request timed out"}
    )
    return {
        "url": url,
        "status": status,
        "span": {"line": 1, "column": 1},
        "duration": {"secs": 1, "nanos": 0},
    }


def _report(error=None, timeout=None, success=None, **extra):
    rep = {
        "total": 0,
        "unique": 0,
        "successful": 0,
        "unknown": 0,
        "unsupported": 0,
        "timeouts": 0,
        "redirects": 0,
        "remaps": 0,
        "excludes": 0,
        "errors": 0,
        "cached": 0,
        "success_map": success or {},
        "error_map": error or {},
        "timeout_map": timeout or {},
        "suggestion_map": {},
        "redirect_map": {},
        "excluded_map": {},
    }
    rep.update(extra)
    return rep


def _write(path: Path, content) -> None:
    if content is None:
        return
    path.write_text(content if isinstance(content, str) else json.dumps(content))


def _list(tmp_path: Path, code: str, report):
    rep = tmp_path / "out.json"
    _write(rep, report)
    out = tmp_path / "recheck.txt"
    out.write_text("stale line from an earlier run\n")
    gh_out = tmp_path / "gh_output"
    gh_out.write_text("")
    proc = subprocess.run(
        ["bash", str(SCRIPT), "list", code, str(rep), str(out), "0"],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "GITHUB_OUTPUT": str(gh_out)},
    )
    return proc, out.read_text().splitlines()


def _skips(tmp_path: Path) -> bool:
    """Whether list told the workflow to skip the recheck (the only skip: an explicit recheck=no)."""
    return "recheck=no" in (tmp_path / "gh_output").read_text().splitlines()


def _verify(tmp_path: Path, code: str, listed, report):
    lst = tmp_path / "recheck.txt"
    lst.write_text("".join(u + "\n" for u in listed))
    rep = tmp_path / "recheck.json"
    _write(rep, report)
    return subprocess.run(
        ["bash", str(SCRIPT), "verify", code, str(lst), str(rep)],
        capture_output=True,
        text=True,
        timeout=30,
    )


# ── list ──────────────────────────────────────────────────────────────


def test_failed_and_timed_out_urls_listed_once_each(tmp_path):
    report = _report(
        error={
            "README.md": [
                _body("https://a.example.test/x", 500),
                _body("https://b.example.test/y", 404),
            ],
            "docs/z.md": [_body("https://a.example.test/x", 500)],
        },
        timeout={"docs/z.md": [_body("https://c.example.test/slow")]},
    )
    proc, lines = _list(tmp_path, "2", report)
    assert proc.returncode == 0, proc.stderr
    assert lines == [
        "https://a.example.test/x",
        "https://b.example.test/y",
        "https://c.example.test/slow",
    ]
    assert not _skips(tmp_path)


def test_timeouts_alone_are_rechecked(tmp_path):
    proc, lines = _list(
        tmp_path, "2", _report(timeout={"README.md": [_body("https://slow.example.test/")]})
    )
    assert proc.returncode == 0, proc.stderr
    assert lines == ["https://slow.example.test/"]


def test_older_fail_map_key_is_read(tmp_path):
    rep = {"fail_map": {"README.md": [_body("https://c.example.test/", 502)]}}
    proc, lines = _list(tmp_path, "2", rep)
    assert proc.returncode == 0, proc.stderr
    assert lines == ["https://c.example.test/"]


def test_first_run_passed_means_nothing_to_recheck(tmp_path):
    proc, lines = _list(tmp_path, "0", None)
    assert proc.returncode == 0, proc.stderr
    assert lines == []
    assert _skips(tmp_path)


@pytest.mark.parametrize("code", ["1", "3", "", "02"])
def test_a_lychee_error_that_is_not_a_link_failure_fails(tmp_path, code):
    proc, lines = _list(
        tmp_path, code, _report(error={"README.md": [_body("https://d.example.test/", 500)]})
    )
    assert proc.returncode != 0
    assert lines == []
    assert not _skips(tmp_path)


def test_a_failed_local_link_fails_without_a_recheck(tmp_path):
    report = _report(
        error={
            "README.md": [
                _body("https://e.example.test/", 503),
                _body("file:///repo/docs/gone.md#part", None, "Cannot find file"),
            ]
        }
    )
    proc, lines = _list(tmp_path, "2", report)
    assert proc.returncode != 0
    assert lines == []
    assert "file:///repo/docs/gone.md#part" in proc.stderr


@pytest.mark.parametrize(
    "report",
    [
        None,
        "not json",
        {"total": 3},
        {"error_map": []},
        _report(),
        _report(error={"README.md": []}),
        _report(error={"README.md": [{}]}),
        _report(error={"README.md": [{"url": None}]}),
        _report(error={"README.md": [{"url": ""}]}),
        _report(error={"README.md": [{"url": 7}]}),
        _report(error={"README.md": [_body("https://h2.example.test/", 500), {"url": None}]}),
        _report(
            error={"README.md": [{"url": "https://f.example.test/a\nhttps://g.example.test/"}]}
        ),
        _report(
            error={"README.md": [_body("https://h.example.test/", 500), "https://i.example.test/"]}
        ),
        _report(error={"README.md": {"url": "https://j.example.test/"}}),
        _report(error={"README.md": {"a": _body("https://j2.example.test/", 500)}}),
        {"timeout_map": {"README.md": [_body("https://j3.example.test/")]}},
        _report(error={"README.md": [_body("https://k.example.test/", 500)]}, timeout_map=[]),
    ],
    ids=[
        "missing",
        "garbage",
        "no-map",
        "map-not-object",
        "empty-map",
        "empty-list",
        "entry-no-url",
        "url-null",
        "url-empty",
        "url-number",
        "valid-then-null",
        "url-multiline",
        "entry-not-object",
        "value-not-list",
        "value-object-of-entries",
        "timeouts-without-error-map",
        "timeout-map-not-object",
    ],
)
def test_link_failures_without_a_usable_list_fail_closed(tmp_path, report):
    proc, lines = _list(tmp_path, "2", report)
    assert proc.returncode != 0, proc.stdout
    assert lines == []
    assert not _skips(tmp_path)


# ── verify ────────────────────────────────────────────────────────────

LISTED = ["https://a.example.test/x", "https://b.example.test/y"]


def test_verify_passes_when_every_listed_url_answered(tmp_path):
    ok = _report(success={"recheck.txt": [_body(u, 200) for u in LISTED]})
    proc = _verify(tmp_path, "0", LISTED, ok)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "code,report",
    [
        (
            "2",
            _report(
                error={"recheck.txt": [_body(LISTED[0], 404)]},
                success={"recheck.txt": [_body(LISTED[1], 200)]},
            ),
        ),
        ("0", _report(success={"recheck.txt": [_body(LISTED[1], 200)]})),
        ("0", _report()),
        (
            "0",
            _report(success={"recheck.txt": [_body(LISTED[0] + "/", 200), _body(LISTED[1], 200)]}),
        ),
        (
            "0",
            _report(
                success={
                    "recheck.txt": [_body("https://a.example.test/", 200), _body(LISTED[1], 200)]
                }
            ),
        ),
        ("", _report(success={"recheck.txt": [_body(u, 200) for u in LISTED]})),
        ("0", None),
        ("0", "not json"),
        ("0", _report(success={"recheck.txt": [_body(u, 200) for u in LISTED] + [{"url": None}]})),
    ],
    ids=[
        "still-failing",
        "one-not-checked",
        "none-checked",
        "different-url",
        "success-is-a-prefix",
        "no-exit-code",
        "no-report",
        "garbage",
        "bad-success-entry",
    ],
)
def test_verify_fails_unless_every_listed_url_answered(tmp_path, code, report):
    proc = _verify(tmp_path, code, LISTED, report)
    assert proc.returncode != 0, proc.stdout


def _grep_shim(tmp_path: Path, failing_flag: str) -> dict:
    """A PATH with a grep that exits 2 (an operational error, no output) when called with failing_flag."""
    real = subprocess.run(
        ["bash", "-c", "command -v grep"], capture_output=True, text=True, check=True
    ).stdout.strip()
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "grep"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        f'for a in "$@"; do [ "$a" = "{failing_flag}" ] && exit 2; done\n'
        f'exec {real} "$@"\n'
    )
    shim.chmod(0o755)
    return {**os.environ, "PATH": f"{shim_dir}:{os.environ['PATH']}"}


def test_verify_fails_when_the_comparison_itself_fails(tmp_path):
    env = _grep_shim(tmp_path, "-vxF")
    lst = tmp_path / "recheck.txt"
    lst.write_text("".join(u + "\n" for u in LISTED))
    rep = tmp_path / "recheck.json"
    _write(rep, _report(success={"recheck.txt": [_body(LISTED[1], 200)]}))
    proc = subprocess.run(
        ["bash", str(SCRIPT), "verify", "0", str(lst), str(rep)],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert proc.returncode != 0, proc.stdout


def test_list_fails_when_the_scheme_check_itself_fails(tmp_path):
    env = _grep_shim(tmp_path, "-cvE")
    rep = tmp_path / "out.json"
    _write(
        rep,
        _report(
            error={"README.md": [_body("file:///repo/docs/gone.md", None, "Cannot find file")]}
        ),
    )
    out = tmp_path / "recheck.txt"
    proc = subprocess.run(
        ["bash", str(SCRIPT), "list", "2", str(rep), str(out), "0"],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert proc.returncode != 0, proc.stdout
    assert out.read_text() == ""


def test_verify_fails_on_an_empty_list(tmp_path):
    proc = _verify(tmp_path, "0", [], _report(success={"recheck.txt": [_body(LISTED[0], 200)]}))
    assert proc.returncode != 0


# ── workflow ──────────────────────────────────────────────────────────


def test_workflow_runs_first_pass_soft_then_rechecks_and_verifies():
    text = WORKFLOW.read_text()
    job = text.split("\n  lychee:\n", 1)[1].split("\n  # ── Prose linting", 1)[0]
    first, rest = job.split("- name: List the failed URLs and wait", 1)
    listing, rest = rest.split("- name: Recheck the failed URLs once", 1)
    recheck, verify = rest.split("- name: Fail unless every rechecked URL answered", 1)
    assert "id: lychee" in first and "fail: false" in first and "fail: true" not in first
    assert "output: lychee/out.json" in first and "format: json" in first
    assert "steps.lychee.outputs.exit_code" in listing
    assert "scripts/lychee-recheck.sh list" in listing and "lychee/recheck.txt" in listing
    # The only skip signal is the helper's explicit recheck=no; the step itself publishes nothing (#719 r3: a
    # `count=$(grep -c ... || true)` there published 0 on a grep error and skipped the recheck).
    assert "GITHUB_OUTPUT" not in listing and "grep" not in listing
    assert "if: steps.failed.outputs.recheck != 'no'" in recheck
    assert "id: recheck" in recheck and "lychee/recheck.txt" in recheck and "--verbose" in recheck
    assert "output: lychee/recheck.json" in recheck and "format: json" in recheck
    assert "--config lychee.toml" in recheck
    assert "if: steps.failed.outputs.recheck != 'no'" in verify
    assert "steps.recheck.outputs.exit_code" in verify
    assert "scripts/lychee-recheck.sh verify" in verify and "lychee/recheck.json" in verify


def test_workflow_runs_when_the_helper_changes():
    text = WORKFLOW.read_text()
    on = text.split("\non:\n", 1)[1].split("\nconcurrency:", 1)[0]
    push, pr = on.split("  pull_request:", 1)
    assert "'scripts/lychee-recheck.sh'" in push
    assert "'scripts/lychee-recheck.sh'" in pr
