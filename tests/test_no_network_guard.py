"""The no-phone-home guard (tests/_no_network.py): CLAUDE.md "Privacy by architecture"."""

import os
import socket
import tempfile
import types

import pytest

import _no_network as N

# 192.0.2.0/24 is TEST-NET-1 (RFC 5737): documentation only, never routed. Nothing is sent: the guard refuses first.
OUTSIDE = ("192.0.2.1", 9)


def _drain():
    """The attempts recorded so far in this test; the test then goes on guarded (so its teardown stays clean)."""
    got = N.end()
    N.begin(allow=False)
    return got


def test_a_non_loopback_connect_is_refused_and_recorded():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(N.NetworkBlocked):
            s.connect(OUTSIDE)
    finally:
        s.close()
    assert _drain() == [("192.0.2.1:9", True)]


def test_connect_ex_is_refused_too():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(N.NetworkBlocked):
            s.connect_ex(OUTSIDE)
    finally:
        s.close()
    assert len(_drain()) == 1


def test_a_swallowed_refusal_is_still_recorded():
    """A telemetry client catches its own errors; the record is what fails the test."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            s.connect(OUTSIDE)
        except OSError:
            pass
    finally:
        s.close()
    assert len(_drain()) == 1


def test_a_host_name_is_refused_without_a_lookup():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(N.NetworkBlocked):
            s.connect(("phone-home.invalid", 443))
    finally:
        s.close()
    assert _drain() == [("phone-home.invalid:443", True)]


def test_loopback_is_allowed():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        c.connect(srv.getsockname())
        c2 = socket.create_connection(("localhost", srv.getsockname()[1]), timeout=5)
        c2.close()
    finally:
        c.close()
        srv.close()
    assert _drain() == []


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="no Unix sockets here")
def test_a_unix_socket_is_allowed():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "s")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        c.connect(path)
    finally:
        c.close()
        srv.close()
        os.unlink(path)
        os.rmdir(d)
    assert _drain() == []


@pytest.mark.network
def test_a_network_marked_test_is_let_through():
    assert N.STATE.allow is True
    assert N.allowed(socket.AF_INET, OUTSIDE) is False, (
        "the decision itself is unchanged; only the test is exempt"
    )


def test_an_attempt_between_tests_is_charged_with_its_origin():
    N.end()  # as between two tests
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(N.NetworkBlocked):
            s.connect(OUTSIDE)
    finally:
        s.close()
    N.begin(allow=False)
    assert _drain() == [("192.0.2.1:9", False)]


def test_the_decision():
    a = N.allowed
    assert a(socket.AF_INET, ("127.0.0.1", 1)) and a(socket.AF_INET, ("127.8.9.10", 1))
    assert a(socket.AF_INET, ("0.0.0.0", 1)) and a(socket.AF_INET6, ("::1", 1, 0, 0))
    assert a(socket.AF_INET, ("localhost", 1)) and a(socket.AF_INET, ("db.localhost", 1))
    assert not a(socket.AF_INET, ("10.1.2.3", 1)), "a private LAN address is not this machine"
    assert not a(socket.AF_INET6, ("2001:db8::1", 1, 0, 0))
    assert a(socket.AF_INET, ("pg.test-host", 5432), names=frozenset({"pg.test-host"}))
    assert a(socket.AF_INET, ("10.1.2.3", 5432), ips=frozenset({"10.1.2.3"}))


def test_ipv4_literal_forms_and_bytes_hosts():
    """What connect() itself accepts: a bytes host, and the short IPv4 forms inet_aton reads (no DNS)."""
    a = N.allowed
    assert a(socket.AF_INET, (b"127.0.0.1", 1))
    assert a(socket.AF_INET, ("127.1", 1)), "inet_aton's short form of 127.0.0.1"
    assert not a(socket.AF_INET, ("10.1", 1)), "the short form of 10.0.0.1 is not this machine"
    assert not a(socket.AF_INET, (b"192.0.2.1", 1))
    assert a(socket.AF_INET, ("10.1", 5432), ips=frozenset({"10.0.0.1"}))


def test_an_ipv6_service_matches_in_any_spelling():
    """The resolved set holds the canonical spelling; a connect in another spelling of that address is allowed."""
    ips = N._resolve(["2001:0db8:0:0:0:0:0:1"])
    assert ips == frozenset({"2001:db8::1"})
    a = N.allowed
    assert a(socket.AF_INET6, ("2001:0db8:0:0:0:0:0:1", 6333, 0, 0), ips=ips)
    assert a(socket.AF_INET6, ("2001:db8::1", 6333, 0, 0), ips=ips)
    assert a(socket.AF_INET6, ("2001:DB8::1", 6333, 0, 0), ips=ips)
    assert not a(socket.AF_INET6, ("2001:db8::2", 6333, 0, 0), ips=ips)


def test_hosts_from_the_operators_test_service_variables_only():
    env = {
        "TEST_POSTGRES_DSN": "postgresql://u:p@pg-one:5432/db",
        "MEMPALACE_QDRANT_LIVE_URL": "http://qd-two:6333",
        "TEST_OTHER_DSN": "host=pg-three port=5432 dbname=x",
        "TEST_SOCKET_DSN": "host=/var/run/postgresql dbname=x",
        "MEMPALACE_POSTGRES_DSN": "postgresql://u:p@prod-db/db",
        "PATH": "/usr/bin",
    }
    assert N.hosts_from_env(env) == frozenset({"pg-one", "qd-two", "pg-three"})


def test_the_real_embedding_modules_are_marked_network():
    import conftest

    added = []
    item = types.SimpleNamespace(
        module=types.SimpleNamespace(__name__="test_embedding"), add_marker=added.append
    )
    other = types.SimpleNamespace(
        module=types.SimpleNamespace(__name__="test_config"), add_marker=added.append
    )
    conftest.pytest_collection_modifyitems(None, [item, other])
    assert [m.name for m in added] == ["network"]


_SWALLOWS = """
import socket
import pytest

def _try():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.2)
    try:
        s.connect(("192.0.2.1", 9))
    except OSError:
        pass
    finally:
        s.close()

def test_swallows():
    _try()

@pytest.mark.network
def test_marked():
    _try()
"""


def test_a_swallowed_attempt_fails_the_test_at_teardown(tmp_path):
    """The fixture's teardown is the mechanism: a client that eats the refusal still fails its test."""
    import subprocess
    import sys

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    (tmp_path / "test_swallow_probe.py").write_text(_SWALLOWS)
    env = dict(os.environ, PYTHONPATH=here + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            "-c",
            os.path.join(root, "pyproject.toml"),
            "--rootdir",
            str(tmp_path),
            str(tmp_path / "test_swallow_probe.py"),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    out = r.stdout + r.stderr
    assert r.returncode != 0, out[-2000:]
    assert "1 non-loopback connect(s) refused: 192.0.2.1:9" in out, out[-2000:]
    assert "2 passed, 1 error" in out, out[
        -2000:
    ]  # test_swallows: call passed, teardown errored; test_marked passed


_LATE = """
import socket
import pytest

@pytest.fixture(scope="session", autouse=True)
def _late():
    yield
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.2)
    try:
        s.connect(("192.0.2.1", 9))
    except OSError:
        pass
    finally:
        s.close()

def test_only():
    pass
"""


def test_a_refusal_after_the_last_teardown_fails_the_run(tmp_path):
    """Session- and module-scoped cleanup runs after the last test's check; a refusal there still fails the run."""
    import subprocess
    import sys

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    (tmp_path / "test_late_probe.py").write_text(_LATE)
    env = dict(os.environ, PYTHONPATH=here + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            "-c",
            os.path.join(root, "pyproject.toml"),
            "--rootdir",
            str(tmp_path),
            str(tmp_path / "test_late_probe.py"),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    out = r.stdout + r.stderr
    assert r.returncode != 0, out[-2000:]
    assert "after the last test: 1 non-loopback connect(s) refused: 192.0.2.1:9" in out, out[-2000:]
    assert "1 passed" in out, out[-2000:]


def test_a_network_marked_test_keeps_its_exemption_through_cleanup(tmp_path):
    """A session fixture's cleanup after a marked last test runs under that test's marker, so it is not refused."""
    import subprocess
    import sys

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    marked = _LATE.replace("def test_only():", "@pytest.mark.network\ndef test_only():")
    assert marked != _LATE
    (tmp_path / "test_late_marked_probe.py").write_text(marked)
    env = dict(os.environ, PYTHONPATH=here + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            "-c",
            os.path.join(root, "pyproject.toml"),
            "--rootdir",
            str(tmp_path),
            str(tmp_path / "test_late_marked_probe.py"),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]
    assert "after the last test" not in out, out[-2000:]
    assert "1 passed" in out, out[-2000:]
