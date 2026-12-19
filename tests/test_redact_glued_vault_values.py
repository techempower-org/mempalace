"""A strong vault value glued inside a longer token is redacted when the prefix file is present (2026-12-18).

A 10-character WiFi password sat raw in a drawer glued after 9 letters: the hash pass judges whole tokens, so the
19-character token never matched. ``vault_hashes build`` now also writes ``vault-hash-prefixes`` (0600): a keyed
hash of each strong value's first 10 characters and the set of value lengths (never a value). The hash pass slides
one 10-character window per offset over tokens of 11 to 120 characters and, on a prefix hit, confirms the full
value only at the listed lengths. Without the prefix file the pass behaves as before: no probe, no error.
Fakes are built at run time.
"""

from __future__ import annotations

import json
import os
import secrets
import string
import time

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

KEY = bytes(range(32))
GONE = "[redacted vault listed]"


def _fake(n=10):
    alphabet = string.ascii_letters
    return "".join(secrets.choice(alphabet) for _ in range(n))


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _write(cfg, values, prefixes=True, mode=0o600, header=None, extra_lines=()):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER + "\n" + "".join(R.vault_hash(KEY, v) + "\n" for v in values)
    )
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    if prefixes:
        pp = cfg / R.VAULT_PREFIX_FILE
        long_ = [v for v in values if len(v) >= R._PREFIX_LEN]
        body = "".join(f"p {R.vault_hash(KEY, v[: R._PREFIX_LEN])}\n" for v in long_)
        body += "".join(f"l {n}\n" for n in sorted({len(v) for v in long_}))
        pp.write_text((header or R.VAULT_PREFIX_HEADER) + "\n" + body + "".join(extra_lines))
        os.chmod(pp, mode)
    R._cache["key"] = None


def test_a_value_glued_after_nine_letters_is_redacted():
    v = _fake()
    _write(_config_dir(), [v])
    glued = "abcdefghi" + v
    out = R.redact(f"wifi {glued}, then more")
    assert v not in out and GONE in out


def test_the_same_letters_alone_stay():
    v = _fake()
    _write(_config_dir(), [v])
    text = "wifi abcdefghi, then more"
    assert R.redact(text) == text


@pytest.mark.parametrize("shape", ["{p}{v}", "{v}{p}", "{p}{v}{p}", "{p}-{v}"])
def test_a_value_glued_on_either_side_is_redacted(shape):
    v = _fake(12)
    _write(_config_dir(), [v])
    out = R.redact("x " + shape.format(p="Qrstuvw", v=v) + " y")
    assert v not in out


def test_a_prefix_hit_without_the_full_value_stays():
    v = _fake(14)
    _write(_config_dir(), [v])
    tail = "0000"  # digits: never the fake's letters; reaches the listed length; 16 chars stay under every shape
    for text in (
        "x zz" + v[:12] + "Q y",
        "x zz" + v[:10] + tail + " y",
    ):  # the first 10 match, the full 14 do not
        assert R.redact(text) == text


def test_without_the_prefix_file_a_glued_value_is_left_as_before():
    v = _fake()
    _write(_config_dir(), [v], prefixes=False)
    text = f"x abcdefghi{v} y"
    assert R.redact(text) == text
    assert R.redact(f"x {v} y") == f"x {GONE} y"  # the whole-token pass still works


def test_a_token_longer_than_120_is_not_probed():
    v = _fake()
    _write(_config_dir(), [v])
    text = "x " + "a" * 115 + v + " y"
    assert R.redact(text) == text


@pytest.mark.parametrize(
    "breakage",
    ["mode", "header", "line"],
)
def test_a_broken_prefix_file_fails_closed(breakage):
    v = _fake()
    if breakage == "mode":
        _write(_config_dir(), [v], mode=0o644)
    elif breakage == "header":
        _write(_config_dir(), [v], header="not the header")
    else:
        _write(_config_dir(), [v], extra_lines=["q something\n"])
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")


def test_build_writes_the_prefix_file_with_no_value(monkeypatch, capsys):
    cfg = _config_dir()
    v, short = _fake(16), _fake(7)
    items = [{"name": "a", "login": {"password": v}}, {"name": "b", "login": {"password": short}}]
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    monkeypatch.setattr(VH, "_vault_items", lambda: items)
    assert VH.build() == 0
    pp = cfg / R.VAULT_PREFIX_FILE
    assert pp.stat().st_mode & 0o777 == 0o600
    body = pp.read_text()
    assert v not in body and short not in body and v[:10] not in body
    assert (
        "l 16" in body and "l 7" not in body
    )  # lengths of values long enough to probe, never a value
    out = capsys.readouterr().out
    assert v not in out
    R._cache["key"] = None
    assert v not in R.redact(f"x Abcdefghi{v} y")


def test_the_probe_costs_little_on_a_long_document():
    vals = [_fake(n) for n in (10, 12, 16, 24, 32)]
    words = [_fake(secrets.choice(range(4, 30))) for _ in range(10_000)]
    doc = " ".join(words)

    def best(fn):
        b = float("inf")
        for _ in range(3):
            t = time.process_time()
            fn()
            b = min(b, time.process_time() - t)
        return b

    _write(_config_dir(), vals, prefixes=False)
    R.redact("warm")
    base = best(lambda: R._cache["patterns"] and R.redact(doc))
    _write(_config_dir(), vals, prefixes=True)
    R.redact("warm")
    probed = best(lambda: R.redact(doc))
    ratio = probed / base
    print(f"probe timing ratio on a 10k-token document: {ratio:.2f}")
    assert ratio < 3.0


def _config_dir():
    return __import__("pathlib").Path(os.environ["MEMPALACE_CONFIG_DIR"])
