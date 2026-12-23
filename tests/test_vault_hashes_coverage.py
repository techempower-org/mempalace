"""What the vault hash list covers beyond logins, hidden fields, cards and identities (Flow 868b38ff).

realmwatch's confirmed leaks held values the list missed: rotated passwords kept in ``passwordHistory``, text
fields named like ``api_key`` and ``security_code``, and tokens written into secure notes. Each test below fails
without its part of ``vault_hashes.secret_fields``. Every value is built at run time, so this file holds no
credential-shaped literal.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets

import pytest

from mempalace import redact as R
from mempalace import vault_hashes as VH

GONE = "[redacted vault listed]"
OLD_PW = "cobalt" + "lantern" + "29"  # a rotated password: no shape rule takes it
TEXT_SECRET = "ferry" + "quartz" + "1188"
NOTE_VALUE = "willow" + "signal" + "4417"
HEX_TOKEN = hashlib.sha256(b"vault-hashes coverage hex").hexdigest()  # 64 hex characters
B64_TOKEN = (
    base64.urlsafe_b64encode(hashlib.sha256(b"vault-hashes coverage b64").digest())
    .decode()
    .rstrip("=")
)
PREFIXED = (
    "tok" + "_" + hashlib.sha1(b"vault-hashes coverage prefixed").hexdigest()[:30].upper() + "x9q"
)


# The system dictionaries differ by host (CI has none): the slug rule reads this fixed set instead.
WORDS = frozenset(
    {
        "docs",
        "release",
        "service",
        "prod",
        "final",
        "version",
        "notes",
        "nightly",
        "compute",
        "harbor",
    }
)


@pytest.fixture(autouse=True)
def _words(monkeypatch):
    monkeypatch.setattr(VH, "dictionary_words", lambda *a, **k: WORDS)


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir(mode=0o700)
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    R._cache["key"] = None
    yield cfg
    R._cache["key"] = None


def _build(cfg, monkeypatch, items):
    (cfg / "config.json").write_text(json.dumps({"secret_vault_hashes": True}))
    monkeypatch.setattr(VH, "_vault_items", lambda: items)
    assert VH.build() == 0
    R._cache["key"] = None


def _kinds(items):
    return {v: k for v, k in VH.secret_fields(items)}


# ---- passwordHistory ----


def test_a_rotated_password_in_the_history_is_listed():
    items = [
        {
            "name": "a",
            "login": {"password": "current" + "Value" + "77"},
            "passwordHistory": [{"lastUsedDate": "2026-09-26T04:15:00Z", "password": OLD_PW}],
        }
    ]
    assert _kinds(items).get(OLD_PW) == VH.FREE


def test_a_malformed_history_is_skipped_not_fatal():
    items = [
        {"name": "a", "passwordHistory": "x"},
        {"name": "b", "passwordHistory": [None, 3, {"password": 5}]},
    ]
    assert VH.secret_fields(items) == []


# ---- text fields under a secret label ----


@pytest.mark.parametrize(
    "label",
    [
        "api_key",
        "API Key",
        "security_code",
        "Security Code",
        "Recovery codes",
        "backup code",
        "Seed phrase",
        "CVV",
        "client secret",
        "token",
        "Password",
        "license key",
    ],
)
def test_a_text_field_under_a_secret_label_is_listed(label):
    items = [{"name": "a", "fields": [{"name": label, "type": 0, "value": TEXT_SECRET}]}]
    assert TEXT_SECRET in VH.secret_values(items)


@pytest.mark.parametrize(
    "label",
    [
        "note",
        "username",
        "Email",
        "URL",
        "Account",
        "region",
        "codes of conduct",
        "Security",
        None,
        7,
        # a label that mentions a secret without naming one (xreview #680 r1)
        "Security code documentation",
        "Recovery codes help URL",
        "License key format example",
        "token help",
    ],
)
def test_a_text_field_under_another_label_stays_out(label):
    items = [{"name": "a", "fields": [{"name": label, "type": 0, "value": TEXT_SECRET}]}]
    assert VH.secret_values(items) == []


def test_a_boolean_or_linked_field_is_never_listed_by_its_label():
    items = [
        {
            "name": "a",
            "fields": [{"name": "api_key", "type": t, "value": TEXT_SECRET} for t in (2, 3)],
        }
    ]
    assert VH.secret_values(items) == []


# ---- notes ----


@pytest.mark.parametrize(
    "line",
    [
        "API key: {v}",
        "- Security code = {v}",
        "Recovery phrase: `{v}`",
        "  * token:{v}",
        'client_secret: "{v}"',
    ],
)
def test_a_labelled_note_line_is_listed(line):
    items = [
        {"name": "n", "type": 2, "notes": "account notes\n" + line.format(v=NOTE_VALUE) + "\nmore"}
    ]
    assert _kinds(items).get(NOTE_VALUE) == VH.FREE


def test_an_unlabelled_note_line_is_not_listed():
    items = [{"name": "n", "type": 2, "notes": f"Account: {NOTE_VALUE}\nSupport: call them"}]
    assert NOTE_VALUE not in VH.secret_values(items)


def test_a_note_line_that_only_mentions_a_secret_is_not_listed():
    notes = f"Security code documentation: {NOTE_VALUE}\nRecovery codes help URL: {NOTE_VALUE}x"
    assert VH.secret_fields([{"name": "n", "type": 2, "notes": notes}]) == []


QUOTED = "aB7" + "cD8" + "eF9"


def test_a_quoted_value_is_listed_bare_and_as_written():
    vals = VH.secret_values([{"name": "n", "notes": f'Password: "{QUOTED}"'}])
    assert QUOTED in vals and f'"{QUOTED}"' in vals


def test_an_unpaired_quote_is_kept_and_its_body_listed_too():
    # The secret really ends in a quote. The value as written stays listed; the redactor cuts at quotes, so the
    # body is what it meets in a transcript, and that is listed as well.
    vals = VH.secret_values([{"name": "n", "notes": f"Password: {QUOTED}'"}])
    assert f"{QUOTED}'" in vals and QUOTED in vals


@pytest.mark.parametrize(
    "text",
    [
        'password="{v}" set',
        "the old password: {v}' (rotated)",
        # no credential cue: only the hash list can take these (xreview #680 r2)
        'previous value was "{v}" yesterday',
        "previous value was {v}' yesterday",
    ],
)
def test_quote_bearing_note_values_reach_the_redactor(_config, monkeypatch, text):
    _build(
        _config, monkeypatch, [{"name": "n", "notes": f'Password: "{QUOTED}"\npin: {QUOTED}x\''}]
    )
    for v in (QUOTED, QUOTED + "x"):
        out = R.redact(text.format(v=v))
        assert v not in out and GONE in out


def test_cue_free_text_keeps_the_value_without_the_list(_config):
    # The control for the cue-free cases above: no other rule takes the value, so the list is what redacts it.
    (_config / "config.json").write_text("{}")
    assert QUOTED in R.redact(f'previous value was "{QUOTED}" yesterday')


def test_without_a_dictionary_no_note_token_is_listed(monkeypatch):
    # A host with no system word list cannot tell a slug or relative path from a token: it lists none, and labelled
    # note lines still go (xreview #680 r2).
    monkeypatch.setattr(VH, "dictionary_words", lambda *a, **k: frozenset())
    notes = f"docs/release/v1a2b3c4d5e6f7\n{HEX_TOKEN}\napi key: {NOTE_VALUE}"
    kinds = _kinds([{"name": "n", "notes": notes}])
    assert [v for v, k in kinds.items() if k == VH.FIXED] == []
    assert kinds.get(NOTE_VALUE) == VH.FREE


@pytest.mark.parametrize("token", [HEX_TOKEN, B64_TOKEN, PREFIXED])
@pytest.mark.parametrize(
    "template", ["{t}", "key below\n{t}\n", "use {t}.", "export X={t}", "(see {t})"]
)
def test_a_token_in_a_note_is_listed_fixed(token, template):
    items = [{"name": "n", "type": 2, "notes": template.format(t=token)}]
    assert _kinds(items).get(token) == VH.FIXED


def test_a_dotted_token_ending_a_sentence_is_listed_whole():
    # A JWT-shaped token: the redactor meets it whole (its first cut, less the trailing "."), so the list holds it whole.
    dotted = ".".join(p[:24] for p in (B64_TOKEN, HEX_TOKEN, PREFIXED))
    items = [{"name": "n", "type": 2, "notes": f"the session token is {dotted}."}]
    assert _kinds(items).get(dotted) == VH.FIXED


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com/a1b2c3d4e5/f6g7h8i9j0",
        "/home/user/projects/2024/archive1/final2",
        "release_notes_2024_final_version2",
        "2026-12-11T08:42:38-08:00 rotated",
        "someone.else2024@example.org",
        "Call the support line on weekdays, ask for the 2024 renewal form",
        "aaaa1111aaaa1111aaaa1111",
        "ABCDEFGHIJKLMNOPQRST1",
        # xreview #680 r1: relative paths, UUIDs, versions, slugs and hostnames
        "docs/release/v1a2b3c4d5e6f7",
        "550e8400-e29b-41d4-a716-446655440000",
        "1.113.2-nightly.20261211a9b8",
        "v2.0.1-rc7.build20261211x9",  # only the dotted rule takes this one
        "my-service-2024-prod-v3-eu1x",
        "ip-10-0-6-11.us-west-2.compute.internal",
        "harbor-7f3a-9c2e-41b8-final2",
    ],
)
def test_words_paths_urls_dates_and_low_entropy_runs_stay_out(text):
    items = [{"name": "n", "type": 2, "notes": text}]
    assert [v for v, k in VH.secret_fields(items) if k == VH.FIXED] == []


def test_a_one_class_random_token_is_left_to_a_labelled_line():
    # The documented gap: a random all-letter token is not token-shaped (no digit), so only a label lists it.
    alpha = "".join(c for c in B64_TOKEN if c.isalpha())[:28]
    assert [v for v, k in VH.secret_fields([{"name": "n", "notes": alpha}]) if k == VH.FIXED] == []
    assert alpha in VH.secret_values([{"name": "n", "notes": f"api key: {alpha}"}])


def test_a_dotted_token_reaches_the_redactor_whole(_config, monkeypatch):
    dotted = ".".join(p[:24] for p in (B64_TOKEN, HEX_TOKEN, PREFIXED))
    _build(_config, monkeypatch, [{"name": "n", "notes": f"session: see {dotted}."}])
    out = R.redact(f"it was {dotted}. Then")
    assert dotted not in out and GONE in out


def test_a_dictionary_word_in_the_history_goes_only_after_a_cue(_config, monkeypatch):
    word = "harbor"  # in WORDS, so the build lists it context-only
    _build(_config, monkeypatch, [{"name": "a", "passwordHistory": [{"password": word}]}])
    assert R.redact(f"the {word} was calm") == f"the {word} was calm"
    assert word not in R.redact(f"password: {word}")


def test_every_note_token_is_one_the_redactor_meets(_config, monkeypatch):
    notes = f"setup\nAPI key: {NOTE_VALUE}\nbackup {HEX_TOKEN}\nold: {B64_TOKEN}.\n"
    _build(_config, monkeypatch, [{"name": "n", "type": 2, "notes": notes}])
    for v in (NOTE_VALUE, HEX_TOKEN, B64_TOKEN):
        out = R.redact(f"a transcript line holding {v} in passing")
        assert v not in out and GONE in out


def test_history_and_labelled_text_fields_reach_the_redactor(_config, monkeypatch):
    items = [
        {
            "name": "a",
            "login": {"password": "current" + "Value" + "77"},
            "passwordHistory": [{"password": OLD_PW}],
            "fields": [{"name": "security_code", "type": 0, "value": TEXT_SECRET}],
        }
    ]
    _build(_config, monkeypatch, items)
    for v in (OLD_PW, TEXT_SECRET):
        assert v not in R.redact(f"mail from 2021: {v}")


def test_a_long_note_scans_in_linear_time(scales_linearly):
    # Growth from n to 8n in CPU time (8n is the old fixed note), not a 2 s wall clock (fbc43bb9's pattern)
    scales_linearly(
        lambda n: ("ab1:" * (8 * n)) + "\n" + ("x" * 60 + "=\n") * (4 * n // 5),
        lambda notes: VH.secret_fields([{"name": "n", "type": 2, "notes": notes}]),
        n=2_500,
    )


# 2026-12-13: public values in notes (an HP switch backup's port names, a signer's fingerprint, nkey public keys, age
# recipients) were listed, so every drawer that printed them was redacted, though nothing secret was printed. A note
# token is left out only when it is a public key encoding that checks, or when the item's owner declares it public
# in a "palace-public" text field; never by the words around it (xreview r1) or a syntax a person could choose (r2).
# Fakes built here; the two published examples are public by design.
NATS_DOCS_USER = (
    "UDXU4RCSJNZOIQHZNWXHXORDPRTGNJAHAHFRGZNEEJCPQTT2M7NLCNF4"  # NATS docs example user key
)
AGE_README_RCPT = (
    "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"  # age README example
)
PORT = "Ten-GigabitEthernet1/0/25"
FPR = hashlib.sha1(b"vault-hashes coverage fingerprint").hexdigest().upper()  # 40 hex


def _b32(raw):
    return base64.b32encode(raw).decode().rstrip("=")


def _nkey_public(role, key=None, corrupt=False):
    raw = bytes([role]) + (key or hashlib.sha256(b"nkey %d" % role).digest())
    crc = VH._crc16_xmodem(raw) ^ (1 if corrupt else 0)
    return _b32(raw + crc.to_bytes(2, "little"))


def _nkey_seed(role):
    # the real seed format: two prefix bytes (seed, role), 32 seed bytes, CRC16: 58 characters "S<role>..."
    raw = (
        bytes([(18 << 3) | (role >> 5), (role & 31) << 3])
        + hashlib.sha256(b"seed %d" % role).digest()
    )
    return _b32(raw + VH._crc16_xmodem(raw).to_bytes(2, "little"))


def _bech32(hrp, data5, upper=False):
    exp = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    mod = VH._bech32_polymod(exp + data5 + [0] * 6) ^ 1
    s = (
        hrp
        + "1"
        + "".join(VH._BECH32[d] for d in data5 + [(mod >> 5 * (5 - i)) & 31 for i in range(6)])
    )
    return s.upper() if upper else s


def _five_bit(data: bytes, pad_bits=0):
    bits = (int.from_bytes(data, "big") << 4) | pad_bits  # 256 bits padded on the RIGHT to 260
    return [(bits >> (5 * (51 - i))) & 31 for i in range(52)]


RCPT = _bech32("age", _five_bit(hashlib.sha256(b"rcpt").digest()))
RCPT_BAD_PADDING = _bech32(
    "age", _five_bit(hashlib.sha256(b"rcpt").digest(), pad_bits=1)
)  # checksum is valid
RCPT_BAD_CHECKSUM = RCPT[:-1] + ("q" if RCPT[-1] != "q" else "p")
AGE_SECRET = _bech32("age-secret-key-", _five_bit(hashlib.sha256(b"sk").digest()), upper=True)


def test_crc16_xmodem_known_answer():
    assert VH._crc16_xmodem(b"123456789") == 0x31C3


def test_published_public_keys_are_recognised():
    assert VH._public_value(NATS_DOCS_USER)
    assert VH._public_value(AGE_README_RCPT)


@pytest.mark.parametrize(
    "role", [13 << 3, 2 << 3, 14 << 3, 0, 20 << 3, 23 << 3], ids=list("NCOAUX")
)
def test_every_public_nkey_role_is_recognised_and_a_seed_of_it_is_not(role):
    pub = _nkey_public(role)
    assert len(pub) == 56 and VH._public_value(pub)
    seed = _nkey_seed(role)
    assert len(seed) == 58 and seed.startswith("S") and not VH._public_value(seed)
    assert not VH._public_value(_nkey_public(role, corrupt=True))


def test_an_age_recipient_must_be_canonical():
    assert VH._public_value(RCPT)
    assert not VH._public_value(RCPT_BAD_PADDING)  # checksum valid, padding bits not zero
    assert not VH._public_value(RCPT_BAD_CHECKSUM)
    assert AGE_SECRET.startswith("AGE-SECRET-KEY-1") and not VH._public_value(AGE_SECRET)


@pytest.mark.parametrize("value", [NATS_DOCS_USER, _nkey_public(20 << 3), RCPT, AGE_README_RCPT])
@pytest.mark.parametrize("template", ["{v}", "public key: {v}", "password: x\n{v}\n"])
def test_a_public_key_encoding_in_a_note_is_not_listed(value, template):
    assert VH.token_shaped(value, WORDS), value  # so the rule is what decides
    assert value not in _kinds([{"name": "n", "type": 2, "notes": template.format(v=value)}])


@pytest.mark.parametrize(
    "value",
    [PORT, FPR, _nkey_seed(20 << 3), RCPT_BAD_PADDING, HEX_TOKEN, B64_TOKEN],
    ids=["port-name", "hex-fingerprint", "nkey-seed", "age-noncanonical", "hex", "b64"],
)
@pytest.mark.parametrize("template", ["fingerprint: {v}", "interface {v}", "public key {v}", "{v}"])
def test_anything_else_in_a_note_is_listed_whatever_its_label(value, template):
    """r1: words around a token prove nothing; r2: a port name is a syntax a person could choose as a password."""
    assert VH.token_shaped(value, WORDS), value
    items = [{"name": "n", "type": 2, "notes": template.format(v=value)}]
    assert _kinds(items).get(value) == VH.FIXED


def _declared(values, ftype=0, name="palace-public"):
    return {"name": name, "type": ftype, "value": values}


def test_values_the_owner_declares_public_are_not_listed_from_the_notes():
    notes = f"interface {PORT}\nfingerprint {FPR}\nkey {HEX_TOKEN}\n"
    item = {"name": "n", "type": 2, "notes": notes, "fields": [_declared(f"{PORT}, {FPR}")]}
    kinds = _kinds([item])
    assert PORT not in kinds and FPR not in kinds
    assert kinds.get(HEX_TOKEN) == VH.FIXED  # an undeclared token in the same note is still listed


@pytest.mark.parametrize(
    "field",
    [
        _declared(FPR, ftype=1),
        _declared(FPR, name="public"),
        _declared(FPR, name="palace-public-x"),
        _declared(FPR, ftype=False),  # equal to 0 in Python, but not a field type (xreview r3)
        _declared(FPR, ftype=0.0),
    ],
    ids=["hidden-field", "other-name", "longer-name", "type-false", "type-float"],
)
def test_only_a_plain_text_field_named_palace_public_declares(field):
    item = {"name": "n", "type": 2, "notes": f"fingerprint {FPR}", "fields": [field]}
    assert _kinds([item]).get(FPR) == VH.FIXED


def test_a_declaration_covers_only_note_tokens_of_its_own_item():
    mine = {
        "name": "a",
        "type": 1,
        "login": {"password": FPR},
        "notes": f"fingerprint {FPR}",
        "fields": [_declared(FPR)],
    }
    other = {"name": "b", "type": 2, "notes": f"key {FPR}"}
    assert FPR in _kinds([mine])  # its password is still listed
    assert _kinds([other]).get(FPR) == VH.FIXED  # another item's note is not covered


def test_public_key_checks_scan_in_linear_time(scales_linearly):
    # Growth from n to 8n in CPU time (8n is the old 3000 lines), not a 5 s wall clock: it ran 5.66 s on a loaded
    # CI runner (3.10, mempalace PR 709) while main and the other versions were green (fbc43bb9's pattern)
    scales_linearly(
        lambda n: "\n".join(f"{NATS_DOCS_USER} {RCPT} {FPR} {PORT}" for _ in range(n)),
        lambda notes: VH.secret_fields(
            [{"name": "n", "type": 2, "notes": notes, "fields": [_declared(PORT)]}]
        ),
        n=375,
    )


# 2026-12-18: a hidden custom field holding a public value (a WiFi network's SSID kept next to its PSK) was listed, so
# every drawer that named the network was redacted. A palace-public declaration now also leaves out a HIDDEN field
# whose value equals a declared value; nothing else is demoted (a login password, its history, a TOTP seed, a card,
# an identity or a secret-labelled text field equal to a declared value is still listed). Fakes built at run time.
def _fake(prefix):
    return prefix + secrets.token_hex(6)


def _hidden(name, value):
    return {"name": name, "type": 1, "value": value}


def test_a_hidden_field_declared_public_is_not_listed():
    ssid = _fake("fake-net-")
    item = {"name": "n", "type": 1, "fields": [_hidden("WIFI_SSID", ssid), _declared(ssid)]}
    kinds = _kinds([item])
    assert ssid not in kinds


def test_a_hidden_field_declared_public_is_left_out_trimmed_too():
    ssid = _fake("fake-net-")
    item = {"name": "n", "type": 1, "fields": [_hidden("WIFI_SSID", f" {ssid} "), _declared(ssid)]}
    kinds = _kinds([item])
    assert ssid not in kinds and f" {ssid} " not in kinds


def test_an_undeclared_hidden_field_in_the_same_item_is_still_listed():
    ssid, psk = _fake("fake-net-"), _fake("Pk")
    item = {
        "name": "n",
        "type": 1,
        "fields": [_hidden("WIFI_SSID", ssid), _hidden("WIFI_PASS", psk), _declared(ssid)],
    }
    kinds = _kinds([item])
    assert ssid not in kinds and psk in kinds


@pytest.mark.parametrize(
    "where",
    ["login-password", "password-history", "totp", "secret-labelled-text"],
)
def test_a_declared_value_elsewhere_than_a_hidden_field_is_still_listed(where):
    value = _fake("Dv")
    item = {"name": "n", "type": 1, "fields": [_declared(value)]}
    if where == "login-password":
        item["login"] = {"password": value}
    elif where == "password-history":
        item["passwordHistory"] = [{"password": value}]
    elif where == "totp":
        item["login"] = {"totp": value}
    else:
        item["fields"].append({"name": "password", "type": 0, "value": value})
    assert value in _kinds([item])


def test_a_hidden_field_with_no_declaration_is_unchanged():
    ssid = _fake("fake-net-")
    assert ssid in _kinds([{"name": "n", "type": 1, "fields": [_hidden("WIFI_SSID", ssid)]}])


def test_a_declaration_in_another_item_does_not_cover_a_hidden_field():
    ssid = _fake("fake-net-")
    mine = {"name": "a", "type": 1, "fields": [_hidden("WIFI_SSID", ssid)]}
    other = {"name": "b", "type": 2, "fields": [_declared(ssid)]}
    assert ssid in _kinds([mine, other])


# xreview r1 of #747: adversarial declarations. The exemption is exact, case-sensitive equality between a hidden
# field's trimmed value and one declared token, inside one item; anything else leaves the hidden value listed.
@pytest.mark.parametrize(
    "declare, hidden",
    [
        ("{s}x", "{s}"),  # a declared token that contains the value
        ("{s}", "{s}x"),  # a value that contains the declared token
        ("{p}", "{s}"),  # a prefix of the value
        ("{S}", "{s}"),  # a case variant
        ("", "{s}"),  # an empty declaration
        (" ,\n, ", "{s}"),  # separators only
        (
            "Home {s}",
            "Home {s}",
        ),  # a value with an internal space: never one token (the known gap; it stays listed)
        ("Home,{s}", "Home {s}"),
    ],
    ids=[
        "declared-contains",
        "value-contains",
        "prefix",
        "case",
        "empty",
        "separators-only",
        "inner-space",
        "inner-space-comma",
    ],
)
def test_only_an_exact_declared_token_leaves_a_hidden_field_out(declare, hidden):
    s = _fake("fake-net-")
    names = {"s": s, "S": s.upper(), "p": s[:-1]}
    value = hidden.format(**names)
    item = {
        "name": "n",
        "type": 1,
        "fields": [_hidden("WIFI_SSID", value), _declared(declare.format(**names))],
    }
    assert value in _kinds([item]) or value.strip() in _kinds([item])


def test_empty_entries_and_mixed_separators_still_declare_each_token():
    a, b = _fake("fake-net-"), _fake("fake-mac-")
    item = {
        "name": "n",
        "type": 1,
        "fields": [
            _hidden("WIFI_SSID", a),
            _hidden("BSSID", b),
            _declared(f" ,, {a},\n\t,{b} ,, "),
        ],
    }
    kinds = _kinds([item])
    assert a not in kinds and b not in kinds


@pytest.mark.parametrize(
    "field",
    [
        _declared(None),
        _declared(["VALUE"]),
        _declared(7),
        _declared("VALUE", ftype=1),  # a hidden field named palace-public is not a declaration
        _declared("VALUE", ftype=False),
        _declared("VALUE", name="palace-public-x"),
        {"name": None, "type": 0, "value": "VALUE"},
        "palace-public VALUE",  # not a field at all
    ],
    ids=[
        "none",
        "list",
        "int",
        "hidden-type",
        "type-false",
        "longer-name",
        "no-name",
        "not-a-dict",
    ],
)
def test_a_malformed_declaration_leaves_the_hidden_field_listed(field):
    s = _fake("fake-net-")
    if isinstance(field, dict) and field.get("value") == "VALUE":
        field = {**field, "value": s}
    elif isinstance(field, dict) and field.get("value") == ["VALUE"]:
        field = {**field, "value": [s]}
    item = {"name": "n", "type": 1, "fields": [_hidden("WIFI_SSID", s), field]}
    assert s in _kinds([item])


@pytest.mark.parametrize(
    "where", ["card-number", "card-code", "ssn", "passport", "licence", "note-labelled"]
)
def test_a_declared_value_equal_to_a_card_identity_or_labelled_note_value_is_still_listed(where):
    value = _fake("4111")
    item = {"name": "n", "type": 1, "fields": [_declared(value)]}
    if where == "card-number":
        item["card"] = {"number": value}
    elif where == "card-code":
        item["card"] = {"code": value}
    elif where == "ssn":
        item["identity"] = {"ssn": value}
    elif where == "passport":
        item["identity"] = {"passportNumber": value}
    elif where == "licence":
        item["identity"] = {"licenseNumber": value}
    else:
        item["notes"] = f"password: {value}\n"
    assert value in _kinds([item])


# ---- the Unicode hash-token cut and note tokens (mp#786 review round 1, finding 4) ----
#
# The redactor's [\w-] cut also runs in _note_secrets, so it could have changed which note tokens get listed.
# It does not: token_shaped takes only the ASCII token alphabet, and an all-ASCII run of the Unicode cut is
# bounded by non-word characters, so the ASCII cut produces the same run. These pin that.

_FW_DIGITS = "".join(chr(0xFF10 + i) for i in range(10))
_FW_ALNUM = (
    _FW_DIGITS
    + "".join(chr(0xFF21 + i) for i in range(26))
    + "".join(chr(0xFF41 + i) for i in range(26))
)
_AI_DIGITS = "".join(chr(0x0660 + i) for i in range(10))


def _rand(n, alphabet):
    return "".join(secrets.choice(alphabet) for _ in range(n))


@pytest.mark.parametrize(
    "fragment",
    [
        lambda: _rand(8, _FW_DIGITS),
        lambda: _rand(24, _FW_ALNUM),
        lambda: _rand(12, _AI_DIGITS) + "a1b2c3d4e5f6g7h8",
    ],
    ids=["fullwidth-digits-8", "fullwidth-alnum-24", "arabic-indic-and-ascii"],
)
@pytest.mark.parametrize("template", ["abc.{f}.abc", "密码{f}是", "{f}", "see {f}."])
def test_a_non_ascii_fragment_in_a_note_is_not_listed(fragment, template):
    f = fragment()
    items = [{"name": "n", "type": 2, "notes": template.format(f=f)}]
    fixed = [v for v, k in VH.secret_fields(items) if k == VH.FIXED]
    assert all(v.isascii() for v in fixed)


def test_a_non_ascii_value_on_a_labelled_note_line_is_listed():
    value = _rand(24, _FW_ALNUM)
    assert _kinds([{"name": "n", "notes": f"password: {value}\n"}]).get(value) == VH.FREE


@pytest.mark.parametrize("token", [HEX_TOKEN, B64_TOKEN, PREFIXED])
def test_an_ascii_token_glued_to_cjk_in_a_note_is_listed(token):
    items = [{"name": "n", "type": 2, "notes": f"密码{token}是"}]
    assert _kinds(items).get(token) == VH.FIXED


def test_the_unicode_cut_lists_no_note_token_the_ascii_cuts_do_not(monkeypatch):
    rng = __import__("random").Random()
    ascii_keyish = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    other = "密码是的值鍵éßЖжΩ" + _FW_ALNUM[:20] + _AI_DIGITS
    seps = [".", "-", "_", " ", "\n", ":", "=", "/", "@", "、", "。", "：", "\u3000", ""]
    pools = [ascii_keyish, other, ascii_keyish + other]

    def note():
        out = []
        for _ in range(rng.randint(3, 12)):
            pool = rng.choice(pools)
            out.append("".join(rng.choice(pool) for _ in range(rng.randint(4, 36))))
            out.append(rng.choice(seps))
        return "".join(out)

    assert len(R._HASH_TOKENS) == 4
    notes = [note() for _ in range(1500)]
    listed = [set(VH._note_secrets(n, WORDS)[1]) for n in notes]
    # the corpus lists tokens at all, so an equal set is not two empties
    assert sum(map(len, listed)) > 0
    monkeypatch.setattr(VH, "_HASH_TOKENS", R._HASH_TOKENS[:3])
    assert [set(VH._note_secrets(n, WORDS)[1]) for n in notes] == listed
