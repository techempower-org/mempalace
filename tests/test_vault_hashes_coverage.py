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


def test_a_long_note_scans_in_linear_time():
    import time

    notes = ("ab1:" * 20000) + "\n" + ("x" * 60 + "=\n") * 2000
    t0 = time.monotonic()
    VH.secret_fields([{"name": "n", "type": 2, "notes": notes}])
    assert time.monotonic() - t0 < 2.0


# 2026-12-13: a switch-config backup's port names and a signer item's key fingerprint were listed as note tokens,
# so every drawer that printed them was redacted though nothing secret was printed. Fake values built here.
FPR = (
    hashlib.sha1(b"vault-hashes coverage fingerprint").hexdigest().upper()
)  # 40 hex, a fingerprint's shape
PORTS = ("GigabitEthernet1/0/12", "Ten-GigabitEthernet1/0/25", "Bridge-Aggregation1x7Q2")


def test_the_public_values_here_would_otherwise_be_listed():
    # the rule is what keeps them out: each is token-shaped on its own
    for v in (FPR, *PORTS):
        assert VH.token_shaped(v, WORDS), v


@pytest.mark.parametrize("port", PORTS)
def test_a_port_name_on_an_interface_line_is_not_listed(port):
    notes = f"#\ninterface {port}\n port link-type trunk\n#\n interface {port}  \n"
    assert port not in _kinds([{"name": "n", "type": 2, "notes": notes}])


@pytest.mark.parametrize(
    "line",
    [
        "fingerprint {t}",
        "Fingerprint: {t}",
        "release signer, ed25519 private key backup (fingerprint {t}) in the attachment",
        "fpr={t}",
        "pubkey: '{t}'",
        "public key {t}",
        "PUBLIC-KEY:{t}",
    ],
)
def test_a_token_after_a_public_key_cue_is_not_listed(line):
    notes = "ONE encrypted backup of the release key\n" + line.format(t=FPR)
    assert FPR not in _kinds([{"name": "n", "type": 2, "notes": notes}])


@pytest.mark.parametrize(
    "notes",
    [
        "password cipher {t}",  # a cipher line in the same note stays listed
        "interface {t} description uplink",  # more than a name on an interface line
        "fingerprint reader password: {t}",  # the cue word, but not right before the token
        "fingerprint\n{t}",  # the cue on the line above is no cue
        "snmp-agent community read cipher {t}",
        "key below\n{t}\n",
    ],
)
def test_a_secret_elsewhere_in_such_a_note_is_still_listed(notes):
    for t in (HEX_TOKEN, B64_TOKEN, FPR):
        items = [{"name": "n", "type": 2, "notes": notes.format(t=t)}]
        assert _kinds(items).get(t) == VH.FIXED, (notes, t)


def test_public_cues_scan_in_linear_time_on_one_long_line():
    import time

    line = " ".join(f"fpr {FPR} interface {PORTS[0]}" for _ in range(4000))
    t0 = time.monotonic()
    VH.secret_fields([{"name": "n", "type": 2, "notes": line}])
    assert time.monotonic() - t0 < 2.0
