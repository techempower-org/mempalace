"""``_net.urlopen(deadline=)``: one absolute deadline for the whole exchange.

A socket timeout bounds each read, never their sum: a peer that answers every
read just inside it (a byte of status line at a time, or ``100 Continue``
blocks, which ``http.client`` skips without limit) holds the caller for ever.
With ``deadline=`` (a ``time.monotonic()`` value) connecting, the TLS
handshake, sending, the status line and headers, and every body read each
wait at most what is left of it. Real sockets throughout; nothing is mocked
but the clock-free ``create_connection`` probe.
"""

import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error

import pytest

from mempalace import _net


class _RawServer:
    """A TCP server that runs ``script(conn, stop)`` for every connection."""

    def __init__(self, script):
        self.stop = threading.Event()
        self.hits = 0
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._script = script
        self._conns = []
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self):
        while not self.stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            self.hits += 1
            self._conns.append(conn)
            threading.Thread(target=self._run, args=(conn,), daemon=True).start()

    def _run(self, conn):
        try:
            self._script(conn, self.stop)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self._thread.join(5)
        self._sock.close()


def _continue_forever(conn, stop, gap_s=0.05):
    conn.recv(65536)
    while not stop.is_set():
        conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
        time.sleep(gap_s)


def _silent(conn, stop):
    stop.wait(30)


def _bounded_call(fn, limit_s):
    """Run ``fn`` in a thread; the test, not the code under test, ends a hang."""
    box = {}

    def run():
        t0 = time.monotonic()
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            box["error"] = exc
        box["elapsed"] = time.monotonic() - t0

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit_s)
    assert not thread.is_alive(), f"still running after {limit_s} s: the deadline did not land"
    return box


def test_repeated_100_continue_is_cut_at_the_deadline():
    server = _RawServer(_continue_forever)
    try:
        url = f"http://127.0.0.1:{server.port}/"
        box = _bounded_call(
            lambda: _net.urlopen(url, timeout=5, deadline=time.monotonic() + 0.5), 15
        )
        assert isinstance(box.get("error"), OSError), box
        assert "deadline" in str(box["error"])
        assert box["elapsed"] < 2.0
    finally:
        server.close()


def test_a_silent_server_is_cut_at_the_deadline_not_the_socket_timeout():
    server = _RawServer(lambda conn, stop: (conn.recv(65536), _silent(conn, stop)))
    try:
        url = f"http://127.0.0.1:{server.port}/"
        box = _bounded_call(
            lambda: _net.urlopen(url, timeout=5, deadline=time.monotonic() + 0.5), 15
        )
        assert isinstance(box.get("error"), OSError), box
        assert box["elapsed"] < 2.0
    finally:
        server.close()


def test_a_stalled_tls_handshake_is_cut_at_the_deadline():
    # The server accepts and never says a word of TLS.
    server = _RawServer(_silent)
    try:
        url = f"https://127.0.0.1:{server.port}/"
        box = _bounded_call(
            lambda: _net.urlopen(url, timeout=5, deadline=time.monotonic() + 0.5), 15
        )
        assert isinstance(box.get("error"), OSError), box
        assert "deadline" in str(box["error"])
        assert box["elapsed"] < 2.0
    finally:
        server.close()


class _Blackhole:
    """A socket whose connect hangs for its whole timeout, as a dropped SYN does."""

    attempts = []

    def __init__(self, *args):
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def connect(self, sockaddr):
        _Blackhole.attempts.append(self.timeout)
        time.sleep(self.timeout)
        raise TimeoutError("timed out")

    def close(self):
        pass


def _many_addresses(monkeypatch, n=6):
    entry = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [entry] * n)
    monkeypatch.setattr(socket, "socket", _Blackhole)
    _Blackhole.attempts = []


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_address_loop_stops_at_the_deadline(monkeypatch, scheme):
    # Six blackholed addresses, a 0.3 s socket timeout, a 0.5 s deadline: the
    # stock loop would spend 1.8 s; each attempt gets only what is left.
    _many_addresses(monkeypatch)
    t0 = time.monotonic()
    with pytest.raises(urllib.error.URLError, match="deadline"):
        _net.urlopen(f"{scheme}://peer.example:9/", timeout=0.3, deadline=t0 + 0.5)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.8, elapsed
    assert len(_Blackhole.attempts) == 2, _Blackhole.attempts
    assert _Blackhole.attempts[0] == 0.3 and 0 < _Blackhole.attempts[1] <= 0.2 + 0.05


def test_connect_waits_at_most_what_is_left(monkeypatch):
    _many_addresses(monkeypatch, n=1)
    # The last address times out at the deadline: connect() names it.
    with pytest.raises(urllib.error.URLError, match="deadline"):
        _net.urlopen("http://peer.example:9/", timeout=30, deadline=time.monotonic() + 0.3)
    assert len(_Blackhole.attempts) == 1 and 0 < _Blackhole.attempts[0] <= 0.3


def test_nothing_is_attempted_once_the_deadline_has_passed(monkeypatch):
    _many_addresses(monkeypatch)
    with pytest.raises(urllib.error.URLError, match="deadline"):
        _net.urlopen("http://peer.example:9/", timeout=30, deadline=time.monotonic() - 1)
    assert _Blackhole.attempts == []


def test_a_prompt_reply_is_unchanged_under_a_deadline():
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"ok": 1}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with _net.urlopen(url, timeout=5, deadline=time.monotonic() + 5) as resp:
            assert resp.status == 200
            assert resp.read() == b'{"ok": 1}'
    finally:
        server.shutdown()
        server.server_close()


def test_a_redirect_is_still_refused_under_a_deadline():
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with pytest.raises(urllib.error.HTTPError, match="not followed"):
            _net.urlopen(url, timeout=5, deadline=time.monotonic() + 5)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl CLI for a cert")
def test_certificates_are_still_verified_under_a_deadline(tmp_path):
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)

    def tls(conn, stop):
        with context.wrap_socket(conn, server_side=True) as tls_conn:
            tls_conn.recv(65536)

    server = _RawServer(tls)
    try:
        url = f"https://127.0.0.1:{server.port}/"
        with pytest.raises(urllib.error.URLError, match="CERTIFICATE_VERIFY_FAILED"):
            _net.urlopen(url, timeout=5, deadline=time.monotonic() + 5)
    finally:
        server.close()


def test_the_socket_timeout_still_bounds_each_wait_under_a_longer_deadline():
    server = _RawServer(lambda conn, stop: (conn.recv(65536), _silent(conn, stop)))
    try:
        url = f"http://127.0.0.1:{server.port}/"
        box = _bounded_call(
            lambda: _net.urlopen(url, timeout=0.3, deadline=time.monotonic() + 10), 15
        )
        assert isinstance(box.get("error"), OSError), box
        assert box["elapsed"] < 3.0
    finally:
        server.close()


def test_send_waits_at_most_what_is_left():
    waits = []

    class _Sock:
        def settimeout(self, value):
            waits.append(value)

        def sendall(self, data):
            pass

    conn = _net._DeadlineHTTPConnection("127.0.0.1", 9, timeout=30, deadline=time.monotonic() + 0.5)
    conn.sock = _Sock()
    conn.send(b"GET / HTTP/1.1\r\n\r\n")
    assert len(waits) == 1 and 0 < waits[0] <= 0.5
    late = _net._DeadlineHTTPConnection("127.0.0.1", 9, timeout=30, deadline=time.monotonic() - 1)
    late.sock = _Sock()
    with pytest.raises(TimeoutError, match="deadline"):
        late.send(b"x")


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl CLI for a cert")
def test_an_https_reply_is_read_whole_through_the_bounded_reader(tmp_path, monkeypatch):
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    # urllib's default context loads the default verify paths, which honour
    # SSL_CERT_FILE: the self-signed cert is trusted, nothing else changes.
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    body = b'{"ok": 1}' + b" " * 200_000

    def tls(conn, stop):
        with context.wrap_socket(conn, server_side=True) as tls_conn:
            tls_conn.recv(65536)
            tls_conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body)
                + body
            )

    server = _RawServer(tls)
    try:
        url = f"https://127.0.0.1:{server.port}/"
        with _net.urlopen(url, timeout=5, deadline=time.monotonic() + 5) as resp:
            assert isinstance(resp.fp.raw, _net._DeadlineReader)
            assert resp.read() == body
    finally:
        server.close()


def test_the_handshake_gets_only_what_the_connect_left(monkeypatch):
    class _SlowConnect(_Blackhole):
        def connect(self, sockaddr):
            time.sleep(0.3)  # connects, but late

    entry = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 9))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [entry])
    monkeypatch.setattr(socket, "socket", _SlowConnect)
    conn = _net._DeadlineHTTPSConnection(
        "peer.example", 9, timeout=30, deadline=time.monotonic() + 0.5
    )
    sock = conn._create_connection(("peer.example", 9))
    # The TLS handshake runs next under this timeout.
    assert 0 < sock.timeout <= 0.2 + 0.05, sock.timeout


def _trickle_status_and_headers(conn, stop):
    conn.recv(65536)
    for byte in b"HTTP/1.1 200 OK\r\nX-Slow: ":
        if stop.is_set():
            return
        conn.sendall(bytes([byte]))
        time.sleep(0.03)
    while not stop.is_set():
        conn.sendall(b"a")
        time.sleep(0.03)


def test_a_trickled_status_line_and_header_are_cut_at_the_deadline():
    server = _RawServer(_trickle_status_and_headers)
    try:
        url = f"http://127.0.0.1:{server.port}/"
        box = _bounded_call(
            lambda: _net.urlopen(url, timeout=5, deadline=time.monotonic() + 0.5), 15
        )
        assert isinstance(box.get("error"), OSError), box
        assert "deadline" in str(box["error"])
        assert box["elapsed"] < 2.0
    finally:
        server.close()


def _trickle_a_header(conn, stop):
    conn.recv(65536)
    conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
    while not stop.is_set():
        conn.sendall(b"a")
        time.sleep(0.03)


def test_a_header_trickled_after_a_prompt_status_line_is_cut_at_the_deadline():
    # xreview round 2 on PR 716: the status line comes at once, so only the
    # header reads can hold the call.
    server = _RawServer(_trickle_a_header)
    try:
        url = f"http://127.0.0.1:{server.port}/"
        box = _bounded_call(
            lambda: _net.urlopen(url, timeout=5, deadline=time.monotonic() + 0.5), 15
        )
        assert isinstance(box.get("error"), OSError), box
        assert "deadline" in str(box["error"])
        assert box["elapsed"] < 2.0
    finally:
        server.close()
