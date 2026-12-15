"""One ``urlopen`` for every request that carries a credential.

``urllib.request.urlopen`` follows redirects, and its redirect handler copies
every header but the content ones onto the new request: ``Authorization``
and API-key headers included, whatever host the ``Location`` names. A sync
peer, an LLM or embedding endpoint, a Qdrant server or a hub that answered
``302 Location: http://elsewhere/`` would be handing the credential meant
for it to ``elsewhere``. Nothing MemPalace talks to legitimately redirects a
credentialed call, so this opener follows none: a 3xx is raised as the
``HTTPError`` it is, naming the target that was not followed.

``urlopen(deadline=)`` also bounds the whole exchange in time. A socket
timeout bounds each read, never their sum, so a peer that answers every read
just inside it (a status line a byte at a time, or ``100 Continue`` blocks,
which ``http.client`` skips without limit) would otherwise hold the caller
for ever.
"""

from __future__ import annotations

import functools
import http.client
import io
import socket
import threading
import time
import urllib.request
from urllib.error import HTTPError


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Raise on every redirect instead of re-sending the request elsewhere."""

    def http_error_302(self, req, fp, code, msg, headers):
        location = headers.get("Location") or headers.get("URI") or ""
        raise HTTPError(
            req.full_url,
            code,
            f"{msg} (redirect to {location!r} not followed: the request carries credentials)",
            headers,
            fp,
        )

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


# Built on first use, not at import: an opener's HTTPSHandler creates the
# default SSL context and loads the CA store, about 22 ms measured on a lane
# host, and ``from mempalace import cli`` imports this module on every hook
# invocation (tests/benchmarks/test_performance_budgets.py).
_OPENER = None
_OPENER_LOCK = threading.Lock()


def _opener():
    global _OPENER
    if _OPENER is None:
        with _OPENER_LOCK:
            if _OPENER is None:
                _OPENER = urllib.request.build_opener(NoRedirectHandler)
    return _OPENER


def urlopen(url, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, *, deadline=None):
    """``urllib.request.urlopen`` that never follows a redirect.

    Takes ``url``, ``data`` and ``timeout`` (not urllib's ``context``) and
    returns what urllib does; a 3xx reply raises ``HTTPError``.

    ``deadline`` is an absolute ``time.monotonic()`` value. With it, every
    wait on the connection (connecting, the TLS handshake, sending, the
    status line and headers however many ``100 Continue`` blocks precede
    them, and each read of the body through the returned response) lasts at
    most the lesser of ``timeout`` and what is left of the deadline, and
    once it has passed the exchange raises ``TimeoutError`` naming the
    deadline: as ``URLError`` while connecting or sending, as itself after.
    Name resolution is not bounded by it.
    """
    if deadline is None:
        return _opener().open(url, data, timeout)
    opener = urllib.request.build_opener(
        _DeadlineHTTPHandler(deadline), _DeadlineHTTPSHandler(deadline), NoRedirectHandler
    )
    return opener.open(url, data, timeout)


# --- Fork: the connection deadline (Flow 164d75d9) -------------------------
#
# urllib builds each connection through its handler's do_open(http_class,
# req). The handlers below hand it a connection class that bounds connect
# and send by the deadline and reads the reply through a file whose every
# socket read is bounded the same way; http.client reads the status line,
# every 100 Continue block, the headers and the body through that file.


def _left(deadline, timeout):
    """The wait one socket call may take: what is left, capped by ``timeout``."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("connection deadline passed")
    if isinstance(timeout, (int, float)) and timeout < left:
        return timeout
    return left


class _DeadlineReader(io.RawIOBase):
    """The socket's reads, each waiting at most what is left of the deadline."""

    def __init__(self, sock, deadline, timeout):
        super().__init__()
        self._sock = sock
        # The socket's own file: it holds a reference, so urllib closing the
        # connection's socket after getresponse leaves the body readable.
        self._raw = sock.makefile("rb", buffering=0)
        self._deadline = deadline
        self._timeout = timeout

    def readable(self):
        return True

    def readinto(self, buffer):
        self._sock.settimeout(_left(self._deadline, self._timeout))
        try:
            return self._raw.readinto(buffer)
        except TimeoutError:
            if time.monotonic() >= self._deadline:
                raise TimeoutError("connection deadline passed") from None
            raise

    def fileno(self):
        return self._raw.fileno()

    def close(self):
        if not self.closed:
            self._raw.close()
        super().close()


class _DeadlineResponse(http.client.HTTPResponse):
    def __init__(self, sock, *args, deadline, timeout, **kwargs):
        super().__init__(sock, *args, **kwargs)
        # Nothing has been read yet: swap the plain file for a bounded one.
        self.fp.close()
        self.fp = io.BufferedReader(_DeadlineReader(sock, deadline, timeout))


class _DeadlineConnection:
    """Mixed into ``HTTPConnection`` / ``HTTPSConnection``."""

    def __init__(self, *args, deadline, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline = deadline
        self._read_timeout = self.timeout
        # getresponse and the CONNECT tunnel both read through response_class.
        self.response_class = functools.partial(
            _DeadlineResponse, deadline=deadline, timeout=self._read_timeout
        )
        # http.client connects through this attribute (HTTPS then wraps the
        # socket it returns), so the address loop is the deadline's.
        self._create_connection = self._connect_by_deadline

    def _connect_by_deadline(self, address, timeout=None, source_address=None):
        """``socket.create_connection`` with each address's attempt given only
        what is left: the stock loop gives every address the full timeout
        (xreview round 1 on PR 716). The TLS handshake that follows runs
        under the socket's timeout, so it is left at what remains."""
        host, port = address
        last = None
        for af, socktype, proto, _name, sockaddr in socket.getaddrinfo(
            host, port, 0, socket.SOCK_STREAM
        ):
            wait = _left(self._deadline, self._read_timeout)
            sock = socket.socket(af, socktype, proto)
            try:
                sock.settimeout(wait)
                if source_address:
                    sock.bind(source_address)
                sock.connect(sockaddr)
                sock.settimeout(_left(self._deadline, self._read_timeout))
            except OSError as exc:
                # A timeout at the deadline is named by the next _left(), or
                # by connect() when this was the last address.
                sock.close()
                last = exc
                continue
            return sock
        if last is not None:
            raise last
        raise OSError("getaddrinfo returns an empty list")

    def connect(self):
        try:
            super().connect()
        except TimeoutError:
            if time.monotonic() >= self._deadline:
                raise TimeoutError("connection deadline passed") from None
            raise

    def send(self, data):
        if self.sock is not None:
            self.sock.settimeout(_left(self._deadline, self._read_timeout))
        super().send(data)


class _DeadlineHTTPConnection(_DeadlineConnection, http.client.HTTPConnection):
    pass


class _DeadlineHTTPSConnection(_DeadlineConnection, http.client.HTTPSConnection):
    pass


_DEADLINE_CLASSES = {
    http.client.HTTPConnection: _DeadlineHTTPConnection,
    http.client.HTTPSConnection: _DeadlineHTTPSConnection,
}


class _DeadlineHandler:
    """Mixed into ``HTTPHandler`` / ``HTTPSHandler``: urllib's own handler,
    certificate checking included, with the deadline's connection class."""

    def __init__(self, deadline):
        super().__init__()
        self._deadline = deadline

    def do_open(self, http_class, req, **kwargs):
        bounded = functools.partial(_DEADLINE_CLASSES[http_class], deadline=self._deadline)
        return super().do_open(bounded, req, **kwargs)


class _DeadlineHTTPHandler(_DeadlineHandler, urllib.request.HTTPHandler):
    pass


class _DeadlineHTTPSHandler(_DeadlineHandler, urllib.request.HTTPSHandler):
    pass


# --- Fork: the one way to build an opener --------------------------------
#
# A redirect handler only helps if it is the one urllib consults: two
# redirect handlers in one opener share a priority, and whichever was added
# first answers the 3xx. So the package builds every opener here, with this
# module's handler and no other (xreview round 3 on techempower-org/mempalace
# PR 712); a test refuses build_opener and HTTPRedirectHandler anywhere else.


def build_opener(*handlers, proxies=None, context=None):
    """``urllib.request.build_opener`` with ``NoRedirectHandler`` installed.

    Callers pass settings, never handler objects: any handler, even one of an
    accepted type, can carry its own ``http_error_302`` and an earlier
    ``handler_order`` and answer a 3xx before ours (xreview rounds 5 and 8 on
    techempower-org/mempalace PR 712). So the handlers are built here, fresh:

    - ``proxies``: a mapping for a ``ProxyHandler`` (``{}`` means no proxy at
      all, as the daemon client needs); ``None`` keeps urllib's default.
    - ``context``: an ``ssl.SSLContext`` for an ``HTTPSHandler``; ``None``
      keeps urllib's default certificate checking.

    Any positional argument is a ``TypeError``.
    """
    if handlers:
        raise TypeError("_net.build_opener takes no handler objects; pass proxies= or context=")
    built = []
    if proxies is not None:
        built.append(urllib.request.ProxyHandler(dict(proxies)))
    if context is not None:
        built.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*built, NoRedirectHandler)
