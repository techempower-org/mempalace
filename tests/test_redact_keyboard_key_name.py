"""A "keyboard" key names no secret, though it holds the letters of "key".

The list of words that make a key a secret's is read anywhere in the key, so that glued names count. That also took a
file name after "keyboard=". The word is left out of the question; every other word in the key still counts. Made-up
names and values only.
"""

import pytest

from mempalace.redact import redact

NAME = "GardenPlans2024_FinalDraft-v6"
VALUE = "BrassLantern4719_HarborQuill"


@pytest.mark.parametrize(
    "text",
    [
        "keyboard={}.pdf",
        "--keyboard={}.pdf",
        "the example is now `keyboard={}.pdf`, which is kept",
        "notes.md;keyboard={}.pdf;other.pdf",
        "keyboard={}/notes",
        "KEYBOARD={}.pdf",
        "usb_keyboard={}.pdf",
        "keyboard_layout={}.pdf",
        "keyboards={}.pdf",
        "--keyboard%3D{}.pdf",
        "keyboard is set, see --config={}.pdf",
    ],
)
def test_a_file_name_after_a_keyboard_key_is_kept(text):
    line = text.format(NAME)
    assert redact(line) == line


@pytest.mark.parametrize(
    "key",
    [
        "key",
        "api_key",
        "apikey",
        "key_board",
        "keyboar",
        "keyboard_key",
        "keyboardkey",
        "keykeyboard",
        "keyboard_password",
        "keyboardpassword",
        "passkeyboard",
        "keyboard_token",
        "keyboardpin",
        "pinkeyboard",
        "keyboard_pin",
        "keyboardsecret",
        "clientsecret",
        "PGPASSWORD",
    ],
)
@pytest.mark.parametrize("line", ["{}={}.pdf", "--{}={}.pdf", "{}={}/notes", "{}%3D{}.pdf"])
def test_every_other_word_in_the_key_still_takes_the_value(key, line):
    assert VALUE not in redact(line.format(key, VALUE))


@pytest.mark.parametrize(
    "text",
    [
        "keyboard={}",  # no file mark
        "keyboard={}.v2",  # a version is no extension
        "clientsecret=x&keyboard={}.pdf",  # inside a secret's value
        "clientsecret=3 run --keyboard={}.pdf",  # a secret is named in the text
        "the password is keyboard={}.pdf",
        "keyboard={}.pdf is the password",
        "keyboard=x&api_key={}.pdf",
    ],
)
def test_a_value_after_a_keyboard_key_is_taken_where_the_text_says_it_is_one(text):
    assert VALUE not in redact(text.format(VALUE))


@pytest.mark.parametrize("key", ["ke%79board", "keybo%61rd", "keyb\\u006fard"])
def test_an_encoded_keyboard_key_is_read_like_the_plain_one(key):
    line = f"{key}={NAME}.pdf"
    assert redact(line) == line
