"""A value that looks like a file name, right after a secret's word or key that is not written "key=value".

"key=NAME.pdf" is judged by its key. Here the same key or word leads in with a colon, a blank, a verb or JSON, and the
file ending must not save the value there either. Made-up values only."""

from __future__ import annotations

import pytest

from mempalace.redact import redact

PW = "SunsetBeach2024_Guest"
NAMES = ["{}.pdf", "src/{}", "{}.v2.md"]
LEAD_INS = [
    # a short word of its own
    *("the pin ", "pin: ", "pin is ", "my PIN is ", "the new pin:\n", "pins: ", "my pins are "),
    # a key of several words in one, with blanks round its sign
    *("PGPASSWORD = ", "PGPASSWORD= ", "clientsecret = ", "export PGPASSWORD = "),
    # YAML
    *("PGPASSWORD: ", "clientsecret: ", "db_pin: ", "PGPASSWORD:\n  ", "env:\n  PGPASSWORD: "),
    *("PGPASSWORD: |\n  ", "db_pin: >-\n  ", "PGPASSWORD:\n  - "),
    # a pair's value does not end with a sentence
    "PGPASSWORD: a.\\n",
    # JSON
    *('{"PGPASSWORD": "', '{"clientsecret":"', '{\n  "PGPASSWORD": "'),
    # an arrow, bold text, a remark in brackets
    *(
        "PGPASSWORD -> ",
        "db_pin -> ",
        "**PGPASSWORD**: ",
        "**clientsecret:** ",
        "PGPASSWORD (prod): ",
        "PGPASSWORD (production): ",
    ),
    # a sentence
    *(
        "PGPASSWORD ",
        "PGPASSWORD is ",
        "PGPASSWORD is now ",
        "DBPASS is ",
        "set PGPASSWORD to ",
        "the clientsecret is ",
        "clientsecret ",
    ),
]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("lead", LEAD_INS)
def test_a_value_right_after_a_secrets_word_is_taken(lead, name):
    assert PW not in redact(lead + name.format(PW))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("lead", ["the password ", "password: ", "my password is ", "PGPASSWORD="])
def test_the_words_and_keys_known_so_far_take_it(lead, name):
    assert PW not in redact(lead + name.format(PW))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "lead",
    [
        *("see ", "the file ", "report: ", "--config=", '{"artifact": "'),
        # "pin" inside another word
        *("pinned ", "the spin ", "the spins ", "pinout: ", "shipping: "),
        # the word is there, and its sentence is over
        *("PGPASSWORD is set. See ", "PGPASSWORD is set.\n", "PGPASSWORD is set.\\nSee%20"),
        "PGPASSWORD. ",
        # words that name a secret as a key, not in a sentence
        *("the session ", "the author ", "the code is ", "the session is: ", "the spin_session "),
        # the placeholder is the value
        "PGPASSWORD [redacted assignment] ",
        # too far from the word: a remark with no sign after it, three words, a new line after an arrow
        *("PGPASSWORD (prod) ", "PGPASSWORD is right now ", "PGPASSWORD ->\n"),
        # an encoded sign has its value right after it
        "PGPASSWORD%3D ",
        *("artifact -> ", "**report**: ", "report (draft): "),
    ],
)
def test_a_file_name_that_nothing_ties_to_a_secret_is_kept(lead, name):
    assert PW in redact(lead + name.format(PW))


def test_a_name_in_the_remark_between_a_key_and_its_value_is_taken():
    assert PW not in redact(f"PGPASSWORD ({PW}.pdf): x")
