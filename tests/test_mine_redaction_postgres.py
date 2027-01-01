"""What a mine stores on the postgres backend holds no vault-listed value: every table, every column.

The mine runs as the child the palace daemon starts, ``mempalace mine <dir> --mode convos|projects --wing W``,
in a subprocess with its own config dir: a postgres backend, ``secret_vault_hashes`` on, and a vault hash
list holding one value built at run time (as ``test_redact_vault_hashes`` builds one). The source holds that
value in several places. Each test gets a database of its own, and afterwards every row of every table in it
(drawers, closets, side tables) is read as text: none may hold the value. A control with the value off the
list sees it stored, so a green comes from the vault-hash pass.

Runs only against a throwaway database server: set ``TEST_POSTGRES_DSN`` (as the CI postgres job does).
``--direct`` and a private HOME keep the child off any running daemon and any real config.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mempalace import redact as R

POSTGRES_DSN = os.environ.get("TEST_POSTGRES_DSN")
pytestmark = pytest.mark.skipif(
    POSTGRES_DSN is None, reason="set TEST_POSTGRES_DSN to run postgres backend tests"
)

# Built at run time: a plain lower-case value no shape takes, so only the vault-hash pass can catch it.
LISTED = "amber" + "willow" + "thirty"
KEY = bytes(range(32))
GONE = "[redacted vault listed]"
MEMPALACE = str(Path(sys.executable).with_name("mempalace"))


@pytest.fixture
def pg_db():
    """A database of its own on the test server, with the extensions the backend uses."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    name = f"mine_redact_{secrets.token_hex(6)}"
    with psycopg.connect(POSTGRES_DSN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    dsn = make_conninfo(POSTGRES_DSN, dbname=name)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        try:
            conn.execute("CREATE EXTENSION IF NOT EXISTS age")
        except psycopg.Error:
            pass  # the knowledge graph is not what this checks
    yield dsn
    with psycopg.connect(POSTGRES_DSN, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _config(tmp_path: Path, listed: str) -> Path:
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    (cfg / "config.json").write_text(
        json.dumps(
            {
                "palace_path": str(tmp_path / "palace"),
                "backend": "postgres",
                "secret_vault_hashes": True,
            }
        )
    )
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(R.VAULT_HASHES_HEADER + "\n" + R.vault_hash(KEY, listed) + "\n")
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    return cfg


def _mine(tmp_path: Path, dsn: str, source: Path, mode: str, listed: str = LISTED):
    """``mempalace mine`` as the daemon's child runs it, against this test's config and database."""
    cfg = _config(tmp_path, listed)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (tmp_path / "palace").mkdir(exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "MEMPALACE_CONFIG_DIR": str(cfg),
        "MEMPALACE_BACKEND": "postgres",
        "MEMPALACE_POSTGRES_DSN": dsn,
        "MEMPALACE_PALACE_PATH": str(tmp_path / "palace"),
    }
    for name in ("HF_HOME", "HF_HUB_OFFLINE", "XDG_CACHE_HOME", "TMPDIR"):
        if name in os.environ:
            env[name] = os.environ[name]
    done = subprocess.run(
        [MEMPALACE, "mine", str(source), "--mode", mode, "--wing", "srv", "--direct"],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, (done.returncode, done.stderr[-2000:])
    return done


def _every_row(dsn: str):
    """(table, row as text) for every row of every ordinary table outside the system schemas."""
    import psycopg
    from psycopg import sql

    out = []
    with psycopg.connect(dsn) as conn:
        tables = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_type = 'BASE TABLE' "
            "AND table_schema NOT IN ('pg_catalog', 'information_schema', 'ag_catalog')"
        ).fetchall()
        for schema, table in tables:
            rows = conn.execute(
                sql.SQL("SELECT t::text FROM {}.{} AS t").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            ).fetchall()
            out.extend((f"{schema}.{table}", r[0]) for r in rows)
    return out


def _turn(kind: str, text: str, n: int, cwd: str) -> str:
    content = text if kind == "user" else [{"type": "text", "text": text}]
    return json.dumps(
        {
            "type": kind,
            "message": {"role": kind, "content": content},
            "timestamp": f"2026-12-28T10:{n:02d}:00.000Z",
            "sessionId": "0b5e7d3a-1111-4222-8333-944455556666",
            "cwd": cwd,
            "uuid": f"00000000-0000-4000-8000-{n:012d}",
        }
    )


def _transcript(tmp_path: Path) -> Path:
    """A Claude Code session file holding LISTED in user and assistant text, and as a directory of its
    path and of the session's cwd (so it reaches metadata too)."""
    d = tmp_path / "sessions" / LISTED / "-home-user-proj"
    d.mkdir(parents=True)
    filler = " ".join(f"word{i}" for i in range(60))
    turns = [
        ("user", f"please set up the build, the login is {LISTED} for now. {filler}"),
        ("assistant", f"Done. I used {LISTED} as the login and wrote the notes. {filler}"),
        ("user", f"now run the tests and tell me what failed. {filler}"),
        ("assistant", f"All tests passed; the config still names {LISTED}. {filler}"),
        ("user", f"thanks, write it up. {filler}"),
        ("assistant", f"Written up in the notes file. {filler}"),
    ]
    f = d / "session.jsonl"
    f.write_text(
        "".join(
            _turn(k, t, i, f"/home/user/{LISTED}/proj") + "\n" for i, (k, t) in enumerate(turns)
        ),
        encoding="utf-8",
    )
    return f


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / LISTED).mkdir(parents=True)  # a directory on the path: it reaches metadata
    filler = "".join(f"line {i} of the build notes\n" for i in range(40))
    (root / LISTED / "notes.md").write_text(
        f"# Build notes\n\nThe login is {LISTED} for now.\n\n{filler}\npassword {LISTED}\n",
        encoding="utf-8",
    )
    return root


def _assert_clean(dsn: str):
    rows = _every_row(dsn)
    assert rows, "the mine stored nothing: the check would be vacuous"
    held = sorted({table for table, text in rows if LISTED in text})
    assert held == [], f"tables holding the listed value: {held}"
    assert any(GONE in text for _t, text in rows)
    return rows


def test_a_convos_mine_stores_no_listed_value(tmp_path, pg_db):
    _mine(tmp_path, pg_db, _transcript(tmp_path), "convos")
    _assert_clean(pg_db)


def test_a_convos_mine_of_the_directory_stores_no_listed_value(tmp_path, pg_db):
    _transcript(tmp_path)
    _mine(tmp_path, pg_db, tmp_path / "sessions", "convos")
    _assert_clean(pg_db)


def test_a_projects_mine_stores_no_listed_value(tmp_path, pg_db):
    _mine(tmp_path, pg_db, _project(tmp_path), "projects")
    _assert_clean(pg_db)


def test_a_listed_value_a_later_rule_cuts_free_is_not_stored(tmp_path, pg_db):
    """LISTED glued after a one-time code and after a PIN: the hash pass sees one token, the code and PIN rules
    then cut the digits off, and LISTED stood alone in what was stored."""
    d = tmp_path / "sessions" / "-home-user-proj"
    d.mkdir(parents=True)
    filler = " ".join(f"word{i}" for i in range(60))
    turns = [
        ("user", f"the sign-in page says: your verification code 482113{LISTED} expires. {filler}"),
        ("assistant", f"Noted. The notice also says Your PIN 4821{LISTED} was set. {filler}"),
        ("user", f"thanks, write it up. {filler}"),
        ("assistant", f"Written up in the notes file. {filler}"),
    ]
    f = d / "session.jsonl"
    f.write_text(
        "".join(_turn(k, t, i, "/home/user/proj") + "\n" for i, (k, t) in enumerate(turns)),
        encoding="utf-8",
    )
    _mine(tmp_path, pg_db, f, "convos")
    _assert_clean(pg_db)


def test_the_list_is_what_redacts_here(tmp_path, pg_db):
    """Control: with LISTED off the list, the same convos mine stores it."""
    _mine(tmp_path, pg_db, _transcript(tmp_path), "convos", listed="some" + "other" + "value")
    assert any(LISTED in text for _t, text in _every_row(pg_db))


@pytest.fixture
def manifest(tmp_path, pg_db, monkeypatch):
    """A postgres collection's source manifest, in-process, with LISTED on this process's list."""
    from mempalace.backends.postgres import PostgresCollection

    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(_config(tmp_path, LISTED)))
    R._cache["key"] = None
    col = PostgresCollection(pg_db, table_name="mempalace_drawers")
    yield col
    R._cache["key"] = None


def _manifest_paths(dsn: str):
    import psycopg

    with psycopg.connect(dsn) as conn:
        return {
            r[0] for r in conn.execute("SELECT source_file FROM mempalace_drawers_source_manifest")
        }


def test_a_plain_path_keeps_its_manifest_row(manifest, pg_db):
    manifest.manifest_put("/notes/plain/session.jsonl", "exchange", 1.0, 3, 1)
    assert manifest.manifest_get("exchange", ["/notes/plain/session.jsonl"])
    assert _manifest_paths(pg_db) == {"/notes/plain/session.jsonl"}


def test_a_path_the_boundary_rewrites_gets_no_manifest_row(manifest, pg_db):
    import psycopg

    held = f"/notes/{LISTED}/session.jsonl"
    manifest.manifest_put("/notes/plain/session.jsonl", "exchange", 1.0, 3, 1)  # creates the table
    with psycopg.connect(pg_db, autocommit=True) as conn:  # a row an earlier write left
        conn.execute(
            "INSERT INTO mempalace_drawers_source_manifest"
            " (source_file, extract_mode, source_mtime, chunk_total, normalize_version)"
            " VALUES (%s, 'exchange', 1.0, 3, 1)",
            (held,),
        )
    manifest.manifest_put(held, "exchange", 2.0, 4, 1)
    assert manifest.manifest_get("exchange", [held]) == {}
    assert _manifest_paths(pg_db) == {"/notes/plain/session.jsonl"}


def test_a_second_mine_of_the_same_session_adds_nothing(tmp_path, pg_db):
    """With no manifest row the next mine checks the file's drawers: every drawer stays as it was and no
    content is filed twice. It may add the registry row a no-manifest re-mine of this path adds on every
    backend (the duplicate check compares stored paths), which holds no listed value either."""
    import psycopg

    source = _transcript(tmp_path)
    _mine(tmp_path, pg_db, source, "convos")
    with psycopg.connect(pg_db) as conn:
        first = conn.execute("SELECT id, document FROM mempalace_drawers ORDER BY id").fetchall()
    shutil.rmtree(tmp_path / "config")
    _mine(tmp_path, pg_db, source, "convos")
    with psycopg.connect(pg_db) as conn:
        second = conn.execute("SELECT id, document FROM mempalace_drawers ORDER BY id").fetchall()
    assert first and set(first) <= set(second)
    added = [row for row in second if row not in first]
    assert all(i.startswith("_reg_") for i, _d in added), added
    assert not any(LISTED in d for _i, d in second)
