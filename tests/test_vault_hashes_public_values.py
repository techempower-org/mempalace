"""A value the vault itself holds as an identifier is not a secret, wherever else it is stored.

A trace of the list's matches in transcripts found no password or token shape among them. Most were fixture echoes;
the rest were an app's client id that one item stores as its login username, and the organisation's employer
identification number, which is public. Each was listed because the same string also sat in a hidden field or a note
of some item. The list is for secret fields only. So the build first collects every value the vault holds in an
identifier place, across all items:

- a login's username and its URIs;
- an identity's username, e-mail, phone and company;
- a plain text custom field whose label names an identifier ("Client ID", "Username", "EIN", ...).

A hidden custom field, a note's labelled value or a note token equal to one of them is left out. A login password,
its history, a TOTP seed, a card or identity number and a secret-labelled text field are still listed whatever they
equal: a value in a password place is a password. Nothing is promoted: a context-only value stays context-only.
"""

from __future__ import annotations

import pytest

from mempalace import vault_hashes as VH

CLIENT_ID = "Xk7pQ2vR9tLm4wZb8nC3dF"  # 22 mixed characters: token-shaped in a note
EIN = "84-1234567"
SECRET = "Zq8!vRt2#mLp9wXk"


def _values(*items):
    return {v for v, _k in VH.secret_fields(list(items), words=frozenset({"zoom", "client", "app"}))}


def _kinds(*items):
    return dict(VH.secret_fields(list(items), words=frozenset({"zoom", "client", "app"})))


def _login(username=None, password=None, uris=(), **extra):
    login = {"username": username, "password": password, "uris": [{"uri": u} for u in uris]}
    item = {"name": "n", "type": 1, "login": login}
    item.update(extra)
    return item


def _hidden(name, value):
    return {"name": name, "type": 1, "value": value}


def _text(name, value):
    return {"name": name, "type": 0, "value": value}


def test_a_note_token_equal_to_a_login_username_is_not_listed():
    item = _login(CLIENT_ID, SECRET, notes=f"Zoom app\n{CLIENT_ID}\n")
    out = _values(item)
    assert CLIENT_ID not in out
    assert SECRET in out


def test_a_hidden_field_equal_to_another_items_username_is_not_listed():
    owner = _login(CLIENT_ID, SECRET)
    other = {"name": "m", "type": 2, "fields": [_hidden("app", CLIENT_ID), _hidden("key", "Hv3!pQ9#xRt7mWz2")]}
    out = _values(owner, other)
    assert CLIENT_ID not in out
    assert "Hv3!pQ9#xRt7mWz2" in out


@pytest.mark.parametrize("label", ["EIN", "FEIN", "Client ID", "client_id", "Username", "App ID", "Tenant id"])
def test_a_labelled_note_value_equal_to_an_identifier_field_is_not_listed(label):
    org = {"name": "org", "type": 2, "fields": [_text(label, EIN)]}
    noted = {"name": "n", "type": 2, "notes": f"password: {EIN}\n"}
    assert EIN not in _values(org, noted)


def test_a_hidden_field_equal_to_a_uri_or_an_identity_field_is_not_listed():
    site = _login("someone", SECRET, uris=["https://example.test/app"])
    person = {"name": "p", "type": 4, "identity": {"email": "someone@example.test", "company": "Example Org"}}
    holder = {
        "name": "h",
        "type": 2,
        "fields": [
            _hidden("a", "https://example.test/app"),
            _hidden("b", "someone@example.test"),
            _hidden("c", "Example Org"),
        ],
    }
    out = _values(site, person, holder)
    assert out.isdisjoint({"https://example.test/app", "someone@example.test", "Example Org"})


def test_a_password_equal_to_an_identifier_is_still_listed():
    owner = _login(CLIENT_ID, SECRET)
    reused = _login("other", CLIENT_ID, passwordHistory=[{"password": EIN + "x"}])
    org = {"name": "org", "type": 2, "fields": [_text("EIN", EIN + "x")]}
    out = _values(owner, reused, org)
    assert CLIENT_ID in out
    assert EIN + "x" in out


def test_a_secret_labelled_text_field_equal_to_an_identifier_is_still_listed():
    owner = _login(CLIENT_ID, SECRET)
    labelled = {"name": "m", "type": 2, "fields": [_text("client secret", CLIENT_ID)]}
    assert CLIENT_ID in _values(owner, labelled)


@pytest.mark.parametrize("label", ["Notes", "Network", "Account number", "Wifi", "Recovery codes"])
def test_a_text_field_under_another_label_makes_nothing_public(label):
    org = {"name": "org", "type": 2, "fields": [_text(label, SECRET)]}
    holder = {"name": "h", "type": 2, "fields": [_hidden("k", SECRET)]}
    assert SECRET in _values(org, holder)


def test_a_username_held_only_in_a_retired_item_is_still_an_identifier():
    retired = _login(CLIENT_ID, SECRET, name="RETIRED-old app")
    holder = {"name": "h", "type": 2, "fields": [_hidden("k", CLIENT_ID)]}
    assert CLIENT_ID not in _values(retired, holder)


def test_a_username_padded_with_whitespace_still_matches():
    owner = _login("  " + CLIENT_ID + " ", SECRET)
    holder = {"name": "h", "type": 2, "fields": [_hidden("k", CLIENT_ID)], "notes": f"{CLIENT_ID}\n"}
    assert CLIENT_ID not in _values(owner, holder)


def test_nothing_changes_kind():
    """A value that stays listed keeps its kind: a dictionary-word hidden field stays FREE (written context-only)."""
    holder = {"name": "h", "type": 2, "fields": [_hidden("k", "pineapple")]}
    words = frozenset({"pineapple"})
    fields = VH.secret_fields([_login(CLIENT_ID, SECRET), holder], words=words)
    assert ("pineapple", VH.FREE) in fields
    assert VH.context_only("pineapple", VH.FREE, words)
