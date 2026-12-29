"""Every vault secret is checked by keyed hash on every write (Flow 462f3772, 2026-12-10).

The shapes miss a short or plain password printed alone (75e825a1: 47 live vault values were found verbatim in
session transcripts). With ``secret_vault_hashes`` on, a token whose HMAC is in the vault hash list becomes
``[redacted vault listed]``.
"""

from __future__ import annotations

import json
import pathlib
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


@pytest.mark.parametrize("tail", ["x", "", "u12", "\\u12"])
def test_a_long_backslash_run_scans_in_linear_time(_config, tail, scales_linearly):
    # A required escape suffix made the escape search retry at every backslash: quadratic in the run.
    _write(_config)
    scales_linearly(lambda n: "\\" * n + tail, R.redact, n=25_000)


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


def test_many_cue_tier_words_scan_in_linear_time(_config, monkeypatch, scales_linearly):
    # Flow fbc43bb9: growth from n to 8n in CPU time, not a 2 s wall-clock bound (failed ~1 in 3 under load)
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    scales_linearly(lambda n: f"x_y.z-pass_word_a {WORDY} " * n, R.redact, n=2_500)


def test_camel_case_near_misses_scan_in_linear_time(_config, monkeypatch, scales_linearly):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    near = "aBcDeFgHiJkLmNoPqRsTuVwXyZaBcDeFgHiJkLmNoPqRsTx"  # 47 chars of capitals, no cue word, no "="
    scales_linearly(lambda n: f"{near} {WORDY} " * n, R.redact, n=1_250)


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


# --- The miss cache (Flow 49bccf86: the daily full-palace scan timed out; 94% of hash candidates repeat) ---


def _hash_pass():
    (hp,) = [p for p, kinds in R.patterns() if kinds == [R.HASH_KIND]]
    return hp


def _counting_hash(monkeypatch):
    calls = []
    real = R.vault_hash

    def counted(key, value):
        calls.append(value)
        return real(key, value)

    monkeypatch.setattr(R, "vault_hash", counted)
    return calls


def test_a_repeated_unlisted_token_is_hashed_once(_config, monkeypatch):
    _write(_config)
    calls = _counting_hash(monkeypatch)
    for _ in range(3):
        R.redact("an ordinary sentence with nothing secret inside")
    assert calls and len(calls) == len(set(calls))


def test_a_listed_value_is_never_cached_and_always_redacted(_config, monkeypatch):
    _write(_config)
    calls = _counting_hash(monkeypatch)
    for _ in range(3):
        out = R.redact(f"the password is {PLAIN} for now")
        assert PLAIN not in out and GONE in out
    assert calls.count(PLAIN) == 3
    assert PLAIN not in _hash_pass()._misses


def test_a_rebuilt_list_catches_a_token_cached_as_a_miss(_config):
    _write(_config, values=(SHORT,))
    assert PLAIN in R.redact(f"the password is {PLAIN}")
    assert PLAIN in _hash_pass()._misses
    # A rebuild rewrites the list in place (no cache reset here): the changed file loads a new pass.
    lp = _config / R.VAULT_HASHES_FILE
    lp.write_text(lp.read_text() + R.vault_hash(KEY, PLAIN) + "\n")
    out = R.redact(f"the password is {PLAIN}")
    assert PLAIN not in out and GONE in out


def test_the_miss_cache_is_bounded(_config, monkeypatch):
    _write(_config)
    monkeypatch.setattr(R, "_HASH_MISS_MAX", 3)
    long_token = "x" * (R._HASH_MISS_TOKEN_MAX + 1)
    R.redact("alpha1 bravo2 charlie3 delta4 echo55 " + long_token)
    misses = _hash_pass()._misses
    assert 0 < len(misses) <= 3
    assert long_token not in misses


def test_min_length_token_runs_give_the_same_spans_as_plain_runs(_config):
    """_HASH_TOKENS match runs of at least _HASH_MIN characters: the same spans the plain "+" runs gave on any
    text, since a shorter run can never hold a listed value (Flow 49bccf86)."""
    import random
    import re

    _write(_config)
    hp = _hash_pass()
    suffix = "{%d,}" % R._HASH_MIN
    assert all(r.pattern.endswith(suffix) for r in R._HASH_TOKENS)
    assert R._HASH_ALNUM.pattern.endswith(suffix)
    plain = tuple(re.compile(r.pattern[: -len(suffix)] + "+") for r in R._HASH_TOKENS)
    alnum, plain_alnum = R._HASH_ALNUM, re.compile(R._HASH_ALNUM.pattern[: -len(suffix)] + "+")
    rng = random.Random(49)
    alphabet = "ab1_-.!?:=@/\\ \n\"',;()[]{}<>|`" + PLAIN[:4]
    pieces = [PLAIN, SHORT, N_PLAIN, "\\n", "\\\\", "[redacted vault listed]"]
    tokens, with_spans = R._HASH_TOKENS, 0
    for _ in range(400):
        text = "".join(
            rng.choice(pieces) if rng.random() < 0.08 else rng.choice(alphabet)
            for _ in range(rng.randint(0, 120))
        )
        new = hp.spans(text)
        R._HASH_TOKENS, R._HASH_ALNUM = plain, plain_alnum
        try:
            old = hp.spans(text)
        finally:
            R._HASH_TOKENS, R._HASH_ALNUM = tokens, alnum
        assert new == old, text
        with_spans += bool(new)
    assert with_spans > 100  # the texts do reach listed values


def test_a_context_only_value_seen_uncued_is_still_taken_when_cued(_config, monkeypatch):
    # The cue decides per occurrence; the miss cache must not remember an uncued sighting as a miss.
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    assert R.redact(f"the {WORDY} were calm") == f"the {WORDY} were calm"
    assert WORDY not in _hash_pass()._misses
    out = R.redact(f"password: {WORDY}")
    assert WORDY not in out and GONE in out


# Flow 673a7bda (CHECK palace-secret-drawers, 2026-12-29 04:40): the hash pass ran once, before the later passes. A
# long value after the cue pushed it out of the cue window, so a context-only word after that value stayed; a later
# pass then shortened the value to a placeholder, the cue came within reach of the word, and a SECOND redact() took
# it. Built at run time: no credential-shaped literal in the file.
_LONG_VALUES = [
    "".join("%02x" % ((i * 37 + 11) % 256) for i in range(32)),  # 64 hex characters
    "Kq7" + "".join("abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"[(i * 13) % 56] for i in range(57)),
]


@pytest.mark.parametrize("value", _LONG_VALUES)
@pytest.mark.parametrize("text", ["password: {v} {w}", "password={v} {w}"])  # a quoted JSON value is taken whole
def test_a_context_only_word_after_a_long_cued_value_goes_on_the_first_call(_config, monkeypatch, text, value):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    t = text.format(v=value, w=WORDY)
    once = R.redact(t)
    assert value not in once, once  # a later pass takes the value: the shape this case needs
    assert WORDY not in once and GONE in once, once
    assert R.redact(once) == once  # the docstring's promise: a second call changes nothing


def test_control_the_word_alone_after_a_short_value_is_already_taken(_config, monkeypatch):
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    once = R.redact(f"password: {WORDY}")
    assert WORDY not in once and R.redact(once) == once


_CHAIN = ("sunshine", "butterfly", "elephant", "rainbow", "mountain")


def _build_words(_config, monkeypatch, words):
    _build_with(
        _config,
        monkeypatch,
        _items() + [{"name": f"w{i}", "login": {"password": w}} for i, w in enumerate(words)],
        words=frozenset(words),
    )


def test_a_chain_of_context_only_words_past_the_round_cap_goes_on_the_first_call(_config, monkeypatch):
    """money r1 on #854: each hash pass exposes only the next word of a chain, and the passes are capped
    (1 + _LATE_ROUNDS). Five words outlasted the cap and the last stayed in clear for a second call to take. At the
    cap the hash pass fails closed, as the assignments' wide pass does."""
    _build_words(_config, monkeypatch, _CHAIN)
    t = "password: " + _LONG_VALUES[0] + " " + " ".join(w + "-password" for w in _CHAIN[:4]) + " " + _CHAIN[4]
    once = R.redact(t)
    for w in _CHAIN:
        assert w not in once, (w, once)
    assert R.redact(once) == once


def test_a_chain_longer_than_one_more_pass_goes_too(_config, monkeypatch):
    """Nine words: one more uncued hash pass at the cap takes one more word, not the rest. The cap pass is cued."""
    words = _CHAIN + ("harbor", "lantern", "meadow", "pebble")
    _build_words(_config, monkeypatch, words)
    t = "password: " + _LONG_VALUES[0] + " " + " ".join(w + "-password" for w in words[:-1]) + " " + words[-1]
    once = R.redact(t)
    for w in words:
        assert w not in once, (w, once)
    assert R.redact(once) == once


def test_a_chain_that_settles_in_the_rounds_leaves_an_uncued_word(_config, monkeypatch):
    """The rounds themselves take a short chain: a listed word with no cue before it stays. With one late round
    the chain outlasts the passes, and a cap pass that takes every listed word takes that one too."""
    _build_words(_config, monkeypatch, _CHAIN)
    t = (
        "mountain was the codename. password: "
        + _LONG_VALUES[0]
        + " sunshine-password butterfly-password rainbow"
    )
    once = R.redact(t)
    for w in ("sunshine", "butterfly", "rainbow"):
        assert w not in once, (w, once)
    assert once.startswith("mountain was the codename."), once
    assert R.redact(once) == once


def test_text_with_nothing_for_a_later_pass_takes_one_hash_pass(_config, monkeypatch):
    """The rerun in the late rounds (Flow 673a7bda) is only for a text that changed since the hash pass read it: an
    ordinary text costs one hash pass, as before, and skip_vault_hash none."""
    _build_with(_config, monkeypatch, _items() + [{"name": "w", "login": {"password": WORDY}}])
    calls = []
    real = R._HashPass.spans
    monkeypatch.setattr(R._HashPass, "spans", lambda self, *a, **k: (calls.append(1), real(self, *a, **k))[1])
    t = f"the {WORDY} were calm and nothing here is a secret"
    assert R.redact(t) == t and len(calls) == 1
    calls.clear()
    assert R.redact(f"password: {_LONG_VALUES[0]} {WORDY}", skip_vault_hash=True) and calls == []


def test_a_new_key_loads_a_pass_with_no_cached_misses(_config):
    _write(_config, values=(SHORT,))
    assert PLAIN in R.redact(f"the password is {PLAIN}")
    assert PLAIN in _hash_pass()._misses
    # A key rotation rewrites both files in place; no manual cache reset.
    other = bytes(range(1, 33))
    kp, lp = _config / R.VAULT_HASH_KEY_FILE, _config / R.VAULT_HASHES_FILE
    kp.write_text(other.hex() + "\n")
    lp.write_text(
        R.VAULT_HASHES_HEADER
        + "\n"
        + "".join(R.vault_hash(other, v) + "\n" for v in (SHORT, PLAIN))
    )
    out = R.redact(f"the password is {PLAIN}")
    assert PLAIN not in out and GONE in out
    assert PLAIN not in _hash_pass()._misses


def test_the_miss_cache_bound_holds_across_threads(_config, monkeypatch):
    # Two threads that both see one free slot must not both add: the check, clear and add hold one lock.
    import threading
    import time

    _write(_config)
    hp = _hash_pass()
    monkeypatch.setattr(R, "_HASH_MISS_MAX", 2)
    both_checked = threading.Barrier(2, timeout=0.3)

    class _SlowSet(set):
        def __len__(self):
            n = super().__len__()
            try:
                both_checked.wait()  # unlocked, both threads get here with the same count
            except threading.BrokenBarrierError:
                pass  # locked, the second thread is still waiting on the lock: go on alone
            time.sleep(0.01)
            return n

    hp._misses = _SlowSet({"filler" + "aaaa"})
    threads = [threading.Thread(target=hp._tier, args=(f"token{i}" + "zzzz",)) for i in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert set.__len__(hp._misses) <= 2


# --- Row fe1e83a8 (2026-12-17): a short all-digit vault value took the microseconds of system timestamps ---------
# Fake values, built at run time: a 6-digit "PIN", and the ISO timestamps a write stamps (datetime.isoformat()).
D6 = "40" + "71" + "93"
D8 = "52" + "08" + "16" + "37"
D9 = "61" + "39" + "27" + "485"
STAMP = "2026-12-16T08:15:06." + D6
DIGEST = "ab" * 32  # a sha256 hex digest's shape


def test_a_timestamp_whose_fraction_is_a_listed_value_is_unchanged_in_metadata(_config):
    # The structural rule: listed STRONG (the list as it stood), the typed values still come through whole.
    _write(_config, values=(PLAIN, D6))
    meta = {"filed_at": STAMP, "last_modified": STAMP, "content_hash": DIGEST, "note": f"pin {D6}"}
    out = R.redact_metadatas([meta])[0]
    assert out["filed_at"] == STAMP and out["last_modified"] == STAMP, out
    assert out["content_hash"] == DIGEST
    assert out["note"] == f"pin {GONE}"  # control: the pass still runs on every other value
    for t in (STAMP, "2026-12-16 08:15:06." + D6 + "+05:30", "2026-12-16T08:15:06." + D6 + "Z"):
        assert R.redact_metadatas({"seen_at": t})["seen_at"] == t, t  # any key: the shape decides


def test_a_content_hash_digest_list_is_typed_and_only_under_its_key(_config):
    _write(_config, values=(DIGEST,))  # a listed 64-hex value, to see which values skip the pass
    joined = DIGEST + "," + "cd" * 32
    assert R.redact_metadatas({"content_hash": joined})["content_hash"] == joined
    assert GONE in R.redact_metadatas({"body": DIGEST})["body"]  # another key: not typed


@pytest.mark.parametrize(
    "key,value",
    [
        ("filed_at", STAMP + " extra"),  # anything more than the timestamp
        ("filed_at", "at " + STAMP),
        ("filed_at", "2026-13-40T08:15:06." + D6),  # no such date
        ("filed_at", "2026-12-16T25:15:06." + D6),  # no such hour
        ("filed_at", STAMP + "+24:00"),  # no such offset
        ("content_hash", DIGEST.upper()),  # not a lower-case digest
        ("content_hash", DIGEST[:-2] + " " + D6),  # not a digest list
        (
            "content_hash",
            DIGEST + " " + D6,
        ),  # a digest, then more: a prefix match is not the whole value
        ("content_hash", DIGEST + "," + D6),  # a list whose second item is no digest
    ],
)
def test_a_value_that_only_looks_typed_still_goes_through_the_pass(_config, key, value):
    _write(_config, values=(D6, DIGEST.upper()))
    assert GONE in R.redact_metadatas({key: value})[key], value


def test_a_short_digit_password_is_listed_context_only(_config, monkeypatch):
    _build_with(_config, monkeypatch, [{"name": "p", "login": {"password": D6}}], words=frozenset())
    assert len(_cue_lines(_config)) == 1
    assert R.redact(STAMP) == STAMP  # in a document's text too: an uncued digit run is left
    assert R.redact(f"logged {D6} rows") == f"logged {D6} rows"
    for cued in (f"password: {D6}", f"pin {D6}", f"PIN={D6}"):
        assert D6 not in R.redact(cued) and GONE in R.redact(cued), cued


def test_the_digit_floor_is_nine(_config, monkeypatch):
    items = [{"name": "a", "login": {"password": D8}}, {"name": "b", "login": {"password": D9}}]
    _build_with(_config, monkeypatch, items, words=frozenset())
    assert len(_cue_lines(_config)) == 1  # the 8-digit one
    assert R.redact(f"logged {D8} rows") == f"logged {D8} rows"
    assert D9 not in R.redact(f"logged {D9} rows")  # 9 digits: strong, everywhere


def test_non_ascii_digits_are_not_a_short_digit_run(_config, monkeypatch):
    arabic = "".join(chr(0x0660 + int(c)) for c in D6)  # the same number in Arabic-Indic digits
    _build_with(
        _config, monkeypatch, [{"name": "p", "login": {"password": arabic}}], words=frozenset()
    )
    assert _cue_lines(_config) == []
    assert arabic not in R.redact(f"logged {arabic} rows")


def _digits(run: str, zero: int) -> str:
    """``run`` (ASCII digits) written in another Unicode digit set, ``zero`` being that set's 0."""
    return "".join(chr(zero + int(c)) for c in run)


FULLWIDTH, ARABIC_INDIC = 0xFF10, 0x0660


NON_ASCII_STAMPS = {
    # a fullwidth-digit fraction: \d took it, so the value was typed and skipped the pass
    "fullwidth-fraction": "2026-12-16T08:15:06." + _digits(D6, FULLWIDTH),
    # an Arabic-Indic year (int() reads it as 2026)
    "arabic-indic-year": _digits("2026", ARABIC_INDIC) + "-12-16T08:15:06." + D6,
    # an Arabic-Indic fraction
    "arabic-indic-fraction": "2026-12-16T08:15:06." + _digits(D6, ARABIC_INDIC),
}


@pytest.mark.parametrize("stamp", list(NON_ASCII_STAMPS.values()), ids=list(NON_ASCII_STAMPS))
def test_a_timestamp_with_non_ascii_digits_is_not_typed_and_goes_through_the_pass(
    _config, monkeypatch, stamp
):
    # The typed shape is ASCII only: a timestamp the system writes has ASCII digits, so a value in any other digit
    # set is one someone wrote, and the vault-hash pass runs on it like on any other value.
    _write(_config, values=(PLAIN, D6))
    assert not R._is_timestamp(stamp)
    seen = []
    spans = R._HashPass.spans

    def spy(self, text, *a):
        seen.append(text)
        return spans(self, text, *a)

    monkeypatch.setattr(R._HashPass, "spans", spy)
    R.redact_metadatas({"filed_at": stamp})
    assert stamp in seen, "the vault-hash pass did not run on the value"


def test_a_listed_value_in_a_timestamp_with_an_arabic_indic_year_is_redacted(_config):
    _write(_config, values=(PLAIN, D6))
    out = R.redact_metadatas({"filed_at": NON_ASCII_STAMPS["arabic-indic-year"]})["filed_at"]
    assert D6 not in out and GONE in out, out
    # Not covered here, and not by this change: a listed run of non-ASCII digits glued to the "." before it is no
    # token of any cut (the ASCII-only third cut cannot separate it), in a timestamp or in any other text. That gap
    # predates the typed values and is tracked separately.


def test_a_short_digit_fixed_value_stays_strong_but_never_takes_a_typed_timestamp(
    _config, monkeypatch
):
    # A 6-digit identity number is FIXED: never demoted, taken everywhere in text; a typed metadata value is still
    # out of the pass's reach.
    _build_with(
        _config, monkeypatch, [{"name": "i", "identity": {"licenseNumber": D6}}], words=frozenset()
    )
    assert _cue_lines(_config) == []
    assert D6 not in R.redact(f"logged {D6} rows")
    assert R.redact_metadatas({"filed_at": STAMP})["filed_at"] == STAMP


# A metadata key that names a credential cues its value (review of 6a33ecd): a short-digit value is listed context-only,
# and a metadata value is redacted without its key, so before this "password": <the value> was kept. The key is now
# the cue, at the top level and below it (the nearest credential-named key up the tree).
CUED_METADATA = {
    "password": lambda v: {"password": v},
    "pin": lambda v: {"pin": v},
    "secret": lambda v: {"secret": v},
    "token": lambda v: {"token": v},
    "camel-case": lambda v: {"dbPassword": v},
    "nested-dict": lambda v: {"account": {"password": v}},
    "nested-list": lambda v: {"pin_codes": [v, "x"]},
    "nearest-cue-up-the-tree": lambda v: {"secret": {"history": {"rows": [v]}}},
    # a key longer than the vault-hash pass's look-back for its cue (review of e5911d9)
    "long-key": lambda v: {"password_" + "x" * 50: v},
    "long-camel-case-key": lambda v: {"dbPasswordFor" + "x" * 50: v},
    "long-nested-key": lambda v: {"account": {"pin_" + "y" * 60: [v]}},
    # the whole value is credential context: no cue window, and not only the first token (review of e7c0569)
    "leading-whitespace": lambda v: {"password": " " * 50 + v},
    "leading-whitespace-in-a-list": lambda v: {"password": [" " * 50 + v]},
    "leading-whitespace-in-a-tuple": lambda v: {"secret": {"a": (" " * 50 + v,)}},
    "not-the-first-token": lambda v: {"password": "old one " + v},
    "long-prose": lambda v: {
        "password": "the old garage code we used for years and years was " + v
    },
}


def _free_short_digits(_config, monkeypatch):
    _build_with(
        _config,
        monkeypatch,
        [{"name": "p", "login": {"password": D6}}, {"name": "q", "login": {"password": PLAIN}}],
        words=frozenset(),
    )
    assert len(_cue_lines(_config)) == 1  # D6 context-only, PLAIN strong


@pytest.mark.parametrize("shape", list(CUED_METADATA.values()), ids=list(CUED_METADATA))
def test_a_short_digit_value_under_a_credential_key_in_metadata_is_redacted(
    _config, monkeypatch, shape
):
    _free_short_digits(_config, monkeypatch)
    out = R.redact_metadatas(shape(D6))
    assert D6 not in json.dumps(out) and GONE in json.dumps(out), out


PLAIN_METADATA = {
    "note": lambda v: {"note": v},
    "count": lambda v: {"count": v},
    "rows": lambda v: {"rows": v},
    "nested": lambda v: {"stats": {"rows": [v]}},
}


@pytest.mark.parametrize("shape", list(PLAIN_METADATA.values()), ids=list(PLAIN_METADATA))
def test_the_same_digits_under_a_key_that_names_no_credential_are_kept(_config, monkeypatch, shape):
    _free_short_digits(_config, monkeypatch)
    assert R.redact_metadatas(shape(D6)) == shape(D6)


def test_a_dictionary_word_password_under_a_credential_key_is_redacted(_config, monkeypatch):
    # A dictionary-word password is context-only too: under a credential-named key it is taken anywhere in the value;
    # under a plain key, as in prose, it is kept.
    _build_with(_config, monkeypatch, [{"name": "w", "login": {"password": WORDY}}])
    assert len(_cue_lines(_config)) == 1
    out = R.redact_metadatas({"password": "it was " + WORDY + " then"})
    assert WORDY not in json.dumps(out) and GONE in json.dumps(out), out
    assert R.redact_metadatas({"note": "it was " + WORDY + " then"}) == {
        "note": "it was " + WORDY + " then"
    }


def test_a_timestamp_under_an_identity_key_is_typed(_config):
    # The typed check runs before the identity branch, so a timestamp under "id" keeps its fraction like under any key.
    _write(_config, values=(PLAIN, D6))
    for key in ("id", "ids", "drawer_id"):
        assert R.redact_metadatas({key: STAMP}) == {key: STAMP}, key
    assert (
        D6 not in R.redact_metadatas({"id": "x " + STAMP})["id"]
    )  # control: not typed, the pass runs


# ---- Oracle round 1 on #728 (head 41e097aa): the forms main redacted and the head kept -----------------------------
# Synthetic values only; the listed value is a made-up 6-digit password built through _vault_items.
CRED_KEYS = [
    "passcode",
    "pinCode",
    "pin_code",
    "pin-code",
    "PINCODE",
    "otp",
    "cvv",
    "cvv2",
    "pins",
    "passwords",
    "mypin",
    "myPassword",
    "userPasscode",
    "totp",
    "authorization",  # CodeRabbit 5072951349
    "Authorization",
    "proxy_authorization",
    "bearer",
    "bearerValue",
]


@pytest.mark.parametrize("key", CRED_KEYS)
def test_a_short_digit_value_under_more_credential_key_names_is_redacted(_config, monkeypatch, key):
    _build_with(_config, monkeypatch, [{"name": "p", "login": {"password": D6}}], words=frozenset())
    out = R.redact_metadatas([{key: D6}])[0][key]
    assert D6 not in out and GONE in out, (key, out)


@pytest.mark.parametrize(
    "key",
    [
        "code",
        "login",
        "pinned",
        "spinning",
        "compass",
        "pincher",
        "otpx",
        "authorized_by",
        "forbearer",
    ],
)
def test_the_same_digits_under_names_that_are_no_credential_stay(_config, monkeypatch, key):
    _build_with(_config, monkeypatch, [{"name": "p", "login": {"password": D6}}], words=frozenset())
    assert R.redact_metadatas([{key: D6}])[0][key] == D6, key


CUED_FORMS = [
    "sshpass -p {v} ssh ops@host.example",
    "curl -u admin:{v} https://host.example/api",
    "curl --user admin:{v} https://host.example/api",
    "echo {v} | sudo -S systemctl restart x",
    "echo '{v}' | sudo -S -k true",
    # CodeRabbit 5070703596: an option's own argument stood between sudo and -S
    "echo {v} | sudo -u root -S true",
    "echo {v} | sudo -u root -g wheel --stdin true",
    "echo {v} | sudo -nu root -S true",
    "echo {v} | sudo --user root -S true",
    "echo {v} | sudo --user=root -S true",
    "echo {v} | sudo -p '' -S true",
    'echo {v} | sudo -p "sudo password: " -S true',
    'echo {v} | sudo -p \\"sudo password: \\" -S true',  # the same in a raw JSONL line
    # CodeRabbit 5070703600: labels that cue a metadata key and not a line of text
    "otp: {v}",
    "totp: {v}",
    "TOTP={v}",
    "passwords: {v}",
    "passcode: {v}",
    "userOtp: {v}",
    "backup_otp = {v}",
    "the otp is {v}",
    "login admin / {v}",
    "the pin was: {v}",
    "the pin is: {v}",
    "the password for the router is {v}",
    "the password for my home wifi router was {v}",
    "password -> {v}",
    "password => {v}",
    "password - {v}",
    "| password | {v} |",
    "password({v})",
    "unlock code {v}",
    "the door code is {v}",
]


@pytest.mark.parametrize("form", CUED_FORMS)
def test_a_short_digit_password_after_a_command_or_prose_cue_is_redacted(
    _config, monkeypatch, form
):
    _build_with(_config, monkeypatch, [{"name": "p", "login": {"password": D6}}], words=frozenset())
    out = R.redact(form.format(v=D6))
    assert D6 not in out and GONE in out, (form, out)


@pytest.mark.parametrize(
    "text",
    [
        "{v} rows were loaded",
        "build -p {v} of the batch",  # -p without sshpass
        "ls -u {v}",
        "echo {v} | wc -l",
        "echo {v} | sudo true",  # sudo without -S
        "echo {v} | sudo -u root true",
        "echo {v} | sudo -u root true -S",  # the command's own -S
        "echo {v} | sudo -u root; sort -S 1",
        "otpx: {v}",
        "tokens: {v}",  # a count, in every usage log
        "the password for the router is set",  # no value
        "code {v} was shipped",
        "order {v} - shipped",
        "| id | {v} |",
        "total({v})",
    ],
)
def test_the_same_digits_without_a_credential_cue_stay(_config, monkeypatch, text):
    _build_with(_config, monkeypatch, [{"name": "p", "login": {"password": D6}}], words=frozenset())
    assert R.redact(text.format(v=D6)) == text.format(v=D6), text


def test_a_typed_value_still_goes_through_every_other_pass(_config):
    """Oracle round 1 on #728 (mutant `clean = v`): a typed value skips the vault-hash pass and nothing else, so a
    configured pattern still redacts it. Synthetic pattern: the made-up fraction D6 and the made-up digest."""
    _write(_config, values=(PLAIN,))
    (_config / "config.json").write_text(
        json.dumps({"secret_vault_hashes": True, "secret_patterns": [D6 + r"\b", "abab" * 4]})
    )
    R._cache["key"] = None
    out = R.redact_metadatas([{"filed_at": STAMP, "content_hash": DIGEST}])[0]
    assert D6 not in out["filed_at"] and out["filed_at"] != STAMP, out
    assert out["content_hash"] != DIGEST and "abab" * 4 not in out["content_hash"], out


def test_the_content_hash_exemption_is_by_key_and_is_stated(_config):
    """Oracle round 1 on #728, item 3: a listed 64-hex value under `content_hash` is kept (a system-written digest
    field), under any other key it is redacted. The exemption is by key and by shape together, and the fork-change
    entry says so."""
    _write(_config, values=(DIGEST,))
    assert R.redact_metadatas({"content_hash": DIGEST})["content_hash"] == DIGEST
    for key in ("api_key", "note", "hash_of_it"):
        assert GONE in R.redact_metadatas({key: DIGEST})[key], key
    entry = (
        pathlib.Path(__file__).parent.parent
        / "docs"
        / "fork-changes"
        / "2026-12-17-vault-hash-short-digits-typed-metadata.yaml"
    ).read_text()
    assert "content_hash" in entry and "by key" in entry


# ---- CodeRabbit on #728 (head 41e097aa): a long metadata key, and a timestamp under content_hash -------------------
# The cue pattern was searched over the whole key: quadratic for a key of many segments or humps (3.6 s at 8,000
# characters), cubic when they are cue words themselves (1.4 s at 1,000), with vault-hash matching off as well.
LONG_KEYS = {
    "segments": (lambda n: "a_" * n, 250),
    "camel-humps": (lambda n: "a" + "Key" * n + "!", 250),
    "cue-words-that-do-not-end-the-key": (lambda n: "key_" * n + "!", 30),
}


@pytest.mark.parametrize("make,n", list(LONG_KEYS.values()), ids=list(LONG_KEYS))
def test_a_long_metadata_key_is_judged_in_linear_time(make, n, scales_linearly):
    scales_linearly(make, lambda key: R.redact_metadatas({key: "x"}), n=n)


FAR = (
    "_" + "x" * 60
)  # further from the end of the key than the vault-hash pass looks back for a cue


@pytest.mark.parametrize(
    "key",
    [
        w + FAR
        for w in ("api_key", "apikey", "private-key", "key", "creds", "credentials", "auth", "ssid")
    ]
    + [w + FAR for w in ("wifi", "wiFi", "WLAN", "network", "db.password", "my_token")]
    + [w + "For" + "x" * 60 for w in ("dbApiKey", "myURLToken", "homeWifi", "userAuth", "dbCreds")]
    + ["the door code is", "home wifi", "ssid is", "userPASSCODE" + FAR],
)
def test_a_cue_anywhere_in_a_long_metadata_key_still_cues_its_value(_config, monkeypatch, key):
    _free_short_digits(_config, monkeypatch)
    out = R.redact_metadatas({key: D6})[key]
    assert D6 not in out and GONE in out, (key, out)


def test_every_key_the_cue_pattern_names_is_a_credential_key():
    # The linear rule may name more keys than the document cue pattern, never fewer: every way of joining these
    # pieces that the whole-key search finds, _credential_key finds too.
    pieces = [
        "db",
        "x1",
        "password",
        "Token",
        "KEY",
        "wiFi",
        "URLPin",
        "api",
        "Api",
        "Key",
        "code",
        "is",
        "monkey",
    ]
    joins = ["", "_", "-", ".", " ", "__", "/"]
    keys = [
        a + i + b + j + c
        for a in pieces
        for i in joins
        for b in pieces
        for j in joins
        for c in pieces
    ]
    named = [k for k in keys if R._HASH_CRED_CUE.search(k + ": ")]
    assert len(named) > 10_000  # control: the corpus holds keys the pattern names
    assert [k for k in named if not R._credential_key(k)] == []


def test_a_timestamp_under_content_hash_is_typed(_config):
    # 5063510671: under content_hash only a digest list was typed, so a timestamp there lost its fraction.
    _write(_config, values=(PLAIN, D6))
    assert R.redact_metadatas({"content_hash": STAMP}) == {"content_hash": STAMP}
    assert D6 not in R.redact_metadatas({"content_hash": STAMP + " x"})["content_hash"]  # not typed


@pytest.mark.parametrize("key", ["password", "pin", "dbPassword", "api_key", "otp"])
def test_a_credential_key_is_judged_before_the_typed_value_rule(_config, key):
    # The typed exemption is for values the system stamps; what stands under a credential key is a credential.
    _write(_config, values=(PLAIN, D6))
    out = R.redact_metadatas({key: STAMP})[key]
    assert D6 not in out and GONE in out, (key, out)
    # control: the same value under a key that names no credential is typed
    assert R.redact_metadatas({"filed_at": STAMP}) == {"filed_at": STAMP}


def test_a_credential_name_inside_nested_metadata_cues_its_value(_config, monkeypatch):
    _free_short_digits(_config, monkeypatch)
    for key in ("authorization", "bearer"):
        out = R.redact_metadatas({"headers": [{key: D6}], "n": D6})
        assert GONE in out["headers"][0][key] and out["n"] == D6, out


def test_a_time_under_a_key_that_only_starts_like_a_credential_is_still_typed(_config):
    _write(_config, values=(PLAIN, D6))
    for key in ("authorized_at", "authored_at"):
        assert R.redact_metadatas({key: STAMP}) == {key: STAMP}


@pytest.mark.parametrize(
    "option", [" -u root", " -p 'a b'", ' -p "a b"', " -n", " -u", " --user x", ' -p "']
)
def test_a_long_run_of_sudo_options_is_read_in_linear_time(option, scales_linearly):
    scales_linearly(lambda n: "' | sudo" + option * n + " true", R._HASH_CRED_AFTER.match, n=250)


# ---- CodeRabbit's review body of 41e097aa on #728: a row stored before the value was demoted -----------------------
class _Rows:
    def __init__(self, **rows):
        self.rows = rows

    def get(self, ids, include=None):
        held = [i for i in ids if i in self.rows]
        return {"ids": held, "metadatas": [self.rows[i] for i in held]}


OLD_PATH = f"/chats/{D6}/notes-{D6}.jsonl"


def _stored_before(_config, monkeypatch, keyed):
    """The row of OLD_PATH as the strong list stored it, with the list then rebuilt context-only."""
    from mempalace.ids import source_key

    _write(_config, values=(PLAIN, D6))
    row = R.redact_metadatas({"source_file": OLD_PATH, "chunk_index": 0})
    assert row["source_file"].count(GONE) == 2 and D6 not in row["source_file"]
    _free_short_digits(_config, monkeypatch)
    assert (
        R.stored_identity("source_file", OLD_PATH) == OLD_PATH
    )  # the same path is stored whole now
    return {**row, "source_key": source_key(OLD_PATH)} if keyed else row


@pytest.mark.parametrize("keyed", [True, False])
def test_a_file_stored_before_its_value_was_demoted_is_mined_again(_config, monkeypatch, keyed):
    from mempalace.collision_scan import assert_no_collisions

    row = _stored_before(_config, monkeypatch, keyed)
    assert_no_collisions([("d1", {"source_file": OLD_PATH, "chunk_index": 0})], _Rows(d1=row))


@pytest.mark.parametrize("keyed", [True, False])
@pytest.mark.parametrize(
    "meta",
    [
        {"source_file": f"/chats/{D6}/other-{D6}.jsonl", "chunk_index": 0},
        {"source_file": f"/chats/{D6}/notes-{D6}.jsonl.bak", "chunk_index": 0},
        {"source_file": "/chats//notes-.jsonl", "chunk_index": 0},  # nothing where a value stood
        {"source_file": OLD_PATH, "chunk_index": 1},
    ],
    ids=["another name", "another ending", "no value", "another chunk"],
)
def test_another_file_or_chunk_is_still_a_collision(_config, monkeypatch, keyed, meta):
    from mempalace.collision_scan import CollisionError, assert_no_collisions

    row = _stored_before(_config, monkeypatch, keyed)
    with pytest.raises(CollisionError):
        assert_no_collisions([("d1", meta)], _Rows(d1=row))


def test_a_row_with_another_files_key_is_still_a_collision(_config, monkeypatch):
    from mempalace.collision_scan import CollisionError, assert_no_collisions

    row = {**_stored_before(_config, monkeypatch, False), "source_key": "0" * 64}
    with pytest.raises(CollisionError):
        assert_no_collisions([("d1", {"source_file": OLD_PATH, "chunk_index": 0})], _Rows(d1=row))


@pytest.mark.parametrize(
    "value, stored, fits",
    [
        ("/a/x.md", f"/a/{GONE}.md", True),
        ("/a/xy", f"/a/{GONE}{GONE}", True),
        ("/a/x-b-y", f"/a/{GONE}-b-{GONE}", True),
        ("/a/x", f"/a/{GONE}{GONE}", False),  # one character for two placeholders
        ("/a/-b-y", f"/a/{GONE}-b-{GONE}", False),
        ("/a/x-b-", f"/a/{GONE}-b-{GONE}", False),
        ("/a/x-c-y", f"/a/{GONE}-b-{GONE}", False),
        ("/z/x.md", f"/a/{GONE}.md", False),
        ("/a/x.txt", f"/a/{GONE}.md", False),
        ("/a/x.md", "/a/x.md", False),  # no placeholder: the plain comparison's case
    ],
)
def test_a_value_fits_a_stored_form_around_its_placeholders(value, stored, fits):
    assert R.fits_stored_form(value, stored) is fits
