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


# --- review round 2: names across a line break, Rust paths, brackets in comments, JSON fields --------------------


@pytest.mark.parametrize(
    "decl, opener, closer",
    [
        ("const uint8_t GROUP_KEY[8] =\n    ", "{", "};"),
        ('"apiKey":\n    ', "[", "]"),
        ("let group_key: [u8; 8] =\n    ", "[", "];"),
        ("secret_seed:\n  ", "[", "]"),  # a YAML flow sequence on the next line
        # a Python list inside a multi-line parenthesised assignment
        ("token = (\n    ", "[", "]\n)"),
        # a call opened on the line between the name and the array: the name is two lines up
        ("let secret =\n    alloc::vec::Vec::from(\n        ", "[", "]\n    );"),
        ("token = bytes(\n    bytearray(\n        ", "[", "]\n    )\n)"),
    ],
    ids=[
        "c-decl",
        "json-label",
        "rust-let",
        "yaml-flow",
        "python-paren",
        "rust-call-lines",
        "python-call-lines",
    ],
)
@pytest.mark.parametrize(
    "between",
    ["", "// from the vendor: do not log\n    ", "# note: from the vendor = v2\n    "],
    ids=["adjacent", "slash-comment-line", "hash-comment-line"],
)
def test_a_name_on_the_line_above_the_array_names_it(decl, opener, closer, between):
    if between.startswith("#") and decl.startswith(("const uint8_t", "let ")):
        pytest.skip("a # line is not a comment in C or Rust")
    k = _key(8)
    body = opener + _dec(k) + closer[0]
    text = decl + between + body + closer[1:]
    assert R.redact(text) == decl + between + P(body) + closer[1:]


@pytest.mark.parametrize(
    "earlier",
    ["## Group key\n\n", "Signing key\n\n", "the group key\n"],
    ids=["heading", "prose-line", "prose-adjacent"],
)
def test_a_label_on_an_earlier_line_of_prose_does_not_name_a_table(earlier):
    # control for the line-spanning statement: a key word on a line above is not the array's name. The heading is
    # also a # comment and dropped as one; the prose lines are not comments, so only the label's own line keeps them out
    text = earlier + "font_table: [" + _hex(_key(16)) + "]"
    assert R.redact(text) == text


@pytest.mark.parametrize(
    "expr",
    ["alloc::vec::Vec::from(", "alloc::boxed::Box::new(", "::core::convert::identity("],
)
def test_a_rust_path_does_not_hide_the_declared_name(expr):
    k = _key(8)
    body = "[" + _dec(k) + "]"
    text = "let secret = " + expr + body + ");"
    assert R.redact(text) == "let secret = " + expr + P(body) + ");"


def test_a_rust_path_alone_names_nothing():
    text = "let pixels = alloc::vec::Vec::from([" + _dec(_key(8)) + "]);"
    assert R.redact(text) == text


@pytest.mark.parametrize(
    "noise",
    ["/* ] */ ", "// ] here\n", '"]" ', "'[' ", "# ]\n"],
    ids=["block-comment", "line-comment", "double-quoted", "single-quoted", "hash-comment"],
)
def test_a_bracket_in_a_comment_or_string_does_not_end_the_tail(noise):
    k = _key(11)
    head = "key = ["
    body = f"{_dec(k[:8])}, {k[8]} as u8, {noise}{k[9]} as u8, {k[10]} as u8]"
    text = head + body + ";"
    assert R.redact(text) == head[:-1] + P("[" + body) + ";"


def test_a_json_array_takes_its_own_key_not_the_field_before_it():
    k = _key(8)
    for before in ('"secret": 0, ', '"secret": null, ', '"secret": 0,\n  '):
        text = "{" + before + '"pixels": [' + _dec(k) + "]}"
        assert R.redact(text) == text, before
    named = '{"pixels": 0, "secret": [' + _dec(k) + "]}"
    assert R.redact(named) == '{"pixels": 0, "secret": ' + P("[" + _dec(k) + "]") + "}"


# --- scaling, measured per near-miss family (no general bound is claimed) -------------------------------------


@pytest.mark.parametrize(
    "family",
    [
        lambda n: "key = [" + ", ".join("1" for _ in range(n)) + "\n" + "secret [0x1, " * n,
        lambda n: "key = [1, 2, 3, 4, 5, 6, 7]\n" * n,  # one value short, every time
        lambda n: "key = [1, 2, 3, 4, 5, 6, 7, 8, x\n" * n,  # interrupted and unclosed, every time
        lambda n: "key = [1, /* " * n,  # unclosed comments
        lambda n: "key = [" + " " * n + "1" + ", 2" * 7,  # a long gap
        lambda n: "k" * n + " = [1, 2, 3, 4, 5, 6, 7, 8]",  # a long name
        lambda n: "key = [# " * n,  # openers inside one long # line comment
        lambda n: "key = [// " * n,  # the same with // comments
        # tails with unclosed comments holding ]
        lambda n: "key = [1, 2, 3, 4, 5, 6, 7, 8, x /* ] " * n,
    ],
    ids=[
        "mixed",
        "short",
        "unclosed",
        "open-comments",
        "long-gap",
        "long-name",
        "hash-line",
        "slash-line",
        "tail-comments",
    ],
)
def test_the_rule_scales_linearly_on_near_misses(scales_linearly, family):
    scales_linearly(family, R._redact_byte_arrays, n=2_000)


def test_byte_array_scan_is_linear_end_to_end(scales_linearly):
    scales_linearly(
        lambda n: "key = [" + ", ".join("1" for _ in range(n)) + "\n" + "secret [0x1, " * n,
        R.redact,
        n=2_000,
    )


# --- review round 3 ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, typed",
    [
        # the reviewer's line: "secret: <value>" is also the assignment rule's shape, and that rule replaces the type
        # path itself (it did before this change too); the array is this rule's
        ("secret", "[redacted assignment]<u8>"),
        ("group_key", "std::vec::Vec<u8>"),
        ("signing_seed", "std::vec::Vec<u8>"),
    ],
)
def test_a_rust_type_path_in_the_annotation_keeps_the_declared_name(name, typed):
    # the annotation is cut at its own single colon, never at the last colon of a :: path
    body = "[" + _dec(_key(8)) + "]"
    text = f"let {name}: std::vec::Vec<u8> = vec!{body};"
    assert R.redact(text) == f"let {name}: {typed} = vec!{P(body)};"


@pytest.mark.parametrize("comment", ["#metadata: public", "#note=public", "#: vendor = v2"])
def test_a_hash_comment_with_no_space_after_the_hash_does_not_name_the_array(comment):
    body = "[" + _dec(_key(8)) + "]"
    head = "token = (\n    " + comment + "\n    "
    assert R.redact(head + body + "\n)") == head + P(body) + "\n)"


def test_a_define_line_still_names_its_array():
    # control for the # comment rule: a C preprocessor line is not a comment
    body = "{" + _hex(_key(8)) + "}"
    assert R.redact("#define GROUP_KEY " + body) == "#define GROUP_KEY " + P(body)


def test_a_statement_ended_by_a_line_break_still_names_the_list_below_the_bound():
    # Pinned bound, the safe direction: two Python statements, yet the list is taken as key's. The reader does
    # not know the language: in JavaScript the same text indexes the string, and a C++ brace initialiser often
    # opens on the line after its declaration.
    body = "[" + _dec(_key(8)) + "]"
    assert R.redact('key = "public"\n' + body) == 'key = "public"\n' + P(body)


# --- review threads on 35934ab8: an ellipsis before the closer, an identifier that is a modifier word, a far name -----


@pytest.mark.parametrize("dots", ["...", "\u2026"], ids=["three-dots", "ellipsis-char"])
def test_an_ellipsis_inside_a_closed_array_does_not_end_the_span(dots):
    # the ellipsis elides values, it does not cut the quote: the array closes later, so its values after the
    # ellipsis are redacted with the rest
    k = _key(16)
    body = "[" + _dec(k[:8], sep=",") + ", " + dots + ", " + _dec(k[8:], sep=",") + "]"
    assert R.redact("GROUP_KEY = " + body + ";") == "GROUP_KEY = " + P(body) + ";"


def test_an_ellipsis_with_no_closer_after_it_still_keeps_the_ellipsis():
    # control: a quote cut short on purpose, more prose after it on the line and none of the array's closer
    span = "[" + _hex(_key()[:12]) + ","
    text = f"GROUP_KEY was {span} ... and so on\nnext line"
    assert R.redact(text) == f"GROUP_KEY was {P(span)} ... and so on\nnext line"


@pytest.mark.parametrize(
    "decl, named",
    [
        ("private = ", True),  # valid Python: the identifier itself is the modifier word
        ("private static final byte[] HMAC_KEY = ", True),
        ("public = ", False),  # a modifier word that is no key name stays
        ("static const uint8_t table[16] PROGMEM = ", False),
    ],
    ids=["private-alone", "java-modifiers", "public-alone", "progmem-table"],
)
def test_a_modifier_word_is_the_name_only_when_nothing_else_is(decl, named):
    body = "[" + _dec(_key(8)) + "]"
    want = decl + (P(body) if named else body)
    assert R.redact(decl + body) == want


def test_a_name_beyond_the_look_back_is_found_in_one_call_once_a_long_run_is_shortened():
    # the reviewer's repro: the 360-character run puts GROUP_KEY past the 256-character look back until the shape
    # pass replaces the run; the byte pass then runs again inside the settling loop, so one call redacts the array
    # and a second call changes nothing
    run = "AbcdefgH0123456789" * 20
    body = "[" + _dec(_key(8), sep=",") + "]"
    text = 'GROUP_KEY = make_bytes("' + run + '", ' + body + ");"
    once = R.redact(text)
    assert (
        once == 'GROUP_KEY = make_bytes("' + R._placeholder("token", run) + '", ' + P(body) + ");"
    )
    assert R.redact(once) == once
