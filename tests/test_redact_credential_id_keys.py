"""A metadata key that names a credential gets no digest-or-id exemption (Flow 5a8f7157).

``webhook_id`` ends like an id, so its whole-hex value skipped the hex shape and was stored as written; a webhook id
is a bearer credential (#692). Fake values only, built at run time.
"""

import itertools
import random
import string

import pytest

from mempalace.redact import _CREDENTIAL_KEY, redact, redact_metadatas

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
        # names the first pattern missed (review round 1 of #835)
        "passphrase_hash",
        "credential_id",
        "credentials_id",
        "private_key_id",
        "privatekey_id",
        "access_key_id",
        "aws-access-key_id",
        "api-key_id",
        "bearer_id",
        # camelCase: a capital starts a new word, so these are not "tokenisation", "secretary" or "author"
        "tokenIssued_hash",
        "secretArn_id",
        "authOrigin_id",
        "secretARN_id",
        "tokenISO_id",
        "authORG_id",
        "SECRET_HASH",
        "TOKEN_ID",
        "AUTHORIZATION_ID",
        "AUTHORISATION_ID",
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
        # at any depth: Home Assistant keeps a map of named webhooks
        {"webhooks": {"living_room": {"id": _H64}}},
        {"webhooks": {"living_room": [{"id": _H64}]}},
        {"webhooks": [{"living_room": {"id": _H64}}]},
        {"webhooks": [[{"living_room": {"id": _H64}}]]},
        {"webhooks": {"home": {"living_room": {"door": {"device_ids": _H64}}}}},
        {"webhooks": {7: {"ID": _H64}}},
        # a digest directly inside the credential's own dict is that credential's
        {"api_key": {"sha256": _H64}},
        {"api_keys": [{"sha256": _H64}]},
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
        "AUTHOR_ID",
        "Author_id",
        "TOKENIZER_SHA256",
        "Tokeniser_hash",
        "SECRETARY_ID",
        "Secretariat_id",
        "public_key_id",
        # "pin", "session" and "hmac" are too broad to be roots, so these stay (decided on #835)
        "pin_hash",
        "session_key_id",
        "hmac_key_id",
    ],
)
def test_a_digest_or_id_under_any_other_key_is_kept(key):
    assert redact(_H64) != _H64  # positive control: only the key keeps it
    meta = {key: _H64}
    assert redact_metadatas(meta) == meta


@pytest.mark.parametrize(
    "meta",
    [
        {"recipe": {"inner_hash": _H64, "id": _H64}},  # no credential above it
        # deeper than the credential's own dict, only an id loses the exemption: a digest is some content's
        {"webhook": {"event": {"content_hash": _H64}}},
        {"webhooks": [{"event": [{"body_sha256": _H64, "etag": _H64}]}]},
        # a sibling of the credential is not inside it
        {"ha": {"webhook": {"name": "door"}, "id": _H64, "room": {"id": _H64}}},
        {"items": [{"webhook": "door"}, {"id": _H64}]},
    ],
)
def test_the_nested_exemption_stays_for_a_deeper_digest_and_outside_a_credential(meta):
    assert redact_metadatas(meta) == meta


@pytest.mark.parametrize("key", ["id", "ids", "drawer_id", "source_path"])
def test_a_generated_id_under_an_identity_key_is_kept(key):
    assert redact(_TOKEN) != _TOKEN  # positive control
    assert redact_metadatas({key: _TOKEN}) == {key: _TOKEN}


@pytest.mark.parametrize("key", ["secret_hash", "webhook_id"])
def test_a_40_hex_value_is_a_git_sha_everywhere(key):
    # the hex shape's own exemption, not the key's
    assert redact_metadatas({key: _SHA}) == {key: _SHA}


# A case change inside a word (CodeRabbit 5066682664 and Oracle on #835): only a capital after a lower-case letter starts
# a new word, whatever the case of the rest.
@pytest.mark.parametrize(
    "key",
    [
        "AUTHORization_id",
        "AUTHorization_id",
        "Authorization_id",
        "AUTHORisation_id",
        # a new word
        "secretArn_id",
        "SecretARN_id",
        "secretAriaLabel_id",
        "authOrigin_id",
        "authORIGIN_id",
        "tokenIssued_hash",
        "tokenIsActive_id",
        # a new word that goes on like the exempt one
        "tokenIsactive_id",
        "secretArial_id",
        # no new word by its case, but not the exempt word either
        "SECRETArn_id",
        "SECRETARN_ID",
        "secretarn_id",
        "TOKENIssued_hash",
        "TOKENISSUED_HASH",
        "tokenissued_hash",
        "AUTHOrigin_id",
        "AUTHORIGIN_ID",
        # "Or" inside a word is not the end of "author" (Oracle round 1 on #837)
        "AUTHOrIZATION_id",
        "AUTHOrIzation_id",
        "AUTHOrIZE_hash",
        "AUTHOrISATION_ID",
        "AUTHOrIGIN_id",
        # a new word inside the letters that tell the exempt word (CodeRabbit 5067368411)
        "TOKENIsActive_id",
        "TOKENIsExpired_hash",
        "tokenisActive_id",
        "SECRETAriaLabel_id",
        "SECRETAriaTitle_id",
        "SECRETArYear_id",
        # the same, between any two of those letters (CodeRabbit 5068009492)
        "AUTHoR_id",
        "authoR_sha256",
        "AUTHoRITY_id",
        "SECRETaRy_id",
        "SECRETARiEs_id",
        "SECRETARiAl_id",
        "TOKENiZer_id",
        "tokeniZation_id",
    ],
)
def test_a_credential_key_is_one_in_any_casing(key):
    for meta in ({key: _H64}, {"n": [{key: _H64}]}):
        assert _H64 not in str(redact_metadatas(meta))


_WORDS = {
    "author": [
        "author",
        "authors",
        "authored",
        "authoring",
        "authority",
        "authorities",
        "authorship",
        "coauthor",
    ],
    "token": [
        "tokenize",
        "tokenizer",
        "tokenizing",
        "tokenization",
        "tokenise",
        "tokeniser",
        "tokenisation",
    ],
    "secret": ["secretary", "secretaries", "secretarial", "secretariat"],
}


@pytest.mark.parametrize("word", [w for words in _WORDS.values() for w in words])
def test_a_word_that_only_starts_like_a_credential_is_kept_wherever_its_capitals_end(word):
    # AUTHOr, TOKENIzer, SECRETAry: every split into capitals then lower case, and the usual three forms
    forms = {word[:n].upper() + word[n:] for n in range(len(word) + 1)}
    for form in sorted(forms | {word.capitalize(), "co" + word.capitalize()}):
        meta = {form + "_id": _H64, form + "_sha256": _H64}
        assert redact_metadatas(meta) == meta, form


@pytest.mark.parametrize(
    "word",
    ["author", "tokenize", "tokenisa", "secretary", "secretarie", "secretarial", "secretariat"],
)
def test_a_word_is_kept_only_when_no_new_word_starts_inside_it(word):
    """Every casing of the word: a capital after a lower-case letter anywhere in it, and the key is a credential's."""
    for bits in itertools.product((False, True), repeat=len(word)):
        form = "".join(c.upper() if up else c for c, up in zip(word, bits))
        new_word = any(a.islower() and b.isupper() for a, b in zip(form, form[1:]))
        assert bool(_CREDENTIAL_KEY.search(form + "_id")) is new_word, form


def test_a_capital_after_the_word_author_starts_another_word():
    keys = ("authorIzation_id", "AUTHorIzation_id", "authorId_hash", "authorIsActive_id")
    meta = dict.fromkeys(keys, _H64)
    assert redact_metadatas(meta) == meta
