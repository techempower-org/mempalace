"""A key written as a byte-array literal (a firmware group key in Rust or C) is redacted.

2026-12-18: a 32-byte mesh key, written as a Rust ``[u8; 32]`` literal, sat raw in three drawers. No rule saw it:
each element is one to four characters, so no shape matches, and the vault hash list holds other encodings. An
array of 8 or more byte values, 5 or more of them distinct, is redacted when its NAME is a key name: the declared
identifier, JSON key or label before it, split into segments (``GROUP_KEY``, ``apiKey``, ``signingKey``,
``groupkey``). Outputs are asserted whole. Fake keys are built at run time.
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


def _hex(b, sep=", ", upper=False):
    f = "0x{:02X}" if upper else "0x{:02x}"
    return sep.join(f.format(x) for x in b)


def _dec(b, sep=", "):
    return sep.join(str(x) for x in b)


def P(span):
    return R._placeholder("bytes", span)


# --- named arrays are redacted, the whole array and nothing else ---------------------------------------------


def test_a_rust_const_key_in_hex_is_redacted_and_its_name_kept():
    arr = f"[{_hex(_key())}]"
    assert (
        R.redact(f"pub const GROUP_KEY: [u8; 32] = {arr};")
        == f"pub const GROUP_KEY: [u8; 32] = {P(arr)};"
    )


def test_a_multi_line_decimal_key_is_redacted_whole():
    b = _key()
    body = ",\n    ".join(_dec(b[i : i + 8]) for i in range(0, 32, 8))
    arr = f"[\n    {body},\n]"
    assert R.redact(f"let secret = {arr};") == f"let secret = {P(arr)};"


def test_a_c_initialiser_in_braces_is_redacted():
    arr = "{ " + _hex(_key(16), upper=True) + " }"
    assert (
        R.redact(f"static const uint8_t psk[16] = {arr};")
        == f"static const uint8_t psk[16] = {P(arr)};"
    )


def test_a_truncated_quote_keeps_its_ellipsis():
    span = "[" + _hex(_key()[:20]) + ","
    assert R.redact(f"GROUP_KEY was {span} ...") == f"GROUP_KEY was {P(span)} ..."


def test_a_prose_label_reaches_past_connector_words():
    arr = f"[{_hex(_key())}]"
    assert R.redact(f"the GROUP_KEY value is now {arr}.") == f"the GROUP_KEY value is now {P(arr)}."


def test_an_eight_value_prefix_of_a_named_key_is_redacted():
    b = secrets.token_bytes(8)
    while len(set(b)) < 5:
        b = secrets.token_bytes(8)
    arr = f"[{_dec(b)}]"
    assert R.redact(f"GROUP_KEY prefix: {arr}") == f"GROUP_KEY prefix: {P(arr)}"


@pytest.mark.parametrize(
    "rows",
    [
        "{a},  # first row\n    {b},  # second row\n    {c},\n    {d}",
        "{a}, // first row\n    {b}, // second row\n    {c},\n    {d}",
        "{a}, /* row 1 */ {b}, /* row 2 */ {c}, {d}",
        "/* the key */ {a},\n    {b}\n    /* between */ , {c}, {d}",
    ],
    ids=["hash-comments", "slash-comments", "block-comments", "comment-first-and-before-comma"],
)
def test_comments_between_rows_do_not_hide_the_array(rows):
    b = _key()
    arr = (
        "[\n    "
        + rows.format(**{k: _hex(b[i * 8 : i * 8 + 8]) for i, k in enumerate("abcd")})
        + "\n]"
    )
    assert R.redact(f"signing_key = {arr}\n") == f"signing_key = {P(arr)}\n"


@pytest.mark.parametrize(
    "decl, close",
    [
        ('{{"apiKey": ', "}"),
        ("signingKey = ", ""),
        ("let netkey: Vec<u8> = vec!", ";"),
        ("KEY: bytes = bytes(", ")"),
        ("private static final byte[] HMAC_KEY = new byte[] ", ";"),
        (
            "static const uint8_t SIGNING_KEY[32] __attribute__((aligned(4))) "
            "/* the mesh group key, rotated yearly; see the provisioning notes for how */ = ",
            ";",
        ),
    ],
    ids=["json-camel", "python-camel", "rust-vec", "python-bytes", "java", "c-annotated-far"],
)
def test_a_key_name_in_any_declaration_shape_names_the_array(decl, close):
    b = _key()
    arr = "{" + _dec(b) + "}" if "new byte" in decl else f"[{_dec(b)}]"
    text = decl.replace("{{", "{") + arr + close
    assert R.redact(text) == decl.replace("{{", "{") + P(arr) + close


def test_a_valid_prefix_cut_off_by_other_values_is_redacted_to_its_closing_bracket():
    b = _key(16)
    arr = "[" + _dec(b) + ", 16 as u8, 17 as u8, [3, 4], 18 as u8]"
    assert R.redact(f"const KEY: [u8; 32] = {arr};") == f"const KEY: [u8; 32] = {P(arr)};"


def test_a_valid_prefix_then_values_over_255_runs_to_the_bracket():
    arr = "[" + _dec(_key(16)) + ", 300, 400, 12, 13]"
    assert R.redact(f"seed = {arr} # end") == f"seed = {P(arr)} # end"


def test_an_unclosed_interrupted_array_runs_to_the_end_of_its_line():
    head = "[" + _dec(_key(16)) + ", then the rest of it"
    assert R.redact(f"key = {head}\nnext line stays") == f"key = {P(head)}\nnext line stays"


def test_redaction_is_idempotent():
    once = R.redact(f"pub const GROUP_KEY: [u8; 32] = [{_hex(_key(), upper=True)}];")
    assert R.redact(once) == once


# --- what stays (the bound, stated) --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "const CRC_TABLE: [u8; 32] =",
        "let pixels =",
        "font glyph data:",
        "keyboard_image =",
        "The key point is that CRC_TABLE =",
        "That was the key point. CRC_TABLE:",
        "monkey_patch_count:",
    ],
)
def test_an_array_whose_name_is_not_a_key_name_stays(name):
    text = f"{name} [{_hex(_key())}];"
    if name == "monkey_patch_count:":
        # segments monkey, patch, count: "monkey" ends in "key" and counts (a stated over-redaction)
        assert R.redact(text) != text
        return
    assert R.redact(text) == text


def test_seven_values_stay():
    text = f"GROUP_KEY prefix: [{_hex(_key()[:7])}]"
    assert R.redact(text) == text


def test_a_placeholder_key_of_few_distinct_values_stays():
    text = "pub const GROUP_KEY: [u8; 32] = [" + _hex(bytes(32)) + "];"
    assert R.redact(text) == text
    text2 = "key = [" + _dec(bytes([1, 2, 3, 4] * 8)) + "]"
    assert R.redact(text2) == text2


def test_a_key_name_outside_the_statement_does_not_count():
    text = "the key;\ntable: [" + _hex(_key()) + "]"
    assert R.redact(text) == text


def test_values_above_255_are_not_a_byte_array():
    vals = [secrets.randbelow(60000) + 256 for _ in range(32)]
    text = "seed list: [" + ", ".join(map(str, vals)) + "]"
    assert R.redact(text) == text


# --- linear, on this rule alone, near-miss inputs ------------------------------------------------------------


@pytest.mark.parametrize(
    "family",
    [
        lambda n: "key = [" + ", ".join("1" for _ in range(n)) + "\n" + "secret [0x1, " * n,
        lambda n: "key = [1, 2, 3, 4, 5, 6, 7]\n" * n,  # one value short, every time
        lambda n: "key = [1, 2, 3, 4, 5, 6, 7, 8, x\n" * n,  # interrupted and unclosed, every time
        lambda n: "key = [1, /* " * n,  # unclosed comments
        lambda n: "key = [" + " " * n + "1" + ", 2" * 7,  # a long gap
        lambda n: "k" * n + " = [1, 2, 3, 4, 5, 6, 7, 8]",  # a long name
    ],
    ids=["mixed", "short", "unclosed", "open-comments", "long-gap", "long-name"],
)
def test_the_rule_scales_linearly_on_near_misses(scales_linearly, family):
    scales_linearly(family, R._redact_byte_arrays, n=2_000)


def test_byte_array_scan_is_linear_end_to_end(scales_linearly):
    scales_linearly(
        lambda n: "key = [" + ", ".join("1" for _ in range(n)) + "\n" + "secret [0x1, " * n,
        R.redact,
        n=2_000,
    )
