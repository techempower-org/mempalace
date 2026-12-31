"""``scripts/normalize_filed_at.py`` on a Postgres palace (mempalace#506).

Runs only against a throwaway database: set ``TEST_POSTGRES_DSN`` (as the CI postgres job does). Each test makes and
drops its own table.
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    POSTGRES_DSN is None, reason="set TEST_POSTGRES_DSN to run postgres backend tests"
)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "normalize_filed_at.py"
LA = ZoneInfo("America/Los_Angeles")
ROWS = {
    "a_local": {"filed_at": "2026-07-07T15:33:54.926000"},
    "b_z": {"filed_at": "2026-07-07T22:33:54.926Z"},
    "c_offset": {"filed_at": "2026-01-05T08:00:00+00:00"},
    "d_missing": {"wing": "w"},
    "e_odd": {"filed_at": "not-a-time"},
}


@pytest.fixture
def script():
    spec = importlib.util.spec_from_file_location("normalize_filed_at", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def palace(script):
    import psycopg

    table = f"t506_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(POSTGRES_DSN) as conn:
        conn.execute(f"CREATE TABLE {table} (id text PRIMARY KEY, metadata jsonb DEFAULT '{{}}')")
        for drawer_id, meta in ROWS.items():
            conn.execute(
                f"INSERT INTO {table} VALUES (%s, %s::jsonb)", (drawer_id, json.dumps(meta))
            )
        conn.commit()
    try:
        yield table
    finally:
        with psycopg.connect(POSTGRES_DSN) as conn:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.commit()


def _meta(table):
    import psycopg

    with psycopg.connect(POSTGRES_DSN) as conn:
        return dict(conn.execute(f"SELECT id, metadata FROM {table} ORDER BY id").fetchall())


def test_count_reads_each_form_in_a_read_only_session(script, palace):
    with script._connect(POSTGRES_DSN, read_only=True, timeout_ms=10_000) as conn:
        assert conn.execute("SHOW default_transaction_read_only").fetchone()[0] == "on"
        conn.rollback()
        counts = script.count(conn, palace)
    assert counts == {
        "total": 5,
        "missing": 1,
        "utc_z": 1,
        "utc_offset": 1,
        "naive_local": 1,
        "other": 1,
    }


def test_a_dry_run_changes_nothing(script, palace):
    before = _meta(palace)
    with script._connect(POSTGRES_DSN, read_only=True, timeout_ms=10_000) as conn:
        result = script.migrate(conn, palace, LA, apply=False, batch=1)
    assert result["aware"] == 2 and result["changed"] == 2
    assert _meta(palace) == before


def test_migrate_converts_the_utc_rows_keeps_the_old_value_and_reruns_as_a_no_op(script, palace):
    with script._connect(POSTGRES_DSN, read_only=False, timeout_ms=10_000) as conn:
        first = script.migrate(conn, palace, LA, apply=True, batch=1)
    meta = _meta(palace)
    assert first["changed"] == 2
    assert meta["b_z"] == {
        "filed_at": "2026-07-07T15:33:54.926000",
        "filed_at_before_506": "2026-07-07T22:33:54.926Z",
    }
    assert meta["c_offset"] == {
        "filed_at": "2026-01-05T00:00:00",
        "filed_at_before_506": "2026-01-05T08:00:00+00:00",
    }
    assert meta["a_local"] == ROWS["a_local"] and meta["d_missing"] == ROWS["d_missing"]
    assert meta["e_odd"] == ROWS["e_odd"]
    with script._connect(POSTGRES_DSN, read_only=False, timeout_ms=10_000) as conn:
        again = script.migrate(conn, palace, LA, apply=True, batch=1)
    assert again["aware"] == 0 and again["changed"] == 0
    assert _meta(palace) == meta


def test_a_row_rewritten_after_the_read_is_left_as_its_writer_left_it(script, palace, monkeypatch):
    import psycopg

    real = script.local_naive

    def rewrite_then_convert(value, zone):
        with psycopg.connect(POSTGRES_DSN) as other:
            other.execute(
                f"UPDATE {palace} SET metadata = jsonb_build_object('filed_at', '2026-08-01T09:00:00')"
                " WHERE id = 'b_z'"
            )
            other.commit()
        return real(value, zone)

    monkeypatch.setattr(script, "local_naive", rewrite_then_convert)
    with script._connect(POSTGRES_DSN, read_only=False, timeout_ms=10_000) as conn:
        result = script.migrate(conn, palace, LA, apply=True, batch=10)
    assert _meta(palace)["b_z"] == {"filed_at": "2026-08-01T09:00:00"}
    assert result["skipped_changed_meanwhile"] == 1


def test_apply_without_a_zone_is_refused(script, palace, monkeypatch, capsys):
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", POSTGRES_DSN)
    before = _meta(palace)
    assert script.main(["migrate", "--apply", "--table", palace]) == 2
    assert "--tz" in capsys.readouterr().err
    assert _meta(palace) == before


def test_a_table_name_that_is_not_a_plain_identifier_is_refused(script, monkeypatch):
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", POSTGRES_DSN)
    with pytest.raises(SystemExit):
        script.main(["count", "--table", "x; DROP TABLE y"])
