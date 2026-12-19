"""A key written as a byte-array literal (a firmware group key in Rust or C) is redacted.

2026-12-18: a 32-byte mesh key, written as a Rust ``[u8; 32]`` literal, sat raw in three drawers. No rule saw it:
each element is one to four characters, so no shape matches, and the vault hash list holds other encodings. An
array of 16 or more byte values, 8 or more of them distinct, is redacted when a key word names it (``key``,
``secret``, ``psk``, ``seed``, ``salt``, ``token``, ``passw…``, ``cred…``, ``priv…``) within 64 characters before it.
Fake keys are built at run time.
"""

from __future__ import annotations

import secrets

import pytest

from mempalace import redact as R


def _key(n=32):
    while True:
        b = secrets.token_bytes(n)
        if len(set(b)) >= 8:
            return b


def _hex_array(b, sep=", ", upper=False):
    f = "0x{:02X}" if upper else "0x{:02x}"
    return "[" + sep.join(f.format(x) for x in b) + "]"


def _dec_array(b, sep=", "):
    return "[" + sep.join(str(x) for x in b) + "]"


def _redact(text):
    return R.redact(text)


def _no_bytes_left(out, b):
    return all(f"0x{x:02x}" not in out.lower() for x in b[:16]) and _dec_array(b) not in out


def test_a_rust_const_key_in_hex_is_redacted_and_its_name_kept():
    b = _key()
    out = _redact(f"pub const GROUP_KEY: [u8; 32] = {_hex_array(b)};")
    assert "GROUP_KEY" in out and "[redacted bytes sha256:" in out
    assert _no_bytes_left(out, b)


def test_a_multi_line_decimal_key_is_redacted():
    b = _key()
    body = ",\n    ".join(", ".join(str(x) for x in b[i : i + 8]) for i in range(0, 32, 8))
    out = _redact(f"let secret = [\n    {body},\n];")
    assert "[redacted bytes sha256:" in out and str(b[17]) + ", " + str(b[18]) not in out


def test_a_c_initialiser_in_braces_is_redacted():
    b = _key(16)
    arr = "{ " + ", ".join(f"0x{x:02X}" for x in b) + " }"
    out = _redact(f"static const uint8_t psk[16] = {arr};")
    assert "[redacted bytes sha256:" in out and _no_bytes_left(out, b)


def test_a_truncated_quote_of_20_values_is_redacted():
    b = _key()
    arr = "[" + ", ".join(f"0x{x:02x}" for x in b[:20]) + ", ..."
    out = _redact(f"GROUP_KEY was {arr}")
    assert "[redacted bytes sha256:" in out


@pytest.mark.parametrize(
    "name",
    ["const CRC_TABLE: [u8; 32] =", "let pixels =", "font glyph data:"],
)
def test_an_array_with_no_key_word_before_it_stays(name):
    text = f"{name} {_hex_array(_key())};"
    assert _redact(text) == text


def test_fewer_than_16_values_stay():
    text = f"GROUP_KEY prefix: {_hex_array(_key()[:15])}"
    assert _redact(text) == text


def test_a_placeholder_key_of_few_distinct_values_stays():
    text = "pub const GROUP_KEY: [u8; 32] = " + _hex_array(bytes(32)) + ";"
    assert _redact(text) == text
    text2 = "key = " + _dec_array(bytes([1, 2, 3, 4] * 8))
    assert _redact(text2) == text2


def test_a_key_word_further_than_64_characters_back_does_not_count():
    text = "key " + "x" * 70 + " " + _hex_array(_key())
    assert _redact(text) == text


def test_values_above_255_are_not_a_byte_array():
    vals = [secrets.randbelow(60000) + 256 for _ in range(32)]
    text = "seed list: [" + ", ".join(map(str, vals)) + "]"
    assert _redact(text) == text


def test_redaction_is_idempotent():
    once = _redact(f"pub const GROUP_KEY: [u8; 32] = {_hex_array(_key(), upper=True)};")
    assert _redact(once) == once


def test_byte_array_scan_is_linear(scales_linearly):
    scales_linearly(
        lambda n: "key = [" + ", ".join("1" for _ in range(n)) + "\n" + "secret [0x1, " * n,
        _redact,
        n=2_000,
    )
