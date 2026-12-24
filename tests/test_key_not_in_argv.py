"""The palace-daemon key never rides in curl's argv (the dt#601 class, Sen 2026-12-23).

A key on curl's command line is readable in /proc/<pid>/cmdline by every process
on the host while curl runs. The shell scripts here pass it to curl on stdin as
one config line (``... | curl -K -``) written by the bash builtin printf, with
backslash and double quote escaped for curl's config grammar and a key holding
CR/LF or longer than 4096 bytes refused.

1. static: in every tracked shell script, the only non-comment line naming an
   X-API-Key / Authorization header is a helper's own ``builtin printf`` line,
   matched whole and only inside that helper's function body;
2. live: hooks/palace-session-start.sh and scripts/mempalace-search.sh run
   against a stub curl that records argv and stdin: the key is on stdin and in
   no argv;
3. real curl: each helper feeds real ``curl -K -`` against a raw-socket listener
   that must receive the key byte-for-byte; a CR/LF key or one over 4096 bytes
   sends no key header.

The sentinel is a non-secret test value.
"""

from __future__ import annotations

import re
import shlex
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SENT = "sentinelkey4f29abc"
ALLOWED = {
    "_pd_key_cfg": '  builtin printf \'header = "X-API-Key: %s"\\n\' "$k"',
    "_auth_cfg": '  builtin printf \'header = "Authorization: Bearer %s"\\n\' "$k"',
}
HELPER_FILES = {
    "hooks/palace-session-start.sh": ("_pd_key_cfg", "X-API-Key"),
    "scripts/mempalace-search.sh": ("_auth_cfg", "Authorization"),
    "docs/ops/2026-10-24-upstream-port-live-move/move.sh": ("_pd_key_cfg", "X-API-Key"),
    "docs/ops/2026-10-24-upstream-port-live-move/rollback.sh": ("_pd_key_cfg", "X-API-Key"),
}
BASH = shutil.which("bash")
CURL = shutil.which("curl")


def _shell_scripts() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "*.sh", "*.bash"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    return [ROOT / p for p in out if not p.startswith("tests/")]


def _offending(text: str, label: str) -> list[str]:
    bad, fn = [], None
    for n, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^(_[a-z_]+_cfg)\(\)\{$", line)
        if m:
            fn = m.group(1)
            continue
        if fn and line == "}":
            fn = None
            continue
        if not re.search(r"x-api-key|authorization:", line, re.I) or re.match(r"^\s*#", line):
            continue
        if fn and ALLOWED.get(fn) == line:
            continue
        bad.append(f"{label}:{n}: {line.strip()[:120]}")
    return bad


def test_no_script_builds_a_key_header_outside_a_stdin_helper():
    scripts = _shell_scripts()
    assert scripts, "git ls-files found no shell scripts: the instrument sees nothing"
    bad = [
        b
        for p in scripts
        for b in _offending(p.read_text(errors="replace"), str(p.relative_to(ROOT)))
    ]
    assert bad == []


def test_the_static_rule_catches_a_header_appended_to_the_helper_line():
    text = (
        "_pd_key_cfg(){\n"
        + ALLOWED["_pd_key_cfg"]
        + '; curl -H "X-API-Key: $KEY" http://x\n}\n'
        + 'curl -H "$HDR" --header "Authorization: Bearer $T" http://y\n'
        + ALLOWED["_pd_key_cfg"]
        + "\n"
    )
    assert [b.split(":")[1] for b in _offending(text, "x")] == ["2", "4", "5"]


def _stub_curl(tmp_path: Path, body: str) -> Path:
    b = tmp_path / "bin"
    b.mkdir(parents=True)
    argv_log = shlex.quote(str(tmp_path / "argv.log"))
    stdin_log = shlex.quote(str(tmp_path / "stdin.log"))
    env_log = shlex.quote(str(tmp_path / "env.log"))
    (b / "curl").write_text(
        "#!/bin/bash\n"
        f"printf '%s\\n' \"$*\" >> {argv_log}\n"
        f"env >> {env_log}\n"
        f'case " $* " in *" -K - "*) cat >> {stdin_log};; esac\n'
        f"printf '%s' '{body}'\n"
        "exit 0\n"
    )
    (b / "curl").chmod(0o755)
    return b


def _env(tmp_path: Path, bindir: Path) -> dict:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(home),
        "PALACE_API_KEY": SENT,
        "PALACE_DAEMON_URL": "http://127.0.0.1:9",
    }


def _read(p: Path) -> str:
    return p.read_text() if p.exists() else ""


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_session_start_hook_sends_the_key_on_stdin_only(tmp_path):
    bindir = _stub_curl(tmp_path, '{"total_drawers":1,"wings":{"x":1}}')
    subprocess.run(
        [BASH, str(ROOT / "hooks/palace-session-start.sh")],
        input='{"session_id":"s1","cwd":"/nonexistent","source":"startup"}',
        env=_env(tmp_path, bindir),
        capture_output=True,
        text=True,
        timeout=60,
    )
    argv = _read(tmp_path / "argv.log")
    assert "/status/fast" in argv
    assert SENT not in argv
    assert f"X-API-Key: {SENT}" in _read(tmp_path / "stdin.log")


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_the_stub_logs_under_a_path_with_a_space(tmp_path):
    base = tmp_path / "key tests"
    bindir = _stub_curl(base, '{"total_drawers":1,"wings":{"x":1}}')
    subprocess.run(
        [BASH, str(ROOT / "hooks/palace-session-start.sh")],
        input='{"session_id":"s1","cwd":"/nonexistent","source":"startup"}',
        env=_env(base, bindir),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "/status/fast" in _read(base / "argv.log")
    assert f"X-API-Key: {SENT}" in _read(base / "stdin.log")


@pytest.mark.skipif(BASH is None, reason="bash not installed")
@pytest.mark.parametrize("bad", [SENT + "\r", "k" * 4097], ids=["cr", "over-4096"])
def test_session_start_hook_names_a_rejected_key(tmp_path, bad):
    bindir = _stub_curl(tmp_path, "")
    env = _env(tmp_path, bindir)
    env["PALACE_API_KEY"] = bad
    r = subprocess.run(
        [BASH, str(ROOT / "hooks/palace-session-start.sh")],
        input='{"session_id":"s1","cwd":"/nonexistent","source":"startup"}',
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "/status/fast" in _read(tmp_path / "argv.log")
    assert "X-API-Key" not in _read(tmp_path / "stdin.log")
    assert "PALACE_API_KEY rejected (CR/LF or over 4096 bytes)" in r.stdout


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_session_start_hook_without_a_rejected_key_says_unreachable_only(tmp_path):
    bindir = _stub_curl(tmp_path, "")
    r = subprocess.run(
        [BASH, str(ROOT / "hooks/palace-session-start.sh")],
        input='{"session_id":"s1","cwd":"/nonexistent","source":"startup"}',
        env=_env(tmp_path, bindir),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "/status/fast" in _read(tmp_path / "argv.log")
    assert f"X-API-Key: {SENT}" in _read(tmp_path / "stdin.log")
    assert "daemon unreachable" in r.stdout
    assert "rejected" not in r.stdout


@pytest.mark.skipif(BASH is None, reason="bash not installed")
@pytest.mark.parametrize(
    "inherited", [None, "KCFG", "KEY"], ids=["plain", "kcfg-exported", "key-exported"]
)
def test_session_start_hook_keeps_the_key_out_of_curls_environment(tmp_path, inherited):
    """The key comes from the env file (not an exported PALACE_API_KEY): no child env may carry it."""
    bindir = _stub_curl(tmp_path, '{"total_drawers":1,"wings":{"x":1}}')
    env = _env(tmp_path, bindir)
    env.pop("PALACE_API_KEY")
    cfg = Path(env["HOME"]) / ".config/palace-daemon"
    cfg.mkdir(parents=True)
    (cfg / "env").write_text(f"PALACE_API_KEY={SENT}\n")
    if inherited is not None:
        env[inherited] = "x"
    subprocess.run(
        [BASH, str(ROOT / "hooks/palace-session-start.sh")],
        input='{"session_id":"s1","cwd":"/nonexistent","source":"startup"}',
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "/status/fast" in _read(tmp_path / "argv.log")
    assert f"X-API-Key: {SENT}" in _read(tmp_path / "stdin.log")
    assert _read(tmp_path / "env.log"), "the stub logged no environment: the instrument saw nothing"
    assert SENT not in _read(tmp_path / "env.log")


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_search_shim_sends_the_key_on_stdin_only(tmp_path):
    bindir = _stub_curl(tmp_path, "[]")
    r = subprocess.run(
        [BASH, str(ROOT / "scripts/mempalace-search.sh"), "hello"],
        env=_env(tmp_path, bindir),
        capture_output=True,
        text=True,
        timeout=60,
    )
    argv = _read(tmp_path / "argv.log")
    assert r.returncode == 0, r.stderr
    assert "/search?q=hello" in argv
    assert SENT not in argv
    assert f"Authorization: Bearer {SENT}" in _read(tmp_path / "stdin.log")


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_search_shim_without_a_key_sends_no_auth_header(tmp_path):
    bindir = _stub_curl(tmp_path, "[]")
    env = _env(tmp_path, bindir)
    env.pop("PALACE_API_KEY")
    r = subprocess.run(
        [BASH, str(ROOT / "scripts/mempalace-search.sh"), "hello"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 0, r.stderr
    assert "Authorization" not in _read(tmp_path / "stdin.log")
    assert "Authorization" not in _read(tmp_path / "argv.log")


class _RawListener:
    """Accepts HTTP requests and records the named header's raw bytes per request."""

    def __init__(self, header: str):
        self.header = header.lower().encode() + b":"
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.got: list[list[bytes]] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = c.recv(65536)
                if not chunk:
                    break
                data += chunk
            head = data.split(b"\r\n\r\n", 1)[0]
            self.got.append(
                [
                    ln[len(self.header) :]
                    for ln in head.split(b"\r\n")
                    if ln.lower().startswith(self.header)
                ]
            )
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            c.close()


def _helper_source(path: Path, name: str) -> str:
    lines, on = [], False
    for line in path.read_text().splitlines():
        if line == f"{name}(){{":
            on = True
        if on:
            lines.append(line)
            if line == "}":
                break
    assert lines and lines[-1] == "}", f"{name} not found as a multi-line function in {path}"
    return "\n".join(lines)


_LONG = "k" * 4096
_BS = "\\" * 40
_CASES = [
    "plainKEY123",
    "a b c",
    'q"uote',
    "back\\slash",
    "tail\\",
    'mix\\"x',
    "tab\there",
    "hash#key",
    "-dash",
    "=eq",
    f"run{_BS}end",
    f'q{_BS}"x',
    _LONG,
]


@pytest.mark.skipif(BASH is None or CURL is None, reason="bash or curl not installed")
@pytest.mark.parametrize("rel", sorted(HELPER_FILES))
def test_each_helper_gets_the_key_to_real_curl_byte_for_byte(rel):
    name, header = HELPER_FILES[rel]
    src = _helper_source(ROOT / rel, name)
    srv = _RawListener(header)
    prefix = b" Bearer " if header == "Authorization" else b" "
    script = src + "\n" + name + ' "$K" | "$CURL" -s -o /dev/null -K - "http://127.0.0.1:$P/x"\n'
    for k in _CASES + [_LONG + "k", 'a\rheader = "X-Evil: 1"', 'a\nheader = "X-Evil: 1"']:
        n = len(srv.got)
        subprocess.run(
            [BASH, "-c", script],
            env={"K": k, "CURL": CURL, "P": str(srv.port), "PATH": "/usr/bin:/bin"},
            timeout=30,
            check=False,
        )
        assert len(srv.got) == n + 1, f"no request for key {k[:24]!r}"
        got = srv.got[-1]
        if k in _CASES:
            assert got == [prefix + k.encode()], (k[:24], got)
        else:
            assert got == [], (k[:24], got)
    srv.sock.close()
