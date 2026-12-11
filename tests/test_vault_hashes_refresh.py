"""The vault hash list is kept current (Flow 4186c47c, 2026-12-10).

A list built once goes stale: an item added to the vault later is never hashed. The builder now syncs the CLI's
local copy before listing, ``diff`` reports (counts only, writing nothing) how far the list is from the vault, and
``status --max-age`` turns the list's age into an exit code a timer or a CHECK can act on.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

PLAIN = "maple" + "harbor" + "seven"
LATER = "quartz" + "lantern" + "nine"  # an item added to the vault after the list was built
KEY = bytes(range(32))


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _items(*values):
    return [{"name": f"i{n}", "login": {"password": v}} for n, v in enumerate(values)]


def _write(cfg, entries, key=KEY):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(key.hex() + "\n")
    lp.write_text(R.VAULT_HASHES_HEADER + "\n" + "".join(e + "\n" for e in entries))
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)


def _strong(*values):
    return [R.vault_hash(KEY, v) for v in values]


class _FakeCli:
    """Stands in for subprocess.run: records each CLI call's arguments, answers from a script."""

    def __init__(self, items, sync_rc=0, list_rc=0):
        self.calls, self.items, self.sync_rc, self.list_rc = [], items, sync_rc, list_rc

    def __call__(self, argv, **kw):
        args = [a for a in argv[1:] if a != "--nointeraction"]
        self.calls.append(args)
        if args == ["sync"]:
            return subprocess.CompletedProcess(argv, self.sync_rc, b"Syncing complete.", b"")
        if args == ["list", "items"]:
            return subprocess.CompletedProcess(
                argv, self.list_rc, json.dumps(self.items).encode(), b""
            )
        raise AssertionError(f"unexpected CLI call {args}")


def test_a_build_syncs_the_clis_copy_before_listing(_config, monkeypatch):
    # Red before 4186c47c: the builder listed the CLI's local copy as it stood, so an item added since the last
    # unlock or sync was never hashed however often the list was rebuilt.
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    cli = _FakeCli(_items(PLAIN, LATER))
    monkeypatch.setattr(VH.subprocess, "run", cli)
    assert VH.build() == 0
    assert cli.calls == [["sync"], ["list", "items"]]
    R._cache["key"] = None
    assert LATER not in R.redact(f"pw {LATER}")


def test_a_failed_sync_lists_nothing_and_keeps_the_old_list(_config, monkeypatch, capsys):
    _write(_config, _strong(PLAIN))
    lp = _config / R.VAULT_HASHES_FILE
    before = lp.read_bytes()
    cli = _FakeCli(_items(PLAIN, LATER), sync_rc=1)
    monkeypatch.setattr(VH.subprocess, "run", cli)
    assert VH.main(["build"]) == VH.EXIT_FAILED
    assert cli.calls == [["sync"]]  # a stale local copy is never listed as if it were current
    assert lp.read_bytes() == before
    err = capsys.readouterr().err
    assert "sync answered rc 1" in err and "Syncing" not in err


def test_diff_reports_a_vault_secret_missing_from_the_list_and_writes_nothing(
    _config, monkeypatch, capsys
):
    _write(_config, _strong(PLAIN))
    lp, kp = _config / R.VAULT_HASHES_FILE, _config / R.VAULT_HASH_KEY_FILE
    old = time.time() - 7200
    os.utime(lp, (old, old))
    before = (lp.read_bytes(), lp.stat().st_mtime_ns, kp.read_bytes())
    monkeypatch.setattr(VH, "_vault_items", lambda: _items(PLAIN, LATER))
    assert VH.main(["diff"]) == VH.EXIT_STALE
    assert (lp.read_bytes(), lp.stat().st_mtime_ns, kp.read_bytes()) == before
    assert sorted(os.listdir(_config)) == sorted(
        ["config.json", R.VAULT_HASHES_FILE, R.VAULT_HASH_KEY_FILE]
    )
    out = capsys.readouterr().out
    assert "STALE: 1 vault secrets not on the list" in out and "2.0 h ago" in out
    for v in (PLAIN, LATER):
        assert v not in out and R.vault_hash(KEY, v) not in out


def test_diff_of_a_current_list_exits_0(_config, monkeypatch, capsys):
    monkeypatch.setattr(VH, "_vault_items", lambda: _items(PLAIN, LATER))
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    assert VH.build() == 0
    capsys.readouterr()
    assert VH.main(["diff"]) == 0
    assert (
        "current: 0 vault secrets not on the list, 0 listed in the other tier"
        in capsys.readouterr().out
    )


def test_diff_counts_a_value_that_left_the_vault_without_calling_it_stale(
    _config, monkeypatch, capsys
):
    _write(_config, _strong(PLAIN, LATER))
    monkeypatch.setattr(VH, "_vault_items", lambda: _items(PLAIN))
    assert (
        VH.main(["diff"]) == 0
    )  # an extra entry over-redacts a dead value; it never lets a live one through
    assert "1 listed values no longer in the vault" in capsys.readouterr().out


def test_diff_sees_a_value_listed_in_the_wrong_tier(_config, monkeypatch, capsys):
    _write(
        _config, ["c " + h for h in _strong(PLAIN)]
    )  # listed context-only; the vault now says strong
    monkeypatch.setattr(VH, "_vault_items", lambda: _items(PLAIN))
    assert VH.main(["diff"]) == VH.EXIT_STALE
    assert "1 listed in the other tier" in capsys.readouterr().out


@pytest.mark.parametrize("missing", [R.VAULT_HASH_KEY_FILE, R.VAULT_HASHES_FILE])
def test_diff_without_a_list_or_key_makes_nothing_and_asks_no_vault(_config, monkeypatch, missing):
    _write(_config, _strong(PLAIN))
    (_config / missing).unlink()

    def never():
        raise AssertionError("diff fetched the vault with nothing to compare")

    monkeypatch.setattr(VH, "_vault_items", never)
    assert VH.main(["diff"]) == VH.EXIT_FAILED
    assert not (_config / missing).exists()  # no key made, no list written


def test_diff_of_an_unusable_list_exits_4_naming_no_value(_config, monkeypatch, capsys):
    _write(_config, _strong(PLAIN))
    os.chmod(_config / R.VAULT_HASHES_FILE, 0o644)
    monkeypatch.setattr(VH, "_vault_items", lambda: _items(PLAIN))
    assert VH.main(["diff"]) == VH.EXIT_FAILED
    err = capsys.readouterr().err
    assert "unusable" in err and PLAIN not in err


def test_status_max_age_turns_age_into_an_exit_code(_config, capsys):
    _write(_config, _strong(PLAIN))
    lp = _config / R.VAULT_HASHES_FILE
    assert VH.main(["status", "--max-age", "12"]) == 0
    old = time.time() - 13 * 3600
    os.utime(lp, (old, old))
    assert VH.main(["status", "--max-age", "12"]) == VH.EXIT_STALE
    assert "STALE: older than 12 h" in capsys.readouterr().out
    assert VH.main(["status"]) == 0  # without --max-age: a report, never a verdict


@pytest.mark.parametrize("bad", ["0", "-3", "nan", "inf", "x", ""])
def test_status_max_age_refuses_a_meaningless_bound(_config, bad):
    _write(_config, _strong(PLAIN))
    assert VH.main(["status", "--max-age", bad]) == 22


def test_status_max_age_without_a_list_is_stale(_config):
    assert VH.main(["status", "--max-age", "12"]) == 1
