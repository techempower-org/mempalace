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
QUOTED = "slate" + '"' + "Willow" + "84"
ACCENTED = "caf\u00e9" + "Orchard" + "52"
PIN = "48" + "13"
AT = "Fern" + "@Gully" + "77"
FOREIGN = "Moss" + "%Gate" + "5"  # in no vault item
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

    def redacts(self, metadata):
        """Whether a write of ``metadata`` changes it, with the vault list on."""
        (self.cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
        R._cache["key"] = None
        return R.redact_metadatas(metadata) != metadata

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
    if os.name != "posix":
        pytest.skip("build() needs POSIX private files")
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
    "metadata",
    [{"note": HIDDEN}, {"a": [{"b": f"x {HIDDEN}"}]}, {f"k {HIDDEN}": 1}],
    ids=["value", "nested", "key"],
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


@pytest.mark.parametrize("value", ["sunshine", "4813" + "57"], ids=["word", "short-digits"])
@pytest.mark.parametrize(
    "metadata, rows",
    [
        ({"password": "a {} b"}, 1),
        ({"login": {"dbPassword": [{"now": "a {} b"}]}}, 1),
        ({"note": "a {} b"}, 0),
        ({"password": "x", "note": "a {} b"}, 0),
    ],
    ids=["under-the-key", "at-depth", "another-key", "beside-the-key"],
)
def test_a_cue_only_value_matches_under_a_credential_key(lab, value, metadata, rows):
    # As redact_metadatas() judges it: the key makes its whole value credential context.
    metadata = json.loads(json.dumps(metadata).replace("{}", value))
    a = item(1, "Porch", value)
    lab.build(a)
    lab.rows(row(metadata=metadata))
    assert lab.redacts(metadata) == bool(rows)
    assert lab.run()[:2] == (0, line(a, 1) if rows else "")


@pytest.mark.parametrize(
    "metadata, rows",
    [
        ({"filed_at": "2026-12-28T08:15:06.{}"}, 0),
        ({"password": "2026-12-28T08:15:06.{}"}, 1),
        ({"note": "at 2026-12-28T08:15:06.{}"}, 1),
        ({"deep": {"filed_at": "2026-12-28T08:15:06.{}"}}, 1),
    ],
    ids=["timestamp", "credential-key", "more-text", "nested"],
)
def test_a_digit_run_of_a_timestamp_is_no_match(lab, metadata, rows):
    digits = "4813" + "57"
    metadata = json.loads(json.dumps(metadata).replace("{}", digits))
    a = item(1, "Licence", identity={"licenseNumber": digits})
    lab.build(a)
    lab.rows(row(metadata=metadata))
    assert lab.redacts(metadata) == bool(rows)
    assert lab.run()[:2] == (0, line(a, 1) if rows else "")


@pytest.mark.parametrize(
    "metadata, rows",
    [
        ({"source_key": "{}"}, 0),
        ({"source_key": "x {}"}, 1),
        ({"deep": {"source_key": "{}"}}, 1),
        ({"another_key": "{}"}, 1),
    ],
    ids=["source-key", "more-text", "nested", "another-key"],
)
def test_a_source_key_is_no_match_where_the_redactor_keeps_it(lab, metadata, rows):
    digest = "ab12" * 16
    metadata = json.loads(json.dumps(metadata).replace("{}", digest))
    a = item(1, "Digest", digest)
    lab.build(a)
    lab.rows(row(metadata=metadata))
    assert lab.redacts(metadata) == bool(rows)
    assert lab.run()[:2] == (0, line(a, 1) if rows else "")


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
    ids=[
        "alone",
        "dash-before",
        "marks-after",
        "escape-before",
        "placeholder",
        "cut-short",
        "lower-case",
        "short-after-dash",
        "short-before-underscore",
        "short-in-url",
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
    "name",
    [f"old {PASSWORD}", f"x{OTHER}y", f"key {AWS_SHAPED}", "Porch sunshine"],
    ids=["own", "glued", "provider-shape", "word"],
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
    "name",
    [
        f"https://admin:{FOREIGN}@router.lan",
        f"Router password={FOREIGN}",
        f"password = {list(AT.encode())}",
    ],
    ids=["url-password", "assignment", "byte-array"],
)
def test_a_name_the_redactor_changes_is_withheld(lab, name):
    lab.secret |= {AT, FOREIGN, str(list(AT.encode()))}
    assert R.redact(name) != name
    a = item(1, name, AT)
    lab.build(a)
    lab.rows(row(AT))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


@pytest.mark.parametrize(
    "name",
    [
        f"https://admin\uff1a{FOREIGN}\uff20router.lan",
        f"Router pass\u034fword={FOREIGN}",
        f"Router pass\uff05\uff17\uff17ord={FOREIGN}",
    ],
    ids=["url-fullwidth", "assignment-split", "assignment-fullwidth-percent"],
)
def test_a_name_the_redactor_changes_once_it_is_plain_is_withheld(lab, name):
    lab.secret.add(FOREIGN)
    assert R.redact(name) == name
    a = item(1, name, PASSWORD)
    lab.build(a)
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


def _percent(value):
    return "".join(f"%{b:02X}" for b in value.encode())


@pytest.mark.parametrize(
    "value, spelled",
    [
        (AT, AT.replace("@", "%40")),
        (AT, _percent(AT)),
        (AT, _percent(_percent(AT))),
        (AT, "\\u0046" + AT[1:]),
        (AT, "\\x46" + AT[1:]),
        (AT, AT.replace("@", "\\@")),
        (AT, AT.lower()),
        (AT, AT.upper()),
        (AT, AT.replace("@", "&#64;")),
        (AT, AT.replace("@", "%40").lower()),
        (AT, AT.replace("@", "%5Cu0040")),
        (AT, AT[:6] + " " + AT[6:]),
        (AT, AT[:6] + "\u200b" + AT[6:]),
        (ACCENTED, ACCENTED.replace("\u00e9", "e\u0301")),
        ("Caf" + "e", "Caf" + "e\u0301"),  # too short for the hash pass
        (AT, AT[:6] + "&#8203;" + AT[6:]),
        ("nova" + '"' + "Slate" + "66", "\\nova" + '\\"' + "Slate" + "66"),
        (AT, AT[:6] + "\u034f" + AT[6:]),
        (AT, AT[:6] + "\ufe0f" + AT[6:]),
        (AT, AT[:6] + "\u3164" + AT[6:]),
        (AT, AT[:6] + "\u2800" + AT[6:]),
        (AT, "\u0336".join(AT)),
        (AT, AT[:6] + "%CD%8F" + AT[6:]),
        (AT, AT[:6] + "%00" + AT[6:]),
        (AT, AT.replace("@", "% 40")),
        (AT, AT.replace("@", "%4\u034f0")),
        (AT, AT.replace("@", "\uff05\uff14\uff10")),
        (AT, AT.replace("@", "% 25 40")),
        (AT, AT.replace("@", "&# 64;")),
        (AT, AT.replace("@", "\uff3cu0040")),
        ("Nov" + "@7", "\uff3cNov" + "\uff3cu00407"),  # too short for the hash pass
        ("\u2800" * 4, "\u2800" * 4 + " desk"),
        (AT, AT.replace("@", "\\100")),
        (AT, "".join(f"\\{ord(c):03o}" for c in AT)),
        (AT, AT.replace("@", "\\\\100")),
        (AT, AT.replace("@", "\\100").lower()),
        (AT, "\\U00000046" + AT[1:]),
        (AT, "\\u{46}" + AT[1:]),
        ("Fern" + "1Gully" + "77", "Fern" + "\\1Gully" + "77"),
    ],
    ids=[
        "percent-one",
        "percent-all",
        "percent-twice",
        "backslash-u",
        "backslash-x",
        "backslash-char",
        "lower",
        "upper",
        "html",
        "percent-and-lower",
        "percent-then-backslash-u",
        "split-by-space",
        "split-by-zero-width",
        "decomposed",
        "accent-after-the-end",
        "split-by-encoded-zero-width",
        "escape-that-eats-the-first-letter",
        "split-by-grapheme-joiner",
        "split-by-variation-selector",
        "split-by-hangul-filler",
        "split-by-blank-braille",
        "struck-through",
        "split-by-encoded-grapheme-joiner",
        "split-by-encoded-control",
        "percent-split-by-space",
        "percent-split-by-grapheme-joiner",
        "percent-fullwidth",
        "percent-twice-split-by-space",
        "html-split-by-space",
        "backslash-u-fullwidth",
        "case-that-an-escape-needs",
        "a-value-that-does-not-show",
        "octal",
        "octal-all",
        "octal-escaped-twice",
        "octal-and-lower",
        "backslash-U",
        "backslash-u-braces",
        "backslash-digit-that-is-the-digit",
    ],
)
@pytest.mark.parametrize("glue", ["Router {}", "x{}y"], ids=["apart", "glued"])
def test_a_name_holding_a_secret_spelled_another_way_is_withheld(lab, value, spelled, glue):
    lab.secret |= {value, spelled}
    assert value not in spelled or value.endswith(("e", "\u2800"))
    a = item(1, glue.format(spelled), value, **hidden(PASSWORD))
    lab.build(a)
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


@pytest.mark.parametrize(
    "name",
    [
        "100% wool & co",
        "50%25 off \\o/ caf\u00e9",
        "C:\\new\\ud800abcdef &amp; more",
        "Lock \\999 \\U00110000 \\u{110000} \\u{d800}",
        "ROUTER at Home",
        "Cr\u00e8me Br\u00fbl\u00e9e re\u0301sume\u0301 \u2764\ufe0f \ud55c\uae00 \u0939\u093f\u0928\u094d\u0926\u0940",
        "Home Assistant Long Lived Access Page For The Harbor 2026 Kitchen Tablet",
        "Home%0AAssistant%0ALong%0ALived%0AAccess%0APage%0AFor%0AThe%0AHarbor%0A2026%0AKitchen%0ATablet",
    ],
)
def test_a_name_that_only_looks_encoded_is_printed_as_it_is(lab, name):
    a = item(1, name, PASSWORD)
    lab.build(a, item(2, "Blank", "\u200b" * 7))
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1))


def test_a_name_with_too_many_decodings_to_judge_is_withheld(lab):
    a = item(1, "%" + "25" * 7 + " &" + "amp;" * 7 + " " + "\\" * 128, PASSWORD)
    lab.build(a)
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


def public_field(value):
    return {
        "fields": [
            {"name": "ssid", "type": 1, "value": value},
            {"name": "palace-public", "type": 0, "value": value},
        ]
    }


GONE = {
    "replaced": lambda it: it | {"login": {"password": AT}},
    "deleted": lambda it: None,
    "retired": lambda it: it | {"name": "RETIRED-" + it["name"]},
    "declared-public": lambda it: it | {"login": {}} | public_field(it["login"]["password"]),
}


def _gone(lab, name, value, how):
    """An item called ``name``, after ``value`` was listed for another item and then left the vault."""
    a, was = item(1, name, PASSWORD), item(2, "Door", value)
    lab.build(a, was)
    now = GONE[how](was)
    lab.items(a, *([now] if now else []))
    lab.rows(row(PASSWORD))
    return a


@pytest.mark.parametrize("how", GONE)
@pytest.mark.parametrize("glue", ["old {} desk", "x{}y"], ids=["apart", "glued"])
def test_a_name_holding_a_listed_value_the_vault_no_longer_has_is_withheld(lab, how, glue):
    name = glue.format(OTHER)
    a = _gone(lab, name, OTHER, how)
    assert lab.redacts({"note": name})
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


@pytest.mark.parametrize(
    "value, spelled",
    [
        (OTHER, _percent(OTHER)),
        (OTHER, _percent(_percent(OTHER))),
        (OTHER, "\\u0076" + OTHER[1:]),
        (OTHER, "&#118;" + OTHER[1:]),
        (OTHER, "\\166" + OTHER[1:]),
        (OTHER, OTHER[:6] + "\u200b" + OTHER[6:]),
        (OTHER, OTHER[:6] + " " + OTHER[6:]),
        (OTHER, OTHER[:6] + "%20" + OTHER[6:]),
        (SHORT, SHORT),
        (SHORT, _percent(SHORT)),
        (SHORT, SHORT[:3] + "\u200b" + SHORT[3:]),
        ("sunshine", "sunshine"),
        ("4813" + "57", "4813" + "57"),
    ],
    ids=[
        "percent",
        "percent-twice",
        "backslash-u",
        "html",
        "octal",
        "split-by-zero-width",
        "split-by-space",
        "split-by-encoded-space",
        "short",
        "short-percent",
        "short-split-by-zero-width",
        "word-without-a-cue",
        "digits-without-a-cue",
    ],
)
def test_a_value_the_vault_no_longer_has_is_seen_in_every_form_of_a_name(lab, value, spelled):
    lab.secret |= {value, spelled}
    a = _gone(lab, f"Router {spelled} desk", value, "replaced")
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


def test_a_name_holding_no_listed_value_is_shown_after_one_left_the_vault(lab):
    a = _gone(lab, "Router desk", OTHER, "deleted")
    assert lab.run()[:2] == (0, line(a, 1))


def _once(value, ascii_only=True):
    return json.dumps(value, ensure_ascii=ascii_only)[1:-1]


@pytest.mark.parametrize(
    "value, spelled",
    [
        (QUOTED, _once(QUOTED)),
        (QUOTED, _once(_once(QUOTED))),
        (ACCENTED, _once(ACCENTED)),
        (ACCENTED, _once(_once(ACCENTED))),
        (ACCENTED + '"', _once(ACCENTED + '"', ascii_only=False)),
        (f" {QUOTED} ", _once(QUOTED)),
    ],
    ids=["quote", "quote-twice", "accent", "accent-twice", "accent-kept", "trimmed"],
)
@pytest.mark.parametrize("glue", ["Router {}", "x{}y"], ids=["apart", "glued"])
def test_a_name_holding_an_escaped_secret_is_withheld(lab, value, spelled, glue):
    lab.secret |= {value, spelled}
    assert spelled != value
    a = item(1, glue.format(spelled), value, **hidden(PASSWORD))
    lab.build(a)
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


@pytest.mark.parametrize(
    "more",
    [
        {"login": {"password": PIN}},
        {"login": {"password": f" {PIN} "}},
        {"passwordHistory": [{"password": PIN}]},
        {"notes": f"pin: {PIN}"},
        {"card": {"code": PIN}},
    ],
    ids=["password", "trimmed", "history", "note", "card"],
)
@pytest.mark.parametrize("where", ["same item", "another item"])
def test_a_name_holding_a_secret_too_short_to_list_is_withheld(lab, more, where):
    lab.secret.add(PIN)
    a = item(1, f"Router {PIN} desk", **hidden(PASSWORD))  # no word redact() reads as a cue
    items = [a | more] if where == "same item" else [a, item(2, "Door") | more]
    lab.build(*items)
    # Only names are judged by it: a row holding it alone is no match, and it is not missing from the list.
    lab.rows(row(PASSWORD), row(f"password={PIN}"))
    rc, out, err = lab.run()
    assert (rc, out) == (0, line(a, 1, "<name withheld>"))
    assert "not on the list" not in err


def test_a_name_holding_a_secret_too_long_to_list_is_withheld(lab):
    long = "ab, " * 150
    lab.secret.add(long.strip())
    a = item(1, f"note {long}", long, **hidden(PASSWORD))
    lab.build(a)
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1, "<name withheld>"))


def test_a_short_value_that_is_no_secret_withholds_no_name(lab):
    public = [
        {"name": "ssid", "type": 1, "value": PIN},
        {"name": "palace-public", "type": 0, "value": PIN},
    ]
    a = item(1, f"Router {PIN} at home", PASSWORD, fields=public)
    lab.build(a, item(2, "RETIRED-Door", PIN), item(3, "Blank", " "), item(4, "Empty", ""))
    lab.rows(row(PASSWORD))
    assert lab.run()[:2] == (0, line(a, 1))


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


@pytest.mark.parametrize("mode, said", [(0o600, False), (0o640, True), (0o604, True)])
def test_a_rows_file_open_to_others_is_said_on_stderr(lab, mode, said):
    a = item(1, "Harbor login", PASSWORD)
    lab.build(a)
    lab.rows(row(PASSWORD))
    lab.file.chmod(mode)
    rc, out, err = lab.run()
    assert (rc, out) == (0, line(a, 1))
    assert ("the rows file is open to other users" in err) is said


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
        b'{"id": "a", "document": "first", "document": "b", "metadata": "{}"}',
        b'{"id": "a", "document": "b", "metadata": {"k": "first", "k": 1}}',
        b'{"id": "a", "document": "b", "metadata": "{\\"a\\": {\\"k\\": 1, \\"k\\": 2}}"}',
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


def test_exit_2_when_the_vault_answer_is_nested_too_deep(lab):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(PASSWORD))
    (lab.vault / "items.json").write_text("[" * 200_000 + "]" * 200_000)
    _failed(lab, 2)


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


@pytest.mark.parametrize("how", ["gone", "another-build", "malformed", "open"])
def test_exit_4_when_redaction_would_refuse_the_prefix_file(lab, how):
    lab.build(item(1, "Harbor login", PASSWORD))
    lab.rows(row(PASSWORD))
    path = lab.cfg / R.VAULT_PREFIX_FILE
    if how == "gone":
        path.unlink()
    elif how == "another-build":
        path.write_text(path.read_text().replace("p ", "p 0", 1)[:-1] + "\n")
    elif how == "malformed":
        path.write_text("junk\n")
    else:
        path.chmod(0o644)
    with pytest.raises(R.SecretPatternsUnavailable):
        R._hash_passes(True)
    _failed(lab, 4)
    assert lab.calls() == []


def test_exit_4_names_a_stale_list_as_a_possible_cause(lab):
    # Short values only, so the list has no mark; every one of them has been replaced since the build.
    lab.build(item(1, "Pin", SHORT))
    lab.items(item(1, "Pin", MARKED))
    lab.rows(row(MARKED))
    rc, out, err = lab.run()
    assert (rc, out) == (4, "")
    assert "key" in err and "stale" in err and "run build" in err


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


@pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="no list of open descriptors here")
@pytest.mark.parametrize("closed", [False, True], ids=["stdout-open", "stdout-closed"])
def test_output_that_fails_leaves_no_descriptor_open(monkeypatch, closed):
    """Failed output goes to /dev/null through stdout's own number, and nothing else stays open."""
    r, w = os.pipe()

    class Broken:
        def write(self, _text):
            if closed:
                os.close(w)  # so the next open() is given stdout's number
            raise BrokenPipeError

        def fileno(self):
            return w

    monkeypatch.setattr(sys, "stdout", Broken())
    before = set(os.listdir("/dev/fd"))
    try:
        with pytest.raises(BrokenPipeError):
            VH._print_lines(["x"])
        monkeypatch.undo()
        assert set(os.listdir("/dev/fd")) == before
        assert os.path.samestat(os.fstat(w), os.stat(os.devnull))
    finally:
        os.close(r)
        os.close(w)


@pytest.mark.parametrize("rows", [1, 3000])
def test_exit_5_when_nobody_reads_the_output(lab, rows):
    # A few lines fail only at the flush, and Python would flush them again at exit (rc 120).
    lab.build(*(item(n, f"Item {n} " + "x" * 60, PASSWORD) for n in range(rows)))
    lab.rows(row(PASSWORD))
    r, w = os.pipe()
    os.close(r)
    try:
        p = subprocess.run(
            [sys.executable, "-m", "mempalace.vault_hashes", "attribute", str(lab.file)],
            stdout=w,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
    finally:
        os.close(w)
    lab.clean(p.stderr)
    assert (p.returncode, p.stderr) == (5, "vault_hashes attribute: failed (BrokenPipeError)\n")


@pytest.mark.parametrize("rows, rc", [(PASSWORD, 0), (None, 3)], ids=["match", "failed"])
@pytest.mark.parametrize("how", ["closed", "nobody-reads"])
def test_a_summary_nobody_can_get_changes_nothing_else(lab, how, rows, rc):
    a = item(1, "Harbor login", PASSWORD)
    lab.build(a)
    lab.rows(*([row(rows)] if rows else []))
    r, w = os.pipe()
    os.close(r)
    close = "2>&-" if how == "closed" else ""
    try:
        p = subprocess.run(
            ["/bin/sh", "-c", f'exec "$@" {close}', "sh"]
            + [sys.executable, "-m", "mempalace.vault_hashes", "attribute", str(lab.file)],
            stdout=subprocess.PIPE,
            stderr=w,
            text=True,
            timeout=60,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
    finally:
        os.close(w)
    lab.clean(p.stdout)
    assert (p.returncode, p.stdout) == (rc, line(a, 1) if rows else "")
