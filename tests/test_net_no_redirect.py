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
# No module is exempt: update_awareness's PyPI check goes through _net too
# (a refused redirect fails that advisory check quietly; it catches OSError).

# The names a no-redirect handler may go by. Each binding of one of them is
# checked: a class defined in the module that subclasses HTTPRedirectHandler
# and raises from its redirect hook, or an import from mempalace's own _net.
HANDLER_NAMES = {"NoRedirectHandler", "_NoRedirectHandler", "_NoRedirect"}
# Names that must only ever mean mempalace's _net or its urlopen.
NET_NAMES = {"_net", "urlopen"} | HANDLER_NAMES
# Clients the package must not use: they follow redirects by default
# (requests, aiohttp, urllib3, httplib2, pycurl) or bypass every handler
# (raw http.client connections). httpx follows none unless configured to, so
# any way of configuring it to is refused.
FORBIDDEN_MODULES = {"requests", "aiohttp", "urllib3", "httplib2", "pycurl"}
FORBIDDEN_ATTRS = {"HTTPConnection", "HTTPSConnection", "OpenerDirector", "install_opener"}
STDLIB_ENTRY_POINTS = {"urlopen", "build_opener"}
HTTPX_CLIENTS = {"Client", "AsyncClient"}


def _symbol(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_own_net(level: int, module: str) -> bool:
    """Whether ``from <level dots><module> import ...`` names mempalace's _net
    (for ``_net`` itself: the package; for its members: the _net module)."""
    return (level >= 1 and module in ("", "_net")) or module in ("mempalace", "mempalace._net")


def _raises_on_redirect(cls: ast.ClassDef) -> bool:
    bases = {_symbol(b) for b in cls.bases}
    if "HTTPRedirectHandler" not in bases:
        return False
    for item in cls.body:
        if isinstance(item, ast.FunctionDef) and (
            item.name == "redirect_request" or item.name.startswith("http_error_30")
        ):
            if any(isinstance(n, ast.Raise) for n in ast.walk(item)):
                return True
    return False


def _not_false(value) -> bool:
    return not (isinstance(value, ast.Constant) and value.value is False)


def _opener_offences(tree, found):
    """build_opener calls; returns the ids of the function nodes it judged."""
    checked = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _symbol(node.func) == "build_opener":
            checked.add(id(node.func))
            ok = False
            for arg in node.args:
                if isinstance(arg, ast.Name) and arg.id in HANDLER_NAMES:
                    ok = True  # its binding is checked by the other rules
                elif isinstance(arg, ast.Attribute) and arg.attr == "NoRedirectHandler":
                    ok = isinstance(arg.value, ast.Name) and arg.value.id == "_net"
            if not ok:
                found.append((node.lineno, "build_opener without a no-redirect handler"))
    return checked


def _import_offences(node, found):
    for alias in node.names:
        bound = alias.asname or alias.name.split(".")[0]
        if alias.name.split(".")[0] in FORBIDDEN_MODULES:
            found.append((node.lineno, f"import {alias.name}"))
        if bound in NET_NAMES and alias.name != "mempalace._net":
            found.append((node.lineno, f"import {alias.name} as {bound}"))


def _import_from_offences(node, found):
    mod = node.module or ""
    if mod.split(".")[0] in FORBIDDEN_MODULES:
        found.append((node.lineno, f"from {mod} import"))
    own_members = mod == "mempalace._net" or (node.level >= 1 and mod == "_net")
    for alias in node.names:
        bound = alias.asname or alias.name
        if mod == "urllib.request" and alias.name in STDLIB_ENTRY_POINTS | FORBIDDEN_ATTRS:
            found.append((node.lineno, f"from urllib.request import {alias.name}"))
        if mod == "http.client" and alias.name in FORBIDDEN_ATTRS:
            found.append((node.lineno, f"from http.client import {alias.name}"))
        if bound == "_net" and not (alias.name == "_net" and _is_own_net(node.level, mod)):
            found.append((node.lineno, f"_net bound to {mod}.{alias.name}"))
        members = NET_NAMES - {"_net"}
        if bound in members and not (alias.name in members and own_members):
            found.append((node.lineno, f"{bound} bound to {mod}.{alias.name}"))


def _assign_offences(node, found):
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        for t in ast.walk(target):
            if isinstance(t, ast.Name) and t.id in NET_NAMES:
                found.append((node.lineno, f"{t.id} rebound by assignment"))
            if isinstance(t, ast.Attribute) and t.attr == "follow_redirects":
                if node.value is None or _not_false(node.value):
                    found.append((node.lineno, "follow_redirects assigned"))


def _attribute_offences(node, checked_openers, found):
    owner = node.value.id if isinstance(node.value, ast.Name) else None
    if node.attr == "urlopen" and owner != "_net":
        found.append((node.lineno, f"reference to {ast.unparse(node)}"))
    elif node.attr == "build_opener" and id(node) not in checked_openers:
        found.append((node.lineno, f"reference to {ast.unparse(node)}"))
    elif node.attr in FORBIDDEN_ATTRS:
        found.append((node.lineno, f"reference to {ast.unparse(node)}"))


def _dict_offences(node, found):
    for key, value in zip(node.keys, node.values):
        if isinstance(key, ast.Constant) and key.value == "follow_redirects" and _not_false(value):
            found.append((node.lineno, "follow_redirects in a mapping"))


def _call_offences(node, found):
    fname = _symbol(node.func)
    named = STDLIB_ENTRY_POINTS | FORBIDDEN_ATTRS | {"follow_redirects"}
    if (
        fname in ("getattr", "setattr")
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value in named
    ):
        found.append((node.lineno, f"{fname}(..., {node.args[1].value!r})"))
    for kw in node.keywords:
        if kw.arg == "follow_redirects" and _not_false(kw.value):
            found.append((node.lineno, "follow_redirects not False"))
        if kw.arg is None and fname in HTTPX_CLIENTS:
            found.append((node.lineno, f"{fname}(**...) hides its redirect setting"))


def _http_offences(path: Path):
    """(line, what) for each way a module could send a request that follows a
    redirect, judged by what names are bound to, never by how they are spelled."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    checked_openers = _opener_offences(tree, found)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            _import_offences(node, found)
        elif isinstance(node, ast.ImportFrom):
            _import_from_offences(node, found)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            _assign_offences(node, found)
        elif isinstance(node, ast.ClassDef) and node.name in HANDLER_NAMES:
            if not _raises_on_redirect(node):
                found.append((node.lineno, f"class {node.name} does not refuse redirects"))
        elif isinstance(node, ast.Attribute):
            _attribute_offences(node, checked_openers, found)
        elif isinstance(node, ast.Dict):
            _dict_offences(node, found)
        if isinstance(node, ast.Call):
            _call_offences(node, found)
    return sorted(set(found))


def test_every_http_call_in_the_package_refuses_redirects():
    offenders = []
    for path in sorted(PACKAGE.rglob("*.py")):
        rel = path.relative_to(PACKAGE).as_posix()
        if rel == "_net.py":
            continue
        offenders += [f"{rel}:{line}: {what}" for line, what in _http_offences(path)]
    assert offenders == [], "a request that can follow a redirect:\n" + "\n".join(offenders)


_HOSTILE = [
    "from urllib.request import urlopen",
    "from urllib.request import urlopen as fetch",
    "urllib.request.urlopen('x')",
    "fetch = request.urlopen",  # xreview r1 on PR 712: an alias by reference
    "f = getattr(urllib.request, 'urlopen')",
    "urllib.request.build_opener(urllib.request.ProxyHandler({}))",
    "build_opener(ProxyHandler({'http': 'http://NoRedirect.proxy:8080'}))",  # r1
    "make = urllib.request.build_opener",
    "import requests",
    "from aiohttp import ClientSession",
    "import urllib3",
    "http.client.HTTPSConnection('h')",
    "from http.client import HTTPConnection",
    "urllib.request.install_opener(o)",
    "httpx.Client(follow_redirects=True)",
    "httpx.get(u, follow_redirects=flag)",
    # xreview r2 on PR 712: names trusted by spelling.
    "from urllib.request import HTTPRedirectHandler as _NoRedirect",
    "from urllib import request as _net",
    "import urllib.request as _net",
    "_net = urllib.request",
    "urlopen = opener.open",
    "class _NoRedirect(urllib.request.HTTPRedirectHandler):\n    pass",
    "class _NoRedirect(HTTPRedirectHandler):\n    def redirect_request(self, *a):\n        return None",
    "client.follow_redirects = True",
    "options = {'follow_redirects': True}",
    "httpx.Client(**options)",
    "setattr(client, 'follow_redirects', True)",
]


@pytest.mark.parametrize("line", _HOSTILE)
def test_the_guard_flags_each_way_round_it(tmp_path, line):
    """Negative controls: each line alone is an offence."""
    probe = tmp_path / "probe.py"
    probe.write_text(line + "\n", encoding="utf-8")
    assert _http_offences(probe), line


def test_the_guard_passes_the_allowed_forms(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import http.client\nimport urllib.request\n"
        "from . import _net\nfrom ._net import NoRedirectHandler as _NoRedirectHandler\n"
        "from ._net import urlopen\nfrom mempalace import _net\n"
        "class _NoRedirect(urllib.request.HTTPRedirectHandler):\n"
        "    def redirect_request(self, req, fp, code, msg, headers, newurl):\n"
        "        raise ValueError(newurl)\n"
        "_net.urlopen(r, timeout=5)\nurlopen(r)\n"
        "urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler)\n"
        "urllib.request.build_opener(_NoRedirect)\nurllib.request.build_opener(_net.NoRedirectHandler)\n"
        "httpx.AsyncClient(timeout=5)\nhttpx.Client(follow_redirects=False)\n"
        "http.client.HTTPException\n",
        encoding="utf-8",
    )
    assert _http_offences(probe) == []


@pytest.mark.parametrize("module", ["slack", "outline"])
def test_the_sources_own_handlers_refuse_a_redirect(redirector, module):
    """The guard trusts these two handlers by name; prove each refuses."""
    import importlib

    handler = importlib.import_module(f"mempalace.sources.{module}")._NoRedirect
    opener = urllib.request.build_opener(handler)
    with pytest.raises(HTTPError):
        opener.open(_request(redirector), timeout=5)
    assert _Sink.seen == []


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
