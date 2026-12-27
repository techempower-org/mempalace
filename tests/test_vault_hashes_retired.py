"""A vault item named RETIRED-... or REVOKED-... holds a dead value, not a leak (Sen 2026-12-26 17:3x).

Its values are not listed, whatever field holds them. The prefix is matched case-insensitively at the start of
the name only: "Retiredness notes" and a name with RETIRED- in the middle still list their values.
"""

from __future__ import annotations

import pytest

from mempalace import vault_hashes as VH

PASSWORD = "Zq8!vRt2#mLp9wXk"
HIDDEN = "hidden-Kp3Wq7Rz1Xv9"
TOTP = "JBSWY3DPEHPK3PXPJBSWY3DP"


def _item(name):
    return {
        "name": name,
        "type": 1,
        "login": {"password": PASSWORD, "totp": TOTP},
        "fields": [{"name": "api secret", "type": 1, "value": HIDDEN}],
    }


def _values(name):
    return {v for v, _k in VH.secret_fields([_item(name)])}


@pytest.mark.parametrize(
    "name",
    [
        "RETIRED-x",
        "REVOKED-20261210",
        "retired-old api",
        "Revoked-github token",
        "  RETIRED-padded",
    ],
)
def test_a_retired_or_revoked_item_lists_no_values(name):
    assert _values(name) == set()


@pytest.mark.parametrize(
    "name",
    [
        "Retiredness notes",
        "github RETIRED-token",
        "api REVOKED-x",
        "RETIRED",
        "REVOKEDx",
        "normal item",
    ],
)
def test_other_names_still_list_their_values(name):
    assert {PASSWORD, HIDDEN, TOTP} <= _values(name)


def test_a_retired_item_does_not_hide_a_live_one_beside_it():
    out = {v for v, _k in VH.secret_fields([_item("RETIRED-x"), _item("live")])}
    assert {PASSWORD, HIDDEN, TOTP} <= out
