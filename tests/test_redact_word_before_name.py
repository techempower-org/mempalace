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
    *("the pin ", "pin: ", "pin is ", "my PIN is ", "the new pin:\n"),
    # a key of several words in one, with blanks round its sign
    *("PGPASSWORD = ", "PGPASSWORD= ", "clientsecret = ", "export PGPASSWORD = "),
    # YAML
    *("PGPASSWORD: ", "clientsecret: ", "db_pin: ", "PGPASSWORD:\n  ", "env:\n  PGPASSWORD: "),
    # JSON
    *('{"PGPASSWORD": "', '{"clientsecret":"', '{\n  "PGPASSWORD": "'),
    # an arrow, bold text, a remark in brackets
    *(
        "PGPASSWORD -> ",
        "db_pin -> ",
        "**PGPASSWORD**: ",
        "**clientsecret:** ",
        "PGPASSWORD (prod): ",
    ),
    # a sentence
    *(
        "PGPASSWORD ",
        "PGPASSWORD is ",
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
        *("pinned ", "the spin ", "pinout: ", "shipping: "),
        # the word is there, and its sentence is over
        *("PGPASSWORD is set. See ", "PGPASSWORD is set.\n", "PGPASSWORD is set.\\nSee%20"),
        *("artifact -> ", "**report**: ", "report (draft): "),
    ],
)
def test_a_file_name_that_nothing_ties_to_a_secret_is_kept(lead, name):
    assert PW in redact(lead + name.format(PW))
