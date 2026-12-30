"""What redact() must leave readable: shapes from a sample of drawers a refile would have changed (row d703f066).

Each negative is a synthetic copy of one false positive: the identifier, measure or name it held, with a PIN word
in reach where the original had one. The positive control is a synthetic password in the shape of that
sample's one real secret. The PIN rule's own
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
        # a file stem as a query value
        ("open?doc=LeaseRenewal2026_SignedCopy-v3.pdf", "LeaseRenewal2026_SignedCopy-v3.pdf"),
        # a file stem in a path value: the encoded pass must not see the stem as a piece to cut
        ("path=reports/LeaseRenewal2026_SignedCopy-v3", "reports/LeaseRenewal2026_SignedCopy-v3"),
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


def test_a_password_shaped_like_the_samples_secret_is_still_redacted():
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


@pytest.mark.parametrize(
    "text, gone",
    [
        # a generated passphrase (plain words joined by "-" or "_", one ending in a digit) is no file stem
        ("new login saved: Crane-Sudden-Velvet7-Orbit", "Crane-Sudden-Velvet7-Orbit"),
        ("it is Crane_Sudden_Velvet7_Orbit now", "Crane_Sudden_Velvet7_Orbit"),
        ("use Maple-Tunnel-Orchid4 for the router", "Maple-Tunnel-Orchid4"),
        ("password Crane-Sudden-Velvet7-Orbit", "Crane-Sudden-Velvet7-Orbit"),
        # a camelCase stem right after a credential word is a value, not a name
        ("password: LeaseRenewal2026_SignedCopy-v3", "LeaseRenewal2026_SignedCopy-v3"),
        ("login saved LeaseRenewal2026_SignedCopy-v3", "LeaseRenewal2026_SignedCopy-v3"),
        # one camelCase word, or a stem with a one-letter part, is no file stem
        ("use SilverlakeLighthouse2026 for the router", "SilverlakeLighthouse2026"),
        ("use SilverlakeLighthouse2026_X for the router", "SilverlakeLighthouse2026_X"),
    ],
)
def test_a_passphrase_joined_like_a_name_is_still_taken(text, gone):
    assert gone not in redact(text)


@pytest.mark.parametrize(
    "text, gone",
    [
        # "Pin" in title case before words a notice uses is a PIN word
        ("Enter your Pin to access voicemail: 4821", "4821"),
        ("Use the Pin that we sent you: 4821", "4821"),
        ("Change Pin your new one is 4821", "4821"),
        # "Pin" before "the" with a PIN after it in reach is a PIN word too
        ("Enter the Pin the bank sent: 4821", "4821"),
        # a dashed name holding a 4-8 digit part that is no date, with no id label, may hold a PIN
        ("PIN for line gv-vm-4821-box is set", "4821"),
        ("PIN reset ok, account obi-4821-admin", "4821"),
        # the value right after a PIN word is never a measure or a clock time
        ("PIN 4821 s", "4821"),
        ("voicemail PIN 4821 h", "4821"),
        ("PIN 48:21", "48"),
        ("the PIN, 4821 s later", "4821"),
        # a time unit glued to digits is no measure
        ("PIN reset; code 4821s sent", "4821"),
        # "PIN" in capitals is a PIN word before any word, the PIN on the next line
        ("PIN the door code\n4821", "4821"),
        # "Pin" before a word that is no verb object, the PIN on the next line
        ("Enter your Pin to access voicemail.\n4821", "4821"),
        # an 8-digit part that is no date
        ("PIN for acct-48214821-box", "48214821"),
        # 8 digits with a month and a day but no century
        ("PIN for acct-48211201-box", "48211201"),
        # a dashed name with one part holding a letter is no id
        ("PIN for line v-4821.5 is set", "4821"),
        ("PIN for line v-482-1 is set", "482"),
    ],
)
def test_a_pin_in_a_kept_shape_after_a_pin_word_is_still_taken(text, gone):
    assert gone not in redact(text)


RANDHEX = "3b9e71c4a08f52d6e1b7c39a4f06d82e5c1a97b3d40e6f28a5c7b19e3d02f64a"


@pytest.mark.parametrize(
    "key",
    [
        "pin_sha256",
        "vm_pin_md5",
        "acct_sha256",
        "card.sha1",
        "routing-digest",
        "voicemailPin_md5",
        "cardCvv_sha1",
        "passcode_sha1",
    ],
)
def test_a_digest_of_a_guessable_secret_is_the_secret(key):
    assert RANDHEX not in redact(f'"{key}": "{RANDHEX}"')


@pytest.mark.parametrize(
    "text",
    [
        f'"spinner_sha256": "{RANDHEX}"',
        # unquoted: a quoted mixed-case key is taken by the quoted shape first, and the hex with it
        f"spinnerPinned_md5={RANDHEX}",
        f"spinner_pinned_md5: {RANDHEX}",
        f"pinball_sha256={RANDHEX}",
    ],
)
def test_a_digest_key_that_only_contains_such_a_word_keeps_its_hex(text):
    assert RANDHEX in redact(text)


# Known limits, kept on purpose: a change here is a visible choice.
@pytest.mark.parametrize(
    "text, keep",
    [
        # "Pin" as a verb before "the", the digits on the next line
        ("Pin the code below to the fridge:\n4821", "4821"),
        # an 8-digit date inside a dashed id
        ("PIN for acct-20261230-box", "20261230"),
    ],
)
def test_known_limits_stay_kept(text, keep):
    assert keep in redact(text)


STEM = "LeaseRenewal2026_SignedCopy-v3"


@pytest.mark.parametrize(
    "text, gone",
    [
        # a slash-joined value after a credential word
        ("password BlueHorse7/GreenTiger9/RedPanda4", "GreenTiger9"),
        # a file-stem prefix after a credential word does not hide the value after its "="
        (f"password {STEM}=Abcd", "=Abcd"),
        (f"token {STEM}=Abcd", "=Abcd"),
        ("secret CompanionApp2026_Release=mySecretValue99", "mySecretValue99"),
        ("api key CompanionApp2026_Release=mySecretValue99x", "mySecretValue99x"),
        # a quoted value, two words between, and the other credential words
        (f'password "{STEM}"', STEM),
        (f"password is now {STEM}", STEM),
        (f"secret {STEM}", STEM),
        (f"api key {STEM}", STEM),
        # a digest key joined by a doubled separator or a space
        (f'"password__sha256": "{RANDHEX}"', RANDHEX),
        (f'"pin__sha256": "{RANDHEX}"', RANDHEX),
        (f'"api_key--digest": "{RANDHEX}"', RANDHEX),
        (f"password sha256: {RANDHEX}", RANDHEX),
        # "Pin" is a noun when a PIN with separators follows on its line
        ("Enter the Pin the bank sent: 4 8 2 1", "4 8 2 1"),
        # the value after a PIN word with a compound prefix, a non-breaking space or a quote
        ("PIN is: 4821 s", "4821"),
        ("PIN is: 48:21", "48"),
        ("PIN\u00a04821 s", "4821"),
        ("Your PIN\u00a0is 4821 s", "4821"),
        ("Your PIN is now 4821 minutes", "4821"),
        ("PIN changed to 4821 min ago", "4821"),
        ('Your PIN is "4821 s"', "4821"),
        # a 4-8 digit run inside a dashed part that also holds letters
        ("PIN for line gv-vm-4821a-box is set", "4821"),
        # a measure that continues a PIN's digit groups
        ("PIN 48 21 seconds", "21"),
        ("PIN 48:21 s", "21"),
        # a PIN name as a whole digest key part
        (f"pincode_md5={RANDHEX}", RANDHEX),
        (f'"PINcode_sha256": "{RANDHEX}"', RANDHEX),
        # a run of more than 8 digits in a dashed part
        ("PIN for account acme-east-482148214-box", "482148214"),
        # padding, or a separator other than ":", between a PIN word and its value
        ("PIN" + " " * 38 + "4821 s", "4821"),
        ("PIN" + " " * 80 + "4821 s", "4821"),
        ("PIN; 4821 s", "4821"),
        ("PIN (4821 s)", "4821"),
        ("PIN - 4821 s", "4821"),
        ("PIN -> 4821 min", "4821"),
        ("PIN; 48:21", "48"),
    ],
)
def test_a_credential_in_a_kept_shapes_layout_is_still_taken(text, gone):
    assert gone not in redact(text)


def test_an_assignment_to_a_file_stem_with_no_credential_word_stays():
    assert redact(f"line={STEM}") == f"line={STEM}"


# Known over-redaction, kept on purpose (a kept credential is the worse failure): a credential word with up to two
# prose words before a run of names reads as a cue, so the names go.
@pytest.mark.parametrize(
    "text, gone",
    [
        (
            "the auth flow uses OAuthClient/TokenRefresher/SessionStore",
            "OAuthClient/TokenRefresher/SessionStore",
        )
    ],
)
def test_known_over_redaction_stays_taken(text, gone):
    assert gone not in redact(text)
