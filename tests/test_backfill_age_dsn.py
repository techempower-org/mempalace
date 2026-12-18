"""backfill_age.main takes the DSN from MEMPALACE_POSTGRES_DSN, so a caller need not put it in argv.

A DSN in argv, password included, is readable by every local user through /proc/<pid>/cmdline. ``--dsn``
stays for compatibility and wins when given. The DSNs here are fakes built at run time.
"""

import os
import secrets
import subprocess
import signal
import sys
import traceback
import types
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
    # A smoke check: these paths print independently of the DSN, so this shows only that none of them
    # echoes it. The failure tests below are the ones that feed the secret to an output path.
    assert out.out or out.err
    _assert_no_piece(_password(dsn), out.out + out.err)


LINE_TAIL = " (details withheld: they can quote the DSN)"
FALLBACK = "backfill-age failed (details withheld)"


def _error_in(monkeypatch, module_name, *, name="DriverError", sqlstate=None, register=True):
    """An exception class defined in ``module_name`` (a fake module put in sys.modules), with an optional
    ``sqlstate``. ``register=False`` leaves it off the module, so only its ``__module__`` claims it."""
    module = types.ModuleType(module_name)
    monkeypatch.setitem(sys.modules, module_name, module)
    cls = type(name, (Exception,), {"__module__": module_name, "sqlstate": sqlstate})
    if register:
        setattr(module, name, cls)
    return cls


def _fail_with(monkeypatch, exc, dsn=None):
    dsn = dsn or _fake_dsn()
    monkeypatch.setattr(backfill_age, "backfill", lambda **kw: _raise(exc))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    return dsn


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
    # Defined in this test module, so its name is not trusted: the generic label is printed.
    "base-exception": (lambda dsn, pw: _raise(_NotABackfillError(pw)), "Exception"),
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
    assert out.err == f"backfill-age failed: {name}{LINE_TAIL}\n"
    for secret in (password, password[::-1]):
        _assert_no_piece(secret, out.out + out.err)


def test_a_psycopg_error_adds_its_sqlstate_and_nothing_else(monkeypatch, capsys):
    error = _error_in(monkeypatch, "psycopg.fake_errors", sqlstate="28P01")
    dsn = _fake_dsn()
    # The DSN the backfill gets is the one the error quotes, so the absence check below means something.
    _fail_with(monkeypatch, error(f"password authentication failed for {dsn}"), dsn=dsn)
    assert backfill_age.main([]) == 1
    err = capsys.readouterr().err
    assert err == f"backfill-age failed: DriverError (SQLSTATE 28P01){LINE_TAIL}\n"
    _assert_no_piece(_password(dsn), err)


def test_a_real_psycopg_error_class_is_trusted(monkeypatch, capsys):
    errors = pytest.importorskip("psycopg.errors")
    _fail_with(monkeypatch, errors.InvalidPassword("FAKE-message"))
    assert backfill_age.main([]) == 1
    assert (
        capsys.readouterr().err
        == f"backfill-age failed: InvalidPassword (SQLSTATE 28P01){LINE_TAIL}\n"
    )


@pytest.mark.parametrize(
    "sqlstate",
    ["28P01secret", "28P01\n", "28p01", "2801", "28P011", "", 28501, b"28P01", None],
    ids=["suffix", "newline", "lowercase", "short", "long", "empty", "int", "bytes", "none"],
)
def test_a_sqlstate_is_printed_only_in_its_exact_shape(monkeypatch, capsys, sqlstate):
    error = _error_in(monkeypatch, "psycopg.fake_errors", sqlstate=sqlstate)
    _fail_with(monkeypatch, error("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: DriverError{LINE_TAIL}\n"


def test_only_a_psycopg_class_gets_a_sqlstate(monkeypatch, capsys):
    error = _error_in(monkeypatch, "mempalace.fake_errors", sqlstate="28P01")
    _fail_with(monkeypatch, error("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: DriverError{LINE_TAIL}\n"


def test_a_str_subclass_sqlstate_is_not_printed(monkeypatch, capsys):
    class Shaped(str):
        def __format__(self, spec):
            return "FAKE-leaked"

    error = _error_in(monkeypatch, "psycopg.fake_errors", sqlstate=Shaped("28P01"))
    _fail_with(monkeypatch, error("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: DriverError{LINE_TAIL}\n"


@pytest.mark.parametrize(
    "module_name, register",
    [
        ("psycopg_unrelated", True),  # a lookalike package, not psycopg's namespace
        ("elsewhere.errors", True),
        (
            "psycopg.fake_errors",
            False,
        ),  # claims psycopg in __module__ but is not the module's attribute
        ("builtins", False),  # claims builtins the same way
    ],
    ids=["lookalike-package", "other-package", "spoofed-psycopg", "spoofed-builtins"],
)
def test_an_untrusted_class_gets_the_generic_label_and_no_sqlstate(
    monkeypatch, capsys, module_name, register
):
    if module_name == "builtins":
        cls = type("DriverError", (Exception,), {"__module__": "builtins", "sqlstate": "28P01"})
    else:
        cls = _error_in(monkeypatch, module_name, sqlstate="28P01", register=register)
    _fail_with(monkeypatch, cls("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: Exception{LINE_TAIL}\n"


def test_a_class_whose_name_carries_the_password_is_not_named(monkeypatch, capsys):
    dsn = _fake_dsn()
    password = _password(dsn)
    failure = type("Failure_" + password.replace("-", "_"), (Exception,), {})
    monkeypatch.setattr(backfill_age, "backfill", lambda **kw: _raise(failure("x")))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    assert backfill_age.main([]) == 1
    err = capsys.readouterr().err
    assert err == f"backfill-age failed: Exception{LINE_TAIL}\n"
    _assert_no_piece(password.replace("-", "_"), err)


def test_a_trusted_module_attribute_with_an_odd_name_is_not_named(monkeypatch, capsys):
    error = _error_in(monkeypatch, "mempalace.fake_errors", name="Driver Error\nFAKE")
    _fail_with(monkeypatch, error("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: Exception{LINE_TAIL}\n"


def test_a_sqlstate_that_raises_gives_the_fallback_line(monkeypatch, capsys):
    dsn = _fake_dsn()

    class DriverError(Exception):
        __module__ = "psycopg.fake_errors"

        @property
        def sqlstate(self):
            raise RuntimeError(f"metadata unavailable for {dsn}")

    module = types.ModuleType("psycopg.fake_errors")
    module.DriverError = DriverError
    monkeypatch.setitem(sys.modules, "psycopg.fake_errors", module)
    monkeypatch.setattr(backfill_age, "backfill", lambda **kw: _raise(DriverError(kw["dsn"])))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1
    err = capsys.readouterr().err
    assert err == FALLBACK + "\n"
    _assert_no_piece(_password(dsn), err)


class _NotAnException(BaseException):
    """Not an Exception: a formatter guarded by ``except Exception`` would let it out."""


@pytest.mark.parametrize(
    "raised", [_NotAnException, KeyboardInterrupt, SystemExit], ids=lambda c: c.__name__
)
def test_a_sqlstate_raising_a_non_exception_gives_the_fallback_line(monkeypatch, capsys, raised):
    """Fail closed: even a KeyboardInterrupt or SystemExit raised while reading the error gives the literal
    line and status 1. Only an interrupt from the backfill itself is raised again."""
    dsn = _fake_dsn()

    class DriverError(Exception):
        __module__ = "psycopg.fake_errors"

        @property
        def sqlstate(self):
            raise raised(f"metadata unavailable for {dsn}")

    module = types.ModuleType("psycopg.fake_errors")
    module.DriverError = DriverError
    monkeypatch.setitem(sys.modules, "psycopg.fake_errors", module)
    monkeypatch.setattr(backfill_age, "backfill", lambda **kw: _raise(DriverError(kw["dsn"])))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    try:
        status = backfill_age.main([])
    except BaseException as escaped:  # noqa: BLE001 - an escaped KeyboardInterrupt would stop pytest itself
        pytest.fail(f"{type(escaped).__name__} escaped main()")
    assert status == 1
    err = capsys.readouterr().err
    assert err == FALLBACK + "\n"
    _assert_no_piece(_password(dsn), err)


def test_a_trusted_class_name_longer_than_64_characters_is_not_named(monkeypatch, capsys):
    long_name = "DriverError" + "X" * 54  # 65 characters, a valid identifier
    assert len(long_name) == 65
    error = _error_in(monkeypatch, "mempalace.fake_errors", name=long_name)
    _fail_with(monkeypatch, error("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: Exception{LINE_TAIL}\n"


def test_a_trusted_class_name_of_64_characters_is_named(monkeypatch, capsys):
    name = "DriverError" + "X" * 53
    assert len(name) == 64
    error = _error_in(monkeypatch, "mempalace.fake_errors", name=name)
    _fail_with(monkeypatch, error("x"))
    assert backfill_age.main([]) == 1
    assert capsys.readouterr().err == f"backfill-age failed: {name}{LINE_TAIL}\n"


class _BrokenStderr:
    def write(self, text):
        raise OSError("stderr is gone")

    def flush(self):
        pass


def test_a_failing_stderr_write_does_not_carry_the_original_out(monkeypatch):
    """The line is printed outside the except block: an error from printing it has no context."""
    dsn = _fake_dsn()
    monkeypatch.setattr(
        backfill_age, "backfill", lambda **kw: _raise(RuntimeError(f"connect to {kw['dsn']}"))
    )
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    monkeypatch.setattr(sys, "stderr", _BrokenStderr())

    with pytest.raises(OSError) as raised:
        backfill_age.main([])

    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    rendered = "".join(traceback.format_exception(raised.value))
    _assert_no_piece(_password(dsn), rendered)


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
    # Raised outside the except block, so there is no context to suppress in the first place.
    assert raised.value.__context__ is None
    err = capsys.readouterr().err
    assert (
        err == "backfill-age failed: KeyboardInterrupt (details withheld: they can quote the DSN)\n"
    )
    _assert_no_piece(password, err)


_CHILD = """
import os, sys, types
from mempalace import backfill_age


class DriverError(Exception):
    __module__ = "psycopg.fake_errors"

    @property
    def sqlstate(self):
        raise RuntimeError("metadata unavailable: " + os.environ["MEMPALACE_POSTGRES_DSN"])


fake = types.ModuleType("psycopg.fake_errors")
fake.DriverError = DriverError
sys.modules["psycopg.fake_errors"] = fake


def fail(**kw):
    kind = os.environ["FAIL_KIND"]
    if kind == "raising-sqlstate":
        raise DriverError(kw["dsn"])
    if kind == "secret-class-name":
        raise type("Failure_" + kw["dsn"].split(":")[2].split("@")[0].replace("-", "_"), (Exception,), {})("x")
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

_TAIL = " (details withheld: they can quote the DSN)\n"
# An uncaught KeyboardInterrupt ends the interpreter by SIGINT on POSIX, which the parent sees as
# -SIGINT (-2). On Windows, CPython exits with STATUS_CONTROL_C_EXIT (0xC000013A): CPython's own
# behaviour (since 3.8), not something this module sets, and not run here (the Windows job is dispatch-only).
_INTERRUPTED = 0xC000013A if sys.platform == "win32" else -signal.SIGINT

# kind: (exact first stderr line, exit status). For a KeyboardInterrupt the interpreter then prints a
# traceback for the fresh, empty KeyboardInterrupt.
_CHILD_CASES = {
    "runtime-error": ("backfill-age failed: RuntimeError" + _TAIL, 1),
    "system-exit": ("backfill-age failed: SystemExit" + _TAIL, 1),
    "raising-sqlstate": ("backfill-age failed (details withheld)\n", 1),
    "secret-class-name": ("backfill-age failed: Exception" + _TAIL, 1),
    "keyboard-interrupt": ("backfill-age failed: KeyboardInterrupt" + _TAIL, _INTERRUPTED),
}


@pytest.mark.parametrize("kind", sorted(_CHILD_CASES))
def test_nothing_the_interpreter_prints_at_exit_carries_the_password(tmp_path, kind):
    """End to end, in a child interpreter: what the interpreter itself prints for an uncaught
    exception is checked as well as what main() prints."""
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

    line, status = _CHILD_CASES[kind]
    assert done.returncode == status
    assert done.stdout == ""
    if kind == "keyboard-interrupt":
        assert done.stderr.startswith(line)
        assert done.stderr.rstrip().endswith("\nKeyboardInterrupt"), (
            "a bare KeyboardInterrupt, no message"
        )
    else:
        assert done.stderr == line
    password = _password(dsn)
    for secret in (password, password.replace("-", "_")):
        _assert_no_piece(secret, done.stdout + done.stderr)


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
