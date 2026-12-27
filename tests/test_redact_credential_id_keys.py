"""A metadata key that names a credential gets no digest-or-id exemption (Flow 5a8f7157).

``webhook_id`` ends like an id, so its whole-hex value skipped the hex shape and was stored as written; a webhook id
is a bearer credential (#692). Fake values only, built at run time.
"""

import random
import string

import pytest

from mempalace.redact import redact, redact_metadatas

_RND = random.Random(5871)
_H64 = "".join(_RND.choice("0123456789abcdef") for _ in range(64))
_H32 = "".join(_RND.choice("0123456789abcdef") for _ in range(32))
_SHA = "".join(_RND.choice("0123456789abcdef") for _ in range(40))
_TOKEN = "Zq8" + "".join(_RND.choice(string.ascii_letters + string.digits) for _ in range(26))


@pytest.mark.parametrize("value", [_H64, _H32, _H64.upper(), _H64 + "," + _H32])
@pytest.mark.parametrize(
    "key",
    [
        "webhook_id",
        "webhook_ids",
        "ha_webhook_id",
        "HA_WEBHOOK_ID",
        "api_key_id",
        "apikey_id",
        "client_secret_id",
        "token_id",
        "password_id",
        "passwd_id",
        "auth_id",
        "oauth_id",
        "authorization_id",
        # a digest of a secret goes too: with no key in it, the hash of a short secret can be guessed offline
        "secret_hash",
        "token_sha256",
        "password_digest",
        "api_key_fingerprint",
    ],
)
def test_a_hex_value_under_a_credential_key_is_redacted(key, value):
    out = redact_metadatas({key: value, "wing": "w"})
    assert _H64.lower() not in out[key].lower() and _H32 not in out[key]
    assert out[key].startswith("[redacted ") and out["wing"] == "w"
    assert redact_metadatas(out) == out


@pytest.mark.parametrize(
    "meta",
    [
        {"ha": {"webhook_id": _H64}},
        {"ha": [{"webhook_id": _H64}]},
        {"webhook": {"id": _H64}},  # the parent names the credential
        {"webhooks": [{"id": _H64, "name": "door"}]},
    ],
)
def test_a_nested_credential_id_is_redacted(meta):
    assert _H64 not in str(redact_metadatas(meta))


@pytest.mark.parametrize(
    "key",
    [
        "content_hash",
        "source_key",
        "source_dir_ino",
        "session_id",
        "id",
        "drawer_id",
        # words that only start like a credential's
        "author_id",
        "authority_id",
        "tokenizer_sha256",
        "tokenization_id",
        "secretary_id",
    ],
)
def test_a_digest_or_id_under_any_other_key_is_kept(key):
    assert redact(_H64) != _H64  # positive control: only the key keeps it
    meta = {key: _H64}
    assert redact_metadatas(meta) == meta


def test_the_nested_exemption_stays_where_no_parent_names_a_credential():
    meta = {
        "recipe": {"inner_hash": _H64, "id": _H64},
        "webhook": {"event": {"content_hash": _H64}},  # only the direct parent counts
    }
    assert redact_metadatas(meta) == meta


@pytest.mark.parametrize("key", ["id", "ids", "drawer_id", "source_path"])
def test_a_generated_id_under_an_identity_key_is_kept(key):
    assert redact(_TOKEN) != _TOKEN  # positive control
    assert redact_metadatas({key: _TOKEN}) == {key: _TOKEN}


@pytest.mark.parametrize("key", ["secret_hash", "webhook_id"])
def test_a_40_hex_value_is_a_git_sha_everywhere(key):
    # the hex shape's own exemption, not the key's
    assert redact_metadatas({key: _SHA}) == {key: _SHA}
