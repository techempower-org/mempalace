"""No phone-home during the suite: the mechanism for CLAUDE.md's "Privacy by architecture" rule.

``install()`` (called once from ``conftest.pytest_configure``) wraps ``socket.socket.connect`` and ``connect_ex``.
A connect from Python to an address that is not this machine is refused while a test runs without the ``network``
marker:

- allowed: Unix sockets and other non-IP families; loopback and unspecified addresses (``localhost``,
  ``127.0.0.0/8``, ``::1``, ``0.0.0.0``); the hosts named in the operator's own test service variables
  (``TEST_*_DSN`` / ``TEST_*_URL`` and ``MEMPALACE_*_LIVE_DSN`` / ``MEMPALACE_*_LIVE_URL``), read once at start;
- refused: everything else. The refusal raises :class:`NetworkBlocked` (an ``OSError``, so the caller sees what it
  would see with the network down), AND the attempt is recorded. The autouse fixture fails the test at teardown on
  any recorded attempt, so a library that swallows the error (telemetry clients do) still fails the run. An attempt
  made between tests (a background thread) is charged to the next test, and its message says so.

A test that must reach the network says so with ``@pytest.mark.network``. The modules that load the real ONNX
embedder carry it from conftest, because a cold model cache downloads the model: a documented fetch, not telemetry.

Known limit: only Python-level sockets are seen. A client whose sockets live in C (libpq under psycopg, grpc core)
is not covered; those connect only where the operator points them (the test service variables above).
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
from urllib.parse import urlsplit

_SERVICE_VAR = re.compile(r"^(?:TEST_\w+_(?:DSN|URL)|MEMPALACE_\w+_LIVE_(?:DSN|URL))$")
_KV_HOST = re.compile(r"(?:^|\s)host\s*=\s*'?([^'\s]+)")


class NetworkBlocked(OSError):
    """A non-loopback connect during a test that is not marked ``network``."""


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.allow = False  # the running test is marked network
        self.in_test = False
        self.blocked: list = []  # (address text, during a test?)
        self.names: frozenset = frozenset()
        self.ips: frozenset = frozenset()


STATE = _State()
_installed = False


def hosts_from_env(environ) -> frozenset:
    """The host names in the operator's test service variables (a URL, a URI DSN or a ``host=`` DSN)."""
    out = set()
    for name, value in environ.items():
        if not _SERVICE_VAR.match(name) or not value:
            continue
        host = None
        if "://" in value:
            try:
                host = urlsplit(value).hostname
            except ValueError:
                host = None
        else:
            m = _KV_HOST.search(value)
            host = m.group(1) if m else None
        if host and not host.startswith("/"):
            out.add(host.lower())
    return frozenset(out)


def _canonical(text: str) -> str:
    """An address in its one canonical spelling (``2001:0db8::0:1`` -> ``2001:db8::1``); other text unchanged."""
    try:
        return str(ipaddress.ip_address(text.split("%", 1)[0]))
    except ValueError:
        return text


def _resolve(names) -> frozenset:
    ips = set()
    for n in names:
        try:
            for info in socket.getaddrinfo(n, None):
                ips.add(info[4][0].split("%", 1)[0])
        except OSError:
            pass
    return frozenset(ips)


def _literal_ip(family, host: str):
    """The address ``host`` spells, or None for a name. IPv4 also takes the short forms connect() accepts
    (``127.1``), read with inet_aton, which does no DNS lookup."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if family == socket.AF_INET:
        try:
            return ipaddress.ip_address(socket.inet_ntoa(socket.inet_aton(host)))
        except (OSError, ValueError):
            return None
    return None


def allowed(family, address, names=frozenset(), ips=frozenset()) -> bool:
    """True when a connect to ``address`` keeps to this machine or to an operator-named test service."""
    if family not in (socket.AF_INET, socket.AF_INET6):
        return True
    if not isinstance(address, tuple) or not address:
        return True
    raw = address[0]
    # connect() takes a bytes host too; decode it rather than test the text "b'...'".
    text = raw.decode("ascii", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    host = text.split("%", 1)[0]
    ip = _literal_ip(family, host)
    if ip is None:
        h = host.lower()
        return h == "localhost" or h.endswith(".localhost") or h in names
    # Both sides canonical: an equivalent spelling of an operator-named service is the same address.
    return ip.is_loopback or ip.is_unspecified or str(ip) in {_canonical(x) for x in ips}


def _describe(address) -> str:
    try:
        return f"{address[0]}:{address[1]}"
    except Exception:  # noqa: BLE001 - a description only
        return type(address).__name__


def _check(sock, address) -> None:
    if STATE.allow:
        return
    if allowed(sock.family, address, STATE.names, STATE.ips):
        return
    with STATE.lock:
        STATE.blocked.append((_describe(address), STATE.in_test))
    raise NetworkBlocked(
        f"non-loopback connect refused during the test suite: {_describe(address)}"
    )


def install(environ=None) -> None:
    """Wrap socket.connect/connect_ex once for the session; idempotent."""
    global _installed
    if _installed:
        return
    STATE.names = hosts_from_env(os.environ if environ is None else environ)
    STATE.ips = _resolve(STATE.names)
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def connect(self, address):
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return real_connect_ex(self, address)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    _installed = True


def begin(allow: bool) -> None:
    with STATE.lock:
        STATE.allow = allow
        STATE.in_test = True


def end() -> list:
    """The attempts since the last end(). The exemption is left as it is: conftest clears it after the whole
    teardown, so a marked test's module and session fixture cleanup stays exempt too."""
    with STATE.lock:
        got, STATE.blocked = STATE.blocked, []
        STATE.in_test = False
    return got


def set_allow(allow: bool) -> None:
    """The exemption for everything until the next call: set per test around its whole setup and teardown."""
    with STATE.lock:
        STATE.allow = allow
