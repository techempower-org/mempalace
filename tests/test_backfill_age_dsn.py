"""backfill_age.main takes the DSN from MEMPALACE_POSTGRES_DSN, so a caller need not put it in argv.

A DSN in argv, password included, is readable by every local user through /proc/<pid>/cmdline. ``--dsn``
stays for compatibility and wins when given. The DSNs here are fakes built at run time.
"""

import secrets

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
# Nothing this process prints or logs carries the DSN or its password
# ---------------------------------------------------------------------------


def _password(dsn: str) -> str:
    return dsn.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]


def _assert_absent(dsn, capsys, caplog):
    out = capsys.readouterr()
    text = out.out + out.err + caplog.text
    assert _password(dsn) not in text
    assert dsn not in text
    return out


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
def test_no_path_prints_or_logs_the_environment_dsn(seen, monkeypatch, capsys, caplog, argv, code):
    dsn = _fake_dsn()
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)
    try:
        result = backfill_age.main(argv)
    except SystemExit as exc:
        result = exc.code
    assert result == code
    _assert_absent(dsn, capsys, caplog)


def test_a_failure_that_quotes_the_dsn_is_redacted_in_logs_traceback_and_summary(
    monkeypatch, capsys, caplog
):
    """Driver errors can quote the connection string; the process must not pass that on."""
    dsn = _fake_dsn()
    password = _password(dsn)

    def leaky_backfill(**kw):
        log = backfill_age.logging.getLogger("mempalace.backfill_age")
        log.warning("connecting with %s", kw["dsn"])
        try:
            raise ValueError(f"invalid connection string near {password}")
        except ValueError:
            log.exception("connect failed for %s", kw["dsn"])
        raise RuntimeError(f"connection to {kw['dsn']} failed")

    monkeypatch.setattr(backfill_age, "backfill", leaky_backfill)
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1

    out = _assert_absent(dsn, capsys, caplog)
    assert "backfill-age failed: RuntimeError" in out.err
    assert "[REDACTED]" in out.err and "[REDACTED]" in caplog.text
    assert "Traceback" in out.err, "the traceback is still printed, redacted"


def test_the_percent_decoded_password_is_redacted_too(monkeypatch, capsys, caplog):
    secret = secrets.token_hex(6)
    dsn = f"postgresql://u:FAKE%2D{secret}@h/db"

    def leaky_backfill(**kw):
        raise RuntimeError(f"auth failed for password FAKE-{secret}")

    monkeypatch.setattr(backfill_age, "backfill", leaky_backfill)
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1
    out = capsys.readouterr()
    assert secret not in out.out + out.err + caplog.text


def test_a_key_value_dsn_password_is_found():
    secret = secrets.token_hex(6)
    assert f"FAKE {secret}" in backfill_age._dsn_secrets(
        f"host=h user=u password='FAKE {secret}' dbname=d"
    )
    assert f"FAKE-{secret}" in backfill_age._dsn_secrets(f"host=h password=FAKE-{secret} dbname=d")


def test_the_redaction_filter_is_removed_after_main(seen, monkeypatch):
    import logging

    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", _fake_dsn())
    before = [list(h.filters) for h in logging.getLogger().handlers]
    backfill_age.main([])
    assert [list(h.filters) for h in logging.getLogger().handlers] == before


# ---------------------------------------------------------------------------
# The real driver: a failing connect with a fake DSN (loopback, closed port)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("suffix", ["", "%zz"], ids=["closed-port", "malformed-percent-escape"])
def test_a_real_failing_connect_never_shows_the_password(monkeypatch, capsys, caplog, suffix):
    """A malformed percent-escape makes the driver quote the password; port 1 on loopback refuses."""
    pytest.importorskip("psycopg")
    dsn = f"postgresql://u:FAKE-{secrets.token_hex(8)}{suffix}@127.0.0.1:1/db?connect_timeout=2"
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main(["--skip-entities", "--skip-palace"]) == 1

    out = capsys.readouterr()
    password = dsn.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]
    assert "backfill-age failed:" in out.err
    for leaked in (password, password.removesuffix("%zz"), dsn):
        assert leaked not in out.out + out.err + caplog.text


def test_a_logged_traceback_is_redacted_with_one_root_handler_as_in_production(monkeypatch, capsys):
    """Under pytest the root logger has several handlers; production has basicConfig's one.

    With several, a later handler's filter could hide a gap in an earlier one, so this runs main()
    with a single root handler writing to a buffer.
    """
    import io
    import logging

    dsn = _fake_dsn()
    password = _password(dsn)
    buf = io.StringIO()
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [logging.StreamHandler(buf)])

    def leaky_backfill(**kw):
        try:
            raise ValueError(f"invalid connection string near {password}")
        except ValueError:
            logging.getLogger("mempalace.backfill_age").exception("connect failed")
        return {"ok": True}

    monkeypatch.setattr(backfill_age, "backfill", leaky_backfill)
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 0
    logged = buf.getvalue()
    assert "invalid connection string near" in logged, "the traceback is still logged"
    assert password not in logged
    assert password not in "".join(capsys.readouterr())


# ---------------------------------------------------------------------------
# Review: the query-string password, and a driver that quotes only part of it
# ---------------------------------------------------------------------------


def _pieces(password: str, size: int = 4):
    return {password[i : i + size] for i in range(len(password) - size + 1)}


def _assert_no_piece(password: str, text: str):
    leaked = sorted(p for p in _pieces(password) if p in text)
    assert not leaked, f"{len(leaked)} four-character pieces of the password are in the output"


def test_query_string_passwords_are_found_every_time_they_appear():
    first, second = secrets.token_hex(6), secrets.token_hex(6)
    found = backfill_age._dsn_secrets(
        f"postgresql://u@h/db?password=FAKE-{first}&sslmode=x&password=FAKE%2D{second}"
    )
    assert f"FAKE-{first}" in found
    assert f"FAKE%2D{second}" in found and f"FAKE-{second}" in found


def test_a_password_with_reserved_characters_is_taken_up_to_the_last_at():
    secret = secrets.token_hex(6)
    assert f"FAKE/{secret}@x" in backfill_age._dsn_secrets(f"postgresql://u:FAKE/{secret}@x@h/db")


def test_a_driver_message_quoting_only_part_of_the_password_is_scrubbed(
    monkeypatch, capsys, caplog
):
    dsn = _fake_dsn()
    password = _password(dsn)

    def leaky_backfill(**kw):
        logging_ = backfill_age.logging.getLogger("mempalace.backfill_age")
        logging_.warning('invalid percent-encoded token: "%s"', password[7:])
        raise RuntimeError(f'invalid percent-encoded token: "{password[3:15]}"')

    monkeypatch.setattr(backfill_age, "backfill", leaky_backfill)
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main([]) == 1
    out = capsys.readouterr()
    text = out.out + out.err + caplog.text
    _assert_no_piece(password, text)
    assert "invalid percent-encoded token" in text, "the diagnostic itself is kept"


def test_pieces_of_the_dsn_outside_the_password_are_left_alone():
    dsn = _fake_dsn()
    text = "could not connect to postgresql server at host h"
    assert backfill_age._redact(text, backfill_age._dsn_secrets(dsn)) == text


@pytest.mark.parametrize(
    "suffix", ["", "%zz"], ids=["query-closed-port", "query-malformed-percent-escape"]
)
def test_a_real_failing_connect_with_a_query_password_never_shows_it(
    monkeypatch, capsys, caplog, suffix
):
    pytest.importorskip("psycopg")
    password = f"FAKE-{secrets.token_hex(8)}{suffix}{secrets.token_hex(3)}"
    dsn = f"postgresql://u@127.0.0.1:1/db?password={password}&connect_timeout=2"
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", dsn)

    assert backfill_age.main(["--skip-entities", "--skip-palace"]) == 1

    out = capsys.readouterr()
    assert "backfill-age failed:" in out.err
    text = out.out + out.err + caplog.text
    for spelling in (password, password.replace("%zz", "")):
        _assert_no_piece(spelling, text)
