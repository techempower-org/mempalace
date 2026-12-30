"""A login item's UUID password, listed in that item's "palace-public" field, is not listed (Sen, Flow e22be5bf).

Only on a login item (type 1), only when the password, trimmed, is a whole 8-4-4-4-12 hex UUID, and only when the
item's plain text "palace-public" field lists it. Every other login password stays listed, as do the same UUID in
the password history or the TOTP, and a declaration in a hidden field.
"""

from __future__ import annotations

import pytest

from mempalace import vault_hashes as VH

UUID = "3f2b8c1e-9a4d-4e7b-8c2f-1d6a5b9e0c73"


def _public(value, field_type=0):
    return {"name": "palace-public", "type": field_type, "value": value}


def _login(password, fields=(), item_type=1, **extra):
    item = {"name": "n", "type": item_type, "login": {"password": password}, "fields": list(fields)}
    item.update(extra)
    return item


def _values(*items):
    return {v for v, _k in VH.secret_fields(list(items))}


@pytest.mark.parametrize(
    "password, declared",
    [
        (UUID, UUID),
        (UUID.upper(), UUID.upper()),
        (" " + UUID + " ", UUID),
        (UUID, "ssid-name, " + UUID),
    ],
)
def test_a_declared_uuid_login_password_is_not_listed(password, declared):
    out = _values(_login(password, [_public(declared)]))
    assert password not in out and password.strip() not in out


def test_an_undeclared_uuid_password_is_still_listed():
    assert UUID in _values(_login(UUID, [_public("some-other-value")]))
    assert UUID in _values(_login(UUID))


def test_a_declared_password_that_is_not_a_uuid_is_still_listed():
    password = "Zq8!vRt2#mLp9wXk"
    assert password in _values(_login(password, [_public(password)]))


@pytest.mark.parametrize(
    "almost",
    [
        UUID[:-1],  # one hex digit short
        UUID + "0",  # one too many
        UUID[:-1] + "g",  # not hex
        UUID.replace("-", ""),  # no dashes
        UUID.replace("-", "_"),  # wrong separators
        "x" + UUID,  # a UUID inside a longer string (no prefix or search match)
        UUID + "-extra",
    ],
)
def test_a_declared_string_that_is_not_exactly_a_uuid_is_still_listed(almost):
    assert almost in _values(_login(almost, [_public(almost)]))


def test_a_declaration_in_a_hidden_field_does_not_count():
    # The hidden field lists the UUID itself, so count the entries: the password's must still be there.
    with_hidden = VH.secret_fields([_login(UUID, [_public(UUID, field_type=1)])])
    hidden_only = VH.secret_fields(
        [{"name": "n", "type": 2, "fields": [_public(UUID, field_type=1)]}]
    )
    assert [v for v, _k in with_hidden].count(UUID) > [v for v, _k in hidden_only].count(UUID)


def test_the_same_uuid_in_the_password_history_stays_listed():
    item = _login(UUID, [_public(UUID)], passwordHistory=[{"password": UUID}])
    assert UUID in _values(item)


def test_the_same_uuid_as_the_totp_stays_listed():
    item = _login(UUID, [_public(UUID)])
    item["login"]["totp"] = UUID
    assert UUID in _values(item)


@pytest.mark.parametrize("item_type", [2, 3, 4, None, "1"])
def test_a_non_login_item_is_unaffected(item_type):
    assert UUID in _values(_login(UUID, [_public(UUID)], item_type=item_type))


def test_one_items_declaration_does_not_reach_another_item():
    a = _login(UUID, [_public(UUID)])
    b = _login(UUID)
    assert UUID in _values(a, b)
