"""mempalace.vault_scrub: vault values blanked out of old transcripts, every other byte kept (Flow 49bccf86)."""

from __future__ import annotations

import json
import os
import time

import pytest

from mempalace import redact as R
from mempalace import vault_scrub as S

# Built at run time: no credential-shaped literal in this file.
PLAIN = "maple" + "harbor" + "seven"
OTHER = "qz" + "7k" + "p2" + "wx"
KEY = bytes(range(32))
GONE = S.PLACEHOLDER
OLD = time.time() - 30 * 86400  # idle well past the 7-day rule
SESSION = "6ac4186d-13e5-4abc-a41f-ee20fff08021"


@pytest.fixture
def tmp_path(tmp_path_factory):
    """Transcripts get a directory of their own; the hash list's config dir lives beside it."""
    return tmp_path_factory.mktemp("transcripts")


@pytest.fixture(autouse=True)
def _config(tmp_path_factory, monkeypatch):
    cfg = tmp_path_factory.mktemp("config")
    cfg.chmod(0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER + "\n" + "".join(R.vault_hash(KEY, v) + "\n" for v in (PLAIN, OTHER))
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
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "scrubbed" and not r.error
    out = f.read_text(encoding="utf-8")
    assert out == text.replace(PLAIN, GONE).replace(OTHER, GONE)
    for line in out.splitlines():
        json.loads(line)


def test_the_new_file_is_fresh_keeps_its_mode_and_last_newline(tmp_path):
    # Sen 15:39 rule 4: a fresh mtime, so Syncthing sends it as the newer copy, not a conflict
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS, tail="")
    os.chmod(f, 0o640)
    t0 = time.time()
    S.run([str(f)], apply=True)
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
        S.run([str(f)], apply=True)
    finally:
        os.umask(old)
    assert oct(os.stat(f).st_mode & 0o777) == "0o660"


def test_only_transcripts_idle_for_a_week_are_touched(tmp_path):
    assert S.MIN_IDLE_S == 7 * 86400
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS, mtime=time.time() - 6 * 86400)
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "skipped: modified recently"
    assert f.read_text(encoding="utf-8") == text


def test_a_session_named_by_a_running_process_is_skipped(tmp_path):
    # Sen 15:39 rule 2: the session id in any running process's argv or cwd, on any host
    d = tmp_path / SESSION / "subagents"
    d.mkdir(parents=True)
    f = d / "agent-a1.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(f)], apply=True, live_ids={SESSION}).files
    assert r.status == "skipped: its session is named by a running process"
    assert f.read_text(encoding="utf-8") == text


def test_live_ids_come_from_every_host_and_a_silent_host_stops_the_run():
    seen = []

    def runner(host):
        seen.append(host)
        return {None: f"/home/x claude --resume {SESSION}\n", "h1": "/tmp sleep 9\n"}[host]

    assert S.live_session_ids(["h1"], runner) == {SESSION}
    assert seen == [None, "h1"]

    def failing(host):
        if host == "h2":
            raise S.LiveCheckFailed("h2: exit 255")
        return ""

    with pytest.raises(S.LiveCheckFailed):
        S.live_session_ids(["h2"], failing)


def test_apply_does_nothing_when_a_host_cannot_be_read(tmp_path, monkeypatch, capsys):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)

    def failing(hosts, runner=None):
        raise S.LiveCheckFailed("katana: exit 255")

    monkeypatch.setattr(S, "live_session_ids", failing)
    assert S.main([str(f), "--apply"]) == 5
    assert f.read_text(encoding="utf-8") == text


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
    (r,) = S.run([str(f)], apply=True).files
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


def test_a_symlink_is_not_followed(tmp_path):
    real = tmp_path / "real.jsonl"
    text = _transcript(real, ROWS)
    link = tmp_path / "link.jsonl"
    link.symlink_to(real)
    (r,) = S.run([str(link)], apply=True).files
    assert r.status == "skipped: a symbolic link on the path"
    assert real.read_text(encoding="utf-8") == text


def test_a_symlinked_directory_on_the_path_is_refused(tmp_path):
    (tmp_path / "real").mkdir()
    f = tmp_path / "real" / "s.jsonl"
    text = _transcript(f, ROWS)
    (tmp_path / "linked").symlink_to(tmp_path / "real")
    (r,) = S.run([str(tmp_path / "linked" / "s.jsonl")], apply=True).files
    assert r.status == "skipped: a symbolic link on the path"
    assert f.read_text(encoding="utf-8") == text


def test_a_dotdot_path_is_refused(tmp_path):
    # r2: abspath would collapse "link/.." lexically and hide a link
    (tmp_path / "real").mkdir()
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(tmp_path / "real" / ".." / "s.jsonl")], apply=True).files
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
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "scrubbed" and r.error == "OSError"
    assert PLAIN not in f.read_text(encoding="utf-8")


def test_an_escaped_backslash_before_a_value(tmp_path):
    f = tmp_path / "s.jsonl"
    _transcript(f, [{"p": f"C:\\{PLAIN}"}, {"p": f"x\\\\{PLAIN}"}])
    S.run([str(f)], apply=True)
    out = f.read_text(encoding="utf-8")
    assert PLAIN not in out
    assert [json.loads(line)["p"] for line in out.splitlines()] == [f"C:\\{GONE}", f"x\\\\{GONE}"]


def test_a_directory_is_walked_for_jsonl_only(tmp_path):
    (tmp_path / "a").mkdir()
    _transcript(tmp_path / "a" / "s.jsonl", ROWS)
    notes = tmp_path / "a" / "notes.md"
    notes.write_text(f"password {PLAIN}\n")
    totals = S.run([str(tmp_path)], apply=True)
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
