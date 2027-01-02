"""``search --budget-ms N`` reaches the daemon's /search/hybrid as ``budget_ms`` (#735).

The daemon has taken ``budget_ms`` on /search/hybrid since #284 (50..600000 ms;
past it, or when busy, it answers from BM25 and marks the result degraded). The
CLI had no way to send it. These tests run the REAL CLI, daemon-strict, against a
stand-in daemon on 127.0.0.1 (no network), and assert on what goes on the wire:
the contract's consumer is ``HybridSearchBody`` in palace-daemon, another repo.
"""

import json
import os
import contextlib
import pathlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

import pytest

from mempalace import cli

# The repo whose code is under test, from THIS file's path (tests/ sits in the repo root),
# never from cli.__file__: that would make the check below true of any mempalace on
# sys.path, an installed copy included.
_REPO_ROOT = str(pathlib.Path(__file__).resolve().parents[1])


def _repo_root_of(cli_file: str) -> str:
    """The repo root, after proving ``cli_file`` lies under it (not an installed copy)."""
    resolved = pathlib.Path(cli_file).resolve()
    assert _REPO_ROOT in map(str, resolved.parents), f"{resolved} is not under {_REPO_ROOT}"
    return _REPO_ROOT


_repo_root_of(cli.__file__)

_HIT = {
    "text": "the pgvector advisory lock race",
    "wing": "probe",
    "room": "notes",
    "drawer_id": "drawer_probe_1",
    # A transcript, not a curated document: a first page with nothing curated makes
    # the CLI ask once more, deeper (_deep_fetch_when_nothing_curated), and that
    # second body must carry the budget too.
    "source_file": "/probe/-home-probe/0a1b2c3d.jsonl",
    "similarity": 0.9,
}


class _StandIn(BaseHTTPRequestHandler):
    posts: list = []  # (path, body or GET params)
    fast_hits: list = []

    def _answer(self, payload: dict, code: int = 200):
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"__unparseable__": raw}
        path = self.path.split("?", 1)[0]
        type(self).posts.append((path, body))
        if path == "/search/hybrid":
            self._answer({"results": [dict(_HIT)], "query": body.get("query")})
        else:
            self._answer({"error": f"stand-in has no POST {path}"}, 404)

    def do_GET(self):
        path, _, qs = self.path.partition("?")
        if path == "/search/fast":  # the CLI's BM25 route is a GET with q/limit/wing
            params = {k: v[-1] for k, v in parse_qs(qs).items()}
            type(self).posts.append((path, params))
            self._answer({"results": list(type(self).fast_hits), "query": params.get("q")})
        else:
            type(self).posts.append((path, {k: v[-1] for k, v in parse_qs(qs).items()}))
            self._answer({"ok": True})

    def log_message(self, *a):
        pass


@contextlib.contextmanager
def _serve():
    _StandIn.posts = []
    _StandIn.fast_hits = []
    srv = HTTPServer(("127.0.0.1", 0), _StandIn)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv, _StandIn
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def daemon():
    with _serve() as pair:
        yield pair


def _search(srv, tmp_path, argv):
    home = tmp_path / "home"
    (home / ".mempalace").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(home),
            "PALACE_DAEMON_URL": "http://127.0.0.1:%d" % srv.server_address[1],
            "PALACE_API_KEY": "x",
            "PALACE_DAEMON_STRICT": "1",
            "MEMPALACE_AGENT_NAME": "probe",
        }
    )
    root = _REPO_ROOT
    return subprocess.run(
        [sys.executable, "-m", "mempalace.cli", "search", "advisory lock", "--format", "json"]
        + argv,
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _hybrid_bodies(standin):
    return [body for path, body in standin.posts if path == "/search/hybrid"]


def test_hybrid_mode_sends_the_budget(daemon, tmp_path):
    srv, standin = daemon
    proc = _search(srv, tmp_path, ["--mode", "hybrid", "--budget-ms", "1500"])
    assert proc.returncode == 0, proc.stderr
    bodies = _hybrid_bodies(standin)
    # The first page and the deeper re-fetch for a curated document: both carry it.
    assert len(bodies) == 2, standin.posts
    assert bodies[1]["limit"] > bodies[0]["limit"]
    assert [b.get("budget_ms") for b in bodies] == [1500, 1500]


def test_no_flag_sends_no_budget(daemon, tmp_path):
    srv, standin = daemon
    proc = _search(srv, tmp_path, ["--mode", "hybrid"])
    assert proc.returncode == 0, proc.stderr
    bodies = _hybrid_bodies(standin)
    assert bodies, standin.posts
    assert all("budget_ms" not in b for b in bodies)


def test_auto_modes_hybrid_fallback_sends_the_budget(daemon, tmp_path):
    srv, standin = daemon
    standin.fast_hits = []  # BM25 comes back short, so auto falls back to hybrid
    proc = _search(srv, tmp_path, ["--mode", "auto", "--budget-ms", "800"])
    assert proc.returncode == 0, proc.stderr
    paths = [path for path, _ in standin.posts]
    assert "/search/fast" in paths and "/search/hybrid" in paths, paths
    assert [b.get("budget_ms") for b in _hybrid_bodies(standin)] == [800] * len(
        _hybrid_bodies(standin)
    )
    # The fast route does not take a budget; nothing is sent there.
    assert all("budget_ms" not in b for path, b in standin.posts if path == "/search/fast")


@pytest.mark.parametrize("value", ["0", "49", "600001", "-5", "1.5", "soon"])
def test_a_budget_the_daemon_would_refuse_exits_2_before_any_request(daemon, tmp_path, value):
    srv, standin = daemon
    proc = _search(srv, tmp_path, ["--mode", "hybrid", "--budget-ms", value])
    assert proc.returncode == 2, (proc.returncode, proc.stderr)
    # argparse's own refusal of the VALUE, not "unrecognized arguments" for a missing flag.
    assert "argument --budget-ms:" in proc.stderr, proc.stderr
    assert standin.posts == []


@pytest.mark.parametrize("value", ["50", "600000"])
def test_the_range_ends_are_sent(daemon, tmp_path, value):
    srv, standin = daemon
    proc = _search(srv, tmp_path, ["--mode", "hybrid", "--budget-ms", value])
    assert proc.returncode == 0, proc.stderr
    assert {b.get("budget_ms") for b in _hybrid_bodies(standin)} == {int(value)}


def test_the_help_documents_it():
    root = _REPO_ROOT
    proc = subprocess.run(
        [sys.executable, "-m", "mempalace.cli", "search", "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    flat = " ".join(proc.stdout.split())
    assert "--budget-ms N" in flat
    assert "budget_ms" in flat and "50..600000" in flat and "degraded" in flat


def test_the_help_says_the_budget_is_per_hybrid_request_not_a_cli_deadline():
    proc = subprocess.run(
        [sys.executable, "-m", "mempalace.cli", "search", "--help"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    flat = " ".join(proc.stdout.split())
    assert "per hybrid request" in flat
    assert "not a deadline for the whole command" in flat
    # auto spends time on the fast route first; the deeper re-fetch gets its own budget.
    assert "deeper re-fetch" in flat and "its own" in flat


def test_the_stand_in_records_every_get_not_only_the_fast_route(daemon):
    import urllib.request

    srv, standin = daemon
    urllib.request.urlopen("http://127.0.0.1:%d/stray" % srv.server_address[1]).read()
    assert [path for path, _ in standin.posts] == ["/stray"]


def test_the_stand_in_closes_its_socket():
    with _serve() as (srv, _standin):
        assert srv.socket.fileno() != -1
    assert srv.socket.fileno() == -1


def test_the_repo_root_check_refuses_an_installed_copy(tmp_path, monkeypatch):
    stub = tmp_path / "site-packages" / "mempalace" / "cli" / "__init__.py"
    stub.parent.mkdir(parents=True)
    stub.write_text("")
    # A synthetic checkout beside the stub: with --basetemp inside the repo, tmp_path is under the real
    # _REPO_ROOT, and the check rightly accepts the stub there (CodeRabbit on #859).
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    with monkeypatch.context() as m:
        m.setattr(sys.modules[__name__], "_REPO_ROOT", str(checkout))
        with pytest.raises(AssertionError, match="not under"):
            _repo_root_of(str(stub))
    # and the real one passes, against the real root
    assert _repo_root_of(cli.__file__) == _REPO_ROOT
