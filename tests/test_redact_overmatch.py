"""What redact() must leave readable: shapes from a sample of drawers a refile would have changed (row d703f066).

Each negative is a synthetic copy of one false positive: the identifier, measure or name it held, with a PIN word
in reach where the original had one. The positive control is the one real secret of that sample. The PIN rule's own
positives stay in tests/test_redact.py.
"""

from __future__ import annotations

import pytest

from mempalace.redact import redact

HEX64 = "9f2c4e6a8b0d1f3e5a7c9b2d4f6e8a0c1e3b5d7f9a2c4e6b8d0f1a3c5e7b9d2f"


@pytest.mark.parametrize(
    "text, keep",
    [
        # digit runs inside identifiers, a PIN word in reach
        (
            "PIN check done. A watcher closes ask 76ab5f073bb2 with the call id once it lands.",
            "76ab5f073bb2",
        ),
        ("PIN rule row: flow d703f066 tracks the follow-up.", "d703f066"),
        # a 4+ digit run in a hex id is kept only after an id label
        ("PIN check: ask 7f3a90214bc2 closes it.", "7f3a90214bc2"),
        ("PIN rule landed in commit: 1a2b3c4d5678 today.", "1a2b3c4d5678"),
        (
            "PIN prompt: no account can serve this request for claude-mythos-5-20261101 right now.",
            "claude-mythos-5-20261101",
        ),
        ("Pin the fix to release 4.21.3 before the next build.", "4.21.3"),
        # a measure with its unit
        ("PIN never asked: no person; voicemail at 41.37 s, then the system hung up.", "41.37 s"),
        # a pane id
        ("PIN gate | dev-a 0:12 (email identity gate; answers prefilled)", "dev-a 0:12"),
    ],
)
def test_an_identifier_or_measure_beside_a_pin_word_stays(text, keep):
    assert keep in redact(text)


@pytest.mark.parametrize(
    "text, keep",
    [
        # a digest under a field that declares it
        (
            f"{{'request_id': 'req-20261028-092532-de93', 'scripts_sha256': '{HEX64}', 'kind': 'pstn'}}",
            HEX64,
        ),
        (f'    "scripts_sha256": "{HEX64}",', HEX64),
        # URL path segments
        ('("https://secure.ssa.gov/myssa/bxp-ui/Login.action")', "/myssa/bxp-ui/Login.action"),
        ('{"p":"/myssa/bxp-ui/Login2.action","timedOut":false}', "/myssa/bxp-ui/Login2.action"),
        # prose with slashes
        (
            "Cron: session-only jobs auto-expire after 7 days; CronCreate/CronDelete/CronList share one store.",
            "CronCreate/CronDelete/CronList",
        ),
        # file names
        (
            "~/scripts/sign-pdf LeaseRenewal2026_SignedCopy-v3.pdf /var/tmp/out",
            "LeaseRenewal2026_SignedCopy-v3.pdf",
        ),
        (
            "-> CompanionApp2026_Release.1.16_V20_zipaligned.apk",
            "CompanionApp2026_Release.1.16_V20_zipaligned.apk",
        ),
        # a quoted phrase and a quoted flag
        (
            'was the agent over ssh (the "Brave/Chrome split" premise wrong)',
            '"Brave/Chrome split"',
        ),
        (
            "profile 2 runs with `--user-data-dir=/home/u/.config/Brave2` and a cdp sweep",
            "--user-data-dir=/home/u/.config/Brave2",
        ),
    ],
)
def test_a_digest_path_name_or_quote_that_is_no_credential_stays(text, keep):
    assert keep in redact(text)


def test_the_real_password_in_the_same_sample_is_still_redacted():
    out = redact("portal needs its own fax line. OBi admin password: hUntErGrEeN\n")
    assert "hUntErGrEeN" not in out
    assert "[redacted" in out


@pytest.mark.parametrize(
    "text, gone",
    [
        # a PIN glued into hex as one block is no id (one letter group or one digit group)
        ("PIN 4821abcdefab2", "4821"),
        ("PIN 123456abcdef2", "123456"),
        # a PIN between hex letters, or mixed case, is no hex id; one word and a number is no dashed name
        ("PIN ab4821cd", "4821"),
        # one letter group or one digit group is no hex id, with a short digit block too
        ("PIN 482abcdefab2", "482"),
        ("PIN abcd482ef", "482"),
        # a URL escape before digits is no pane id
        ("PIN: %204821", "4821"),
        # a hex token holding a 4+ digit run and no id label before it may hold a PIN: taken
        ("Your PIN is 9a4821bc", "4821"),
        ("PIN: e5f9a4821bc0d", "4821"),
        ("PIN aB12cD34", "12"),
        ("PIN account-4821", "4821"),
        # a one-letter unit glued to a number is no measure
        ("Your PIN is 4821s", "4821"),
        # "Pin" as a noun, and "PIN" in capitals before a determiner, are still cues
        ("Pin 4821", "4821"),
        ("Pin number 4821", "4821"),
        ("PIN the code 4821 at the door", "4821"),
        # a URL-escaped space before a PIN is no pane id; a date is no dashed name
        ("pin page: PIN%204821", "4821"),
        ("PIN 2026-12-30", "2026"),
    ],
)
def test_the_id_shapes_never_keep_a_pin_written_as_one(text, gone):
    assert gone not in redact(text)


@pytest.mark.parametrize(
    "text, gone",
    [
        # a digest key that also names a secret, and a bare hex run, are still taken
        (f'"password_sha256": "{HEX64}"', HEX64),
        (f"value {HEX64} end", HEX64),
        # a random token with "_" is no name; a base64 key with "/" is no slash-joined name
        ("Xk9_aB3dQ7pLm2ZrT8vWq", "Xk9_aB3dQ7pLm2ZrT8vWq"),
        # one word with digits is no joined name
        ("Abcdefghijklmnop12345", "Abcdefghijklmnop12345"),
        ("Qm8vZ3Jx/Tk2pLw9Ab4Xc/Yz7Rf1", "Qm8vZ3Jx/Tk2pLw9Ab4Xc/Yz7Rf1"),
    ],
)
def test_a_key_shape_beside_the_kept_names_is_still_taken(text, gone):
    assert gone not in redact(text)
