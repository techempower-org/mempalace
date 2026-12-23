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


def _sep(b, kind):
    """Each value spelled with an underscore digit separator where it has two digits or more."""
    out = []
    for x in b:
        if kind == "hex":
            d = f"{x:02x}"
            out.append(f"0x{d[0]}_{d[1]}")
        else:
            d = str(x)
            out.append("_".join(d))
    return ", ".join(out)


@pytest.mark.parametrize("kind", ["dec", "hex"])
def test_digit_separators_in_decimal_and_hex_values_are_redacted(kind):
    arr = f"[{_sep(_key(), kind)}]"
    assert (
        R.redact(f"pub const GROUP_KEY: [u8; 32] = {arr};")
        == f"pub const GROUP_KEY: [u8; 32] = {P(arr)};"
    )


def test_separators_with_leading_zeros_and_a_suffix_are_redacted():
    arr = "[0_0_1_u8, 1_0, 0x1_f, 2_5_5, 0x0_a, 9_9, 0_7_7, 1_2_8u8, 0xf_f]"
    assert R.redact(f"let secret = {arr};") == f"let secret = {P(arr)};"


def test_separated_values_above_255_are_not_a_byte_array():
    text = "seed list: [2_5_6, 3_0_0, 1_0_0_0, 4_0_0, 5_0_0, 6_0_0, 7_0_0, 8_0_0]"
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


def test_both_tail_readings_scale_linearly(scales_linearly):
    # a quote in every interrupted, unclosed array: the tail is read twice (as a literal and as a lifetime), each
    # reading bounded at _BYTES_TAIL_MAX; a smaller n, the per-array cost being twice the unclosed family's
    scales_linearly(
        lambda n: "key = [1, 2, 3, 4, 5, 6, 7, 8, x 'a\n" * n, R._redact_byte_arrays, n=500
    )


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


# --- review threads on f35e6552: zero-padded values, Rust lifetimes and attributes, statements above the name ------


@pytest.mark.parametrize("suffix", ["u8", ""], ids=["u8", "bare"])
def test_zero_padded_decimal_values_are_byte_values(suffix):
    k = _key(8)
    body = "[" + ",".join(f"{x:03d}{suffix}" for x in k) + "]"
    assert R.redact("GROUP_KEY = " + body + ";") == "GROUP_KEY = " + P(body) + ";"


def test_a_rust_lifetime_in_the_tail_is_not_a_quoted_literal():
    # 'a> is a lifetime, not the start of a literal running to the next quote; the ] inside b']' is in a literal,
    # so the array runs on to its own closer and the values after it are redacted too
    k = _key(16)
    body = "[" + _dec(k[:8], sep=",") + ", Byte::<'a>::VALUE, b']', " + _dec(k[8:], sep=",") + "]"
    assert R.redact("GROUP_KEY = " + body + ";") == "GROUP_KEY = " + P(body) + ";"


@pytest.mark.parametrize(
    "literal",
    ["'a ] b'", "']'", "'a'"],
    ids=["single-quoted-string", "bracket-char", "letter-char"],
)
def test_a_single_quoted_literal_in_the_tail_still_hides_its_brackets(literal):
    # control for the lifetime rule: a quote that starts a word is still a literal when no lifetime reading fits
    k = _key(16)
    body = "[" + _dec(k[:8], sep=",") + ", " + literal + ", " + _dec(k[8:], sep=",") + "]"
    assert R.redact("GROUP_KEY = " + body + ";") == "GROUP_KEY = " + P(body) + ";"


@pytest.mark.parametrize(
    "attr",
    ["#[rustfmt::skip] ", "#[rustfmt::skip]\n", "#![allow(dead_code)]\n"],
    ids=["outer-same-line", "outer-line-above", "inner-line-above"],
)
def test_a_rust_attribute_is_not_a_hash_comment(attr):
    body = "[" + _dec(_key(8), sep=",") + "]"
    decl = attr + "const GROUP_KEY: [u8; 8] = "
    assert R.redact(decl + body + ";") == decl + P(body) + ";"


@pytest.mark.parametrize(
    "above",
    ["x: int = 1\n", "name: public\n", "let x: u32 = 1\n"],
    ids=["python-annotated", "yaml-label", "rust-annotated"],
)
def test_a_colon_in_the_statement_above_is_not_the_annotation_of_the_name(above):
    body = "[" + _dec(_key(8), sep=",") + "]"
    assert R.redact(above + "GROUP_KEY = " + body) == above + "GROUP_KEY = " + P(body)


def test_a_type_annotation_on_the_line_after_the_name_still_names_the_array():
    # control for the annotation scope: the colon ends its line and the type is on the next one
    body = "[" + _dec(_key(8), sep=",") + "]"
    decl = "let signing_seed:\n    std::vec::Vec<u8> = vec!"
    assert R.redact(decl + body + ";") == decl + P(body) + ";"


def test_a_modifier_word_that_is_a_key_name_is_the_name_after_an_earlier_statement():
    body = "[" + _dec(_key(8), sep=",") + "]"
    assert R.redact("x = 1\nprivate = " + body) == "x = 1\nprivate = " + P(body)


# --- the shapes nearest those fixes, each failing toward redacting more -------------------------------------------


def _signed(x):
    return x - 256 if x > 127 else x


@pytest.mark.parametrize(
    "spell",
    [
        lambda x: f"{x:04d}",  # four digits, zero-padded
        lambda x: f"0{x:03o}",  # C octal
        lambda x: f"0o{x:o}u8",  # Rust octal
        lambda x: f"0b{x >> 4:04b}_{x & 15:04b}",  # Rust binary with a digit separator
        lambda x: f"0x{x:02X}U",  # C unsigned suffix
        lambda x: f"{_signed(x)}i8",  # Rust i8
        lambda x: f"{_signed(x)}",  # Java signed bytes
        lambda x: f"(byte)0x{x:02X}",  # a Java cast
        lambda x: f"(uint8_t) {x}",  # a C cast
    ],
    ids=[
        "four-digit",
        "c-octal",
        "rust-octal",
        "rust-binary",
        "c-unsigned",
        "rust-i8",
        "java-signed",
        "java-cast",
        "c-cast",
    ],
)
def test_other_spellings_of_a_byte_value_are_byte_values(spell):
    body = "{" + ", ".join(spell(x) for x in _key(16)) + "}"
    assert R.redact("GROUP_KEY = " + body + ";") == "GROUP_KEY = " + P(body) + ";"


@pytest.mark.parametrize(
    "between",
    [
        "X::<'a, 'b, T>::V, b']', ",  # a lifetime after a comma
        "X::<'a, 'b, 'c>::V, b']', ",  # three of them
        "v as &'static [u8], ",  # 'static before a bracket group
        "m as HashMap<&'a str, Vec<u8>>, b']', ",  # a lifetime after & inside generics
        "it's [x] now\n  ",  # an apostrophe in prose, the closer on the next line
    ],
    ids=[
        "comma-lifetime",
        "three-lifetimes",
        "static-lifetime",
        "hashmap-lifetime",
        "apostrophe-next-line",
    ],
)
def test_a_quote_read_either_way_leaves_no_value_after_it_in_clear(between):
    k = _key(16)
    body = "[" + _dec(k[:8], sep=",") + ", " + between + _dec(k[8:], sep=",") + "]"
    assert R.redact("GROUP_KEY = " + body + ";") == "GROUP_KEY = " + P(body) + ";"


@pytest.mark.parametrize(
    "decl",
    [
        "defaults:\nGROUP_KEY = ",  # a label with no value on the line above
        "let signing_seed: alloc::vec\n    ::Vec<u8> = vec!",  # the type's words on two lines
        "const groupKey: Uint8Array = new Uint8Array(",
        "GROUP_KEY: bytes = bytes(",
        "pub(crate) static GROUP_KEY: [u8; 16] = ",
        "static mut SECRET: [u8; 16] = ",
        "#[cfg(test)] #[allow(dead_code)] const GROUP_KEY: [u8; 16] = ",
        '#[doc = "]"] const GROUP_KEY: [u8; 16] = ',
        '#[cfg_attr(test, doc = "[x]")] const GROUP_KEY: [u8; 16] = ',
    ],
    ids=[
        "yaml-label-above",
        "type-on-two-lines",
        "ts-annotation",
        "python-annotation",
        "rust-pub-crate",
        "rust-static-mut",
        "two-attributes",
        "attribute-with-bracket-string",
        "attribute-with-nested-bracket",
    ],
)
def test_the_names_nearest_the_review_cases_are_found(decl):
    body = "[" + _dec(_key(16)) + "]"
    assert R.redact(decl + body) == decl + P(body)


def test_a_type_with_a_key_word_names_the_array_the_bound():
    # Pinned bound, the safe direction: the left side is read whole as well as cut at the annotation, so a type name
    # holding a key word (KeyTable) names an array whose own name (table) is not one: over-redaction, listed in the
    # PR's known bounds.
    body = "[" + _dec(_key(16)) + "]"
    assert R.redact("let table: KeyTable = " + body) == "let table: KeyTable = " + P(body)


# --- review thread on 08cca6bf: conflicting quote styles in one array, a stated bound (follow-up #767) --------------


@pytest.mark.xfail(
    strict=True,
    reason="stated bound, follow-up #767: a Rust lifetime and a single-quoted string with a ] in one array's tail; "
    "the values after the string stay in clear",
)
def test_conflicting_quote_styles_the_bound():
    k = _key(16)
    body = (
        "["
        + _dec(k[:8], sep=",")
        + ", Byte::<'a>::VALUE, b']', 'b ] c', "
        + _dec(k[8:], sep=",")
        + "]"
    )
    out = R.redact("GROUP_KEY = " + body + ";\nnext line")
    assert not any(f",{x}," in out or f",{x}]" in out for x in k[8:])


def test_conflict_recovery_never_swallows_the_next_arrays_opener():
    # review 4993189166: a conflict fallback that read past this array's closer ran over `OTHER_KEY = [` and left the
    # second array's values in clear; the next named array is redacted through its own closer, whatever the first does
    k, kk = _key(8), _key(8)
    body2 = "[\n" + _dec(kk, sep=",") + "]"
    first = (
        "GROUP_KEY = ["
        + _dec(k, sep=",")
        + ", Byte::<'a>::VALUE, b']', 'b ] c', "
        + str(secrets.randbelow(200) + 30)
        + "]; "
    )
    out = R.redact(first + "OTHER_KEY = " + body2 + ";")
    assert out.endswith("; OTHER_KEY = " + P(body2) + ";")
    assert _dec(k, sep=",") not in out


@pytest.mark.parametrize(
    "between",
    [
        "Byte::<'a>::VALUE, b']', ",  # plain Rust
        "m as HashMap<&'a str, Vec<u8>>, b']', ",
        "'a ] b', ",  # a plain single-quoted string
        "'x', 'y', ",  # plain character literals
    ],
    ids=["rust-lifetime", "rust-hashmap", "python-string", "char-literals"],
)
def test_one_quote_style_keeps_its_closer_and_the_rest_of_the_line(between):
    # one quote style: the span ends at the array's own closer, and the text after it on the line stays
    k = _key(16)
    body = "[" + _dec(k[:8], sep=",") + ", " + between + _dec(k[8:], sep=",") + "]"
    assert (
        R.redact("GROUP_KEY = " + body + "; keep = 42") == "GROUP_KEY = " + P(body) + "; keep = 42"
    )


# --- identity fields: a path is an identity, never a byte array -------------------------------------------------


@pytest.mark.parametrize("field", ["source_file", "source_path", "drawer_id", "id", "ids"])
def test_a_key_shaped_path_keeps_its_stored_source_identity(field):
    # A drawer is found again by its source file and ids (re-mine, purge, the collision guard, sync). A path whose name
    # holds a key-named byte array is that identity, not a secret: rewriting it would store a source that differs from
    # the one the drawer id derives from. Identity fields never go through the byte-array pass.
    path = "/srv/data/key=[" + _dec(_key(8), sep=",") + "].bin"
    assert R.redact_metadatas({field: path}) == {field: path}


def test_the_same_text_under_any_other_key_is_still_redacted():
    # control: only the one-identifier identity fields are exempt; every other value goes through the byte pass
    body = "[" + _dec(_key(8), sep=",") + "]"
    text = "/srv/data/key=" + body + ".bin"
    assert R.redact_metadatas({"note": text}) == {"note": "/srv/data/key=" + P(body) + ".bin"}


@pytest.mark.parametrize("field", ["source_file", "source_path"])
def test_a_key_shaped_path_with_a_space_keeps_its_stored_source_identity(field):
    # a path may hold a space; it is still the drawer's identity, so the byte-array rule never rewrites it
    path = "/srv/my data/key=[" + _dec(_key(8), sep=",") + "].jsonl"
    assert R.redact_metadatas({field: path}) == {field: path}


def test_a_spaced_path_still_loses_a_provider_key_and_free_text_its_array():
    # controls: every other rule still applies to a spaced path, and the same text under another key is redacted
    body = "[" + _dec(_key(8), sep=",") + "]"
    text = "/srv/my data/key=" + body + ".jsonl"
    assert R.redact_metadatas({"document": text}) == {
        "document": "/srv/my data/key=" + P(body) + ".jsonl"
    }
    key = "AKIA" + "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567") for _ in range(16))
    assert R.redact(key) != key, "precondition: the aws shape takes it"
    out = R.redact_metadatas({"source_file": f"/srv/my data/{key}/notes.jsonl"})
    assert key not in out["source_file"]


def test_a_spaced_drawer_id_is_free_text_and_still_redacted_the_bound():
    # drawer ids are generated (drawer_<wing>_<room>_<hash>), one identifier with no space, so a spaced value under
    # drawer_id or ids is free text and stays fully redacted; record ids themselves are never redacted
    body = "[" + _dec(_key(8), sep=",") + "]"
    text = "/srv/my data/key=" + body + ".jsonl"
    assert R.redact_metadatas({"drawer_id": text}) == {
        "drawer_id": "/srv/my data/key=" + P(body) + ".jsonl"
    }


# --- the identity exemption is by value: only a path keeps it (post-merge review of #746, round 4) ---------------
# Fixed distinct bytes, so a failure reproduces exactly.
FIXED = bytes([0x3C, 0x91, 0x07, 0xE2, 0x5A, 0xB8, 0x14, 0x6F])


@pytest.mark.parametrize("field", ["source_file", "source_path", "drawer_id", "id", "ids"])
@pytest.mark.parametrize(
    "value",
    [
        "GROUP_KEY=[" + _hex(FIXED, sep=",") + "]",  # one identifier, no space, not a path
        "GROUP_KEY = [" + _hex(FIXED) + "]",  # a statement with spaces, not a path
        "notes:GROUP_KEY=[" + _dec(FIXED, sep=",") + "]",
        "GROUP_KEY = [" + _hex(FIXED) + "]; // from the device",  # a separator only after the array
    ],
    ids=["identifier", "spaced", "relative", "trailing-comment"],
)
def test_a_key_literal_in_an_identity_field_that_is_no_path_is_redacted(field, value):
    out = R.redact_metadatas({field: value})[field]
    assert out != value
    assert (
        _hex(FIXED, sep=",") not in out
        and _hex(FIXED) not in out
        and _dec(FIXED, sep=",") not in out
    )
    assert "[redacted bytes" in out


@pytest.mark.parametrize("field", ["source_file", "source_path"])
@pytest.mark.parametrize(
    "path",
    [
        "/srv/data/key=[" + _dec(FIXED, sep=",") + "].bin",
        "~/notes/key=[" + _dec(FIXED, sep=",") + "].md",
        "C:\\data\\key=[" + _dec(FIXED, sep=",") + "].bin",
        "C:/data/key=[" + _dec(FIXED, sep=",") + "].bin",
    ],
    ids=["absolute", "home", "windows-backslash", "windows-slash"],
)
def test_a_path_in_an_identity_field_keeps_its_bytes(field, path):
    assert R.redact_metadatas({field: path}) == {field: path}


def test_a_path_shaped_value_over_two_lines_is_no_path():
    value = "/srv/data/x.bin\nGROUP_KEY = [" + _hex(FIXED) + "]"
    out = R.redact_metadatas({"source_file": value})["source_file"]
    assert _hex(FIXED) not in out


# --- a quote conflict with an opening bracket never hides the next named array (round 4 finding 4) ---------------
SECOND = bytes([0xA1, 0x2B, 0xC3, 0x4D, 0xE5, 0x6F, 0x17, 0x89])


def test_an_opening_bracket_in_the_conflict_string_never_hides_the_next_array():
    text = (
        "GROUP_KEY = [0,1,2,3,4,5,6,7, Byte::<'a>::VALUE, b']', 'b [ c', 9]; OTHER_KEY = [\n"
        + _dec(SECOND, sep=",")
        + "];"
    )
    out = R.redact(text)
    assert _dec(SECOND, sep=",") not in out
    for x in SECOND:
        assert f",{x}," not in out and f"\n{x}," not in out and f",{x}]" not in out
    # the exact output: one span from the first opener through the second array's closer
    start = text.index("[")
    end = text.rindex("]") + 1
    assert out == text[:start] + P(text[start:end]) + text[end:]


def test_the_ordinary_two_array_line_still_gives_two_spans():
    # control: with no conflict each array keeps its own span and the text between stays
    a = "[" + _hex(FIXED) + "]"
    b = "[" + _hex(SECOND) + "]"
    assert R.redact("GROUP_KEY = " + a + "; OTHER_KEY = " + b + ";") == (
        "GROUP_KEY = " + P(a) + "; OTHER_KEY = " + P(b) + ";"
    )


TAIL = bytes([0x55, 0x66, 0x77, 0x88])


def test_a_swallowed_array_is_covered_through_its_own_closer_past_a_char_literal():
    # the second array's match stops at a char literal; its own tail (not just the match) bounds the span
    text = (
        "GROUP_KEY = [0,1,2,3,4,5,6,7, Byte::<'a>::VALUE, b']', 'b [ c', 9]; OTHER_KEY = [\n"
        + _dec(SECOND, sep=",")
        + ", b'x', "
        + _dec(TAIL, sep=",")
        + "];"
    )
    assert R.redact(text[text.index("OTHER_KEY") :]).count("[redacted bytes") == 1, "precondition"
    out = R.redact(text)
    for x in SECOND + TAIL:
        assert (
            f",{x}," not in out
            and f" {x}," not in out
            and f",{x}]" not in out
            and f"\n{x}," not in out
        )
    assert out.endswith(";") and out.count("[redacted bytes") == 1


def test_an_unnamed_array_taken_in_by_a_fallback_tail_does_not_grow_the_span():
    # only a named array grows the span: a plain counts list on the next lines stays in clear
    counts = _dec(SECOND, sep=",")
    text = (
        "GROUP_KEY = [0,1,2,3,4,5,6,7, Byte::<'a>::VALUE, b']', 'b [ c', 9]; counts = [\n"
        + counts
        + "];"
    )
    out = R.redact(text)
    assert out.endswith("\n" + counts + "];")


# --- round 1 of the follow-up: no opener budget to exhaust; a path is any one line with a separator before the array


def test_many_openers_before_the_next_array_never_exhaust_the_extension():
    text = (
        "GROUP_KEY = [0,1,2,3,4,5,6,7, Byte::<'a>::VALUE, b']', 'b [ c', 9]; /* "
        + "[" * 300
        + " */ OTHER_KEY = [\n"
        + _dec(SECOND, sep=",")
        + "];"
    )
    out = R.redact(text)
    assert _dec(SECOND, sep=",") not in out
    start = text.index("[")
    end = text.rindex("]") + 1
    assert out == text[:start] + P(text[start:end]) + ";"


def test_a_swallowed_brace_array_is_covered_and_a_later_array_keeps_its_own_span():
    third = bytes([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x99])
    first = "GROUP_KEY = [0,1,2,3,4,5,6,7, Byte::<'a>::VALUE, b']', 'b [ c', 9]; OTHER_KEY = {\n"
    swallowed = first + _hex(SECOND, sep=",") + "}"
    later = "{\n" + _hex(third, sep=",") + "}"
    text = swallowed + ";\nSECRET_KEY = " + later + ";"
    out = R.redact(text)
    assert _hex(SECOND, sep=",") not in out and _hex(third, sep=",") not in out
    start = text.index("[")
    assert out == text[:start] + P(swallowed[start:]) + ";\nSECRET_KEY = " + P(later) + ";"


@pytest.mark.parametrize("field", ["source_file", "source_path"])
@pytest.mark.parametrize(
    "path",
    [
        "data/key=[" + _dec(FIXED, sep=",") + "].bin",
        "./data/key=[" + _dec(FIXED, sep=",") + "].bin",
        "../key=[" + _dec(FIXED, sep=",") + "].bin",
        "\\\\host\\share\\key=[" + _dec(FIXED, sep=",") + "].bin",
        "file:///srv/key=[" + _dec(FIXED, sep=",") + "].bin",
        "s3://bucket/key=[" + _dec(FIXED, sep=",") + "].bin",
    ],
    ids=["relative", "dot-relative", "parent", "unc", "file-uri", "s3-uri"],
)
def test_relative_unc_and_uri_paths_keep_their_bytes(field, path):
    assert R.redact_metadatas({field: path}) == {field: path}
