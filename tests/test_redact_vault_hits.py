"""``redact.vault_hits(text)``: the vault labels the redactor's own match pass finds in ``text``, never a value.

A caller that asks "does this text hold a vault value" used to count ``[redacted vault <label>]`` markers before and
after ``redact()``. That reads a NEW marker as a value, which holds only while no pass matches inside or across an
existing placeholder, and it cannot tell a vault value from a credential SHAPE when it looks at "the text changed".
``vault_hits`` answers from the match pass itself: the label of every vault kind a pass replaced, in the same order
and on the same text as ``redact()``.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from mempalace import redact as R

# Built at run time so the file holds no credential-shaped literal: a plain lower-case password no shape takes.
PLAIN = "maple" + "harbor" + "seven"
KEY = bytes(range(32))
MARK = "[redacted vault listed]"


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _write(cfg, values=(PLAIN,), key=KEY):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(key.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER + "\n" + "".join(R.vault_hash(key, v) + "\n" for v in values)
    )
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    R._cache["key"] = None


def test_a_listed_value_is_a_hit_by_its_label_never_its_value(_config):
    _write(_config)
    hits = R.vault_hits(f"the password is {PLAIN} for now")
    assert hits == ["listed"]
    assert PLAIN not in repr(hits)


def test_text_without_a_vault_value_has_no_hit(_config):
    _write(_config)
    assert R.vault_hits("nothing secret here, just prose") == []
    assert R.vault_hits("") == []


def test_a_credential_shape_changes_the_text_but_is_no_vault_hit(_config):
    # "the text changed" is not the vault test: redact() rewrites shapes too
    _write(_config)
    token = "ghp" + "_" + "aB3dEfGh1jKlMnOpQrStUvWxYz0123456789"
    text = f"token {token} in a note"
    assert R.redact(text) != text
    assert R.vault_hits(text) == []


def test_an_existing_placeholder_alone_is_no_hit(_config):
    _write(_config)
    assert R.vault_hits(f"already redacted: {MARK}") == []


def test_a_value_beside_an_existing_placeholder_is_a_hit(_config):
    _write(_config)
    assert R.vault_hits(f"{MARK} and again {PLAIN}") == ["listed"]


def test_a_pass_that_swallows_a_placeholder_still_reports_its_hit(_config, monkeypatch):
    # The counting test's blind spot: a pass whose match spans an existing marker AND a value replaces the two with
    # one marker, so the marker count does not rise. The match pass still saw a vault value.
    value = "river" + "stone" + "nine"
    rx = re.compile(r"(?P<_mprkeep>(?!))|(?P<_mpr0>\[redacted vault demo\] " + value + r")")
    monkeypatch.setattr(R, "patterns", lambda: [(rx, ["vault demo"])])
    text = f"see [redacted vault demo] {value} here"
    out = R.redact(text)
    assert out.count("[redacted vault demo]") == text.count(
        "[redacted vault demo]"
    )  # the count cannot tell
    assert R.vault_hits(text) == ["demo"]


def test_only_vault_kinds_are_hits_labels_unique_and_sorted(_config, monkeypatch):
    a, b = "alpha" + "value" + "one", "bravo" + "value" + "two"
    rx = re.compile(
        r"(?P<_mprkeep>(?!))|(?P<_mpr0>" + a + r")|(?P<_mpr1>" + b + r")|(?P<_mpr2>zzshape)"
    )
    monkeypatch.setattr(R, "patterns", lambda: [(rx, ["vault zeta", "vault alpha", "shape"])])
    assert R.vault_hits(f"{b} {a} {a} zzshape") == ["alpha", "zeta"]


def test_vault_hits_matches_what_redact_replaces(_config):
    # the same pass, the same order: a text redact() leaves without a vault marker has no hit, and the reverse
    _write(_config)
    for text in (f"pw {PLAIN}", "plain prose", f"{MARK} only", f"x={PLAIN};y"):
        out = R.redact(text)
        added = out.count("[redacted vault ") - text.count("[redacted vault ")
        assert bool(R.vault_hits(text)) == (added > 0), text.replace(PLAIN, "<v>")


@pytest.mark.parametrize("lead", ["PIN: 4821", "PIN is 4821", "PIN code 4821"])
def test_a_value_that_a_later_rule_cuts_free_is_a_hit_too(_config, lead):
    # one token to the hash pass until the PIN rule takes the digits; redact() then runs the hash pass again
    _write(_config)
    text = f"{lead}{PLAIN}"
    assert "[redacted vault listed]" in R.redact(text)
    assert R.vault_hits(text) == ["listed"]


def test_a_value_the_webhook_pass_takes_first_is_no_vault_hit(_config):
    # redact() runs the webhook-JSON pass before the vault pass, so a listed value under a webhook key is gone (as a
    # webhook id) before the vault pass looks; vault_hits must read that same text, or it reports a hit redact() never
    # makes (money N1 on #817).
    wid = (
        "1" + "234567890123456789"
    )  # built at run time: a 19-digit webhook id, listed in the vault too
    _write(_config, values=(wid,))
    text = json.dumps({"webhook_id": wid, "note": "x"})
    assert "[redacted vault" not in R.redact(text)
    assert R.vault_hits(text) == []
    assert R.vault_hits(f"plain {wid} here") == [
        "listed"
    ]  # the same value outside a webhook key is a hit


def test_a_kind_glued_into_a_whole_run_take_is_recorded():
    # A whole-run kind's take swallows a later match that starts inside its run (two values glued into one run are
    # one take). That match is replaced too, so its kind is recorded: a vault kind glued after a vendor value is
    # still a vault hit (money N2 on #817).
    rx = re.compile(
        r"(?P<_mprkeep>\[redacted [^\]]*\])|(?P<_mpr0>gh" + r"p_[a-z]{10})|(?P<_mpr1>zz[a-z]{4}zz)"
    )
    text = "see " + "gh" + "p_" + "a" * 10 + "zzabcdzz" + " end"
    seen: set = set()
    out = R._sub_pass(rx, ["github", "vault glued"], text, seen=seen)
    assert out.count("[redacted") == 1 and "zzabcdzz" not in out
    assert seen == {"github", "vault glued"}
