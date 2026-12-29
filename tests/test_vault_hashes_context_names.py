"""``vault_hashes build`` names the items behind the list's context-only entries (Flow 673a7bda).

Everything here is made up. Every build goes through ``Build.run``, which fails when stdout or stderr holds a fake
value, a username, a URI, a field name or anything that looks like a hash.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

WORD, OTHER_WORD, STRONG_WORD = "sunshine", "harvest", "lantern"
PIN = "48" + "1377"
STRONG = "maple" + "Harbor" + "77"
SPACED = "two old" + " boats"
USER, URI, FIELD = "canary-user", "https://canary.example/login", "canary field"
HEAD = "vault_hashes: names of the context-only items: "


def item(name, password=None, **more):
    login = {"username": USER, "uris": [{"uri": URI}], "password": password}
    return {
        "id": "00000000-0000-4000-8000-000000000001",
        "type": 1,
        "name": name,
        "login": login,
    } | more


def hidden(value):
    return {"fields": [{"name": FIELD, "type": 1, "value": value}]}


class Build:
    def __init__(self, cfg, monkeypatch, capfd):
        self.cfg, self.monkeypatch, self.capfd = cfg, monkeypatch, capfd

    def run(self, *items):
        """Build from ``items``: (exit code, the lines printed)."""
        self.monkeypatch.setattr(VH, "_vault_items", lambda: list(items))
        rc = VH.main(["build"])
        out = self.capfd.readouterr()
        for s in (WORD, OTHER_WORD, STRONG_WORD, PIN, STRONG, SPACED, USER, URI, FIELD):
            assert s not in (out.out + out.err).lower() and s not in out.out + out.err
        assert not re.search(r"[0-9a-f]{16}", out.out + out.err), "a hash was printed"
        assert out.err == ""
        return rc, out.out.splitlines()

    def names(self, *items):
        """What the build's names line says after its fixed start."""
        rc, lines = self.run(*items)
        assert rc == 0 and len(lines) == 2 and lines[1].startswith(HEAD)
        return lines[1][len(HEAD) :]


@pytest.fixture
def build(tmp_path, monkeypatch, capfd):
    if os.name != "posix":
        pytest.skip("build() needs POSIX private files")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(tmp_path / ".mempalace"))
    words = frozenset({WORD, OTHER_WORD, STRONG_WORD})
    monkeypatch.setattr(VH, "dictionary_words", lambda *_a: words)
    R._cache["key"] = None
    yield Build(tmp_path / ".mempalace", monkeypatch, capfd)
    R._cache["key"] = None


def test_the_names_are_one_line_sorted_and_each_once(build):
    items = [
        item("Pump house", WORD),
        item("Garden gate", PIN),
        item("Pump house", OTHER_WORD),
        item("Boat shed", None, **hidden(OTHER_WORD)),
        item("Quiet login", STRONG),
        item("No password"),
    ]
    assert build.names(*items) == '["Boat shed", "Garden gate", "Pump house"]'


def test_the_counts_line_is_as_it_was(build):
    _rc, lines = build.run(item("Pump house", WORD), item("Quiet login", STRONG))
    assert lines[0].startswith(
        "vault_hashes: 2 hashes from 2 items written (0600); 1 context-only ("
    )


def test_no_context_only_entry_is_an_empty_list(build):
    assert build.names(item("Quiet login", STRONG)) == "[]"


def test_a_word_that_is_strong_elsewhere_names_nobody(build):
    """The list has it as a strong entry, so no context-only entry is behind the item with the plain word."""
    seed = item("Seed holder", None)
    seed["login"]["totp"] = STRONG_WORD
    assert build.names(item("Pump house", STRONG_WORD), seed) == "[]"


def test_a_retired_item_is_not_named(build):
    assert build.names(item("RETIRED-pump", WORD), item("Gate", PIN)) == '["Gate"]'


def test_a_word_left_in_the_password_history_names_its_item(build):
    old = item("Pump house", STRONG, passwordHistory=[{"password": WORD}])
    assert build.names(old) == '["Pump house"]'


@pytest.mark.parametrize(
    "name",
    [
        f"Pump {WORD}",  # its own value
        f"Pump {WORD.upper()}",
        "Pump " + " ".join(WORD),
        "Pump " + "".join(f"%{ord(c):02x}" for c in WORD),
        f"Pump {STRONG}",  # another item's
        f"Pump{STRONG}x",
        f"Pump {SPACED}",  # one no hash pass can take
    ],
    ids=["own", "case", "split", "percent", "another", "glued", "spaced"],
)
def test_a_name_that_holds_a_secret_is_counted_and_not_shown(build, name):
    items = [item(name, WORD), item("Gate", PIN), item("Quiet", STRONG), item("Boats", SPACED)]
    assert build.names(*items) == '["Gate"]; 1 more withheld (the name may hold a secret)'


@pytest.mark.parametrize(
    "value, name",
    [("Zq" + "7K", "Pump zq7k"), ("\u2800" * 3, "Pump " + "\u2800" * 3)],
    ids=["short-in-other-case", "not-seen"],
)
def test_a_secret_too_odd_for_the_list_is_withheld_too(build, value, name):
    said = build.names(
        item(name, WORD), item("Gate", PIN), item("Boat shed", None, **hidden(value))
    )
    assert said == '["Gate"]; 1 more withheld (the name may hold a secret)'


def test_a_name_the_redactor_would_change_is_withheld(build):
    shaped = "AKIA" + "QX7ZB2MN" + "4LKD9TRW"
    said = build.names(item(f"Pump {shaped}", WORD), item(f"Gate {shaped}", PIN))
    assert said == "[]; 2 more withheld (the name may hold a secret)"


def test_a_name_cannot_start_a_line_or_end_the_list(build):
    said = build.names(item('Pump"]\nvault_hashes: "x', WORD), item("Caf\u00e9 \ud800gate", PIN))
    assert said.isascii()
    assert json.loads(said) == ["Caf\u00e9 gate", 'Pump"] vault_hashes: "x']


def test_an_item_without_a_name_is_still_there(build):
    assert build.names(item(None, WORD), item("Gate", PIN)) == '["<no name>", "Gate"]'


def test_names_that_cannot_be_made_do_not_fail_a_build_that_wrote_its_list(build):
    build.cfg.mkdir(mode=0o700)
    (build.cfg / "config.json").write_text(json.dumps({"secret_patterns": WORD}))
    assert build.names(item("Pump house", WORD)) == "unavailable (SecretPatternsUnavailable)"
    listed = (build.cfg / R.VAULT_HASHES_FILE).read_text().splitlines()
    assert sum(ln.startswith("c ") for ln in listed) == 1
