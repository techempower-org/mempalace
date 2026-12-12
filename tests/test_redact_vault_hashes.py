"""Every vault secret is checked by keyed hash on every write (Flow 462f3772, 2026-12-10).

The shapes miss a short or plain password printed alone (75e825a1: 47 live vault values were found verbatim in
session transcripts). With ``secret_vault_hashes`` on, a token whose HMAC is in the vault hash list becomes
``[redacted vault listed]``.
"""

from __future__ import annotations

import json
import os

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

# Built at run time so the file holds no credential-shaped literal: a plain lower-case password no shape takes.
PLAIN = "maple" + "harbor" + "seven"
# Starts with "n": after an escaped backslash ("\\\\n…") escape blanking alone would eat its first letter.
N_PLAIN = "night" + "owl" + "forty"
SHORT = "qz" + "7k" + "p2"  # 6 characters, the shortest the list holds
KEY = bytes(range(32))
GONE = "[redacted vault listed]"


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _write(
    cfg,
    values=(PLAIN, SHORT, N_PLAIN),
    enabled=True,
    key=KEY,
    mode=0o600,
    header=R.VAULT_HASHES_HEADER,
):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": enabled}))
    kp, lp = cfg / R.VAULT_HASH_KEY_FILE, cfg / R.VAULT_HASHES_FILE
    kp.write_text(key.hex() + "\n")
    lp.write_text(header + "\n" + "".join(R.vault_hash(key, v) + "\n" for v in values))
    os.chmod(kp, mode)
    os.chmod(lp, mode)
    R._cache["key"] = None


@pytest.mark.parametrize(
    "text",
    [
        "the password is {v} for now",  # bare, in prose: no shape takes it
        "password: {v}",
        "login with {v}.",
        '{{"text": "env:\\n{v}\\n"}}',  # a raw JSONL line: escapes glue no letter onto it
        '{{"p": "C:\\\\{v}"}}',  # an escaped backslash right before the value (JSON "\\\\")
        '{{"p": "x\\\\\\\\{v}"}}',  # two escaped backslashes
        "{v}\\n",
        "postgres://user:{v}@db/x",
        "--pass={v} --next",
        '"{v}"',
        "`{v}`",
    ],
)
def test_a_listed_value_is_redacted_wherever_it_stands(_config, text):
    _write(_config)
    out = R.redact(text.format(v=PLAIN))
    assert PLAIN not in out
    assert GONE in out


def test_today_a_plain_password_passes_without_the_list(_config):
    # The gap the order names: no rule takes a bare lower-case password.
    (_config / "config.json").write_text("{}")
    assert PLAIN in R.redact(f"the password is {PLAIN}")


def test_the_shortest_listed_value_is_taken(_config):
    _write(_config)
    assert SHORT not in R.redact(f"pin {SHORT} here")


def test_a_longer_word_holding_the_value_is_left(_config):
    _write(_config)
    for t in (f"x{PLAIN}", f"{PLAIN}9", f"{PLAIN}_suffix"):
        assert R.redact(f"see {t} now") == f"see {t} now"


def test_text_without_a_listed_value_is_unchanged_and_redaction_is_idempotent(_config):
    _write(_config)
    clean = "a plain sentence with harbor and maple in it"
    assert R.redact(clean) == clean
    once = R.redact(f"a {PLAIN} b {PLAIN}")
    assert once == f"a {GONE} b {GONE}"
    assert R.redact(once) == once


def test_off_or_absent_means_no_list_pass(_config):
    _write(_config, enabled=False)
    assert PLAIN in R.redact(PLAIN)
    (_config / "config.json").write_text("{}")
    R._cache["key"] = None
    assert PLAIN in R.redact(PLAIN)


def test_a_rebuilt_list_is_picked_up_without_a_config_change(_config):
    _write(_config, values=(SHORT,))
    assert PLAIN in R.redact(PLAIN)
    lp = _config / R.VAULT_HASHES_FILE
    lp.write_text(R.VAULT_HASHES_HEADER + "\n" + R.vault_hash(KEY, PLAIN) + "\n")
    os.chmod(lp, 0o600)
    assert PLAIN not in R.redact(PLAIN)


@pytest.mark.parametrize(
    "breakage",
    [
        "no-list",
        "no-key",
        "wide-list",
        "wide-key",
        "empty",
        "header",
        "bad-key",
        "bad-entry",
        "flag",
        "link",
    ],
)
def test_the_list_fails_closed(_config, breakage):
    _write(_config)
    kp, lp = _config / R.VAULT_HASH_KEY_FILE, _config / R.VAULT_HASHES_FILE
    if breakage == "no-list":
        lp.unlink()
    elif breakage == "no-key":
        kp.unlink()
    elif breakage == "wide-list":
        os.chmod(lp, 0o644)
    elif breakage == "wide-key":
        os.chmod(kp, 0o640)
    elif breakage == "empty":
        lp.write_text(R.VAULT_HASHES_HEADER + "\n")
    elif breakage == "header":
        lp.write_text("v0\n" + R.vault_hash(KEY, PLAIN) + "\n")
    elif breakage == "bad-key":
        kp.write_text("zz" * 32 + "\n")
    elif breakage == "bad-entry":
        lp.write_text(R.VAULT_HASHES_HEADER + "\nnot-a-hash\n")
    elif breakage == "flag":
        (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": "yes"}))
    elif breakage == "link":
        real = _config / "real-list"
        lp.rename(real)
        lp.symlink_to(real)
    R._cache["key"] = None
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")


def test_the_pass_serves_the_strong_loop_of_the_palace_secrets_check(_config):
    # palace-daemon scripts/checks/palace_secrets.py strong_redact: m.group("_mprkeep"), m.group(f"_mpr{i}").
    _write(_config)
    out = f"x {PLAIN} y"
    kinds_hit = []
    for combined, kinds in R.patterns():

        def sub(m, kinds=kinds):
            if m.group("_mprkeep") is not None:
                return m.group(0)
            kind = next(k for i, k in enumerate(kinds) if m.group(f"_mpr{i}") is not None)
            kinds_hit.append(kind)
            return R._placeholder(kind, m.group(0))

        out = combined.sub(sub, out)
    assert out == f"x {GONE} y" and kinds_hit == [R.HASH_KIND]


# ---- the builder ----


def _items():
    return [
        {"name": "a", "login": {"username": "u", "password": PLAIN, "totp": None}},
        {
            "name": "b",
            "fields": [
                {"name": "pin", "type": 1, "value": " " + SHORT + " "},
                {"name": "note", "type": 0, "value": "public-text"},
            ],
        },
        {"name": "c", "card": {"number": "4111" * 4, "code": "123"}},
        {"name": "d", "login": {"password": "abc"}},  # too short to match safely: left out
    ]


def test_secret_values_takes_secret_fields_only():
    vals = VH.secret_values(_items())
    assert PLAIN in vals and SHORT in vals and "4111" * 4 in vals
    assert "public-text" not in vals and "abc" not in vals and "123" not in vals


def test_build_writes_private_files_reuses_its_key_and_prints_no_hash(_config, monkeypatch, capsys):
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    monkeypatch.setattr(VH, "_vault_items", _items)
    assert VH.build() == 0
    kp, lp = _config / R.VAULT_HASH_KEY_FILE, _config / R.VAULT_HASHES_FILE
    assert kp.stat().st_mode & 0o777 == 0o600 and lp.stat().st_mode & 0o777 == 0o600
    key1 = kp.read_text()
    assert VH.build() == 0
    assert kp.read_text() == key1  # the key is made once
    printed = capsys.readouterr().out
    key = bytes.fromhex(key1.strip())
    for v in VH.secret_values(_items()):
        assert v not in printed and R.vault_hash(key, v) not in printed
    R._cache["key"] = None
    assert PLAIN not in R.redact(f"pw {PLAIN}") and SHORT not in R.redact(f"pin {SHORT}")


def test_a_vault_that_cannot_answer_keeps_the_old_list(_config, monkeypatch):
    _write(_config)
    lp = _config / R.VAULT_HASHES_FILE
    before = lp.read_text()

    def locked():
        raise VH.BuildFailed("vault answered rc 1; old list kept")

    monkeypatch.setattr(VH, "_vault_items", locked)
    with pytest.raises(VH.BuildFailed):
        VH.build()
    assert lp.read_text() == before
    assert VH.main(["build"]) == 4  # a numeric 4, not SystemExit("...")'s 1 (xreview r1)
    assert lp.read_text() == before


@pytest.mark.parametrize("lead", ["\\\\", "\\\\\\\\", "\\", "x\\\\"])
def test_a_value_starting_with_an_escape_letter_after_backslashes_is_redacted(_config, lead):
    # Commit security review: "\\\\n<value>" (an escaped backslash, then a value starting "n").
    _write(_config)
    out = R.redact('{"p": "' + lead + N_PLAIN + '"}')
    assert N_PLAIN not in out and GONE in out


# ---- xreview r1 (2026-12-10) ----


def _untraced(fn):
    """Wall time of fn() with any line tracer (coverage on 3.10) suspended: the bound is for the algorithm."""
    import sys
    import time

    tracer = sys.gettrace()
    sys.settrace(None)
    try:
        start = time.perf_counter()
        fn()
        return time.perf_counter() - start
    finally:
        sys.settrace(tracer)


@pytest.mark.parametrize("tail", ["x", "", "u12", "\\u12"])
def test_a_long_backslash_run_scans_in_linear_time(_config, tail):
    # A required escape suffix made the escape search retry at every backslash: quadratic in the run.
    _write(_config)
    text = "\\" * 200_000 + tail
    assert _untraced(lambda: R.redact(text)) < 2.0


@pytest.mark.parametrize("esc", ["\\b", "\\f", "\\\\\\b", "\\u0041"])
def test_every_json_escape_before_a_value_is_seen_through(_config, esc):
    _write(_config)
    out = R.redact('{"p": "' + esc + PLAIN + '"}')
    assert PLAIN not in out and GONE in out


def test_a_value_ending_a_sentence_with_its_own_punctuation_is_redacted(_config):
    punct = "maple" + ".harbor!"  # a listed value holding "." and ending "!"
    _write(_config, values=(punct,))
    for text in (f"it was {punct}.", f"it was {punct}", f"was {punct}?!", f"({punct}.)"):
        out = R.redact(text)
        assert punct not in out and GONE in out, text
    assert R.redact(f"it was {punct}x.") == f"it was {punct}x."  # glued to a letter: not the value


def test_a_directory_others_can_write_fails_closed(_config):
    _write(_config)
    os.chmod(_config, 0o770)
    try:
        R._cache["key"] = None
        with pytest.raises(R.SecretPatternsUnavailable):
            R.redact("anything")
    finally:
        os.chmod(_config, 0o700)


def test_the_reader_checks_the_file_it_opened(_config, monkeypatch):
    # lstat-then-open could validate one file and read another; the reader opens no-follow and fstat()s.
    _write(_config)
    calls = []
    real_open = os.open

    def spy(path, flags, *a, **k):
        calls.append(flags)
        return real_open(path, flags, *a, **k)

    monkeypatch.setattr(os, "open", spy)
    R._cache["key"] = None
    R.redact("anything")
    assert calls and all(f & os.O_NOFOLLOW for f in calls)


@pytest.mark.parametrize("bad", ["link", "wide", "short", "upper"])
def test_the_builder_refuses_a_key_it_cannot_trust(_config, monkeypatch, bad):
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp = _config / R.VAULT_HASH_KEY_FILE
    if bad == "link":
        real = _config / "elsewhere"
        real.write_text(KEY.hex() + "\n")
        os.chmod(real, 0o600)
        kp.symlink_to(real)
    else:
        text = {"wide": KEY.hex(), "short": KEY.hex()[:62], "upper": KEY.hex().upper()}[bad]
        kp.write_text(text + "\n")
        os.chmod(kp, 0o644 if bad == "wide" else 0o600)
    monkeypatch.setattr(VH, "_vault_items", _items)
    with pytest.raises(VH.BuildFailed):
        VH.build()
    assert not (_config / R.VAULT_HASHES_FILE).exists()


def test_an_existing_key_wins_and_no_temp_key_is_left(_config, monkeypatch):
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    kp = _config / R.VAULT_HASH_KEY_FILE
    kp.write_text(KEY.hex() + "\n")
    os.chmod(kp, 0o600)
    monkeypatch.setattr(VH, "_vault_items", _items)
    assert VH.build() == 0
    assert kp.read_text() == KEY.hex() + "\n"
    assert not list(_config.glob("*.tmp.*"))


def test_a_killed_builds_leftover_is_removed(_config, monkeypatch):
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    dead = _config / (R.VAULT_HASHES_FILE + ".tmp.999999999")  # no such pid
    dead.write_text("leftover\n")
    os.chmod(dead, 0o600)
    monkeypatch.setattr(VH, "_vault_items", _items)
    assert VH.build() == 0
    assert not dead.exists()


def test_the_list_holds_128_bit_entries(_config):
    assert len(R.vault_hash(KEY, PLAIN)) == 32 and R.VAULT_HASHES_HEADER.endswith("hmac-sha256-128")


# ---- xreview r2 (2026-12-10) ----


def test_a_chmod_of_the_directory_is_seen_with_a_warm_cache(_config):
    _write(_config)
    assert PLAIN not in R.redact(PLAIN)  # patterns loaded and cached
    os.chmod(_config, 0o770)
    try:
        with pytest.raises(R.SecretPatternsUnavailable):
            R.redact("anything")  # no cache reset: the signature must move
    finally:
        os.chmod(_config, 0o700)


def test_a_list_whose_key_is_gone_is_never_paired_with_a_new_key(_config, monkeypatch, capsys):
    _write(_config)
    kp = _config / R.VAULT_HASH_KEY_FILE
    kp.unlink()

    def locked():
        raise VH.BuildFailed("vault answered rc 1; old list kept")

    monkeypatch.setattr(VH, "_vault_items", locked)
    assert VH.main(["build"]) == 4
    assert not kp.exists()
    monkeypatch.setattr(VH, "_vault_items", _items)  # even a vault that answers
    assert VH.main(["build"]) == 4
    assert not kp.exists()
    R._cache["key"] = None
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")


def test_a_failed_fetch_on_a_fresh_directory_makes_no_key(_config, monkeypatch):
    def locked():
        raise VH.BuildFailed("vault answered rc 1; old list kept")

    monkeypatch.setattr(VH, "_vault_items", locked)
    assert VH.main(["build"]) == 4
    assert not (_config / R.VAULT_HASH_KEY_FILE).exists()


@pytest.mark.parametrize("where", ["temp-create", "fsync", "replace"])
def test_a_disk_failure_exits_4_with_one_line_and_keeps_the_old_list(
    _config, monkeypatch, capsys, where
):
    _write(_config)
    lp = _config / R.VAULT_HASHES_FILE
    before = lp.read_text()
    monkeypatch.setattr(VH, "_vault_items", _items)
    secret_path = str(_config)
    if where == "temp-create":
        real_open = os.open

        def no_space(path, flags, *a, **k):
            if str(path).startswith(str(lp) + ".tmp."):
                raise OSError(28, "No space left on device", str(path))
            return real_open(path, flags, *a, **k)

        monkeypatch.setattr(VH.os, "open", no_space)
    elif where == "fsync":

        def bad_fsync(fd):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(VH.os, "fsync", bad_fsync)
    else:

        def ro_replace(src, dst):
            raise OSError(30, "Read-only file system", str(dst))

        monkeypatch.setattr(VH.os, "replace", ro_replace)
    assert VH.main(["build"]) == 4
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "OSError" in err and secret_path not in err
    assert lp.read_text() == before
    assert not list(_config.glob("*.tmp.*"))


def test_malformed_item_structures_are_skipped_not_fatal():
    items = [
        {"name": "a", "fields": 5, "login": "x", "card": ["y"], "identity": 7},
        {"name": "b", "fields": [None, 3, {"type": 1, "value": 9}], "login": {"password": PLAIN}},
        "not-an-item",
    ]
    assert VH.secret_values(items) == [PLAIN]


def test_the_sweep_tolerates_a_file_that_vanishes_and_keeps_a_live_builders(_config, monkeypatch):
    lp, kp = (str(_config / n) for n in (R.VAULT_HASHES_FILE, R.VAULT_HASH_KEY_FILE))
    live = _config / (
        R.VAULT_HASHES_FILE + f".tmp.{os.getppid()}"
    )  # the test runner's parent: alive
    live.write_text("in progress\n")
    gone = lp + ".tmp.999999999"  # listed by glob, removed by someone else before the unlink
    real_glob = VH.glob.glob
    monkeypatch.setattr(
        VH.glob, "glob", lambda pat: real_glob(pat) + ([gone] if pat.startswith(lp) else [])
    )
    VH._remove_leftovers(lp, kp)
    assert live.exists()


def test_a_platform_without_no_follow_refuses_instead_of_reading_weakly(_config, monkeypatch):
    _write(_config)
    monkeypatch.setattr(R, "posix_private_files", lambda: False)
    R._cache["key"] = None
    with pytest.raises(R.SecretPatternsUnavailable):
        R.redact("anything")
    # each guard on its own: the reader, and the directory check
    with pytest.raises(OSError):
        R.read_private(str(_config / R.VAULT_HASH_KEY_FILE))
    assert R.private_dir_problem(str(_config)) is not None
    monkeypatch.setattr(VH, "_vault_items", _items)
    assert VH.main(["build"]) == 4


# ---- context-only entries: dictionary-word passwords, non-secret-label hidden fields (2026-12-10) ----

WORDY = "harbors"  # an ordinary word as a password
RANDOM_ONE_CASE = "qwhzkvbnmpta"  # 12 random lower-case letters: a real secret, never demoted


def test_ordinary_word_is_dictionary_only():
    words = frozenset({"harbors", "internationalization"})
    assert VH.ordinary_word("harbors", words) and VH.ordinary_word("Internationalization", words)
    assert not VH.ordinary_word(RANDOM_ONE_CASE, words)  # no shape rule
    assert not VH.ordinary_word("harbors7", words)


def _build_with(_config, monkeypatch, items, words=frozenset({WORDY})):
    (_config / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    monkeypatch.setattr(VH, "_vault_items", lambda: items)
    monkeypatch.setattr(VH, "dictionary_words", lambda: words)
    assert VH.build() == 0
    R._cache["key"] = None


def _cue_lines(_config):
    return [
        ln for ln in (_config / R.VAULT_HASHES_FILE).read_text().splitlines() if ln.startswith("c ")
    ]


def test_a_dictionary_word_password_is_listed_context_only_and_counted(
    _config, monkeypatch, capsys
):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    out = capsys.readouterr().out
    assert "1 context-only" in out and WORDY not in out
    assert len(_cue_lines(_config)) == 1
    assert R.redact(f"the {WORDY} were calm") == f"the {WORDY} were calm"  # prose: kept
    assert PLAIN not in R.redact(f"pw {PLAIN}")  # a strong entry still goes everywhere


def test_a_random_one_case_password_stays_strong(_config, monkeypatch):
    _build_with(_config, monkeypatch, [{"name": "r", "login": {"password": RANDOM_ONE_CASE}}])
    assert _cue_lines(_config) == []
    assert RANDOM_ONE_CASE not in R.redact(f"it was {RANDOM_ONE_CASE} in prose")


# A name no dictionary lists, built at run time (Flow d377ca50: a 9-letter name as a vault value was in 116 files).
NAME_LIKE = "Qu" + "ilvarth"


@pytest.mark.parametrize(
    "item",
    [
        {"name": "p", "login": {"password": NAME_LIKE}},
        {"name": "h", "passwordHistory": [{"password": NAME_LIKE}]},
        {"name": "f", "fields": [{"name": "wifi", "type": 1, "value": NAME_LIKE}]},
        {"name": "n", "notes": "password: " + NAME_LIKE},
        # the shortest listed length, then 10 letters: the longest demoted
        {"name": "s", "login": {"password": "zq" + "xv" + "bn"}},
        {"name": "t", "login": {"password": "qwhz" + "kvbnmp"}},
    ],
)
def test_short_letters_only_values_are_context_only(_config, monkeypatch, item):
    _build_with(_config, monkeypatch, [item], words=frozenset())
    val = (
        item.get("login", {}).get("password")
        or (item.get("passwordHistory") or [{}])[0].get("password")
        or (item.get("fields") or [{}])[0].get("value")
        or item["notes"].split(": ", 1)[1]
    )
    assert len(_cue_lines(_config)) == 1
    assert len(_config.joinpath(R.VAULT_HASHES_FILE).read_text().splitlines()) == 2
    assert R.redact(f"lunch with {val} today") == f"lunch with {val} today"  # prose: kept
    cued = R.redact(f"password={val}")
    assert val not in cued and GONE in cued  # after a cue: taken


@pytest.mark.parametrize(
    "val",
    [
        "qwhzk" + "vbnmpt",  # 11 letters: strong
        "Quilv" + "arth7",  # a digit: strong
        "Quil-" + "varth",  # punctuation: strong
    ],
)
def test_longer_or_mixed_values_stay_strong(_config, monkeypatch, val):
    items = [{"name": "x", "login": {"password": val}}]
    _build_with(_config, monkeypatch, items, words=frozenset())
    assert _cue_lines(_config) == []
    assert val not in R.redact(f"lunch with {val} today")


def test_a_fixed_letters_only_value_is_never_demoted(_config, monkeypatch):
    seed = "JBSW" + "YDPE"  # a TOTP seed of letters only: FIXED, never context-only
    _build_with(_config, monkeypatch, [{"name": "o", "login": {"totp": seed}}], words=frozenset())
    assert _cue_lines(_config) == []
    assert seed not in R.redact(f"seed {seed} here")


# Factory and placeholder passwords (Flow d377ca50): built at run time, never listed when a person typed them.
@pytest.mark.parametrize(
    "default",
    ["pass" + "word", "Pass" + "word", "1234" + "5678", "1234" + "56789", "change" + "me"],
)
@pytest.mark.parametrize(
    "where",
    [
        lambda d: {"login": {"password": d}},
        lambda d: {"passwordHistory": [{"password": d}]},
        lambda d: {"fields": [{"name": "pw", "type": 1, "value": d}]},
        lambda d: {"notes": "password: " + d},
    ],
    ids=["password", "history", "hidden", "note"],
)
def test_a_public_default_password_is_not_listed(_config, monkeypatch, default, where):
    items = [dict(name="d", **where(default)), {"name": "k", "login": {"password": PLAIN}}]
    _build_with(_config, monkeypatch, items, words=frozenset({"password"}))
    lines = _config.joinpath(R.VAULT_HASHES_FILE).read_text().splitlines()
    assert len(lines) == 2  # the header and PLAIN only
    # the DSN form is the shape redactor's (URL userinfo, any value); the list must not add prose hits
    assert R.redact(f"the example uses {default} here") == f"the example uses {default} here"
    assert PLAIN not in R.redact(f"pw {PLAIN}")


def _b64url(obj):
    import base64

    return (
        base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode())
        .decode()
        .rstrip("=")
    )


@pytest.mark.parametrize(
    "item",
    [
        {"login": {"totp": "JBSW" + "Y3DPEHPK3PXP"}},  # a library's documented example seed
        {"notes": "HA_TOKEN: " + _b64url({"alg": "HS256", "typ": "JWT"})},
        {"notes": "token: " + _b64url({"typ": "JWT", "alg": "RS256", "kid": "k1"})},
        {"fields": [{"name": "jwt", "type": 1, "value": _b64url({"alg": "ES256"})}]},
    ],
    ids=["example-seed", "hs256-header", "rs256-header-kid", "hidden-header"],
)
def test_a_documentation_example_or_jwt_header_is_not_listed(_config, monkeypatch, item):
    items = [dict(name="e", **item), {"name": "k", "login": {"password": PLAIN}}]
    _build_with(_config, monkeypatch, items, words=frozenset())
    assert len(_config.joinpath(R.VAULT_HASHES_FILE).read_text().splitlines()) == 2


@pytest.mark.parametrize(
    "obj",
    [
        {"sub": "1234567890", "name": "x", "iat": 1516239022},  # a payload, not a header
        {"alg": "HS256", "typ": "JWT", "jku": "https://k.example"},  # a key outside the header set
        {"typ": "JWT"},  # no alg
    ],
    ids=["payload", "extra-key", "no-alg"],
)
def test_other_base64_json_values_stay_listed(_config, monkeypatch, obj):
    val = _b64url(obj)
    items = [{"name": "j", "fields": [{"name": "t", "type": 1, "value": val}]}]
    _build_with(_config, monkeypatch, items, words=frozenset())
    assert val not in R.redact(f"value {val} here")


def test_a_default_shaped_card_number_is_still_listed(_config, monkeypatch):
    code = "1234" + "56"
    _build_with(_config, monkeypatch, [{"name": "c", "card": {"code": code}}], words=frozenset())
    assert code not in R.redact(f"code {code} here")


@pytest.mark.parametrize(
    "label",
    [
        "account_password",
        "WIFI_PSK",
        "user token",
        "email pin",
        "host_api_key",
        "account 2fa",
        "user MFA",
        "account recovery",
        "network_backup_codes",
        "server",
        "url",
        "login",
        "account",
        "wifi",
        "WLAN",
        "network",
        "",
        "SSID",
        "wifi_name",
        "Network Name",
        "User Name",
        "user",
        "email",
        "host.name",
        "domain",
    ],
)
@pytest.mark.parametrize(
    "val",
    [
        "harbor" + "net5",  # name-like
        "3f9a" + "c2e17b0d4a6f" + "9e8c5b2a1d7f0e3c",  # 32 hex: two classes, 128 bits
        "qwhzkvbn" + "mptaxrel",  # random lower-case letters
        "QwHzKvBn" + "MpTaXrEl",  # random mixed-case letters
    ],
)
def test_no_label_demotes_a_non_word_value(_config, monkeypatch, label, val):
    # xreview 2026-12-10: a field's label cannot show that its value is public, nor can its character classes.
    items = [{"name": "n", "fields": [{"name": label, "type": 1, "value": val}]}]
    _build_with(_config, monkeypatch, items, words=frozenset())
    assert _cue_lines(_config) == []
    assert val not in R.redact(f"joined {val} today")


@pytest.mark.parametrize(
    "text",
    [
        "password={w}",
        "PASSWORD: '{w}'",
        'db_pass = "{w}"',
        "api_token:{w}",
        "export DB_PASSWORD={w}",
        '{{"password" : "{w}"}}',
        "password: {w}",  # YAML
        "the password is {w}",
        "pin {w}",
        "pw={w}",
        "psk={w}",
        "--password {w}",
        "--token {w}",
        "--api-key {w}",
        "ssid: {w}",
        "network_name={w}",
        "postgres://admin:{w}@db/x",
        '{{"clientSecret": "{w}"}}',
        "apiKey={w}",
        "accessToken: {w}",
        "dbPassword={w}",
        "wifiPskValue = {w}",
        "key: {w}",  # a bare key assignment cues, even in music YAML: the value is already a vault value
    ],
)
def test_a_context_only_value_goes_after_a_credential_cue(_config, monkeypatch, text):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    out = R.redact(text.format(w=WORDY))
    assert WORDY not in out and GONE in out, out


@pytest.mark.parametrize(
    "text",
    [
        "the {w} were calm",
        "Note: {w} ahead",
        "see {w}.",
        "user={w}",
        "keyboard layout for {w}",
        "monkey: {w}",
        "keyboard = {w}",
        "compass: {w}",
        "the key {w} idea",
        "monkeyBusiness: {w}",
        "isPinned: {w}",
        "keystone: {w}",
    ],
)
def test_a_context_only_value_stays_in_prose_and_lookalike_names(_config, monkeypatch, text):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    t = text.format(w=WORDY)
    assert R.redact(t) == t


def test_totp_card_and_identity_values_are_never_context_only(_config, monkeypatch):
    items = [
        {"name": "t", "login": {"totp": WORDY}},  # a dictionary word, but a seed field
        {"name": "i", "identity": {"licenseNumber": "QWERTYUI"}},
    ]
    _build_with(_config, monkeypatch, items)
    assert _cue_lines(_config) == []
    assert WORDY not in R.redact(f"seed {WORDY} in prose")


def test_a_value_both_free_and_fixed_stays_strong(_config, monkeypatch):
    items = [{"name": "a", "login": {"password": WORDY}}, {"name": "b", "login": {"totp": WORDY}}]
    _build_with(_config, monkeypatch, items)
    assert _cue_lines(_config) == []
    assert WORDY not in R.redact(f"the {WORDY} were calm")


def test_a_hash_listed_both_ways_loads_as_strong(_config):
    _write(_config)
    lp = _config / R.VAULT_HASHES_FILE
    h = R.vault_hash(KEY, PLAIN)
    lp.write_text(lp.read_text() + "c " + h + "\n")
    os.chmod(lp, 0o600)
    R._cache["key"] = None
    assert PLAIN not in R.redact(f"the {PLAIN} in prose")


def test_many_cue_tier_words_scan_in_linear_time(_config, monkeypatch):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    text = f"x_y.z-pass_word_a {WORDY} " * 20_000
    assert _untraced(lambda: R.redact(text)) < 2.0


def test_camel_case_near_misses_scan_in_linear_time(_config, monkeypatch):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    near = "aBcDeFgHiJkLmNoPqRsTuVwXyZaBcDeFgHiJkLmNoPqRsTx"  # 47 chars of capitals, no cue word, no "="
    text = f"{near} {WORDY} " * 10_000
    assert _untraced(lambda: R.redact(text)) < 2.0


def test_a_v1_list_is_refused(_config):
    _write(_config, header="mempalace-vault-hashes v1 hmac-sha256-128")
    with pytest.raises(R.SecretPatternsUnavailable, match="v2"):
        R.redact("anything")


def test_dictionary_words_reads_what_is_present(tmp_path):
    d = tmp_path / "words"
    d.write_text("Harbor\nmaple\n\n")
    assert VH.dictionary_words([str(d), str(tmp_path / "missing")]) == frozenset(
        {"harbor", "maple"}
    )


def test_an_unhashable_field_type_is_skipped_not_fatal():
    # #674: {"type": []} raised TypeError in the set membership test.
    items = [
        {
            "name": "x",
            "fields": [{"type": [], "value": "abcdef1"}, {"type": True, "value": "abcdef2"}],
        }
    ]
    assert VH.secret_values(items) == []
