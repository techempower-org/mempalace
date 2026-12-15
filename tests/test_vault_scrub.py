"""mempalace.vault_scrub: vault values blanked out of old transcripts, every other byte kept (Flow 49bccf86)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from mempalace import redact as R
from mempalace import vault_scrub as S

# Built at run time: no credential-shaped literal in this file.
PLAIN = "maple" + "harbor" + "seven"
OTHER = "qz" + "7k" + "p2" + "wx"
NUM = "48" + "29" + "13"  # a listed number
KEY = bytes(range(32))
GONE = S.PLACEHOLDER
OLD = time.time() - 30 * 86400  # idle well past the 7-day rule
SESSION = "6ac4186d-13e5-4abc-a41f-ee20fff08021"
NOLIVE = lambda: set()  # noqa: E731 -- no session running anywhere


@pytest.fixture
def tmp_path(tmp_path_factory):
    """Transcripts get a directory of their own; the hash list's config dir lives beside it."""
    return tmp_path_factory.mktemp("transcripts")


@pytest.fixture(autouse=True)
def _config(tmp_path_factory, monkeypatch):
    cfg = tmp_path_factory.mktemp("config")
    cfg.chmod(0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    # the scrub takes the mine-checkpoint lock: a private store, whatever the umask made of $HOME/.mempalace
    monkeypatch.setenv(
        "MEMPALACE_MINE_CHECKPOINT_DIR", str(tmp_path_factory.mktemp("cpstore") / "cp")
    )
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER
        + "\n"
        + "".join(R.vault_hash(KEY, v) + "\n" for v in (PLAIN, OTHER, NUM))
    )
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _transcript(path, rows, mtime=OLD, tail="\n"):
    text = "\n".join(json.dumps(r) for r in rows) + tail
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return text


ROWS = [
    {"type": "user", "message": {"content": "nothing here"}},
    {"type": "assistant", "message": {"content": f"the password is {PLAIN} for now"}},
    {"type": "tool_result", "content": f"env:\nPASS={PLAIN}\nOTHER={OTHER}\n"},
    {"type": "assistant", "message": {"content": "a path C:\\maple\\notes and more"}},
]


def test_a_dry_run_counts_and_changes_nothing(tmp_path):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(tmp_path)], apply=False).files
    assert (r.status, r.lines, r.spans) == ("would-scrub", 2, 3)
    assert f.read_text(encoding="utf-8") == text


def test_apply_replaces_only_the_value_spans(tmp_path):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "scrubbed" and not r.error
    out = f.read_text(encoding="utf-8")
    assert out == text.replace(PLAIN, GONE).replace(OTHER, GONE)
    for line in out.splitlines():
        json.loads(line)


@pytest.fixture
def mine_cp(tmp_path_factory, monkeypatch):
    from mempalace import jsonl_checkpoint as jc

    monkeypatch.setenv(
        "MEMPALACE_MINE_CHECKPOINT_DIR", str(tmp_path_factory.mktemp("cpdir") / "cp")
    )
    monkeypatch.setattr(jc, "CHECKPOINT_MIN_BYTES", 0)
    monkeypatch.setattr(jc, "SCRUB_LOCK_TIMEOUT_S", 0.1)
    return jc


def test_a_scrub_leaves_a_transcript_alone_while_a_mine_holds_its_lock(tmp_path, mine_cp):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    with mine_cp._source_lock(str(f), 1.0):
        totals = S.run([str(f)], apply=True, live_check=NOLIVE)
    assert totals.count("skipped: its mine checkpoint is in use") == 1
    assert f.read_text(encoding="utf-8") == text
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]


def test_a_checkpoint_that_cannot_be_removed_stops_the_scrub_and_is_counted(
    tmp_path, mine_cp, monkeypatch
):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    assert mine_cp.read_claude_code_jsonl(str(f)) is not None

    def fail(dfd, source_file):
        raise PermissionError("no")

    monkeypatch.setattr(mine_cp, "_drop_in", fail)
    totals = S.run([str(f)], apply=True, live_check=NOLIVE)
    assert totals.count("skipped: its mine checkpoint could not be removed") == 1
    assert f.read_text(encoding="utf-8") == text, "the transcript is left as it was"
    assert Path(mine_cp.checkpoint_path(str(f), False)).exists()


def test_a_failed_sync_of_the_checkpoint_drop_stops_the_scrub(tmp_path, mine_cp, monkeypatch):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    assert mine_cp.read_claude_code_jsonl(str(f)) is not None

    def fail(dfd):
        raise OSError("fsync failed")

    monkeypatch.setattr(mine_cp, "_fsync_dir", fail)
    totals = S.run([str(f)], apply=True, live_check=NOLIVE)
    assert totals.count("skipped: its mine checkpoint could not be removed") == 1
    assert f.read_text(encoding="utf-8") == text


def test_the_checkpoint_drop_is_on_disk_before_the_rename(tmp_path, mine_cp, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    assert mine_cp.read_claude_code_jsonl(str(f)) is not None
    events = []
    real_sync, real_replace = mine_cp._fsync_dir, os.replace

    def sync(dfd):
        events.append("checkpoint-dir-fsync")
        return real_sync(dfd)

    def replace(*a, **k):
        events.append("rename")
        return real_replace(*a, **k)

    monkeypatch.setattr(mine_cp, "_fsync_dir", sync)
    monkeypatch.setattr(S.os, "replace", replace)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "scrubbed"
    assert events == ["checkpoint-dir-fsync", "rename"]


def test_a_lock_file_that_is_not_private_stops_the_scrub(tmp_path, mine_cp):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    assert mine_cp.drop_checkpoint(str(f))
    lock = Path(mine_cp.checkpoint_dir()) / (mine_cp._stem(str(f)) + mine_cp._LOCK_SUFFIX)
    os.chmod(lock, 0o644)
    totals = S.run([str(f)], apply=True, live_check=NOLIVE)
    assert totals.count("skipped: its mine checkpoint lock is not private") == 1
    assert f.read_text(encoding="utf-8") == text


def test_a_moved_checkpoint_store_does_not_let_a_scrub_run_beside_a_miner(tmp_path, mine_cp):
    # xreview r3: the store renamed away while a miner holds its locks; the scrub would get a fresh store
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    assert mine_cp.drop_checkpoint(str(f))
    miner_fd = os.open(f, os.O_RDONLY)
    try:
        assert mine_cp._flock_wait(miner_fd, 1.0)
        with mine_cp._source_lock(str(f), 1.0):
            store = Path(mine_cp.checkpoint_dir())
            os.rename(store, store.with_name("moved-away"))
            totals = S.run([str(f)], apply=True, live_check=NOLIVE)
    finally:
        os.close(miner_fd)
    assert totals.count("skipped: its mine checkpoint is in use") == 1
    assert f.read_text(encoding="utf-8") == text


def test_a_scrubbed_transcript_takes_its_mine_checkpoint_with_it(tmp_path, mine_cp):
    # the miner's parse checkpoint is a copy of the old text, values included (row a6cabee8)
    jc = mine_cp
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    assert jc.read_claude_code_jsonl(str(f)) is not None
    cp = Path(jc.checkpoint_path(str(f), False))
    assert cp.exists()
    S.run([str(f)], apply=False)
    assert cp.exists(), "a dry run changes nothing"
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "scrubbed"
    assert not cp.exists()
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]


def test_the_new_file_is_fresh_keeps_its_mode_and_last_newline(tmp_path):
    # Sen 15:39 rule 4: a fresh mtime, so Syncthing sends it as the newer copy, not a conflict
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS, tail="")
    os.chmod(f, 0o640)
    t0 = time.time()
    S.run([str(f)], apply=True, live_check=NOLIVE)
    st = os.stat(f)
    assert st.st_mtime >= t0 - 1
    assert oct(st.st_mode & 0o777) == "0o640"
    assert not f.read_text(encoding="utf-8").endswith("\n")
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]  # no temp file left


def test_the_mode_is_kept_whatever_the_umask(tmp_path):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    os.chmod(f, 0o660)
    old = os.umask(0o077)
    try:
        S.run([str(f)], apply=True, live_check=NOLIVE)
    finally:
        os.umask(old)
    assert oct(os.stat(f).st_mode & 0o777) == "0o660"


def test_only_transcripts_idle_for_a_week_are_touched(tmp_path):
    assert S.MIN_IDLE_S == 7 * 86400
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS, mtime=time.time() - 6 * 86400)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "skipped: modified recently"
    assert f.read_text(encoding="utf-8") == text


def test_a_session_named_by_a_running_process_is_skipped(tmp_path):
    # Sen 15:39 rule 2: the session id in any running process's argv or cwd, on any host
    d = tmp_path / SESSION / "subagents"
    d.mkdir(parents=True)
    f = d / "agent-a1.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(f)], apply=True, live_check=lambda: {SESSION}).files
    assert r.status == "skipped: its session is named by a running process"
    assert f.read_text(encoding="utf-8") == text


def _scan(ids=(), read=5, denied=0, hidden=0):
    return json.dumps({"ids": list(ids), "read": read, "denied": denied, "cwd_hidden": hidden})


def test_live_ids_come_from_every_host():
    seen = []

    def runner(host):
        seen.append(host)
        return {None: _scan([SESSION]), "h1": _scan()}[host]

    assert S.live_session_ids(["h1"], runner) == {SESSION}
    assert seen == [None, "h1"]


@pytest.mark.parametrize(
    "report",
    [_scan(denied=1), _scan(read=0), "not json", json.dumps({"ids": []})],
    ids=["a-process-unreadable", "no-process", "garbage", "incomplete"],
)
def test_a_host_not_fully_read_stops_the_check(report):
    # r3: unreadable processes or an empty /proc must not pass as "no live session"
    with pytest.raises(S.LiveCheckFailed):
        S.live_session_ids(["h1"], lambda host: _scan() if host is None else report)


def test_the_scanner_reads_this_host():
    got = json.loads(S._run_scan(None))
    assert got["read"] > 0 and got["denied"] == 0


def test_the_scanner_ignores_a_planted_module_in_the_working_directory(tmp_path, monkeypatch):
    """``python -`` puts the cwd first on sys.path, and the scan imports json,
    os and re: a ``json.py`` in whatever directory the check runs from would run
    as the user (the class upstream 951b14bf closed for the lock holder). The
    scan source drops that entry before its first import; the local child also
    gets PYTHONSAFEPATH."""
    marker = tmp_path / "HIJACKED"
    (tmp_path / "json.py").write_text(
        f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit('HIJACKED')\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONSAFEPATH", raising=False)
    got = json.loads(S._run_scan(None))
    assert not marker.exists(), "the planted json.py ran"
    assert got["read"] > 0


def test_the_scan_source_drops_the_cwd_before_any_import():
    src = S.SCAN_SOURCE
    drop = src.index("del sys.path[0]")
    assert src.index("import json") > drop
    assert src.lstrip().startswith("import sys\n")


def test_apply_does_nothing_when_a_host_cannot_be_read(tmp_path, monkeypatch, capsys):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)

    def failing(hosts, runner=None):
        raise S.LiveCheckFailed("katana: exit 255")

    monkeypatch.setattr(S, "live_session_ids", failing)
    assert S.main([str(f), "--apply"]) == 5
    assert f.read_text(encoding="utf-8") == text


def test_a_failing_host_is_never_named(tmp_path, monkeypatch, capsys):
    # r3: --hosts values are arguments too; an error names a host by its position only
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)

    def runner(host):
        if host is None:
            return _scan()
        raise OSError("exit 255")

    monkeypatch.setattr(S, "_run_scan", runner)
    assert S.main([str(f), "--apply", "--hosts", PLAIN]) == 5
    err = capsys.readouterr().err
    assert PLAIN not in err and "host 2 of 2" in err


def test_a_session_found_live_right_before_the_rename_is_left_alone(tmp_path):
    d = tmp_path / SESSION
    d.mkdir()
    f = d / "s.jsonl"
    text = _transcript(f, ROWS)
    calls = []

    def check():
        calls.append(1)
        return (
            set() if len(calls) == 1 else {SESSION}
        )  # idle at the start, resumed before the rename

    (r,) = S.run([str(f)], apply=True, live_check=check).files
    assert r.status == "skipped: its session is named by a running process"
    assert f.read_text(encoding="utf-8") == text
    assert [p.name for p in d.iterdir()] == ["s.jsonl"]


def test_a_relative_path_under_a_live_session_is_skipped(tmp_path, monkeypatch):
    # r4: the session id lives in the working directory, not in the argument "s.jsonl"
    d = tmp_path / SESSION
    d.mkdir()
    f = d / "s.jsonl"
    text = _transcript(f, ROWS)
    monkeypatch.chdir(d)
    (r,) = S.run(["s.jsonl"], apply=True, live_check=lambda: {SESSION}).files
    assert r.status == "skipped: its session is named by a running process"
    assert f.read_text(encoding="utf-8") == text


def test_session_ids_match_whatever_their_case(tmp_path):
    # r4: an upper-case id in argv names the lower-case session directory, and the other way round
    upper = SESSION.upper()
    assert S.live_session_ids([], lambda host: _scan([upper])) == {SESSION}
    d = tmp_path / upper
    d.mkdir()
    f = d / "s.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(f)], apply=True, live_check=lambda: {SESSION}).files
    assert r.status == "skipped: its session is named by a running process"
    assert f.read_text(encoding="utf-8") == text


def test_apply_without_a_live_check_is_refused(tmp_path):
    # r4: the process checks are not optional for a caller that writes
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    with pytest.raises(ValueError):
        S.run([str(f)], apply=True)
    assert f.read_text(encoding="utf-8") == text


def test_the_file_level_api_refuses_to_write_without_a_live_check(tmp_path):
    # r5: scrub_file is public too; it must not reach the rename without the process checks
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    with pytest.raises(ValueError):
        S.scrub_file(f, S.hash_pass(), True, S.MIN_IDLE_S)
    assert f.read_text(encoding="utf-8") == text
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]


def test_a_live_check_failing_mid_run_stops_the_run(tmp_path):
    # r5: a host that cannot be read stops --apply there and then; the next file is not touched
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    _transcript(first, ROWS)
    text2 = _transcript(second, ROWS)
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 3:  # start, a.jsonl's re-check, then b.jsonl's re-check fails
            raise S.LiveCheckFailed("host 2 of 5: 1 process(es) unreadable, 9 read")
        return set()

    totals = S.run([str(tmp_path)], apply=True, live_check=check)
    assert [os.path.basename(r.path) for r in totals.files] == ["a.jsonl"]
    assert totals.files[0].status == "scrubbed" and PLAIN not in first.read_text(encoding="utf-8")
    assert totals.stopped.startswith("cannot read running processes")
    assert second.read_text(encoding="utf-8") == text2  # untouched
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jsonl", "b.jsonl"]


def test_the_report_after_a_mid_run_stop_counts_what_was_replaced(tmp_path, monkeypatch, capsys):
    _transcript(tmp_path / "a.jsonl", ROWS)
    _transcript(tmp_path / "b.jsonl", ROWS)
    calls = []

    def flaky(hosts, runner=None):
        calls.append(1)
        if len(calls) == 3:
            raise S.LiveCheckFailed("host 2 of 5: OSError")
        return set()

    monkeypatch.setattr(S, "live_session_ids", flaky)
    assert S.main([str(tmp_path), "--apply"]) == 5
    err = capsys.readouterr().err
    assert "1 file(s) replaced before it" in err and "nothing done" not in err


def test_a_failing_temp_cleanup_does_not_hide_a_failed_live_check(tmp_path, monkeypatch):
    # r6: the cleanup error must not replace the LiveCheckFailed that stops the run
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    _transcript(first, ROWS)
    text2 = _transcript(second, ROWS)
    real_unlink = os.unlink
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 2:  # a.jsonl's re-check, right before its rename
            raise S.LiveCheckFailed("host 3 of 5: OSError")
        return set()

    def unlink(path, *a, **k):
        if str(path).startswith(".a.jsonl.scrub-"):
            raise PermissionError("cannot remove")
        return real_unlink(path, *a, **k)

    monkeypatch.setattr(S.os, "unlink", unlink)
    totals = S.run([str(tmp_path)], apply=True, live_check=check)
    assert totals.stopped.startswith("cannot read running processes")
    assert [
        os.path.basename(r.path) for r in totals.files
    ] == []  # a.jsonl stopped before its rename
    assert second.read_text(encoding="utf-8") == text2
    assert PLAIN in first.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "bad",
    [
        json.dumps({"read": 5, "denied": 0, "cwd_hidden": 0, "ids": None}),
        json.dumps(
            {"read": 5, "denied": 0, "cwd_hidden": 0, "ids": "6ac4186d-13e5-4abc-a41f-ee20fff08021"}
        ),
        json.dumps({"read": 5, "denied": 0, "cwd_hidden": 0, "ids": ["not-a-uuid"]}),
        json.dumps({"read": "5", "denied": 0, "cwd_hidden": 0, "ids": []}),
        json.dumps({"read": 5, "denied": -1, "cwd_hidden": 0, "ids": []}),
        json.dumps({"read": True, "denied": 0, "cwd_hidden": 0, "ids": []}),
        json.dumps({"read": 5, "denied": 0, "ids": []}),
        json.dumps({"read": 5, "denied": 0, "cwd_hidden": -1, "ids": []}),
        json.dumps({"read": 5, "denied": 0, "cwd_hidden": False, "ids": []}),
        json.dumps({"read": 5, "denied": 0, "cwd_hidden": "2", "ids": []}),
    ],
    ids=[
        "ids-null",
        "ids-string",
        "ids-not-uuid",
        "read-text",
        "denied-negative",
        "read-bool",
        "hidden-missing",
        "hidden-negative",
        "hidden-bool",
        "hidden-text",
    ],
)
def test_a_malformed_report_is_a_failed_check(bad):
    with pytest.raises(S.LiveCheckFailed):
        S.live_session_ids([], lambda host: bad)


def test_a_malformed_report_mid_run_stops_and_reports(tmp_path, monkeypatch, capsys):
    # r6: after one file is replaced, a malformed report stops the run with exit 5 and the right count
    _transcript(tmp_path / "a.jsonl", ROWS)
    _transcript(tmp_path / "b.jsonl", ROWS)
    calls = []

    def runner(host):
        calls.append(1)
        if (
            len(calls) > 10
        ):  # start (5 hosts) and a.jsonl's re-check (5 hosts) succeed; then garbage
            return json.dumps({"read": 5, "denied": 0, "cwd_hidden": 0, "ids": None})
        return _scan()

    monkeypatch.setattr(S, "_run_scan", runner)
    assert S.main([str(tmp_path), "--apply"]) == 5
    err = capsys.readouterr().err
    assert "1 file(s) replaced before it" in err


@pytest.mark.parametrize("bad", [float("nan"), float("-inf"), float("inf"), -1.0])
def test_an_idle_threshold_that_is_not_a_finite_number_is_refused(tmp_path, bad):
    # r7: NaN makes every comparison false and would switch the idle rule off
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS, mtime=time.time())
    with pytest.raises(ValueError):
        S.run([str(f)], apply=True, min_idle_s=bad, live_check=NOLIVE)
    with pytest.raises(ValueError):
        S.scrub_file(f, S.hash_pass(), True, bad, live_check=NOLIVE)
    assert f.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("arg", ["nan", "-inf", "-5"])
def test_the_cli_refuses_a_bad_idle_threshold_quietly(tmp_path, arg, capsys):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS, mtime=time.time())
    with pytest.raises(SystemExit) as e:
        S.main([str(f), "--apply", "--min-idle", arg])
    assert e.value.code == 2 and "bad arguments" in capsys.readouterr().err
    assert f.read_text(encoding="utf-8") == text


# A record no placeholder can fit: the listed number stands bare, so the record is copied as it is (unsafe).
UNSAFE = {"n": int(NUM), "p": PLAIN}


@pytest.mark.parametrize("truncate_fails", [False, True], ids=["emptied", "emptying-fails"])
def test_a_temp_that_cannot_be_removed(tmp_path, monkeypatch, truncate_fails):
    # r7/r8: a refused swap's temp holds the scrubbed records and the unsafe ones as they were; emptied first it
    # keeps nothing; if emptying fails too it keeps them (stated, not hidden); either way the failed check stops
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS + [UNSAFE])
    real_unlink = os.unlink
    calls = []

    def check():
        calls.append(1)
        if len(calls) == 2:
            raise S.LiveCheckFailed("host 2 of 5: OSError")
        return set()

    def unlink(path, *a, **k):
        if str(path).startswith(".s.jsonl.scrub-"):
            raise PermissionError("cannot remove")
        return real_unlink(path, *a, **k)

    def ftruncate(fd, n):
        raise OSError("cannot truncate")

    monkeypatch.setattr(S.os, "unlink", unlink)
    if truncate_fails:
        monkeypatch.setattr(S.os, "ftruncate", ftruncate)
    totals = S.run([str(f)], apply=True, live_check=check)
    assert totals.stopped.startswith("cannot read running processes")  # the original failure, kept
    (tmp,) = [p for p in tmp_path.iterdir() if p.name.startswith(".s.jsonl.scrub-")]
    body = tmp.read_text(encoding="utf-8")
    if truncate_fails:
        assert PLAIN in body and GONE in body  # the unsafe record as it was, beside scrubbed ones
    else:
        assert body == ""
    assert PLAIN in f.read_text(encoding="utf-8")  # the transcript itself untouched


def test_a_discovery_error_never_prints_the_path(tmp_path, capsys):
    # r4: an argument too long to stat, holding a value, is reported by class only
    long_name = str(tmp_path / (PLAIN + "x" * 5000))
    assert S.main([long_name, "--list", "--show-paths"]) == 0
    out = capsys.readouterr()
    assert PLAIN not in out.out and PLAIN not in out.err
    assert "skipped" in out.out


def test_a_change_just_before_the_rename_leaves_the_file_alone(tmp_path, monkeypatch):
    # Sen 15:39 rule 3: re-stat (inode, size, mtime) right before the atomic rename
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    real_fsync = os.fsync
    done = []

    def append_after_temp_sync(fd):
        real_fsync(fd)
        if not done:  # the temp file's fsync: a session appends to the original now
            done.append(1)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "user", "message": {"content": "late"}}) + "\n")

    monkeypatch.setattr(S.os, "fsync", append_after_temp_sync)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "skipped: changed while read"
    out = f.read_text(encoding="utf-8")
    assert PLAIN in out and '"late"' in out  # nothing lost, nothing rewritten
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]


def test_a_file_changed_while_read_is_left_alone_even_when_clean(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, [{"type": "user", "message": {"content": "nothing"}}])
    real = S._read_all

    def append_while_read(fd, size):
        data = real(fd, size)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"p": PLAIN}) + "\n")
        return data

    monkeypatch.setattr(S, "_read_all", append_while_read)
    (r,) = S.run([str(f)], apply=False).files
    assert r.status == "skipped: changed while read"  # never "clean" on a read that moved


def test_a_path_replaced_during_the_read_is_not_reported(tmp_path, monkeypatch):
    # r3: the descriptor can stay unchanged while the path now names another file
    f = tmp_path / "s.jsonl"
    _transcript(f, [{"type": "user", "message": {"content": "nothing"}}])
    real = S._read_all

    def swap_while_read(fd, size):
        data = real(fd, size)
        other = tmp_path / "other.jsonl"
        _transcript(other, ROWS)
        os.replace(other, f)
        return data

    monkeypatch.setattr(S, "_read_all", swap_while_read)
    (r,) = S.run([str(f)], apply=False).files
    assert r.status == "skipped: changed while read"


def test_a_swapped_temp_file_is_never_renamed_over_the_transcript(tmp_path, monkeypatch):
    # r3: the temp name must still be the file just written
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    real_fsync = os.fsync
    done = []

    def swap_temp(fd):
        real_fsync(fd)
        if not done:
            done.append(1)
            (tmp,) = [p for p in tmp_path.iterdir() if p.name.startswith(".s.jsonl.scrub-")]
            tmp.unlink()
            tmp.write_text("something else\n")

    monkeypatch.setattr(S.os, "fsync", swap_temp)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "skipped: the temp file was replaced"
    assert f.read_text(encoding="utf-8") == text


def test_a_file_outside_a_private_directory_is_skipped(tmp_path):
    import shutil
    import tempfile

    d = tempfile.mkdtemp(prefix="vault-scrub-test-", dir="/tmp")
    try:
        os.chmod(d, 0o755)  # /tmp itself is shared; nothing private on the way
        f = Path(d) / "s.jsonl"
        text = _transcript(f, ROWS)
        (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
        assert r.status == "skipped: not inside a private directory"
        assert f.read_text(encoding="utf-8") == text
    finally:
        shutil.rmtree(d)


def test_a_unicode_separator_inside_a_string_is_not_a_record_break(tmp_path):
    # r3: str.splitlines splits at U+2028; a JSONL record ends at LF only
    f = tmp_path / "s.jsonl"
    rec = '{"a": "x\u2028y", "n": ' + NUM + ', "p": "' + PLAIN + '"}'
    rec = rec.replace("\\u2028", "\u2028")
    f.write_text(rec + "\n", encoding="utf-8")
    os.utime(f, (OLD, OLD))
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    out = f.read_text(encoding="utf-8")
    assert out.count("\n") == 1 and "\u2028" in out
    json.loads(out)  # still one valid record
    assert (
        r.unsafe == 1 and r.status == "unsafe"
    )  # the bare number cannot take the placeholder: left alone


def test_a_symlink_is_not_followed(tmp_path):
    real = tmp_path / "real.jsonl"
    text = _transcript(real, ROWS)
    link = tmp_path / "link.jsonl"
    link.symlink_to(real)
    (r,) = S.run([str(link)], apply=True, live_check=NOLIVE).files
    assert r.status == "skipped: a symbolic link on the path"
    assert real.read_text(encoding="utf-8") == text


def test_a_symlinked_directory_on_the_path_is_refused(tmp_path):
    (tmp_path / "real").mkdir()
    f = tmp_path / "real" / "s.jsonl"
    text = _transcript(f, ROWS)
    (tmp_path / "linked").symlink_to(tmp_path / "real")
    (r,) = S.run([str(tmp_path / "linked" / "s.jsonl")], apply=True, live_check=NOLIVE).files
    assert r.status == "skipped: a symbolic link on the path"
    assert f.read_text(encoding="utf-8") == text


def test_a_dotdot_path_is_refused(tmp_path):
    # r2: abspath would collapse "link/.." lexically and hide a link
    (tmp_path / "real").mkdir()
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(tmp_path / "real" / ".." / "s.jsonl")], apply=True, live_check=NOLIVE).files
    assert r.status == "skipped: a path component is empty, . or .."
    assert f.read_text(encoding="utf-8") == text


def test_a_line_that_would_stop_parsing_is_left_alone(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    monkeypatch.setattr(S, "PLACEHOLDER", '[redacted "vault" listed]')  # a quote breaks JSON
    (r,) = S.run([str(f)], apply=False).files
    assert r.unsafe == 2 and r.lines == 0 and r.status == "unsafe" and r.has_spans


def test_a_dry_run_says_partial_when_some_lines_would_stay(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS + [{"n": 1}])
    real = S.scrub_line

    def one_unsafe(line, hp):
        if f"is {PLAIN}" in line:
            return line, 0, True
        return real(line, hp)

    monkeypatch.setattr(S, "scrub_line", one_unsafe)
    (r,) = S.run([str(f)], apply=False).files
    assert r.status == "would-scrub (partial)" and r.unsafe == 1


def test_an_error_after_the_rename_is_reported_as_replaced(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    real_replace = os.replace
    real_fsync = os.fsync
    state = {"renamed": False}

    def replace(*a, **k):
        real_replace(*a, **k)
        state["renamed"] = True

    def fsync(fd):
        if state["renamed"]:
            raise OSError("disk went away")
        real_fsync(fd)

    monkeypatch.setattr(S.os, "replace", replace)
    monkeypatch.setattr(S.os, "fsync", fsync)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "scrubbed" and r.error == "directory sync: OSError"
    assert PLAIN not in f.read_text(encoding="utf-8")


def test_a_close_error_after_the_rename_is_reported_as_replaced(tmp_path, monkeypatch):
    # r3: a failure after the rename is never a skip
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    real_replace, real_close = os.replace, os.close
    state = {"renamed": False}

    def replace(*a, **k):
        real_replace(*a, **k)
        state["renamed"] = True

    def close(fd):
        real_close(fd)
        if state["renamed"]:
            raise OSError("close failed")

    monkeypatch.setattr(S.os, "replace", replace)
    monkeypatch.setattr(S.os, "close", close)
    (r,) = S.run([str(f)], apply=True, live_check=NOLIVE).files
    assert r.status == "scrubbed" and "close" in r.error
    assert PLAIN not in f.read_text(encoding="utf-8")


def test_an_escaped_backslash_before_a_value(tmp_path):
    f = tmp_path / "s.jsonl"
    _transcript(f, [{"p": f"C:\\{PLAIN}"}, {"p": f"x\\\\{PLAIN}"}])
    S.run([str(f)], apply=True, live_check=NOLIVE)
    out = f.read_text(encoding="utf-8")
    assert PLAIN not in out
    assert [json.loads(line)["p"] for line in out.splitlines()] == [f"C:\\{GONE}", f"x\\\\{GONE}"]


def test_a_directory_is_walked_for_jsonl_only(tmp_path):
    (tmp_path / "a").mkdir()
    _transcript(tmp_path / "a" / "s.jsonl", ROWS)
    notes = tmp_path / "a" / "notes.md"
    notes.write_text(f"password {PLAIN}\n")
    totals = S.run([str(tmp_path)], apply=True, live_check=NOLIVE)
    assert [os.path.basename(r.path) for r in totals.files] == ["s.jsonl"]
    assert PLAIN in notes.read_text()


def test_the_list_names_files_by_a_path_hash(tmp_path, capsys):
    d = tmp_path / f"proj-{PLAIN}"
    d.mkdir()
    _transcript(d / "s.jsonl", ROWS)
    assert S.main([str(tmp_path), "--list"]) == 0
    out = capsys.readouterr().out
    assert PLAIN not in out and "path#" in out
    assert "1 with vault spans (2 lines, 3 spans)" in out and "dry run" in out


def test_show_paths_replaces_a_value_glued_into_a_name(tmp_path, capsys):
    d = tmp_path / f"proj-{PLAIN}"
    d.mkdir()
    _transcript(d / "s.jsonl", ROWS)
    assert S.main([str(tmp_path), "--list", "--show-paths"]) == 0
    out = capsys.readouterr().out
    assert PLAIN not in out and GONE in out


def test_a_bad_argument_is_not_echoed(capsys):
    with pytest.raises(SystemExit) as e:
        S.main(["x.jsonl", "--min-idle", PLAIN])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert PLAIN not in err and "bad arguments" in err


def test_an_unusable_hash_list_does_nothing(tmp_path, _config):
    (_config / R.VAULT_HASHES_FILE).write_text("not a list\n")
    os.chmod(_config / R.VAULT_HASHES_FILE, 0o600)
    R._cache["key"] = None
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    assert S.main([str(f), "--apply"]) == 4
    assert f.read_text(encoding="utf-8") == text
