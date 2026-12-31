"""A diary write on postgres stores its row or reports a failure (Flow 60c93fdc).

A statement timeout used to be taken for a dead connection: the backend dropped a healthy connection and ran the
statement again. Whatever stops the statement, ``success`` must mean the row is in the table. Each check reads the
table over a connection of its own.

Runs only against a throwaway database: set ``TEST_POSTGRES_DSN`` (as the CI postgres job does).
"""

from __future__ import annotations

import json
import logging
import os
import secrets

import pytest

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    POSTGRES_DSN is None, reason="set TEST_POSTGRES_DSN to run postgres backend tests"
)

TIMEOUT_MS = 1500
SHORT = "A short diary entry, one row."
LONG = "A long diary entry, several rows. " * 100


@pytest.fixture
def pg_diary(tmp_path, monkeypatch, kg):
    """(collection, table): tool_diary_write on a postgres table of its own. Every session it opens, a reconnected one
    too, has a statement_timeout: it is in the DSN."""
    import psycopg
    from psycopg import sql

    from mempalace import mcp_server
    from mempalace.config import MempalaceConfig
    from mempalace.knowledge_graph_age import dsn_with_statement_timeout

    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    palace = tmp_path / "palace"
    palace.mkdir()
    table = f"diary_store_{secrets.token_hex(6)}"
    (cfg / "config.json").write_text(
        json.dumps({"palace_path": str(palace), "backend": "postgres"})
    )
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv(
        "MEMPALACE_POSTGRES_DSN", dsn_with_statement_timeout(POSTGRES_DSN, TIMEOUT_MS)
    )
    monkeypatch.setenv("MEMPALACE_COLLECTION_NAME", table)
    monkeypatch.setattr(mcp_server, "_config", MempalaceConfig(config_dir=str(cfg)))
    monkeypatch.setattr(mcp_server, "_get_kg", lambda *a, **kw: kg)
    monkeypatch.setattr(mcp_server, "_collection_cache", None)
    monkeypatch.setattr(mcp_server, "_postgres_backend_cache", None)

    first = mcp_server.tool_diary_write(agent_name="TestAgent", entry="sets the table up")
    assert first["success"] is True, first
    yield mcp_server._collection_cache, table

    with psycopg.connect(POSTGRES_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(table)))


def _count(table: str) -> int:
    import psycopg
    from psycopg import sql

    with psycopg.connect(POSTGRES_DSN) as conn:
        return conn.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        ).fetchone()[0]


def _backend_pid(col) -> int:
    with col._get_conn().cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        return cur.fetchone()[0]


@pytest.mark.parametrize("entry", [SHORT, LONG], ids=["one-row", "chunked"])
def test_statement_timeout_fails_the_diary_write_once_and_says_so(pg_diary, caplog, entry):
    import psycopg
    from psycopg import sql

    from mempalace.mcp_server import tool_diary_write

    col, table = pg_diary
    pid = _backend_pid(col)
    caplog.set_level(logging.INFO)
    with psycopg.connect(POSTGRES_DSN) as blocker:
        blocker.execute(
            sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(sql.Identifier(table))
        )
        result = tool_diary_write(agent_name="TestAgent", entry=entry)

    assert result["success"] is False, result
    assert "statement timeout" in result["error"]
    assert "Diary entry: " not in caplog.text
    assert _count(table) == 1  # the row of the setup write alone
    assert _backend_pid(col) == pid, "a healthy connection was dropped and the statement run again"

    again = tool_diary_write(agent_name="TestAgent", entry=entry)
    assert again["success"] is True, again
    assert _count(table) == 1 + again["chunks"]


@pytest.mark.parametrize("entry", [SHORT, LONG], ids=["one-row", "chunked"])
def test_dead_connection_still_stores_the_diary_entry(pg_diary, entry):
    import psycopg

    from mempalace.mcp_server import tool_diary_write

    col, table = pg_diary
    pid = _backend_pid(col)
    with psycopg.connect(POSTGRES_DSN, autocommit=True) as conn:
        assert conn.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,)).fetchone()[0]

    result = tool_diary_write(agent_name="TestAgent", entry=entry)

    assert result["success"] is True, result
    assert _count(table) == 1 + result["chunks"]
    assert _backend_pid(col) != pid
