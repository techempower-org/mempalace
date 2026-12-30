"""A strong vault value glued inside a longer token is redacted when the prefix file is present (2026-12-18).

A 10-character WiFi password sat raw in a drawer glued after 9 letters: the hash pass judges whole tokens, so the
19-character token never matched. ``vault_hashes build`` now first writes ``vault-hash-prefixes`` (0600): a keyed
hash of each strong value's first 10 characters with the lengths of the values that start that way (never a value),
then the list, which names that file. The hash pass slides one 10-character window per offset over every token of
the widest cut, of any length, and on a prefix hit confirms the full value against the list. A list that names no
prefix file, with no file, behaves as before. Fakes are built at run time.
"""

from __future__ import annotations

import json
import os
import secrets
import string
import time
import unicodedata

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

KEY = bytes(range(32))
GONE = "[redacted vault listed]"


def _fake(n=10, alphabet=string.ascii_letters):
    return "".join(secrets.choice(alphabet) for _ in range(n))


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _config_dir():
    return __import__("pathlib").Path(os.environ["MEMPALACE_CONFIG_DIR"])


def _prefix_text(values, header=None, extra_lines=()):
    pk = R._prefix_key(KEY)
    by = {}
    for v in values:
        if len(v) >= R._PREFIX_LEN and R._HASH_TOKENS[0].fullmatch(v):
            by.setdefault(R.prefix_hash(pk, v[: R._PREFIX_LEN]), set()).add(len(v))
    body = "".join(
        f"p {h} {','.join(str(n) for n in sorted(ns))}\n" for h, ns in sorted(by.items())
    )
    return (header or R.VAULT_PREFIX_HEADER) + "\n" + body + "".join(extra_lines)


def _write(values, prefixes=True, mode=0o600, header=None, extra_lines=(), marks="match"):
    """The list, its key and (``prefixes``) the prefix file. ``marks``: "match" (the list names this file),
    "none" (an older build's list), "mark-only" (the list says it has a file, names none), "other" (it names
    another file)."""
    cfg = _config_dir()
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(KEY.hex() + "\n")
    entries = [R.vault_hash(KEY, v) for v in values]
    text = _prefix_text(values, header, extra_lines) if prefixes else None
    if marks == "match" and text is not None:
        entries += list(R._prefix_marks(KEY, text))
    elif marks == "mark-only":
        entries.append(R._prefix_marks(KEY, None)[0])
    elif marks == "other":
        entries += list(R._prefix_marks(KEY, (text or "") + f"p {'0' * 32} 12\n"))
    lp.write_text(R.VAULT_HASHES_HEADER + "\n" + "".join(e + "\n" for e in entries))
    os.chmod(kp, 0o600)
    os.chmod(lp, 0o600)
    if text is not None:
        pp = cfg / R.VAULT_PREFIX_FILE
        pp.write_text(text)
        os.chmod(pp, mode)
    R._cache["key"] = None


# --- what is found, exactly ----------------------------------------------------------------------------------


def test_a_value_glued_after_nine_letters_is_redacted():
    v = _fake()
    _write([v])
    assert R.redact(f"wifi abcdefghi{v}, then more") == f"wifi abcdefghi{GONE}, then more"


def test_the_same_letters_alone_stay():
    v = _fake()
    _write([v])
    text = "wifi abcdefghi, then more"
    assert R.redact(text) == text


@pytest.mark.parametrize(
    "shape, want",
    [
        ("{v}0123", "{g}0123"),  # the value starts the token
        ("0123{v}", "0123{g}"),  # the value ends it
        ("01{v}23", "01{g}23"),  # inside
        ("01-{v}-23", "01-{g}-23"),
        ("{v}{w}", "{g}"),  # two values side by side: one span
        ("{v}=={w}", "{g}=={g}"),  # two values apart
    ],
    ids=["prefix", "suffix", "middle", "hyphens", "adjacent", "apart"],
)
def test_the_span_redacted_is_exactly_the_value(shape, want):
    v, w = _fake(12), _fake(14)
    _write([v, w])
    text = "x " + shape.format(v=v, w=w) + " y"
    assert R.redact(text) == "x " + want.format(g=GONE) + " y"


def test_overlapping_values_are_one_span_covering_both():
    up = string.ascii_uppercase
    a, b, c = _fake(6, up), _fake(6, up), _fake(6, up)
    v, w = a + b, b + c + "zz"  # w starts where v's second half does
    _write([v, w])
    assert R.redact(f"x 0{a}{b}{c}zz9 y") == f"x 0{GONE}9 y"


def test_a_prefix_hit_without_the_full_value_stays():
    v = _fake(14)
    _write([v])
    for text in (
        "x zz" + v[:12] + "Q y",
        "x zz" + v[:10] + "0000 y",
    ):  # the first 10 match, the full 14 do not
        assert R.redact(text) == text


def test_a_value_glued_inside_a_very_long_token_is_found():
    v = _fake()
    _write([v])
    head = _fake(10_000, string.digits)
    assert R.redact(f"x {head}{v}zz y") == f"x {head}{GONE}zz y"


def test_a_value_cut_only_by_a_narrower_cut_is_found():
    v = _fake(8) + "=" + _fake(5)  # = ends a token of the second cut, not of the widest
    _write([v])
    assert R.redact(f"x Q{v}Q y") == f"x Q{GONE}Q y"


# --- what is not found (the contract, stated) ----------------------------------------------------------------


@pytest.mark.parametrize(
    "sep", [",", " ", chr(92), "'", "["], ids=["comma", "space", "backslash", "quote", "bracket"]
)
def test_a_value_holding_a_widest_cut_character_is_never_probed(sep, monkeypatch):
    v, other = _fake(6) + sep + _fake(6), _fake(12)
    assert (
        _build(
            monkeypatch,
            [{"name": "a", "login": {"password": v}}, {"name": "b", "login": {"password": other}}],
        )
        == 0
    )
    text = f"x Q{v}Q y"
    assert R.redact(text) == text  # never inside one token: outside the hash pass, glued or not
    cfg = _config_dir()
    key = bytes.fromhex((cfg / R.VAULT_HASH_KEY_FILE).read_text().strip())
    lines = (cfg / R.VAULT_PREFIX_FILE).read_text().splitlines()[1:]
    assert [ln.split()[1] for ln in lines] == [
        R.prefix_hash(R._prefix_key(key), other[:10])
    ]  # no line for v


def test_a_case_variant_is_not_matched():
    v = _fake(12)
    _write([v])
    text = f"x Q{v.swapcase()}Q y"
    assert R.redact(text) == text


def test_a_non_ascii_value_is_matched_exactly_and_not_in_another_normal_form():
    v = "pässwörd-é" + _fake(4)
    nfc, nfd = unicodedata.normalize("NFC", v), unicodedata.normalize("NFD", v)
    assert nfc != nfd
    _write([nfc])
    assert R.redact(f"x Q{nfc}Q y") == f"x Q{GONE}Q y"
    assert R.redact(f"x Q{nfd}Q y") == f"x Q{nfd}Q y"  # no normalisation: out of scope


# --- the prefix file and its generation ----------------------------------------------------------------------


def test_with_no_prefix_file_and_no_mark_a_glued_value_is_left_as_before():
    v = _fake()
    _write([v], prefixes=False, marks="none")
    text = f"x abcdefghi{v} y"
    assert R.redact(text) == text
    assert R.redact(f"x {v} y") == f"x {GONE} y"  # the whole-token pass still works


@pytest.mark.parametrize(
    "prefixes, marks",
    [(False, "mark-only"), (True, "none"), (True, "other"), (True, "mark-only")],
    ids=[
        "file-missing",
        "list-names-no-file",
        "list-names-another-file",
        "list-names-no-generation",
    ],
)
def test_a_list_and_prefix_file_from_different_builds_fail_closed(prefixes, marks):
    _write([_fake()], prefixes=prefixes, marks=marks)
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")


@pytest.mark.parametrize(
    "breakage",
    [
        "mode",
        "header-v1",
        "unknown-line",
        "duplicate-prefix",
        "short-length",
        "no-lengths",
        "empty",
    ],
)
def test_a_broken_prefix_file_fails_closed(breakage):
    v = _fake()
    h = R.prefix_hash(R._prefix_key(KEY), v[:10])
    kw = {
        "mode": {"mode": 0o644},
        "header-v1": {"header": "mempalace-vault-hash-prefixes v1 hmac-sha256-128 first-10"},
        "unknown-line": {"extra_lines": ["q something\n"]},
        "duplicate-prefix": {"extra_lines": [f"p {h} 11\n"]},
        "short-length": {"extra_lines": [f"p {'1' * 32} 9\n"]},
        "no-lengths": {"extra_lines": [f"p {'1' * 32}\n"]},
    }.get(breakage, {})
    _write([v] if breakage != "empty" else [_fake(7)], **kw)
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")


def _build(monkeypatch, items):
    cfg = _config_dir()
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    monkeypatch.setattr(VH, "_vault_items", lambda: items)
    rc = VH.build()
    R._cache["key"] = None
    return rc


def test_build_writes_the_prefix_file_first_with_no_value_and_the_list_names_it(
    monkeypatch, capsys
):
    v, w, short = _fake(16), _fake(16), _fake(7)
    w2 = w[:10] + _fake(9)  # shares w's first 10 characters
    items = [
        {"name": n, "login": {"password": x}}
        for n, x in (("a", v), ("b", w), ("c", w2), ("d", short))
    ]
    assert _build(monkeypatch, items) == 0
    cfg = _config_dir()
    pp = cfg / R.VAULT_PREFIX_FILE
    assert pp.stat().st_mode & 0o777 == 0o600
    body = pp.read_text()
    for x in (v, w, w2, short, v[:10], w[:10]):
        assert x not in body
    lines = body.splitlines()[1:]
    assert len(lines) == 2 and sorted(ln.split()[2] for ln in lines) == ["16", "16,19"]
    out = capsys.readouterr().out
    assert v not in out and "2 prefixes, at most 2 lengths under one" in out
    key = bytes.fromhex((cfg / R.VAULT_HASH_KEY_FILE).read_text().strip())
    listed = (cfg / R.VAULT_HASHES_FILE).read_text().split()
    assert all(m in listed for m in R._prefix_marks(key, body))
    assert not {ln.split()[1] for ln in lines} & set(listed)  # domain-separated from the list
    assert R.redact(f"x Abcdefghi{v} y") == f"x Abcdefghi{GONE} y"
    assert R.redact(f"x {w2}99 y") == f"x {GONE}99 y"


def test_the_prefix_key_is_derived_not_the_list_key():
    w = _fake(10)
    pk = R._prefix_key(KEY)
    assert pk != KEY and len(pk) == 32
    assert (
        R.prefix_hash(pk, w)
        != __import__("hashlib").blake2b(w.encode(), key=KEY, digest_size=16).hexdigest()
    )
    assert R.prefix_hash(pk, w) != R.vault_hash(KEY, w)


def test_diff_does_not_count_the_marks_as_vault_values(monkeypatch, capsys):
    items = [{"name": "a", "login": {"password": _fake(16)}}]
    assert _build(monkeypatch, items) == 0
    capsys.readouterr()
    assert VH.diff() == 0
    assert "0 listed values no longer in the vault" in capsys.readouterr().out


def test_a_build_killed_between_the_two_writes_fails_closed_until_rebuilt(monkeypatch):
    v = _fake(16)
    items = [{"name": "a", "login": {"password": v}}]
    assert _build(monkeypatch, items) == 0
    items.append({"name": "b", "login": {"password": _fake(20)}})
    real = os.replace

    def killed(src, dst):
        if str(dst).endswith(R.VAULT_HASHES_FILE):
            raise KeyboardInterrupt  # the prefix file is replaced, the list is not
        real(src, dst)

    monkeypatch.setattr(VH.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        VH.build()
    R._cache["key"] = None
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")
    monkeypatch.setattr(VH.os, "replace", real)
    assert _build(monkeypatch, items) == 0
    assert R.redact(f"x Q{v} y") == f"x Q{GONE} y"


@pytest.mark.parametrize("change", ["deleted", "replaced", "made-readable"])
def test_a_warm_reader_notices_a_prefix_file_change_with_no_cache_reset(change):
    v = _fake()
    _write([v])
    assert R.redact(f"x abcdefghi{v} y") == f"x abcdefghi{GONE} y"
    assert (
        R._cache["key"] is not None
    )  # warm: the next call reuses the loaded passes unless the signature moved
    pp = _config_dir() / R.VAULT_PREFIX_FILE
    if change == "deleted":
        pp.unlink()
    elif change == "replaced":  # another build's file, renamed over this one
        new = pp.with_name("prefix.new")
        new.write_text(pp.read_text() + f"p {'1' * 32} 12\n")
        os.chmod(new, 0o600)
        os.replace(new, pp)
    else:
        os.chmod(pp, 0o644)
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact(f"x abcdefghi{v} y")


@pytest.mark.parametrize("where", ["on-disk", "in-memory"])
def test_a_non_ascii_prefix_file_fails_closed(where):
    if where == "in-memory":
        with pytest.raises(R.SecretPatternsUnavailable):
            R._prefix_marks(KEY, R.VAULT_PREFIX_HEADER + "\np \u00e9\n")
        return
    _write([_fake()])
    pp = _config_dir() / R.VAULT_PREFIX_FILE
    pp.write_bytes(pp.read_bytes() + "p \u00e9\n".encode("utf-8"))
    R._cache["key"] = None
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")


@pytest.mark.parametrize("change", ["deleted", "replaced", "non-ascii", "not-named"])
def test_diff_with_a_mismatched_prefix_file_says_so_and_counts_no_mark(monkeypatch, capsys, change):
    items = [{"name": "a", "login": {"password": _fake(16)}}]
    assert _build(monkeypatch, items) == 0
    pp = _config_dir() / R.VAULT_PREFIX_FILE
    if change == "deleted":
        pp.unlink()
    elif change == "replaced":
        pp.write_text(pp.read_text() + f"p {'1' * 32} 12\n")
    elif change == "non-ascii":
        pp.write_bytes(pp.read_bytes() + "p \u00e9\n".encode("utf-8"))
    else:  # the list of an older build, with no mark, beside a prefix file
        lp = _config_dir() / R.VAULT_HASHES_FILE
        mark, gen = R._prefix_marks(VH._load_hashes()[0], pp.read_text())
        lp.write_text(
            "".join(ln for ln in lp.read_text().splitlines(True) if ln.strip() not in (mark, gen))
        )
    capsys.readouterr()
    assert VH.diff() == VH.EXIT_STALE
    out = capsys.readouterr().out
    assert "0 vault secrets not on the list" in out
    assert "0 listed values no longer in the vault" in out
    assert "the prefix file is missing, unreadable or not the one the list names" in out


def test_a_build_with_no_value_to_probe_writes_no_file_and_no_mark(monkeypatch):
    items = [{"name": "a", "login": {"password": _fake(8)}}]
    assert _build(monkeypatch, items) == 0
    assert not (_config_dir() / R.VAULT_PREFIX_FILE).exists()
    assert R.redact("x anything y") == "x anything y"


# --- bounded work, measured as hash calls (deterministic) ----------------------------------------------------


@pytest.fixture
def counts(monkeypatch):
    c = {"prefix": 0, "list": []}
    real_p, real_v = R.prefix_hash, R.vault_hash

    def p(k, w):
        c["prefix"] += 1
        return real_p(k, w)

    def v(k, s):
        c["list"].append(s)
        return real_v(k, s)

    monkeypatch.setattr(R, "prefix_hash", p)
    monkeypatch.setattr(R, "vault_hash", v)
    return c


def _reset(c):
    c["prefix"], c["list"] = 0, []


def test_prefix_hashes_are_at_most_two_per_character_of_long_tokens(counts):
    vals = [_fake(n) for n in (10, 12, 16, 24, 32)]
    _write(vals)
    R.redact("warm")
    toks = [_fake(500, string.ascii_letters + string.digits) for _ in range(200)]
    _reset(counts)
    R.redact(" ".join(toks))
    windows = sum(len(t) - 9 for t in toks)
    assert windows <= counts["prefix"] <= 2 * windows


def test_a_shared_prefix_costs_its_lengths_per_hit_and_no_more(counts):
    shared = _fake(10)
    vals = [shared + _fake(n) for n in range(1, 41)]  # 40 values, one prefix, 40 lengths
    _write(vals)
    R.redact("warm")
    toks = [
        shared + _fake(60, string.digits) for _ in range(500)
    ]  # every token a prefix hit, none a value
    _reset(counts)
    text = " ".join(toks)
    assert GONE not in R.redact(
        text
    )  # other rules may take these token-shaped strings; this pass must not
    confirms = [s for s in counts["list"] if s.startswith(shared) and 11 <= len(s) <= 50]
    assert 500 <= len(confirms) <= 2 * 500 * 40  # per view, each prefix hit, at most its 40 lengths


def test_a_repeated_long_token_reuses_its_window_hashes(counts):
    v = _fake(12)
    _write([v])
    R.redact("warm")
    tok = (
        "Q" * 30 + v + "Q" * 30
    )  # 72 characters: over the token cache, so only the window cache serves it
    assert len(tok) > R._PROBE_CACHE_TOKEN_MAX
    _reset(counts)
    out = R.redact(" ".join([tok] * 5_000))
    assert out.count(GONE) == 5_000
    assert counts["prefix"] <= len(tok)


@pytest.fixture
def probes(monkeypatch):
    calls = []
    real = R._HashPass._probe

    def probe(self, tok, windows, confirmed):
        calls.append(tok)
        return real(self, tok, windows, confirmed)

    monkeypatch.setattr(R._HashPass, "_probe", probe)
    return calls


def test_a_repeated_short_token_is_probed_once_per_call(probes):
    v = _fake(12)
    _write([v])
    tok = "Q" * 10 + v + "Q" * 10  # 32 characters: within the token cache
    assert len(tok) <= R._PROBE_CACHE_TOKEN_MAX
    assert R.redact(tok) == "Q" * 10 + GONE + "Q" * 10
    assert probes == [tok]  # one call, one probe
    del probes[:]
    out = R.redact(" ".join([tok] * 5_000))
    assert out.count(GONE) == 5_000
    assert probes == [tok]  # 5,000 occurrences in one call, one probe


def test_a_token_over_the_cache_limit_is_probed_at_every_occurrence(probes):
    v = _fake(12)
    _write([v])
    tok = "Q" * 30 + v + "Q" * 30
    R.redact(tok)
    once = len(probes)
    del probes[:]
    assert R.redact(" ".join([tok] * 50)).count(GONE) == 50
    assert (
        len(probes) == 50 * once
    )  # bounded memoization: no once-only promise past the token limit


def test_full_caches_are_emptied_stay_bounded_and_the_answer_does_not_change(monkeypatch):
    cap = 8
    monkeypatch.setattr(R, "_PROBE_CACHE_MAX", cap)
    sizes, emptied = {}, {}
    real = R._bounded_put

    def put(cache, k, v):
        role = {list: "tokens", tuple: "windows", bool: "candidates"}[type(v)]
        full = len(cache) >= cap
        real(cache, k, v)
        sizes.setdefault(role, []).append(len(cache))
        if full:
            assert len(cache) == 1  # emptied, then the new entry
            emptied[role] = emptied.get(role, 0) + 1

    monkeypatch.setattr(R, "_bounded_put", put)
    shared = _fake(10)
    v = shared + "ab"
    _write([v])
    # Distinct short tokens (token cache), each a prefix hit with a distinct 12-character candidate.
    toks = [f"{shared}{i:02d}{_fake(20, string.digits)}" for i in range(100)] + ["00" + v + "00"]
    out = R.redact(" ".join(toks))
    assert out.endswith(f"00{GONE}00") and out.count(GONE) == 1
    assert set(sizes) == {"tokens", "windows", "candidates"}
    assert all(max(s) <= cap for s in sizes.values())
    assert all(emptied.get(role, 0) >= 1 for role in sizes)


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

    _write(vals, prefixes=False, marks="none")
    R.redact("warm")
    base = best(lambda: R.redact(doc))
    _write(vals)
    R.redact("warm")
    probed = best(lambda: R.redact(doc))
    ratio = probed / base
    print(f"probe timing ratio on a 10k-token document: {ratio:.2f}")
    assert ratio < 3.0


# --- cut 3 reads every script's letters and digits, not only ASCII (Flow 0fb15145) ---------------------------

_FULLWIDTH = "".join(chr(0xFF10 + i) for i in range(10))
_ARABIC_INDIC = "".join(chr(0x0660 + i) for i in range(10))


@pytest.mark.parametrize("digits", [_FULLWIDTH, _ARABIC_INDIC], ids=["fullwidth", "arabic-indic"])
@pytest.mark.parametrize("shape", ["{v}.abc", "abc.{v}", "abc.{v}.abc", "{v}."])
@pytest.mark.parametrize("prefixes", [False, True], ids=["whole-token", "with-prefix-file"])
def test_a_listed_non_ascii_digit_value_glued_to_a_dot_is_redacted(digits, shape, prefixes):
    v = _fake(12, digits)
    _write([v], prefixes=prefixes, marks="match" if prefixes else "none")
    text = "x " + shape.format(v=v) + " y"
    out = R.redact(text)
    assert v not in out and GONE in out


@pytest.mark.parametrize("digits", [_FULLWIDTH, _ARABIC_INDIC], ids=["fullwidth", "arabic-indic"])
def test_the_same_non_ascii_digits_alone_stay(digits):
    _write([_fake(12, digits)])
    text = f"x abc.{_fake(12, digits)} y"
    assert R.redact(text) == text


@pytest.mark.parametrize("prefixes", [False, True], ids=["whole-token", "with-prefix-file"])
def test_an_ascii_listed_value_glued_to_cjk_text_is_still_redacted(prefixes):
    """The Unicode cut is added beside the ASCII one, not in its place: [\\w-] also takes CJK letters, so
    "密码<value>是" is one token to it, and only the ASCII cut still isolates the listed value (review of
    0fb15145's first draft, which replaced the ASCII cut and lost this case without a prefix file)."""
    v = _fake(12, string.ascii_letters + string.digits)
    _write([v], prefixes=prefixes, marks="match" if prefixes else "none")
    out = R.redact(f"x 密码{v}是 y")
    assert v not in out and GONE in out


# The known limit the Unicode cut leaves (mp#786 review round 1, findings 1-3; on main as well): a listed value
# of non-ASCII digits glued to CJK letters is one [\w-] token with them, and no other cut isolates it. With a prefix
# file a value of 10+ characters is found by the prefix probe; a shorter one has no prefix entry. The fix is a cut
# that stops at a change between CJK and other scripts, in its own change with its own scan-time measure
# (Flow 7331966f).
@pytest.mark.xfail(
    strict=True, reason="non-ASCII value glued to CJK: no cut isolates it (known limit, own fix)"
)
@pytest.mark.parametrize(
    "n, prefixes",
    [(8, False), (8, True), (12, False)],
    ids=["8-whole-token", "8-with-prefix-file", "12-whole-token"],
)
def test_a_non_ascii_digit_value_glued_to_cjk_is_redacted(n, prefixes):
    v = _fake(n, _FULLWIDTH)
    _write([v], prefixes=prefixes, marks="match" if prefixes else "none")
    out = R.redact(f"x 密码{v}是 y")
    assert v not in out and GONE in out


def test_a_long_non_ascii_digit_value_glued_to_cjk_is_found_by_the_prefix_probe():
    v = _fake(12, _FULLWIDTH)
    _write([v])
    out = R.redact(f"x 密码{v}是 y")
    assert v not in out and GONE in out
