"""A short listed value glued to a word by "-" is redacted (Flow da26f153 (c), row 04f8aa07, 2026-12-26).

money's city account number (8 digits) sat in 135 drawer runs as "license-<value>": the [A-Za-z0-9_-] cut keeps
"license-<value>" one token, and the prefix probe reaches only values of 10+ characters, so the listed value
never matched. The hash pass now also cuts runs of letters, digits and "_", so a listed value of 6+ characters
between "-" or "." marks is looked up on its own; "_" still joins (an identifier holding a value is left, as
test_redact_vault_hashes pins). Fakes are built at run time.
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


def _digits(n):
    return "".join(secrets.choice(string.digits) for _ in range(n))


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _write(cfg, values):
    """A list of ``values`` and its key, with no prefix file (a short value has no prefix entry anyway)."""
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER + "\n" + "".join(R.vault_hash(KEY, v) + "\n" for v in values)
    )
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    R._cache["key"] = None


@pytest.mark.parametrize(
    "shape",
    ["license-{v}.", "ref-{v}-b", "x.{v}.y", "Licence-{v}", "acct-no-{v},"],
    ids=["hyphen-then-dot", "hyphens-both-sides", "dots", "capital-word", "two-words-then-comma"],
)
def test_a_listed_short_value_glued_by_a_mark_is_redacted(_config, shape):
    v = _digits(8)
    _write(_config, [v])
    text = "see " + shape.format(v=v) + " now"
    assert R.redact(text) == "see " + shape.format(v=GONE) + " now"


@pytest.mark.parametrize("n", [6, 7, 9])
def test_every_short_length_is_covered(_config, n):
    v = _digits(n)
    _write(_config, [v])
    assert R.redact(f"pin-{v} ok") == f"pin-{GONE} ok"


@pytest.mark.parametrize(
    "shape",
    ["#{v} ", "account {v},", "number {v} x"],
    ids=["hash", "account-comma", "number-space"],
)
def test_the_shapes_already_taken_stay_taken(_config, shape):
    v = _digits(8)
    _write(_config, [v])
    assert R.redact(shape.format(v=v)) == shape.format(v=GONE)


def test_an_unlisted_value_in_the_same_shape_stays(_config):
    _write(_config, [_digits(8)])
    text = "license-" + _digits(8) + ". and acct_" + _digits(7)
    assert R.redact(text) == text


@pytest.mark.parametrize("shape", ["abc{v}", "{v}9", "acct_{v}", "{v}_suffix"])
def test_a_listed_value_inside_a_longer_word_stays(_config, shape):
    # the cut is at "-" only: "abc<value>" and "acct_<value>" are one run, as before (the prefix probe takes
    # 10+ characters there)
    v = _digits(8)
    _write(_config, [v])
    text = "id " + shape.format(v=v) + " end"
    assert R.redact(text) == text


def test_a_listed_value_holding_a_hyphen_is_still_taken_whole(_config):
    v = _digits(4) + "-" + _digits(4)
    _write(_config, [v])
    assert R.redact(f"code {v} done") == f"code {GONE} done"


def test_a_second_redact_changes_nothing(_config):
    v = _digits(8)
    _write(_config, [v])
    once = R.redact(f"license-{v}.")
    assert R.redact(once) == once
