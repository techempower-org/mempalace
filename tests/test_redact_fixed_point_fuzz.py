"""redact() is a fixed point: a second call changes nothing, over seeded synthetic text built around listed values.

A write stores what redact() returns, and a later scan judges the stored text with the same rules: whatever a second
call would still take was stored raw. This feeds redact() text built from a fixed seed: listed values (short ones
under the prefix length, longer ones the prefix probe finds inside a token, context-only ones), credential cues,
code and PIN words, digit runs, hex and random runs, and separators, glued in random order. Every key, list and
value is built here; nothing is read from outside the test.

Sized for the suite: INPUTS inputs at SEED take about 10 s, 16 s on a loaded test host. A failure prints the seed's index of
each input that changed on the second call, so it can be rerun alone.
"""

from __future__ import annotations

import json
import os
import random
import string

import pytest

from mempalace import redact as R

KEY = bytes(range(32))
SEED = 884
INPUTS = 8000

_LOWER = string.ascii_lowercase
_ALNUM = string.ascii_letters + string.digits
_SEPS = [
    "",
    "",
    " ",
    " ",
    "  ",
    "-",
    "_",
    ".",
    ":",
    "=",
    ": ",
    "= ",
    "\n",
    " | ",
    ",",
    ", ",
    '"',
    "'",
    "/",
    "@",
]
_CUES = [
    "password",
    "pin",
    "PIN",
    "token",
    "secret",
    "the password is",
    "passcode",
    "api_key",
    "dbPassword",
    "pw",
]
_CODE_WORDS = [
    "verification code",
    "sign-in code",
    "login code",
    "your code",
    "PIN No.",
    "PIN code",
    "account",
]
_FILLER = [
    "the",
    "notes",
    "build",
    "value",
    "set",
    "done",
    "run",
    "file",
    "is",
    "was",
    "for",
    "now",
    "ok",
]


def _run(rng: random.Random, alphabet: str, lo: int, hi: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(lo, hi)))


def _values(rng: random.Random):
    strong = [
        _run(rng, _LOWER, 6, 9) for _ in range(3)
    ]  # under the prefix length: whole tokens only
    strong += [
        _run(rng, _ALNUM, 10, 16) for _ in range(3)
    ]  # the prefix probe finds these inside a token
    context_only = [_run(rng, _LOWER, 8, 12) for _ in range(3)]
    return strong, context_only


def _prefix_text(values):
    pk = R._prefix_key(KEY)
    by: dict = {}
    for v in values:
        if len(v) >= R._PREFIX_LEN and R._HASH_TOKENS[0].fullmatch(v):
            by.setdefault(R.prefix_hash(pk, v[: R._PREFIX_LEN]), set()).add(len(v))
    body = "".join(
        f"p {h} {','.join(str(n) for n in sorted(ns))}\n" for h, ns in sorted(by.items())
    )
    return R.VAULT_PREFIX_HEADER + "\n" + body


@pytest.fixture
def listed(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    strong, context_only = _values(random.Random(SEED))
    prefixes = _prefix_text(strong)
    entries = [R.vault_hash(KEY, v) for v in strong]
    entries += ["c " + R.vault_hash(KEY, v) for v in context_only]
    entries += list(R._prefix_marks(KEY, prefixes))
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    files = {
        R.VAULT_HASH_KEY_FILE: KEY.hex() + "\n",
        R.VAULT_HASHES_FILE: R.VAULT_HASHES_HEADER + "\n" + "".join(e + "\n" for e in entries),
        R.VAULT_PREFIX_FILE: prefixes,
    }
    for name, text in files.items():
        (cfg / name).write_text(text)
        os.chmod(cfg / name, 0o600)
    R._cache["key"] = None
    yield strong, context_only
    R._cache["key"] = None


def _piece(rng: random.Random, strong, context_only) -> str:
    kind = rng.random()
    if kind < 0.22:
        return rng.choice(strong)
    if kind < 0.34:
        return rng.choice(context_only)
    if kind < 0.46:
        return rng.choice(_CUES)
    if kind < 0.56:
        return rng.choice(_CODE_WORDS)
    if kind < 0.70:
        return _run(rng, string.digits, 4, 8)
    if kind < 0.76:
        return _run(rng, "0123456789abcdef", 8, 40)
    if kind < 0.84:
        return _run(rng, _ALNUM, 3, 30)
    return rng.choice(_FILLER)


def _text(rng: random.Random, strong, context_only) -> str:
    out = []
    for _ in range(rng.randint(2, 9)):
        out.append(_piece(rng, strong, context_only))
        out.append(rng.choice(_SEPS))
    return "".join(out)


def test_a_second_redact_changes_nothing(listed):
    strong, context_only = listed
    rng = random.Random(SEED + 1)
    changed = []
    for i in range(INPUTS):
        text = _text(rng, strong, context_only)
        once = R.redact(text)
        if R.redact(once) != once:
            changed.append(i)
    assert changed == [], (
        f"{len(changed)} of {INPUTS} inputs changed on a second redact(): {changed[:20]}"
    )


def test_the_inputs_reach_the_list(listed):
    """Control: the generator's text holds listed values the hash pass takes, so a green above is not vacuous."""
    strong, context_only = listed
    rng = random.Random(SEED + 1)
    taken = sum(
        "[redacted vault listed]" in R.redact(_text(rng, strong, context_only)) for _ in range(500)
    )
    assert taken > 100
