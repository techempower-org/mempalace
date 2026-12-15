"""Credentialed requests never follow a redirect.

The stdlib redirect handler copies ``Authorization`` (and every other
non-content header) onto the redirected request, whatever host ``Location``
names. ``mempalace._net.urlopen`` refuses the redirect instead, so a peer, an
LLM endpoint or a Qdrant server that answers 3xx cannot collect the
credential meant for it.
"""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError

import pytest

from mempalace import _net, transport


class _Sink(BaseHTTPRequestHandler):
    """Where the redirect points: records every request it receives."""

    seen: list = []

    def do_GET(self):
        self.seen.append(dict(self.headers))
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *_args):
        pass


class _Redirector(BaseHTTPRequestHandler):
    target = ""
    code = 302

    def do_GET(self):
        self.send_response(self.code)
        self.send_header("Location", self.target + "/landed")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *_args):
        pass


def _serve(handler):
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


@pytest.fixture
def sink():
    _Sink.seen = []
    server, url = _serve(_Sink)
    yield url
    server.shutdown()
    server.server_close()


@pytest.fixture
def redirector(sink):
    _Redirector.target = sink
    _Redirector.code = 302
    server, url = _serve(_Redirector)
    yield url
    server.shutdown()
    server.server_close()


def _request(url, **headers):
    return urllib.request.Request(url, headers={"Authorization": "Bearer s3cret", **headers})


def test_stdlib_urlopen_forwards_the_credential(redirector):
    """The hazard this module exists for: the control case."""
    with urllib.request.urlopen(_request(redirector), timeout=5) as response:
        assert response.status == 200
    assert _Sink.seen and _Sink.seen[0].get("Authorization") == "Bearer s3cret"


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_net_urlopen_refuses_every_redirect(redirector, code):
    _Redirector.code = code
    with pytest.raises(HTTPError) as caught:
        _net.urlopen(_request(redirector), timeout=5)
    assert caught.value.code == code
    assert "not followed" in str(caught.value.reason)
    assert "/landed" in str(caught.value.reason)
    assert _Sink.seen == []


def test_net_urlopen_refuses_a_redirected_post(redirector):
    with pytest.raises(HTTPError):
        _net.urlopen(_request(redirector), data=b'{"k": 1}', timeout=5)
    assert _Sink.seen == []


def test_net_urlopen_serves_a_direct_reply(sink):
    with _net.urlopen(_request(sink), timeout=5) as response:
        assert json.loads(response.read()) == {"ok": True}
    assert _Sink.seen[0].get("Authorization") == "Bearer s3cret"


def test_peer_transport_reports_the_redirect_and_keeps_the_token(redirector):
    with pytest.raises(transport.TransportError, match="not followed"):
        transport.http_request(redirector, "peer-token", "/sync/version_vector")
    assert _Sink.seen == []


# --- Fork: every credentialed call site, not only upstream's four ------------
#
# The fork sends credentials from many more places than upstream (the palace
# API key from the CLI, the hooks, auto-query and dream; the hub bearer through
# server_registry; LLM and embedding keys). A read of every site on 2026-12-14
# found 22 that followed redirects. They all go through ``_net`` now, and the
# guard below keeps a new one from bypassing it.

import ast  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402

PACKAGE = Path(__file__).resolve().parents[1] / "mempalace"
# Sites that carry no credential and may follow a redirect: the PyPI version
# check (a fixed public HTTPS origin).
REDIRECT_OK = {"update_awareness.py"}


def _stdlib_http_calls(path: Path):
    """(line, what) for each stdlib urlopen import or call and each opener
    built without a no-redirect handler."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "urllib.request":
            for alias in node.names:
                if alias.name in ("urlopen", "build_opener"):
                    found.append((node.lineno, f"from urllib.request import {alias.name}"))
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            owner = (
                func.value.id
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                else ""
            )
            # A bare urlopen() is whatever the module imported; a stdlib import
            # is flagged above, so only attribute calls are judged here.
            if name == "urlopen" and isinstance(func, ast.Attribute) and owner != "_net":
                found.append((node.lineno, ast.unparse(func)))
            if name == "build_opener":
                args = " ".join(ast.unparse(a) for a in node.args)
                if "NoRedirect" not in args:
                    found.append((node.lineno, f"build_opener({args})"))
    return found


def test_every_http_call_in_the_package_refuses_redirects():
    offenders = []
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(PACKAGE).as_posix()
        if rel in REDIRECT_OK or rel == "_net.py":
            continue
        offenders += [f"{rel}:{line}: {what}" for line, what in _stdlib_http_calls(path)]
    assert offenders == [], "a request that can follow a redirect:\n" + "\n".join(offenders)


def test_the_guard_sees_a_stdlib_call(tmp_path):
    """Positive control for the guard above."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import urllib.request\nfrom urllib.request import urlopen\n"
        "urllib.request.urlopen('x')\nurllib.request.build_opener(urllib.request.ProxyHandler({}))\n",
        encoding="utf-8",
    )
    assert [line for line, _ in _stdlib_http_calls(probe)] == [2, 3, 4]


def test_auto_wake_refuses_a_redirect(redirector):
    """urlopen_with_wake carries the palace API key for seven CLI calls."""
    from mempalace import auto_wake

    req = urllib.request.Request(redirector, headers={"x-api-key": "k3y"})
    with pytest.raises(HTTPError) as caught:
        auto_wake.urlopen_with_wake(req, timeout=5)
    assert caught.value.code == 302
    assert _Sink.seen == []


def test_server_tokens_refuse_a_redirect(redirector, monkeypatch):
    """Every hub call goes through urlopen_with_server_tokens."""
    from mempalace import server_registry

    monkeypatch.setattr(server_registry, "load_server_tokens", lambda _p: ("hub-token",))
    with pytest.raises(HTTPError):
        server_registry.urlopen_with_server_tokens("/nowhere", redirector, data=b"{}", timeout=5)
    assert _Sink.seen == []


def test_daemon_client_refuses_a_redirect(redirector, tmp_path, monkeypatch):
    from mempalace import daemon

    monkeypatch.setenv(daemon.STATE_ROOT_ENV, str(tmp_path / "state"))
    palace = tmp_path / "palace"
    palace.mkdir()
    daemon.ensure_token(str(palace))
    port = int(redirector.rsplit(":", 1)[1])
    daemon.state_dir(str(palace)).mkdir(parents=True, exist_ok=True)
    (daemon.state_dir(str(palace)) / "endpoint.json").write_text(
        json.dumps({"host": "127.0.0.1", "port": port, "pid": os.getpid()}) + "\n",
        encoding="utf-8",
    )
    client = daemon.DaemonClient(str(palace))
    req = urllib.request.Request(redirector, headers={"Authorization": f"Bearer {client.token}"})
    with pytest.raises(HTTPError):
        client._opener.open(req, timeout=5)
    assert _Sink.seen == []
