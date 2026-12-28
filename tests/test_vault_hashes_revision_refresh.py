"""``vault_hashes refresh`` rebuilds the list as soon as a vault item is newer than it (Flow 31211275).

The list was rebuilt on a 3 h timer only. On 2026-12-16 an item revised between two builds let its raw value into
drawers until the next one. The vault here is a fake: a script answers for the CLI, and its "local copy" is a file
in the test's own directory.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

PLAIN = "maple" + "harbor" + "seven"
LATER = "quartz" + "lantern" + "nine"
CANARY = "2." + "Q0FOQVJZ" * 4  # stands in for an encrypted field
HOUR = 3600.0
ROOT = Path(__file__).resolve().parents[1]


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


class _FakeVault:
    """The vault and its CLI: ``items`` is {value: revision}; only ``sync`` carries it to the local copy."""

    def __init__(self, data_path):
        self.data, self.items, self.calls = data_path, {}, []
        self.rc = {"sync": 0, "list": 0}
        self.on_list = None

    def write_copy(self, revs, **extra):
        ciphers = {
            f"id-{n}": {"id": f"id-{n}", "name": CANARY, "login": {"password": CANARY}}
            | ({} if rev is None else {"revisionDate": rev})
            for n, rev in enumerate(revs)
        }
        self.data.write_text(json.dumps({"user_u-1_ciphers_ciphers": ciphers} | extra))

    def __call__(self, argv, **_kw):
        args = [a for a in argv[1:] if a != "--nointeraction"]
        self.calls.append(args[0])
        if args == ["sync"]:
            if self.rc["sync"] == 0:
                self.write_copy([_iso(t) for t in self.items.values()])
            return subprocess.CompletedProcess(argv, self.rc["sync"], b"", b"")
        assert args == ["list", "items"], args
        out = json.dumps([{"name": "i", "login": {"password": v}} for v in self.items]).encode()
        if self.on_list:
            self.on_list()
        return subprocess.CompletedProcess(argv, self.rc["list"], out, b"")


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    cfg, appdata = tmp_path / "config", tmp_path / "cli"
    cfg.mkdir(mode=0o700)
    appdata.mkdir()
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("BITWARDENCLI_APPDATA_DIR", str(appdata))
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    fake = _FakeVault(appdata / "data.json")
    fake.list = cfg / R.VAULT_HASHES_FILE
    monkeypatch.setattr(VH.subprocess, "run", fake)
    R._cache["key"] = None
    yield fake
    R._cache["key"] = None


def _built(vault, age, items):
    """A real build of ``items`` {value: seconds ago it was revised}, then aged by ``age`` seconds."""
    now = time.time()
    vault.items = {v: now - ago for v, ago in items.items()}
    assert VH.main(["build"]) == 0
    os.utime(vault.list, (now - age, now - age))
    vault.calls.clear()
    return now


def test_an_item_revised_after_the_build_is_redacted_after_a_refresh(vault, capsys):
    now = _built(vault, HOUR, {PLAIN: 9 * HOUR})
    vault.items[LATER] = now - 0.5 * HOUR
    assert LATER in R.redact(f"note {LATER}")  # the leak: the list does not know it yet
    capsys.readouterr()
    assert VH.main(["refresh"]) == 0
    assert LATER not in R.redact(f"note {LATER}")  # no reload in between
    out = capsys.readouterr()
    for hidden in (PLAIN, LATER, CANARY, "id-0", "id-1"):
        assert hidden not in out.out + out.err


def test_an_unchanged_vault_is_synced_but_never_listed_or_rebuilt(vault, capsys):
    _built(vault, HOUR, {PLAIN: 9 * HOUR, LATER: 2 * HOUR})
    before = (vault.list.read_bytes(), vault.list.stat().st_mtime_ns, vault.list.stat().st_ino)
    assert VH.main(["refresh"]) == 0
    assert vault.calls == ["sync"]
    st = vault.list.stat()
    assert (vault.list.read_bytes(), st.st_mtime_ns, st.st_ino) == before
    assert "current" in capsys.readouterr().out


@pytest.mark.parametrize("position", [0, 1, 2])
def test_one_newer_item_among_old_ones_is_enough(vault, position):
    ages = [9 * HOUR, 8 * HOUR, 7 * HOUR]
    ages[position] = 0.5 * HOUR
    values = [PLAIN, LATER, PLAIN + LATER]
    _built(vault, HOUR, dict(zip(values, ages)))
    assert VH.main(["refresh"]) == 0
    assert "list" in vault.calls


def test_an_edit_made_while_a_build_runs_is_caught_by_the_next_refresh(vault, monkeypatch):
    # The fetch has answered, the list is not written yet: the edit is older than the file, but not in it.
    # It starts in the past, so the file's own write time (the real clock) is later than the edit.
    clock = [time.time() - 600]
    monkeypatch.setattr(VH.time, "time", lambda: clock[0])
    vault.items = {PLAIN: clock[0] - 9 * HOUR}

    def edit_then_a_slow_finish():
        vault.on_list = None
        clock[0] += 200
        vault.items[LATER] = clock[0]
        clock[0] += 400

    vault.on_list = edit_then_a_slow_finish
    assert VH.main(["build"]) == 0
    assert LATER in R.redact(f"note {LATER}")
    assert VH.main(["refresh"]) == 0
    assert LATER not in R.redact(f"note {LATER}")


def test_a_vault_clock_a_minute_behind_does_not_hide_an_edit(vault):
    now = _built(vault, HOUR, {PLAIN: 9 * HOUR})
    vault.items[LATER] = now - HOUR - 60
    assert VH.main(["refresh"]) == 0
    assert LATER not in R.redact(f"note {LATER}")


def test_a_rebuild_settles_the_next_refresh_lists_nothing(vault):
    now = _built(vault, HOUR, {PLAIN: 9 * HOUR})
    vault.items[LATER] = now - 0.5 * HOUR
    assert VH.main(["refresh"]) == 0
    vault.calls.clear()
    assert VH.main(["refresh"]) == 0
    assert vault.calls == ["sync"]


def test_a_list_older_than_the_backstop_is_rebuilt_with_no_newer_item(vault):
    # An item that appears with an old revision (shared into the account) moves no date past the list's.
    _built(vault, 3 * HOUR + 60, {PLAIN: 9 * HOUR})
    vault.items[LATER] = time.time() - 8 * HOUR
    assert VH.main(["refresh"]) == 0
    assert LATER not in R.redact(f"note {LATER}")


@pytest.mark.parametrize(
    "copy",
    [
        "not json",
        "[]",
        json.dumps({"something_else": {}}),
        json.dumps({"user_u_ciphers_ciphers": {}}),
        json.dumps({"user_u_ciphers_ciphers": [1]}),
        json.dumps(
            {
                "user_u_ciphers_ciphers": {
                    "a": {"id": "a", "revisionDate": "2020-01-02T00:00:00Z"}
                },
                "user_v_ciphers_ciphers": {
                    "b": {"id": "b", "revisionDate": "2020-01-02T00:00:00Z"}
                },
            }
        ),
        *(
            json.dumps(
                {
                    "user_u_ciphers_ciphers": {
                        "a": {"id": "a", "revisionDate": "2020-01-02T00:00:00Z"},
                        "b": {"id": "b"} | bad,
                    }
                }
            )
            for bad in (
                {},
                {"revisionDate": "soon"},
                {"revisionDate": "2020-01-02T00:00:00"},  # no zone: no known time
            )
        ),
        None,
    ],
    ids=[
        "not-json",
        "a-list",
        "unknown-shape",
        "no-items",
        "items-not-a-map",
        "two-accounts",
        "no-date",
        "bad-date",
        "no-zone",
        "missing-file",
    ],
)
def test_revisions_that_cannot_be_read_mean_a_rebuild(vault, monkeypatch, copy):
    _built(vault, HOUR, {PLAIN: 9 * HOUR})

    def write_copy(_revs):
        vault.data.unlink(missing_ok=True)
        if copy is not None:
            vault.data.write_text(copy)

    monkeypatch.setattr(vault, "write_copy", write_copy)
    assert VH.main(["refresh"]) == 0
    assert "list" in vault.calls


def test_a_date_with_microseconds_or_none_is_read(vault):
    for rev in ("2020-01-02T00:00:00Z", "2020-01-02T00:00:00.123Z", "2020-01-02T00:00:00.123456Z"):
        vault.write_copy([rev])
        assert int(VH._newest_revision()) == 1577923200, rev


def test_a_failed_sync_exits_4_and_keeps_the_list(vault, capsys):
    now = _built(vault, HOUR, {PLAIN: 9 * HOUR})
    vault.items[LATER] = now
    vault.rc["sync"] = 1
    before = vault.list.read_bytes()
    assert VH.main(["refresh"]) == VH.EXIT_FAILED  # never "current" on a copy it could not renew
    assert vault.calls == ["sync"] and vault.list.read_bytes() == before
    assert "sync answered rc 1" in capsys.readouterr().err


def test_a_locked_vault_with_a_newer_item_exits_4_and_is_tried_again(vault):
    now = _built(vault, HOUR, {PLAIN: 9 * HOUR})
    vault.items[LATER] = now - 0.5 * HOUR
    vault.rc["list"] = 1
    before = vault.list.read_bytes()
    assert VH.main(["refresh"]) == VH.EXIT_FAILED
    assert vault.list.read_bytes() == before
    vault.rc["list"] = 0
    assert VH.main(["refresh"]) == 0
    assert LATER not in R.redact(f"note {LATER}")


def test_a_refresh_with_no_list_builds_one(vault):
    vault.items = {PLAIN: time.time() - 9 * HOUR}
    assert VH.main(["refresh"]) == 0
    assert PLAIN not in R.redact(f"note {PLAIN}")


def test_the_refresh_drop_ins_run_it_every_10_minutes():
    unit = ROOT / "deploy" / "systemd"
    service = (unit / "mempalace-vault-hashes.service.d" / "zz-refresh.conf").read_text()
    timer = (unit / "mempalace-vault-hashes.timer.d" / "zz-refresh.conf").read_text()
    assert "\nEnvironment=VAULT_HASHES_MODE=refresh\n" in service
    # three CLI calls at their full limit fit in the unit's own limit
    minutes = int(service.split("TimeoutStartSec=")[1].split("min")[0])
    assert minutes * 60 > 3 * VH.CLI_TIMEOUT
    # the empty line clears the 3 h schedule; without it the timer would keep both
    assert "\nOnCalendar=\nOnCalendar=*:0/10\n" in timer
