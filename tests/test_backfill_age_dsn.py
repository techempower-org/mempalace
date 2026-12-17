"""backfill_age.main takes the DSN from MEMPALACE_POSTGRES_DSN, so a caller need not put it in argv.

A DSN in argv, password included, is readable by every local user through /proc/<pid>/cmdline. ``--dsn``
stays for compatibility and wins when given. The DSNs here are fakes built at run time.
"""

import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from mempalace import backfill_age


def _fake_dsn() -> str:
    return f"postgresql://u:FAKE-{secrets.token_hex(8)}@h/db"


@pytest.fixture
def seen(monkeypatch):
    got = {}

    def fake_backfill(**kw):
        got.update(kw)
        return {"ok": True}

    monkeypatch.setattr(backfill_age, "backfill", fake_backfill)
    monkeypatch.delenv("MEMPALACE_POSTGRES_DSN", raising=False)
    return got


def test_the_dsn_comes_from_the_environment_without_dsn_in_argv(seen, monkeypatch):
    dsn = _fake_dsn()
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    assert backfill_age.main(["--skip-entities"]) == 0
    assert seen["dsn"] == dsn


def test_an_explicit_dsn_still_works_and_wins(seen, monkeypatch):
    from_env, from_argv = _fake_dsn(), _fake_dsn()
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", from_env)
    assert backfill_age.main(["--dsn", from_argv]) == 0
    assert seen["dsn"] == from_argv


@pytest.mark.parametrize("source", ["environment", "argv"])
def test_a_password_ending_in_an_escaped_space_reaches_backfill_unchanged(
    seen, monkeypatch, source
):
    """Review: whitespace is stripped only to test for blank. In a key/value DSN a trailing
    backslash-space is part of the password, so the value must reach backfill() byte for byte."""
    dsn = f"host=h dbname=d user=u password=FAKE-{secrets.token_hex(6)}\\ "
    if source == "environment":
        monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
        argv = []
    else:
        argv = ["--dsn", dsn]
    assert backfill_age.main(argv) == 0
    assert seen["dsn"] == dsn


@pytest.mark.parametrize("value", [None, "", "   "])
def test_no_dsn_anywhere_is_a_usage_error(seen, monkeypatch, capsys, value):
    if value is not None:
        monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", value)
    with pytest.raises(SystemExit) as exc:
        backfill_age.main([])
    assert exc.value.code == 2
    assert "MEMPALACE_POSTGRES_DSN" in capsys.readouterr().err
    assert seen == {}


# ---------------------------------------------------------------------------
# An explicit --dsn wins even when blank (review round 1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "   "])
def test_an_explicit_blank_dsn_is_a_usage_error_even_with_the_environment_set(
    seen, monkeypatch, capsys, value
):
    """``--dsn ""`` must not fall back to the environment, and whitespace must not reach backfill()."""
    dsn = _fake_dsn()
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    with pytest.raises(SystemExit) as exc:
        backfill_age.main(["--dsn", value])
    assert exc.value.code == 2
    assert seen == {}
    out = capsys.readouterr()
    assert dsn.split(":")[2].split("@")[0] not in out.out + out.err


# ---------------------------------------------------------------------------
# main() prints one fixed line on failure: never the exception's text (review round 2)
# ---------------------------------------------------------------------------


def _password(dsn: str) -> str:
    return dsn.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]


def _pieces(text: str, size: int = 4) -> set[str]:
    return {text[i : i + size] for i in range(len(text) - size + 1)}


def _assert_no_piece(secret: str, text: str) -> None:
    leaked = [p for p in _pieces(secret) if p in text]
    assert not leaked, f"{len(leaked)} four-character pieces of the secret are in the output"


@pytest.mark.parametrize(
    "argv, code",
    [
        ([], 0),  # success
        (["--dsn", ""], 2),  # the missing-DSN error, with the environment set
        (["--help"], 0),
        (["--max-entities", "not-a-number"], 2),  # a bad argument
    ],
    ids=["success", "missing-dsn", "help", "bad-argument"],
)
def test_no_path_prints_the_environment_dsn(seen, monkeypatch, capsys, argv, code):
    dsn = _fake_dsn()
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    try:
        result = backfill_age.main(argv)
    except SystemExit as exc:
        result = exc.code
    assert result == code
    out = capsys.readouterr()
    assert out.out or out.err, "each path prints something, so the absence below is not vacuous"
    _assert_no_piece(_password(dsn), out.out + out.err)


class _PsycopgLikeError(Exception):
    """Stands in for a psycopg error: the module and a ``sqlstate`` attribute are what main() reads."""

    __module__ = "psycopg.errors"

    def __init__(self, message, sqlstate):
        super().__init__(message)
        self.sqlstate = sqlstate


class _NotABackfillError(BaseException):
    pass


def _raise_with_cause(secret):
    try:
        raise ValueError(f"inner: {secret}")
    except ValueError as inner:
        raise RuntimeError("outer") from inner


def _raise_with_context(secret):
    try:
        raise ValueError(f"inner: {secret}")
    except ValueError:
        raise RuntimeError("outer while handling")  # noqa: B904 - the implicit context is the point


def _raise(exc):
    raise exc


# Each case: (how backfill() fails, given the DSN and its password; the class name main() must print).
_FAILURES = {
    "message": (
        lambda dsn, pw: _raise(RuntimeError(f"connection to {dsn} failed")),
        "RuntimeError",
    ),
    "args": (lambda dsn, pw: _raise(RuntimeError("connect", pw, {"dsn": dsn})), "RuntimeError"),
    "cause": (lambda dsn, pw: _raise_with_cause(pw), "RuntimeError"),
    "context": (lambda dsn, pw: _raise_with_context(dsn), "RuntimeError"),
    "repr-with-newline": (
        lambda dsn, pw: _raise(RuntimeError(f"bad password {pw + chr(10) + pw[::-1]!r}")),
        "RuntimeError",
    ),
    "system-exit": (lambda dsn, pw: _raise(SystemExit(f"giving up on {dsn}")), "SystemExit"),
    "base-exception": (lambda dsn, pw: _raise(_NotABackfillError(pw)), "_NotABackfillError"),
}


@pytest.mark.parametrize("case", sorted(_FAILURES))
def test_a_failure_prints_only_its_class_name(monkeypatch, capsys, case):
    dsn = _fake_dsn()
    password = _password(dsn)
    fail, name = _FAILURES[case]
    monkeypatch.setattr(backfill_age, "backfill", lambda **kw: fail(kw["dsn"], password))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1

    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == f"backfill-age failed: {name} (details withheld: they can quote the DSN)\n"
    for secret in (password, password[::-1]):
        _assert_no_piece(secret, out.out + out.err)


def test_a_psycopg_error_adds_its_sqlstate_and_nothing_else(monkeypatch, capsys):
    dsn = _fake_dsn()
    password = _password(dsn)
    monkeypatch.setattr(
        backfill_age,
        "backfill",
        lambda **kw: _raise(
            _PsycopgLikeError(f'password authentication failed: "{password}"', "28P01")
        ),
    )
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1

    err = capsys.readouterr().err
    assert err == (
        "backfill-age failed: _PsycopgLikeError (SQLSTATE 28P01) (details withheld: they can quote the DSN)\n"
    )
    _assert_no_piece(password, err)


@pytest.mark.parametrize(
    "module, sqlstate",
    [("psycopg.errors", None), ("psycopg.errors", "FAKE-not-a-sqlstate"), ("elsewhere", "28P01")],
    ids=["no-sqlstate", "malformed-sqlstate", "not-psycopg"],
)
def test_a_sqlstate_is_printed_only_from_psycopg_and_only_in_its_shape(
    monkeypatch, capsys, module, sqlstate
):
    dsn = _fake_dsn()
    error = _PsycopgLikeError(_password(dsn), sqlstate)
    monkeypatch.setattr(type(error), "__module__", module)
    monkeypatch.setattr(backfill_age, "backfill", lambda **kw: _raise(error))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1

    err = capsys.readouterr().err
    assert "SQLSTATE" not in err
    _assert_no_piece(_password(dsn), err)


def test_a_keyboard_interrupt_is_raised_again_empty_and_without_its_context(monkeypatch, capsys):
    dsn = _fake_dsn()
    password = _password(dsn)

    def interrupted(**kw):
        try:
            raise ValueError(f"inner: {kw['dsn']}")
        except ValueError:
            raise KeyboardInterrupt(password)  # noqa: B904 - the implicit context is the point

    monkeypatch.setattr(backfill_age, "backfill", interrupted)
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    with pytest.raises(KeyboardInterrupt) as raised:
        backfill_age.main([])

    assert raised.value.args == ()
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True
    err = capsys.readouterr().err
    assert (
        err == "backfill-age failed: KeyboardInterrupt (details withheld: they can quote the DSN)\n"
    )
    _assert_no_piece(password, err)


_CHILD = """
import os, sys
from mempalace import backfill_age

def fail(**kw):
    kind = os.environ["FAIL_KIND"]
    try:
        raise ValueError(kw["dsn"])
    except ValueError:
        if kind == "keyboard-interrupt":
            raise KeyboardInterrupt(kw["dsn"])
        if kind == "system-exit":
            raise SystemExit(kw["dsn"])
        raise RuntimeError(kw["dsn"])

backfill_age.backfill = fail
sys.exit(backfill_age.main([]))
"""


@pytest.mark.parametrize("kind", ["runtime-error", "system-exit", "keyboard-interrupt"])
def test_nothing_the_interpreter_prints_at_exit_carries_the_password(tmp_path, kind):
    """End to end, in a child interpreter: what the interpreter itself prints for an uncaught
    exception (a re-raised KeyboardInterrupt) is checked as well as what main() prints."""
    dsn = _fake_dsn()
    script = tmp_path / "child.py"
    script.write_text(_CHILD)
    repo = Path(backfill_age.__file__).resolve().parent.parent
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(repo),
        "MEMPALACE_POSTGRES_DSN": dsn,
        "FAIL_KIND": kind,
    }
    done = subprocess.run(
        [sys.executable, str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert done.returncode != 0
    assert (
        f"backfill-age failed: {'KeyboardInterrupt' if kind == 'keyboard-interrupt' else ''}"
        in done.stderr
    )
    _assert_no_piece(_password(dsn), done.stdout + done.stderr)


@pytest.mark.parametrize("where", ["userinfo", "query"])
def test_a_real_driver_error_that_quotes_the_password_is_not_printed(monkeypatch, capsys, where):
    """psycopg 3 quotes the password of a URI with a malformed percent-escape in its error message."""
    pytest.importorskip("psycopg")
    password = f"FAKE-{secrets.token_hex(8)}%zz{secrets.token_hex(3)}"
    dsn = (
        f"postgresql://u:{password}@127.0.0.1:1/db?connect_timeout=2"
        if where == "userinfo"
        else f"postgresql://u@127.0.0.1:1/db?password={password}&connect_timeout=2"
    )
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main(["--skip-entities", "--skip-palace"]) == 1

    out = capsys.readouterr()
    assert out.err.startswith("backfill-age failed: ProgrammingError")
    for spelling in (password, password.replace("%zz", "")):
        _assert_no_piece(spelling, out.out + out.err)
