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
# found 22 that followed redirects. They all go through ``_net`` now.
#
# SCOPE OF THE GUARD BELOW (Sen 2026-12-14 18:33, after xreview rounds 1 to 7
# on PR 712). It is a tripwire for ordinary edits, not an adversarial boundary:
# a static test cannot catch every way to write code around it. The boundary
# is the runtime: ``_net``'s opener refuses every redirect status, and
# ``_net.build_opener`` takes no handler objects (only proxies=/context= settings,
# from which it builds fresh handlers), which the tests above and below exercise against a real
# redirector. The guard flags the plausible ways round that the reviews found:
# stdlib entry points and aliases, other openers and handlers, rebinding
# ``_net`` or ``urlopen``, httpx redirect settings, star imports, and reading
# Location by hand. Known and accepted outside its scope: deliberate
# re-implementations through other APIs, for example sending httpx's
# ``response.next_request`` (round 7), and anything built with exec,
# importlib or string-built names. New credentialed code belongs in ``_net``
# or goes through it; review catches what this does not.

import ast  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402

PACKAGE = Path(__file__).resolve().parents[1] / "mempalace"
# The rules are structural, so a reader can check them (xreview round 3 on
# PR 712: inferring safety from handler names or a nested raise was evadable):
#   1. Redirect machinery lives in _net.py alone. Elsewhere no reference to
#      build_opener (except _net.build_opener), HTTPRedirectHandler,
#      OpenerDirector, install_opener or a raw http.client connection, and
#      no stdlib urlopen.
#   2. `_net` and `urlopen` are only ever bound by importing mempalace's _net:
#      any other binding, in any scope (an assignment, a parameter, a loop or
#      `with` target), is an offence.
#   3. httpx follows no redirect unless told to, so the token
#      `follow_redirects` may appear only as `follow_redirects=False`.
#   4. No client that follows redirects by default is imported at all.
# No module is exempt but _net.py itself.

NET_NAMES = {"_net", "urlopen"}
REDIRECT_MACHINERY = {
    "HTTPRedirectHandler",
    "OpenerDirector",
    "install_opener",
    "HTTPConnection",
    "HTTPSConnection",
}
FORBIDDEN_MODULES = {"requests", "aiohttp", "urllib3", "httplib2", "pycurl"}
NAMED_BY_STRING = REDIRECT_MACHINERY | {"urlopen", "build_opener"}


def _own_net_import(node: ast.ImportFrom, alias: ast.alias) -> bool:
    """`from . import _net`, `from mempalace import _net`, `from ._net import urlopen`."""
    mod = node.module or ""
    if alias.name == "_net" and (alias.asname in (None, "_net")):
        return (node.level >= 1 and mod == "") or (node.level == 0 and mod == "mempalace")
    if alias.name == "urlopen" and alias.asname in (None, "urlopen"):
        return (node.level >= 1 and mod == "_net") or (node.level == 0 and mod == "mempalace._net")
    return False


def _import_offences(node, found):
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.split(".")[0] in FORBIDDEN_MODULES:
                found.append((node.lineno, f"import {alias.name}"))
            if (alias.asname or alias.name.split(".")[0]) in NET_NAMES:
                found.append((node.lineno, f"import {alias.name} binds {alias.asname}"))
        return
    mod = node.module or ""
    if mod.split(".")[0] in FORBIDDEN_MODULES:
        found.append((node.lineno, f"from {mod} import"))
    for alias in node.names:
        if alias.name == "*":
            # A star import binds names this guard cannot see (xreview r4 on
            # PR 712: `from urllib.request import *` then a bare urlopen()).
            found.append((node.lineno, f"from {mod} import *"))
        if alias.name in NAMED_BY_STRING and not _own_net_import(node, alias):
            found.append((node.lineno, f"from {mod} import {alias.name}"))
        if (alias.asname or alias.name) in NET_NAMES and not _own_net_import(node, alias):
            found.append((node.lineno, f"{alias.asname or alias.name} bound to {mod}.{alias.name}"))


def _reference_offences(node, found):
    if isinstance(node, ast.Name):
        if node.id in REDIRECT_MACHINERY or node.id == "build_opener":
            found.append((node.lineno, f"reference to {node.id}"))
        if node.id in NET_NAMES and isinstance(node.ctx, (ast.Store, ast.Del)):
            found.append((node.lineno, f"{node.id} rebound"))
        if node.id == "follow_redirects":
            # A field or variable of that name feeds **kwargs (xreview r4 on
            # PR 712: a dataclass field passed through asdict()).
            found.append((node.lineno, "the name follow_redirects"))
    elif isinstance(node, ast.Attribute):
        owner = node.value.id if isinstance(node.value, ast.Name) else None
        if node.attr in REDIRECT_MACHINERY:
            found.append((node.lineno, f"reference to {ast.unparse(node)}"))
        elif node.attr in ("urlopen", "build_opener") and owner != "_net":
            found.append((node.lineno, f"reference to {ast.unparse(node)}"))
        elif node.attr == "follow_redirects":
            found.append((node.lineno, f"{ast.unparse(node)}"))
    elif isinstance(node, ast.arg) and node.arg in NET_NAMES | {"follow_redirects"}:
        found.append((node.lineno, f"parameter named {node.arg}"))


def _call_offences(node, found):
    fname = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
    if (
        fname in ("getattr", "setattr", "hasattr")
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value in NAMED_BY_STRING
    ):
        found.append((node.lineno, f"{fname}(..., {node.args[1].value!r})"))
    for kw in node.keywords:
        if kw.arg == "follow_redirects" and not (
            isinstance(kw.value, ast.Constant) and kw.value.value is False
        ):
            found.append((node.lineno, "follow_redirects not False"))


def _http_offences(path: Path):
    """(line, what) for each breach of the four rules above."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            _import_offences(node, found)
        elif isinstance(node, ast.Call):
            _call_offences(node, found)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "follow_redirects" in node.value:
                found.append((node.lineno, "the string 'follow_redirects'"))
        _reference_offences(node, found)
        _handler_offences(node, found)
        _location_offences(node, found)
        if isinstance(node, ast.ExceptHandler) and node.name in NET_NAMES:
            found.append((node.lineno, f"except ... as {node.name}"))
    return sorted(set(found))


# urllib's own handler and processor classes (http.server's request handlers
# are not among them). Outside _net.py nothing may subclass one, define a
# redirect or error hook, or reorder or add handlers: any handler could answer
# a 3xx before _net's (xreview round 5 on PR 712). _net.build_opener also
# takes no handler objects at all, only proxies=/context= settings (round 8).
URLLIB_HANDLER_BASES = {
    name for name in dir(urllib.request) if name.endswith(("Handler", "Processor"))
}
HANDLER_HOOKS = ("http_error_", "https_error_", "redirect_request")


# Following a redirect by hand means reading where it points: a Location or
# URI header taken from a response or an HTTPError (xreview round 6 on PR 712:
# catch the 3xx, then re-send to exc.headers["Location"]). Nothing outside
# _net.py may read either; the server side writing Location is not a read.
HEADER_HOLDERS = {"headers", "hdrs", "msg", "info"}
REDIRECT_HEADERS = {"location", "uri"}


def _is_header_holder(expr) -> bool:
    if isinstance(expr, ast.Attribute):
        return expr.attr in HEADER_HOLDERS
    if isinstance(expr, ast.Name):
        return expr.id in HEADER_HOLDERS
    if isinstance(expr, ast.Call):  # resp.info()["Location"]
        return _is_header_holder(expr.func)
    return False


def _names_redirect_header(expr) -> bool:
    return (
        isinstance(expr, ast.Constant)
        and isinstance(expr.value, str)
        and expr.value.lower() in REDIRECT_HEADERS
    )


def _location_offences(node, found):
    if isinstance(node, ast.Subscript) and _is_header_holder(node.value):
        if _names_redirect_header(node.slice):
            found.append((node.lineno, f"reads {ast.unparse(node)}"))
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
        reader = node.func.attr
        if not _names_redirect_header(node.args[0]):
            return
        if reader == "getheader" or (
            reader in ("get", "get_all") and _is_header_holder(node.func.value)
        ):
            found.append((node.lineno, f"reads {ast.unparse(node.func)}({node.args[0].value!r})"))


def _handler_offences(node, found):
    if isinstance(node, ast.ClassDef):
        for base in node.bases:
            name = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
            if name in URLLIB_HANDLER_BASES:
                found.append((node.lineno, f"class {node.name} subclasses urllib's {name}"))
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if node.name.startswith(HANDLER_HOOKS):
            found.append((node.lineno, f"def {node.name}"))
    elif isinstance(node, ast.Attribute) and node.attr in ("handler_order", "add_handler"):
        found.append((node.lineno, f"{ast.unparse(node)}"))
    elif (
        isinstance(node, ast.Name)
        and node.id in ("handler_order",)
        and isinstance(node.ctx, ast.Store)
    ):
        found.append((node.lineno, "handler_order set"))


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
    "fetch = request.urlopen",  # r1: an alias by reference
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
    # r2: names trusted by spelling.
    "from urllib.request import HTTPRedirectHandler as _NoRedirect",
    "from urllib import request as _net",
    "import urllib.request as _net",
    "_net = urllib.request",
    "urlopen = opener.open",
    "class _NoRedirect(urllib.request.HTTPRedirectHandler):\n    pass",
    "client.follow_redirects = True",
    "options = {'follow_redirects': True}",
    "setattr(client, 'follow_redirects', True)",
    # r3: a competing handler, a partial handler, a parameter, a subscript.
    "o = _net.build_opener(urlrequest.HTTPRedirectHandler())",
    "class H(urllib.request.HTTPRedirectHandler):\n    def redirect_request(self, *a):\n        raise X",
    "def fetch(req, _net=urllib.request):\n    return _net.urlopen(req)",
    "options = {}\noptions['follow_redirects'] = True",
    "for _net in mods:\n    pass",
    "with opener() as urlopen:\n    pass",
    "f = lambda urlopen: urlopen(r)",
    # r4: a star import, and the setting as a field name.
    "from urllib.request import *\nurlopen(r)",
    "from urllib import *",
    "@dataclass\nclass HTTPOptions:\n    follow_redirects: bool = True",
    "def make(follow_redirects=True):\n    pass",
    "follow_redirects = True\nhttpx.Client(**locals())",
    # r5: a plain handler ordered ahead of _net's.
    (
        "class RedirectHandler(urllib.request.BaseHandler):\n"
        "    handler_order = 100\n"
        "    def http_error_302(self, req, fp, code, msg, headers):\n"
        "        return self.parent.open(req)\n"
        "opener = _net.build_opener(RedirectHandler())"
    ),
    "class H(BaseHandler):\n    pass",
    "def http_error_301(self, *a):\n    pass",
    "opener.add_handler(h)",
    "h.handler_order = 1",
    # r6: following the redirect by hand.
    (
        "try:\n    _net.urlopen(request)\n"
        "except urllib.error.HTTPError as exc:\n"
        "    redirected = urllib.request.Request(exc.headers['Location'])\n"
        "    _net.urlopen(redirected)"
    ),
    "target = resp.headers.get('location')",
    "target = resp.getheader('Location')",
    "target = exc.hdrs['URI']",
    "target = resp.info()['Location']",
    "target = resp.headers.get_all('Location')[0]",
]


@pytest.mark.parametrize("snippet", _HOSTILE)
def test_the_guard_flags_each_way_round_it(tmp_path, snippet):
    """Negative controls: each snippet alone is an offence."""
    probe = tmp_path / "probe.py"
    probe.write_text(snippet + "\n", encoding="utf-8")
    assert _http_offences(probe), snippet


def test_the_guard_passes_the_allowed_forms(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import http.client\nimport urllib.request\n"
        "from . import _net\nfrom .. import _net\nfrom mempalace import _net\n"
        "from ._net import urlopen\nfrom mempalace._net import urlopen\n"
        "_net.urlopen(r, timeout=5)\nurlopen(r)\n"
        "o = _net.build_opener(proxies={})\n"
        "httpx.AsyncClient(timeout=5)\nhttpx.Client(follow_redirects=False)\n"
        "http.client.HTTPException\nurllib.request.Request('u')\n",
        encoding="utf-8",
    )
    assert _http_offences(probe) == []


@pytest.mark.parametrize(
    "extra",
    [
        urllib.request.HTTPRedirectHandler,
        urllib.request.HTTPRedirectHandler(),
        type("Sub", (urllib.request.HTTPRedirectHandler,), {}),
        type("SubOfOurs", (_net.NoRedirectHandler,), {}),
        # xreview r5: a plain handler that answers 302 ahead of ours.
        type(
            "Early",
            (urllib.request.BaseHandler,),
            {"handler_order": 100, "http_error_302": lambda self, *a: None},
        )(),
        type("SubProxy", (urllib.request.ProxyHandler,), {})({}),
        urllib.request.ProxyHandler,
        urllib.request.HTTPCookieProcessor(),
    ],
    ids=[
        "class",
        "instance",
        "subclass",
        "subclass-of-ours",
        "plain-early-handler",
        "proxy-subclass",
        "proxy-class-not-instance",
        "processor",
    ],
)
def test_net_build_opener_refuses_any_other_redirect_handler(extra):
    with pytest.raises(TypeError):
        _net.build_opener(extra)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_net_build_opener_refuses_every_redirect(redirector, code):
    """The daemon client and the sources build their openers here."""
    _Redirector.code = code
    opener = _net.build_opener(proxies={})
    with pytest.raises(HTTPError) as caught:
        opener.open(_request(redirector), timeout=5)
    assert caught.value.code == code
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


def test_an_early_plain_handler_cannot_take_the_redirect(redirector):
    """The round-5 example, run: _net.build_opener refuses the handler before
    any request is made, so the sink never sees the credential."""

    class RedirectHandler(urllib.request.BaseHandler):  # the round-5 example itself
        handler_order = 100

        def http_error_302(self, req, fp, code, msg, headers):
            redirected = urllib.request.Request(
                headers["Location"], headers=dict(req.header_items())
            )
            return self.parent.open(redirected, timeout=req.timeout)

    with pytest.raises(TypeError):
        _net.build_opener(RedirectHandler())
    assert _Sink.seen == []


def test_a_tampered_proxy_handler_cannot_take_the_redirect(redirector):
    """xreview round 8 on PR 712: an accepted handler *type* is not an
    accepted handler. A ProxyHandler instance given its own http_error_302
    and an early handler_order would answer the 3xx before _net's. Callers
    hand _net.build_opener no handler objects at all, only settings."""
    h = urllib.request.ProxyHandler({})
    h.handler_order = 100
    h.http_error_302 = lambda req, fp, code, msg, headers: None
    with pytest.raises(TypeError):
        _net.build_opener(h)
    assert _Sink.seen == []


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "settings", [{}, {"proxies": {}}, {"context": None}], ids=["none", "no-proxy", "tls"]
)
def test_net_build_opener_from_settings_refuses_every_redirect(redirector, code, settings):
    _Redirector.code = code
    opener = _net.build_opener(**settings)
    with pytest.raises(HTTPError) as caught:
        opener.open(_request(redirector), timeout=5)
    assert caught.value.code == code
    assert _Sink.seen == []


# --- The opener is built on first use, never at import ------------------------
#
# ``from mempalace import cli`` imports ``_net`` on every hook invocation, and an
# opener's HTTPSHandler creates the default SSL context and loads the CA store
# (about 22 ms on a lane host, 2026-12-15): that put the CLI import at the edge
# of its 100 ms startup budget (tests/benchmarks/test_performance_budgets.py).


def test_importing_net_builds_no_opener():
    import subprocess
    import sys

    code = "import mempalace._net as n; print(n._OPENER is None)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "True"


def test_the_first_urlopen_builds_the_one_opener(sink, monkeypatch):
    monkeypatch.setattr(_net, "_OPENER", None)
    with _net.urlopen(sink) as resp:
        assert resp.status == 200
    first = _net._OPENER
    assert first is not None
    assert any(isinstance(h, _net.NoRedirectHandler) for h in first.handlers)
    with _net.urlopen(sink) as resp:
        assert resp.status == 200
    assert _net._OPENER is first


def test_concurrent_first_uses_build_one_opener(monkeypatch):
    monkeypatch.setattr(_net, "_OPENER", None)
    built = []
    real = urllib.request.build_opener

    def counting(*handlers):
        built.append(1)
        return real(*handlers)

    monkeypatch.setattr(_net.urllib.request, "build_opener", counting)
    start = threading.Barrier(8)
    got = []

    def first_use():
        start.wait()
        got.append(_net._opener())

    workers = [threading.Thread(target=first_use) for _ in range(8)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert len(got) == 8  # every worker got an opener (one that raised would be missing here)
    assert len(built) == 1
    assert len({id(o) for o in got}) == 1
    assert got[0] is not None
