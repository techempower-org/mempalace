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
