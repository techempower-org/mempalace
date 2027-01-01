"""A listed value that a later rule cuts free of its token is redacted in the same call.

The keyed-hash pass looks up whole tokens, and it runs before the one-time-code rule and the PIN rule. Those
two take a digit run even when letters follow it with no separator, so "code 482113<value>" is one token to the
hash pass (the value is not looked up on its own) and, after the code rule, "[redacted code]<value>": the value
now stands alone, and was stored raw. A second redact() then took it, so the stored text was not a fixed point
of the rules it was written under. The hash pass now runs again whenever a later rule changed the text. Fakes are
built at run time: a short value (no prefix entry reaches one under ten characters) and no prefix file.
"""

from __future__ import annotations

import json
import os
import secrets
import string

import pytest

from mempalace import redact as R

KEY = bytes(range(32))
GONE = "[redacted vault listed]"


def _value(n: int) -> str:
    # letters only: the PIN rule takes every digit run near its word, so a digit inside the value would be cut
    # out by it too, and the value would not be the one thing left standing
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(n))


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _write(cfg, values):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER + "\n" + "".join(R.vault_hash(KEY, v) + "\n" for v in values)
    )
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    R._cache["key"] = None


SHAPES = [
    "your verification code 482113{v} expires soon",
    "the login code is 482113{v}",
    "Your PIN 4821{v} was set",
    "PIN No. 4821{v}",
    "the passcode 482113{v} works",
]
IDS = ["verification-code", "login-code", "pin", "pin-no", "passcode"]


@pytest.mark.parametrize("shape", SHAPES, ids=IDS)
@pytest.mark.parametrize("n", [6, 9])
def test_a_value_cut_free_by_a_later_rule_is_redacted(_config, shape, n):
    v = _value(n)
    _write(_config, [v])
    out = R.redact("note: " + shape.format(v=v) + "\n")
    assert v not in out
    assert GONE in out


@pytest.mark.parametrize("shape", SHAPES, ids=IDS)
def test_the_result_is_a_fixed_point(_config, shape):
    v = _value(8)
    _write(_config, [v])
    once = R.redact("note: " + shape.format(v=v) + "\n")
    assert R.redact(once) == once


@pytest.mark.parametrize("shape", SHAPES, ids=IDS)
def test_through_a_write(_config, shape):
    """The documents a backend write stores (BaseCollection's boundary calls redact_documents)."""
    v = _value(7)
    _write(_config, [v])
    (out,) = R.redact_documents(["note: " + shape.format(v=v)])
    assert v not in out


def test_skip_vault_hash_still_skips_it(_config):
    """A typed metadata value skips the hash pass; the second run must not bring it back."""
    v = _value(8)
    _write(_config, [v])
    out = R.redact("your verification code 482113" + v, skip_vault_hash=True)
    assert v in out


def test_text_no_later_rule_touches_is_unchanged(_config):
    """Control: an unlisted token glued to a code is left as the code rule leaves it."""
    v = _value(8)
    _write(_config, [_value(8)])
    out = R.redact("your verification code 482113" + v)
    assert out.endswith(v) and GONE not in out


def _write_context_only(cfg, value):
    """``value`` as a context-only entry ("c <hash>"): taken only after a credential cue, or anywhere in a value
    under a credential-named metadata key."""
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(R.VAULT_HASHES_HEADER + "\n" + "c " + R.vault_hash(KEY, value) + "\n")
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    R._cache["key"] = None


def test_a_context_only_value_cut_free_under_a_credential_key_is_redacted(_config):
    """The second run keeps the call's credential context: under "password" a context-only value is taken
    anywhere, also once the code rule has cut it free."""
    v = _value(8)
    _write_context_only(_config, v)
    (meta,) = R.redact_metadatas([{"password": "sign-in code 482113" + v}])
    assert v not in meta["password"]
    assert R.redact("sign-in code 482113" + v, cued=True).endswith(GONE)


def test_a_context_only_value_cut_free_in_prose_is_left(_config):
    """Control: in plain text, with no credential cue before it, the same context-only value stays."""
    v = _value(8)
    _write_context_only(_config, v)
    assert R.redact("sign-in code 482113" + v).endswith(v)


def _write_strong_and_context_only(cfg, strong, context_only):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER
        + "\n"
        + R.vault_hash(KEY, strong)
        + "\nc "
        + R.vault_hash(KEY, context_only)
        + "\n"
    )
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    R._cache["key"] = None


CUE_ACROSS = [
    "password {s} {c}",
    "password={s} {c}",
    "the password is {s} {c}",
    "token {s} | {c}",
    "pin {s} {c}",
    "password {s}\n{c}",
]


@pytest.mark.parametrize("shape", CUE_ACROSS, ids=lambda s: s.replace("\n", "NL"))
def test_a_cue_across_a_redacted_value_is_read_in_the_same_call(_config, shape):
    """A cue, a strong listed value, then a context-only one. The hash pass blanks placeholders before it reads
    a cue, so once the strong value is a placeholder the cue reaches the context-only value: on main that happened
    only on a second redact(), and the first left the value raw. The hash pass now runs again after its own hits."""
    strong = _value(10)
    context_only = _value(12)
    _write_strong_and_context_only(_config, strong, context_only)
    once = R.redact(shape.format(s=strong, c=context_only))
    assert strong not in once and context_only not in once
    assert R.redact(once) == once
