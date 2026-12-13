"""mempalace.vault_scrub: vault values blanked out of transcripts, every other byte kept (Flow 49bccf86)."""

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
OLD = time.time() - 3 * 86400  # a file idle long enough to be scrubbed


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
    totals = S.run([str(tmp_path)], apply=False)
    (r,) = totals.files
    assert (r.status, r.lines, r.spans) == ("would-scrub", 2, 3)
    assert f.read_text(encoding="utf-8") == text


def test_apply_replaces_only_the_value_spans(tmp_path):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "scrubbed"
    out = f.read_text(encoding="utf-8")
    assert PLAIN not in out and OTHER not in out
    # every other byte kept: the expected file is the original with each value replaced, in the JSON-encoded text
    assert out == text.replace(PLAIN, GONE).replace(OTHER, GONE)
    for line in out.splitlines():
        json.loads(line)


def test_the_file_keeps_its_times_mode_and_last_newline(tmp_path):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS, tail="")  # no newline at the end
    os.chmod(f, 0o640)
    before = os.stat(f)
    S.run([str(f)], apply=True)
    after = os.stat(f)
    assert after.st_mtime_ns == before.st_mtime_ns
    assert oct(after.st_mode & 0o777) == "0o640"
    assert not f.read_text(encoding="utf-8").endswith("\n")
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]  # no temp file left


def test_a_second_run_finds_nothing(tmp_path):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    S.run([str(f)], apply=True)
    os.utime(f, (OLD, OLD))
    (r,) = S.run([str(f)], apply=True).files
    assert (r.status, r.lines) == ("clean", 0)


def test_a_recent_file_is_skipped(tmp_path):
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS, mtime=time.time())
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "skipped: modified recently"
    assert f.read_text(encoding="utf-8") == text


def test_a_file_changed_while_read_is_left_alone(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    real = S.scrub_line
    appended = []

    def append_once(line, hp):  # a live session appends while the scrub reads
        if not appended:
            appended.append(1)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "user", "message": {"content": "late"}}) + "\n")
        return real(line, hp)

    monkeypatch.setattr(S, "scrub_line", append_once)
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "skipped: changed while read"
    out = f.read_text(encoding="utf-8")
    assert PLAIN in out and '"late"' in out  # nothing lost, nothing rewritten
    assert [p.name for p in tmp_path.iterdir()] == ["s.jsonl"]


def test_a_symlink_is_not_followed(tmp_path):
    real = tmp_path / "real.jsonl"
    text = _transcript(real, ROWS)
    link = tmp_path / "link.jsonl"
    link.symlink_to(real)
    (r,) = S.run([str(link)], apply=True).files
    assert r.status == "skipped: a symbolic link on the path"
    assert real.read_text(encoding="utf-8") == text


def test_a_symlinked_directory_on_the_path_is_refused(tmp_path):
    # r1: lstat of the last component alone would follow a linked parent
    (tmp_path / "real").mkdir()
    f = tmp_path / "real" / "s.jsonl"
    text = _transcript(f, ROWS)
    (tmp_path / "linked").symlink_to(tmp_path / "real")
    (r,) = S.run([str(tmp_path / "linked" / "s.jsonl")], apply=True).files
    assert r.status == "skipped: a symbolic link on the path"
    assert f.read_text(encoding="utf-8") == text


def test_a_file_open_in_another_process_is_left_alone(tmp_path):
    import subprocess
    import sys

    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time; f = open(sys.argv[1], 'a'); print('ok', flush=True); time.sleep(30)",
            str(f),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ok"
        (r,) = S.run([str(f)], apply=True).files
    finally:
        holder.kill()
        holder.wait()
    assert r.status == "skipped: open in another process"
    assert f.read_text(encoding="utf-8") == text


def test_an_append_during_the_swap_is_kept_and_scrubbed(tmp_path, monkeypatch):
    # r1: a write landing on the original after the last check and before the rename must not be lost
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    real_replace = os.replace
    late = json.dumps({"type": "user", "message": {"content": f"late {PLAIN}"}}) + "\n"

    def append_then_replace(src, dst, **kw):
        with open(f, "a", encoding="utf-8") as fh:  # the original inode, still at the path
            fh.write(late)
        return real_replace(src, dst, **kw)

    monkeypatch.setattr(S.os, "replace", append_then_replace)
    (r,) = S.run([str(f)], apply=True).files
    assert r.status == "scrubbed" and r.late == len(late.encode())
    out = f.read_text(encoding="utf-8")
    assert out.splitlines()[-1] == json.dumps(
        {"type": "user", "message": {"content": f"late {GONE}"}}
    )
    assert PLAIN not in out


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


def test_a_path_holding_a_value_is_not_printed(tmp_path, capsys):
    d = tmp_path / f"proj-{PLAIN}"
    d.mkdir()
    _transcript(d / "s.jsonl", ROWS)
    assert S.main([str(tmp_path), "--list"]) == 0
    out = capsys.readouterr().out
    assert PLAIN not in out and GONE in out


def test_a_line_that_would_stop_parsing_is_left_alone(tmp_path, monkeypatch):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    monkeypatch.setattr(
        S, "PLACEHOLDER", '[redacted "vault" listed]'
    )  # a placeholder with a quote breaks JSON
    (r,) = S.run([str(f)], apply=True).files
    # r1: values that stay are reported, never as clean
    assert r.unsafe == 2 and r.lines == 0 and r.status == "unsafe" and r.has_spans
    assert PLAIN in f.read_text(encoding="utf-8")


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


def test_the_cli_prints_counts_and_paths_only(tmp_path, capsys):
    f = tmp_path / "s.jsonl"
    _transcript(f, ROWS)
    assert S.main([str(tmp_path), "--list"]) == 0
    out = capsys.readouterr().out
    assert PLAIN not in out and OTHER not in out
    assert "1 with vault spans (2 lines, 3 spans)" in out and "dry run" in out


def test_an_unusable_hash_list_does_nothing(tmp_path, _config, capsys):
    (_config / R.VAULT_HASHES_FILE).write_text("not a list\n")
    os.chmod(_config / R.VAULT_HASHES_FILE, 0o600)
    R._cache["key"] = None
    f = tmp_path / "s.jsonl"
    text = _transcript(f, ROWS)
    assert S.main([str(f), "--apply"]) == 4
    assert f.read_text(encoding="utf-8") == text
