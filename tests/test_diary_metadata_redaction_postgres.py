"""A diary entry's metadata gets the same redaction as its text, on the postgres backend.

``tool_diary_write`` keeps an AAAK-shaped entry verbatim in the ``aaak_source`` metadata value,
next to the expanded document. That value is the whole entry, so a vault-listed value inside it
must be redacted exactly as it is in the document: on the one-row path and on the chunked path
(every chunk carries the same metadata). The check reads the stored rows straight from the
table, every column, so no reader's own filtering can hide what was written.

Runs only against a throwaway database: set ``TEST_POSTGRES_DSN`` (as the CI postgres job does).
"""

from __future__ import annotations

import json
import os
import secrets

import pytest

from mempalace import redact as R

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    POSTGRES_DSN is None, reason="set TEST_POSTGRES_DSN to run postgres backend tests"
)

# Built at run time, as in test_redact_vault_hashes: a plain lower-case value that no shape takes,
# so only the vault-hash pass can catch it.
LISTED = "copper" + "lantern" + "ninety"
KEY = bytes(range(32))
GONE = "[redacted vault listed]"


@pytest.fixture
def pg_diary(tmp_path, monkeypatch, kg):
    """tool_diary_write on a postgres collection of its own, with a vault hash list holding LISTED."""
    from mempalace import mcp_server
    from mempalace.config import MempalaceConfig

    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    palace = tmp_path / "palace"
    palace.mkdir()
    table = f"diary_redact_{secrets.token_hex(6)}"
    (cfg / "config.json").write_text(
        json.dumps({"palace_path": str(palace), "backend": "postgres", "secret_vault_hashes": True})
    )
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(R.VAULT_HASHES_HEADER + "\n" + R.vault_hash(KEY, LISTED) + "\n")
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", POSTGRES_DSN)
    monkeypatch.setenv("MEMPALACE_COLLECTION_NAME", table)
    R._cache["key"] = None

    config = MempalaceConfig(config_dir=str(cfg))
    assert config.backend == "postgres"
    monkeypatch.setattr(mcp_server, "_config", config)
    monkeypatch.setattr(mcp_server, "_get_kg", lambda *a, **kw: kg)
    monkeypatch.setattr(mcp_server, "_collection_cache", None)
    monkeypatch.setattr(mcp_server, "_postgres_backend_cache", None)

    written: list[str] = []
    yield config, table, written

    col = mcp_server._collection_cache
    if col is not None and written:
        col.delete(ids=written)
    R._cache["key"] = None


def _aaak(body_words: int) -> str:
    """An AAAK-shaped entry (pipe fields with a FAM: prefix) holding LISTED once, near the middle."""
    filler = " ".join(f"step{i}" for i in range(body_words))
    half = len(filler) // 2
    return f"SESSION:2026-12-28|{filler[:half]} {LISTED} {filler[half:]}|FAM: ALC|★★★"


def _stored_rows(table: str, ids: list[str]) -> list[tuple[str, str]]:
    """Every stored row of these ids as (document, metadata as JSON text): read from the table itself."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(POSTGRES_DSN) as conn:
        rows = conn.execute(
            sql.SQL("SELECT document, metadata::text FROM {} WHERE id = ANY(%s)").format(
                sql.Identifier(table)
            ),
            (ids,),
        ).fetchall()
    return rows


def _write_and_read(config, table, written, entry):
    from mempalace.mcp_server import tool_diary_write
    from mempalace.dialect import looks_like_aaak

    assert looks_like_aaak(entry)
    result = tool_diary_write(agent_name="TestAgent", entry=entry, topic="status")
    assert result["success"] is True, result
    ids = result.get("chunk_ids") or [result["entry_id"]]
    written.extend(ids)
    rows = _stored_rows(table, ids)
    assert len(rows) == len(ids) == result["chunks"]
    return result, rows


def test_one_row_diary_entry_metadata_is_redacted(pg_diary):
    config, table, written = pg_diary
    entry = _aaak(20)
    assert len(entry) <= config.chunk_size

    _result, rows = _write_and_read(config, table, written, entry)

    ((document, metadata),) = rows
    meta = json.loads(metadata)
    assert "aaak_source" in meta  # the AAAK path ran, so the raw entry went into metadata
    assert LISTED not in document
    assert LISTED not in metadata, "a metadata value holds the listed value"
    assert GONE in meta["aaak_source"] and GONE in document


def test_chunked_diary_entry_metadata_is_redacted(pg_diary):
    config, table, written = pg_diary
    entry = _aaak(config.chunk_size // 3)
    assert len(entry) > config.chunk_size

    result, rows = _write_and_read(config, table, written, entry)

    assert result["chunks"] > 1
    for document, metadata in rows:
        meta = json.loads(metadata)
        assert "aaak_source" in meta
        assert LISTED not in document
        assert LISTED not in metadata, "a chunk's metadata holds the listed value"
        assert GONE in meta["aaak_source"]
    assert any(GONE in document for document, _m in rows)


def test_the_list_is_what_redacts_here(pg_diary):
    """Control: with LISTED off the list, the same entry stores it. Without this, a green above
    could come from some other pass (or no AAAK path) rather than the vault-hash pass."""
    config, table, written = pg_diary
    lp = os.path.join(os.environ["MEMPALACE_CONFIG_DIR"], R.VAULT_HASHES_FILE)
    with open(lp, "w") as f:
        f.write(R.VAULT_HASHES_HEADER + "\n" + R.vault_hash(KEY, "some" + "other" + "value") + "\n")
    R._cache["key"] = None

    _result, rows = _write_and_read(config, table, written, _aaak(20))

    ((_document, metadata),) = rows
    assert LISTED in json.loads(metadata)["aaak_source"]
