"""``vault_hashes attribute <rows.jsonl>`` names the vault items whose values occur in a file of drawer rows.

Everything here is made up: the vault CLI is a script on PATH that answers from a file in the test's own directory,
HOME is a temp directory, and the rows are written by the test. Every run goes through ``Lab.run``, which fails when
stdout or stderr holds a fake value, its hash, a field name or a row's text.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

ROOT = Path(__file__).resolve().parents[1]
# Built from pieces, so no scanner takes this file for one holding a credential.
PASSWORD = "maple" + "Harbor" + "77"
HIDDEN = "quartz" + "Lantern" + "91x"
NOTE = "cobalt" + "Meadow" + "58"
SHORT = "zq7" + "vk2"
MARKED = "zq" + "!7vk2"
OTHER = "violet" + "Anchor" + "36"
AWS_SHAPED = "AKIA" + "QX7ZB2MN" + "4LKD9TRW"
FIELD = "rotor api secret"
ROW_TEXT = "the harvest festival starts at noon"

FAKE_CLI = """#!/bin/sh
[ "$1" = "--nointeraction" ] || exit 9
shift
echo "$*" >> "$FAKE_VAULT/calls"
case "$*" in
  sync) [ -e "$FAKE_VAULT/fail-sync" ] && { cat "$FAKE_VAULT/items.json" >&2; exit 1; }; exit 0 ;;
  "list items") cat "$FAKE_VAULT/items.json"; [ -e "$FAKE_VAULT/fail-list" ] && exit 1; exit 0 ;;
esac
exit 9
"""


def item(n, name, password=None, **more):
    login = {} if password is None else {"login": {"password": password}}
    return {"id": f"00000000-0000-4000-8000-{n:012d}", "type": 1, "name": name} | login | more


def hidden(value):
    return {"fields": [{"name": FIELD, "type": 1, "value": value}]}


def row(document=ROW_TEXT, metadata=None, rid="drawer_x"):
    meta = json.dumps({"wing": "w"} if metadata is None else metadata)
    return {"id": rid, "document": document, "metadata": meta, "embedding": "[0.1,0.2]"}


def line(it, rows, name=None):
    return f"{it['id']}\t{name or it['name']}\t{rows}\n"


class Lab:
    def __init__(self, tmp_path, capfd):
        self.capfd, self.vault = capfd, tmp_path / "vault"
        self.cfg = tmp_path / "home" / ".mempalace"
        self.file = tmp_path / "rows.jsonl"
        self.secret = {PASSWORD, HIDDEN, NOTE, SHORT, MARKED, OTHER, AWS_SHAPED, FIELD, ROW_TEXT}
        self.vault.mkdir()
        self.items()

    def items(self, *items):
        (self.vault / "items.json").write_text(json.dumps(list(items)))

    def build(self, *items):
        """The list and key a real build makes for ``items``, which stay in the vault."""
        self.items(*items)
        assert VH.main(["build"]) == 0
        self.capfd.readouterr()
        (self.vault / "calls").unlink()

    def rows(self, *rows):
        self.file.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def calls(self):
        path = self.vault / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def clean(self, text):
        for s in self.secret:
            assert s not in text, "a fake value, field name or row text was printed"
        assert not re.search(r"[0-9a-f]{16}", text), "a hash was printed"

    def run(self, *args):
        rc = VH.main(["attribute", *(args or [str(self.file)])])
        out = self.capfd.readouterr()
        self.clean(out.out + out.err)
        return rc, out.out, out.err


@pytest.fixture
def lab(tmp_path, monkeypatch, capfd):
    bin_dir, home = tmp_path / "bin", tmp_path / "home"
    bin_dir.mkdir()
    home.mkdir()
    (bin_dir / "bw").write_text(FAKE_CLI)
    (bin_dir / "bw").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FAKE_VAULT", str(tmp_path / "vault"))
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(home / ".mempalace"))
    monkeypatch.setattr(VH, "dictionary_words", lambda *_a: frozenset({"sunshine", "harvest"}))
    R._cache["key"] = None
    yield Lab(tmp_path, capfd)
    R._cache["key"] = None


# --- matches -------------------------------------------------------------------------------------------------


def test_a_password_in_a_document_names_its_item_only(lab):
    a, b = item(1, "Harbor login", PASSWORD), item(2, "Quiet login", OTHER)
    lab.build(a, b)
    lab.rows(row(f"note {PASSWORD} end"), row())
    assert lab.run()[:2] == (0, line(a, 1))
    assert lab.calls() == ["sync", "list items"]


@pytest.mark.parametrize(
    "metadata", [{"note": HIDDEN}, {"a": [{"b": f"x {HIDDEN}"}]}, {f"k {HIDDEN}": 1}]
)
@pytest.mark.parametrize("as_text", [True, False])
def test_a_hidden_field_in_metadata_at_any_depth(lab, metadata, as_text):
    a = item(1, "Lantern", **hidden(HIDDEN))
    lab.build(a)
    r = row(metadata=metadata)
    lab.rows(r if as_text else r | {"metadata": metadata})
    assert lab.run()[:2] == (0, line(a, 1))


def test_a_labelled_note_line(lab):
    a = item(1, "Meadow", notes=f"bought in May\npassword: {NOTE}\n")
    lab.build(a)
    lab.rows(row(f"{NOTE}."))
    assert lab.run()[:2] == (0, line(a, 1))


def test_no_match_prints_nothing_on_stdout(lab):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(), row(metadata=None) | {"document": None, "metadata": None})
    rc, out, err = lab.run()
    assert (rc, out) == (0, "")
    assert "2 rows" in err


def test_a_value_glued_inside_a_longer_token(lab):
    a = item(1, "Harbor login", PASSWORD)
    lab.build(a)
    lab.rows(row(f"prefix{PASSWORD}suffix"))
    assert lab.run()[:2] == (0, line(a, 1))


def test_a_value_declared_public_never_matches(lab):
    public = [
        {"name": "ssid", "type": 1, "value": HIDDEN},
        {"name": "palace-public", "type": 0, "value": HIDDEN},
    ]
    lab.build(item(1, "Network", PASSWORD, fields=public))
    lab.rows(row(f"on {HIDDEN}"))
    assert lab.run()[:2] == (0, "")


@pytest.mark.parametrize("prefix", ["RETIRED-", "revoked-"])
def test_a_dead_item_is_skipped(lab, prefix):
    live = item(2, "Live", OTHER)
    lab.build(item(1, prefix + "Harbor", PASSWORD), live)
    lab.rows(row(f"{PASSWORD} {OTHER}"))
    assert lab.run()[:2] == (0, line(live, 1))


def test_rows_are_counted_not_occurrences_and_shared_values_name_every_item(lab):
    a, b = item(1, "One", PASSWORD), item(2, "Two", PASSWORD, **hidden(HIDDEN))
    lab.build(a, b)
    lab.rows(row(f"{PASSWORD} {PASSWORD}", {"n": PASSWORD}), row(PASSWORD), row(HIDDEN))
    assert lab.run()[:2] == (0, line(b, 3) + line(a, 2))


def test_a_value_hidden_behind_a_longer_match_is_still_named(lab):
    # The matcher stops at the first of "v." and "v" that is listed, so one pass over the row meets only the first.
    # The "!" keeps v out of the cut that takes words alone, which would meet it anyway.
    a, b = item(1, "Dotted", MARKED + "."), item(2, "Plain", MARKED)
    lab.build(a, b)
    lab.rows(row(f"is {MARKED}."))
    assert lab.run()[:2] == (0, line(a, 1) + line(b, 1))


def test_an_ordinary_word_matches_only_after_a_credential_cue(lab):
    a = item(1, "Porch", "sunshine")
    lab.build(a)
    lab.rows(row("a day of sunshine"))
    assert lab.run()[:2] == (0, "")
    lab.rows(row("password=sunshine"))
    assert lab.run()[:2] == (0, line(a, 1))


def test_a_word_another_item_lists_as_strong_is_strong_for_both(lab):
    # The list holds such a value once, in the strong tier (build); both items own it.
    a = item(1, "Porch", "sunshine")
    b = item(2, "Seed", login={"totp": "sunshine"})
    lab.build(a, b)
    lab.rows(row("a day of sunshine"))
    assert lab.run()[:2] == (0, line(a, 1) + line(b, 1))


@pytest.mark.parametrize(
    "text",
    [
        PASSWORD,
        f"x-{PASSWORD}",
        f"{PASSWORD}!.",
        f"\\n{PASSWORD}",
        f"[redacted vault {PASSWORD.lower()}]",
        PASSWORD[:-1],
        PASSWORD.lower(),
        f"license-{SHORT}",
        f"{SHORT}_suffix",
        f"user:{SHORT}@host",
    ],
)
def test_a_hit_here_is_a_hit_of_the_redactors_own_pass(lab, text):
    a = item(1, "Pair", PASSWORD, **hidden(SHORT))
    lab.build(a)
    ((own_pass, _kinds),) = R._hash_passes(True)
    lab.secret.discard(ROW_TEXT)
    lab.rows(row(text))
    assert lab.run()[:2] == (0, line(a, 1) if own_pass.spans(text) else "")


def test_a_value_newer_than_the_list_is_named_and_the_gap_is_counted(lab):
    lab.build(item(1, "Harbor login", PASSWORD))
    late = item(2, "Late", OTHER)
    lab.items(item(1, "Harbor login", PASSWORD), late)
    lab.rows(row(OTHER))
    rc, out, err = lab.run()
    assert (rc, out) == (0, line(late, 1))
    assert "1 vault values are not on the list" in err


# --- what a name may show ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", [f"old {PASSWORD}", f"x{OTHER}y", f"key {AWS_SHAPED}", "Porch sunshine"]
)
def test_a_name_holding_a_secret_is_withheld(lab, name):
    a = item(1, name, PASSWORD)
    lab.build(a, item(2, "Else", OTHER), item(3, "Word", "sunshine"))
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


def test_a_name_a_configured_pattern_takes_is_withheld(lab):
    a = item(1, "ticket HX-4471", PASSWORD)
    lab.build(a)
    (lab.cfg / "config.json").write_text(json.dumps({"secret_patterns": [r"HX-[0-9]{4}"]}))
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


@pytest.mark.parametrize(
    "name, shown",
    [("two\tparts\nhere\x1b[2J", "two parts here [2J"), (None, "<no name>"), ("", "<no name>")],
)
def test_a_name_never_breaks_the_line(lab, name, shown):
    a = item(1, name, PASSWORD)
    lab.build(a)
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, shown))


def test_an_id_that_is_no_id_is_not_printed(lab):
    lab.build(item(1, "Odd", PASSWORD) | {"id": f"x\t{PASSWORD}"})
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, "<no id>\tOdd\t1\n")


# --- the run itself ------------------------------------------------------------------------------------------


def test_nothing_is_written_and_no_extra_vault_call_is_made(lab):
    a = item(1, "Harbor login", PASSWORD)
    lab.build(a)
    # Configured needles are fetched one by one by redact.patterns(): this command must not cause that.
    needles = [{"id": a["id"], "label": "harbor"}]
    (lab.cfg / "config.json").write_text(json.dumps({"secret_vault_items": needles}))
    lab.rows(row(PASSWORD))

    def state():
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in lab.cfg.iterdir()}

    before = state()
    assert lab.run()[:2] == (0, line(a, 1))
    assert state() == before
    assert lab.calls() == ["sync", "list items"]


def test_the_module_command_end_to_end(lab):
    a = item(1, "Harbor login", PASSWORD)
    lab.build(a)
    lab.rows(row(f"note {PASSWORD}"))
    r = subprocess.run(
        [sys.executable, "-m", "mempalace.vault_hashes", "attribute", str(lab.file)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    lab.clean(r.stdout + r.stderr)
    assert (r.returncode, r.stdout) == (0, line(a, 1))


@pytest.mark.parametrize("args", [["attribute"], ["attribute", "a", "b"]])
def test_a_wrong_call_prints_the_usage(lab, args, capfd):
    assert VH.main(args) == 22
    assert "attribute" in capfd.readouterr().err


# --- each failure has its own exit code, prints no line, and names no value ----------------------------------


def _failed(lab, code):
    rc, out, err = lab.run()
    assert (rc, out) == (code, "")
    assert err.startswith("vault_hashes attribute: ") and err.count("\n") == 1


@pytest.mark.parametrize("how", ["sync", "list", "gone", "text", "empty", "object", "no-secret"])
def test_exit_2_when_the_vault_does_not_answer(lab, how):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(PASSWORD))
    items = lab.vault / "items.json"
    if how in ("sync", "list"):
        (lab.vault / f"fail-{how}").touch()
    elif how == "gone":
        (lab.vault.parent / "bin" / "bw").unlink()
    elif how == "no-secret":
        lab.items({"id": "x", "name": "bare"})
    else:
        items.write_text({"text": f"locked {PASSWORD}", "empty": "[]", "object": "{}"}[how])
    _failed(lab, 2)


GOOD = json.dumps(row(PASSWORD)).encode()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\n\n",
        GOOD + b"\n" + GOOD[:-9],
        GOOD + b"\n[1]\n",
        GOOD + b'\n{"id": "a", "document": "b"}\n',
        GOOD + b'\n{"id": "a", "metadata": "{}"}\n',
        GOOD + b'\n{"document": "a", "metadata": "{}"}\n',
        b'{"id": "a", "document": 5, "metadata": "{}"}',
        b'{"id": "a", "document": "b", "metadata": "{no"}',
        b'{"id": "a", "document": "b", "metadata": 7}',
        b'{"id": "a", "document": "b", "metadata": "[]"}',
        b'{"id": "a", "document": "\xff\xfe", "metadata": "{}"}',
        b'{"id": "a", "document": "\\ud800 lone", "metadata": "{}"}',
        b'{"id": "a", "document": "b", "metadata": {"k": "\\ud800"}}',
        b'{"id": "a", "document": "b", "metadata": ' + b'{"k":' * 200000 + b"1" + b"}" * 200001,
    ],
    ids=lambda c: f"{len(c)}b",
)
def test_exit_3_on_a_malformed_file_before_any_vault_call(lab, content):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.file.write_bytes(content)
    _failed(lab, 3)
    assert lab.calls() == []


@pytest.mark.parametrize("how", ["missing", "directory"])
def test_exit_3_on_a_file_that_cannot_be_read(lab, how):
    lab.build(item(1, "Harbor login", PASSWORD))
    if how == "directory":
        lab.file.mkdir()
    _failed(lab, 3)
    assert lab.calls() == []


@pytest.mark.parametrize("how", ["no-key", "no-list", "bad-key", "other-key", "open-key"])
def test_exit_4_when_the_key_is_missing_or_not_the_lists(lab, how):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(PASSWORD))
    key, listed = lab.cfg / R.VAULT_HASH_KEY_FILE, lab.cfg / R.VAULT_HASHES_FILE
    if how == "no-key":
        key.unlink()
    elif how == "no-list":
        listed.unlink()
    elif how == "open-key":
        key.chmod(0o644)
    else:
        key.write_text("zz" if how == "bad-key" else "ab" * 32 + "\n")
    before = sorted(p.name for p in lab.cfg.iterdir())
    _failed(lab, 4)
    assert lab.calls() == []
    assert sorted(p.name for p in lab.cfg.iterdir()) == before  # no key is ever made here


def test_exit_4_when_only_the_vault_can_show_the_key_is_wrong(lab):
    # Short values only: the list has no prefix file and so no mark of its key. No value of the vault is on it.
    lab.build(item(1, "Pin", SHORT))
    lab.rows(row(SHORT))
    assert lab.run()[0] == 0
    (lab.cfg / R.VAULT_HASH_KEY_FILE).write_text("ab" * 32 + "\n")
    _failed(lab, 4)


@pytest.mark.parametrize("config", ['{"secret_patterns": ["("]}', "{broken"])
def test_exit_5_when_names_cannot_be_judged(lab, config):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(PASSWORD))
    (lab.cfg / "config.json").write_text(config)
    rc, out, err = lab.run()  # an unparsed config is also named by mempalace's own notice
    assert (rc, out) == (5, "")
    assert err.splitlines()[-1] == "vault_hashes attribute: failed (SecretPatternsUnavailable)"
    assert lab.calls() == []


def test_exit_5_when_the_terminal_cannot_show_a_name(lab, monkeypatch):
    lab.build(item(1, "Caf\u00e9", PASSWORD))
    lab.rows(row(PASSWORD))
    monkeypatch.setattr(sys, "stdout", open(os.devnull, "w", encoding="ascii"))
    _failed(lab, 5)


def test_exit_5_on_anything_unforeseen_names_the_type_only(lab, monkeypatch):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(PASSWORD))

    def boom(*_a, **_k):
        raise RuntimeError(f"holding {PASSWORD}")

    monkeypatch.setattr(VH, "secret_fields", boom)
    _failed(lab, 5)
