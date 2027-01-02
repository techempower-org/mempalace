"""A run joined by "_" or "-" is kept as a file name only in a file or path context, and a PIN word takes the value
written after it (follow-up to #869). Every value below is fictional.

The file-name keep needs the run to be part of a file name or a path: a letter-led extension at its end or after it
(a dot and digits alone are not one), a "/" or "\\" right before or after it, or a "=" after a key that names a file
or a line ("line=", "out="). Even then, a credential word anywhere in the same clause takes the run. Outside such a
context the run goes through the shape rules. In a PIN window (a
PIN word up to 40 characters before, in the same clause: no newline, ";" or "|" between) a number is taken even when
it is written as a duration, a clock time or a version.
"""

import pytest

from mempalace.redact import _file_context, _FileNames, _shape_spans, redact

PW = "SunsetBeach2024_Guest"

# (text, the value that must be gone)
TAKEN = [
    # a joined value in prose: the credential word further back, after it, or a wifi or JSON key
    (f"The password for the guest network is {PW}", PW),
    (f"guest wifi: {PW}", PW),
    (f"{PW} is the new router password", PW),
    (f"The wifi password at the cabin is {PW}", PW),
    (f"the password we picked is {PW}", PW),
    ("bank login for Dana is HarborLights1987_Boston", "HarborLights1987_Boston"),
    ("ssh key passphrase on the laptop is GreenTea_Mountain2020", "GreenTea_Mountain2020"),
    (f'{{"wifi_psk": "{PW}"}}', PW),
    # a digit run in a PIN window that reads as a duration, a clock time or a version
    ("Your PIN has been changed to 4821 s", "4821"),
    ("Your PIN, which is 48:21", "48:21"),
    ("PIN for acme-box-48.21", "48.21"),
    # a joined value with a dot after it, the credential word further back or after it, or a key that names no file
    ("the login for the storage box is HarborLights1987_Boston.02", "HarborLights1987_Boston"),
    ("the passphrase we set on the laptop is GreenTea_Mountain2020.v3", "GreenTea_Mountain2020"),
    ("HarborLights1987_Boston.02 is the login for the storage box", "HarborLights1987_Boston"),
    ("guest access: name=Lakeside code=MorningStar2019_Lake", "MorningStar2019_Lake"),
    ("new wifi for the cabin, GreenTea_Mountain2020.v3", "GreenTea_Mountain2020"),
    # a joined run on its own in prose, no credential word and no file context: taken (the cost _is_file_name states)
    ("CompanionApp2026_Release is out", "CompanionApp2026_Release"),
    (f"see {PW} for the notes", PW),
    # a version after it is no extension either
    ("the box is HarborLights1987_Boston.v2 now", "HarborLights1987_Boston"),
    (f"artifact={PW}.v3", PW),
]

# controls: taken with or without the file-context rule
STILL_TAKEN = [
    ("wifi password - MyDogRex2019_HomeSweet", "MyDogRex2019_HomeSweet"),
    ("my passphrase for the vault is BlueOcean-Rocket7-Harbor", "BlueOcean-Rocket7-Harbor"),
    (f"Password: {PW}", PW),
    ("Your PIN is 4821", "4821"),
    ("Pin each digit: 4821", "4821"),
    (f"password is now {PW}", PW),
    ("the password we picked is MyDogRex2019_HomeSweet", "MyDogRex2019_HomeSweet"),
    ("the password we picked is BlueOcean-Rocket7-Harbor", "BlueOcean-Rocket7-Harbor"),
    ("the new token for staging is QuietRiver42_DeployBot", "QuietRiver42_DeployBot"),
    (f"export DB_PASS={PW}", PW),
]


@pytest.mark.parametrize("text, gone", TAKEN + STILL_TAKEN)
def test_value_is_taken(text, gone):
    out = redact(text)
    assert out != text
    assert gone not in out


# file names and paths keep their stems (the #869 negatives, restated with the context each needs)
@pytest.mark.parametrize(
    "text, keep",
    [
        (
            "~/scripts/sign-pdf LeaseRenewal2026_SignedCopy-v3.pdf /var/tmp/out",
            "LeaseRenewal2026_SignedCopy-v3.pdf",
        ),
        (
            "-> CompanionApp2026_Release.1.16_V20_zipaligned.apk",
            "CompanionApp2026_Release.1.16_V20_zipaligned.apk",
        ),
        ("open?doc=LeaseRenewal2026_SignedCopy-v3.pdf", "LeaseRenewal2026_SignedCopy-v3.pdf"),
        ("path=reports/LeaseRenewal2026_SignedCopy-v3", "reports/LeaseRenewal2026_SignedCopy-v3"),
        ("see LeaseRenewal2026_SignedCopy-v3/ for the scans", "LeaseRenewal2026_SignedCopy-v3/"),
        ("C:\\docs\\LeaseRenewal2026_SignedCopy-v3", "LeaseRenewal2026_SignedCopy-v3"),
        ("notes are in ReleaseNotes2026_Draft-v2.md", "ReleaseNotes2026_Draft-v2.md"),
        ("edit scripts/BackupRunner2025_Nightly.sh first", "scripts/BackupRunner2025_Nightly.sh"),
        ("out=ReleaseNotes2026_Draft-v2", "out=ReleaseNotes2026_Draft-v2"),
        # a credential word in another clause does not reach the file name
        (
            "the password is in the vault; notes in ReleaseNotes2026_Draft-v2.md",
            "ReleaseNotes2026_Draft-v2.md",
        ),
    ],
)
def test_file_names_and_paths_keep_their_stems(text, keep):
    assert keep in redact(text)


# The file-context check alone: (text, the run, whether it reads as part of a file name or a path)
@pytest.mark.parametrize(
    "text, run, want",
    [
        ("LeaseRenewal2026_SignedCopy-v3.pdf", "LeaseRenewal2026_SignedCopy-v3.pdf", True),
        ("D:\\scans\\LeaseRenewal2026_SignedCopy-v3", "LeaseRenewal2026_SignedCopy-v3", True),
        ("LeaseRenewal2026_SignedCopy-v3\\page1", "LeaseRenewal2026_SignedCopy-v3", True),
        (f"we picked {PW} today", PW, False),
        # a dot and digits count only on the way to a letter-led extension
        ("HarborLights1987_Boston.02 here", "HarborLights1987_Boston", False),
        ("CompanionApp2026_Release.1.16_V20_zipaligned.apk", "CompanionApp2026_Release", True),
        # "=" keeps only after a key that names a file or a line
        ("line=LeaseRenewal2026_SignedCopy-v3", "LeaseRenewal2026_SignedCopy-v3", True),
        ("code=MorningStar2019_Lake", "MorningStar2019_Lake", False),
        # a slash after the run is a path whatever the key; a key that names no file needs such a mark of its own
        ("artifact=LeaseRenewal2026_SignedCopy-v3/notes", "LeaseRenewal2026_SignedCopy-v3", True),
        ("artifact=LeaseRenewal2026_SignedCopy-v3\\notes", "LeaseRenewal2026_SignedCopy-v3", True),
        ("artifact=LeaseRenewal2026_SignedCopy-v3 notes", "LeaseRenewal2026_SignedCopy-v3", False),
        # a version is no extension, in either place one can stand; a file name that holds one still is a file name
        ("HarborLights1987_Boston.v2 here", "HarborLights1987_Boston", False),
        ("HarborLights1987_Boston.V12", "HarborLights1987_Boston", False),
        ("HarborLights1987_Boston.v2", "HarborLights1987_Boston.v2", False),
        ("HarborLights1987_Boston.v1.2", "HarborLights1987_Boston", False),
        ("ReleaseNotes2026_Draft.v2.pdf", "ReleaseNotes2026_Draft", True),
        ("ReleaseNotes2026_Draft.v2.pdf", "ReleaseNotes2026_Draft.v2.pdf", True),
        ("ReleaseNotes2026_Draft.vcf", "ReleaseNotes2026_Draft", True),
        ("ReleaseNotes2026_Draft.v2x", "ReleaseNotes2026_Draft", True),
    ],
)
def test_file_context(text, run, want):
    start = text.index(run)
    assert _file_context(text, start, start + len(run)) is want


# The span pass cuts a joined run that stands alone, as the shape pass does.
def test_shape_spans_cut_a_joined_run_outside_a_file_context():
    assert _shape_spans(PW, skip_hex=False) != []


# The encoded pass sees a run up to its "=" and its value, not the extension after it. It must judge the value in the
# whole text, as the shape pass does.
@pytest.mark.parametrize(
    "text",
    [
        "--config=LeaseRenewal2026_SignedCopy-v3.pdf",
        "run it with --config=LeaseRenewal2026_SignedCopy-v3.pdf --dry-run",
        "config=LeaseRenewal2026_SignedCopy-v3.pdf",
        "two: a=LeaseRenewal2026_SignedCopy-v3.pdf b=CompanionApp2026_Release.1.16_V20_zipaligned.apk",
        "artifact=LeaseRenewal2026_SignedCopy-v3/notes",
        "--config=LeaseRenewal2026_SignedCopy-v3/notes.md",
    ],
)
def test_a_file_name_after_any_key_is_kept_whole(text):
    assert redact(text) == text


# The same inputs with a credential word in the clause, or as the key itself, and a value with no file mark.
@pytest.mark.parametrize(
    "text",
    [
        f"--config={PW}",
        f"the password is --config={PW}.pdf",
        f"--config={PW}.pdf is the password",
        f"the passphrase: artifact={PW}/notes",
        f"artifact={PW}/notes is the wifi key",
        f"--password={PW}.pdf",
        f"password={PW}/notes",
        f"db_pass={PW}/notes",
        f"wifi_psk={PW}/notes",
        f"PGPASSWORD={PW}/notes",
        f"api_key={PW}/notes",
    ],
)
def test_a_credential_word_still_takes_the_value_after_any_key(text):
    assert PW not in redact(text)


# A key that holds a credential word takes its value whatever file mark the value carries, also when the word is glued to
# other letters, where the clause rule does not see it.
SECRET_KEYS = (
    "PGPASSWORD DBPASS dbpw DB_PW mysqlpwd clientsecret accesstoken passkey secretKey wifipass wpapsk dbcreds oauth userlogin"
    " session sessionid cookie bearer jwt sid x_sig signature otp door_pin code access unlock"
).split()
FILE_KEYS = "config artifact design hotpath inside spinner build ref".split()
KEY_MARKS = ["{}.pdf", "{}/notes", "src/{}", "a/b/{}.md"]


@pytest.mark.parametrize("mark", KEY_MARKS)
@pytest.mark.parametrize("key", SECRET_KEYS)
def test_a_key_that_holds_a_credential_word_takes_its_value(key, mark):
    for lead in ("", "--", "export "):
        assert PW not in redact(f"{lead}{key}={mark.format(PW)}")


@pytest.mark.parametrize("mark", KEY_MARKS)
@pytest.mark.parametrize("key", FILE_KEYS)
def test_a_key_that_only_looks_like_one_keeps_the_file_name(key, mark):
    text = f"--{key}={mark.format(PW)}"
    assert redact(text) == text


# What a value can hold before the run. The key is the same key whatever stands there.
VALUE_LEADS = [
    *(
        "pre%2F",
        "a%40",
        "~",
        "~/",
        "u:",
        "u@",
        "a+",
        "a,",
        "a&",
        "a?",
        "a#",
        "a!",
        "a*",
        "$",
        "{",
        "(",
        "[",
        "<",
        "\u00e9",
    ),
    *("'", '"', "`", '\\"', "'src/", "'my ", '"my ', "x&b=", "x&b=src/", "ab="),
]


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes"])
@pytest.mark.parametrize("lead", VALUE_LEADS)
def test_a_key_is_found_whatever_the_value_holds_before_the_run(lead, mark):
    for key in ("PGPASSWORD", "clientsecret"):
        assert PW not in redact(f"{key}={lead}{mark.format(PW)}")
        assert PW not in redact(f"run a=1 {key}={lead}{mark.format(PW)} b=2")


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes"])
@pytest.mark.parametrize("lead", [v for v in VALUE_LEADS[:-3] if v != "a+"])
def test_the_same_values_after_an_ordinary_key_keep_the_file_name(lead, mark):
    """Not "a+": with a "+" the run reads as encoded text, which is taken after any key."""
    assert PW in redact(f"artifact={lead}{mark.format(PW)}")


def _long_key(word, n, last=True):
    filler = ("application" * (n // 11 + 1))[: n - len(word)]
    return filler + word if last else word + filler


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes"])
@pytest.mark.parametrize("lead", ["", "--", "?", "&", "run --"])
@pytest.mark.parametrize("last", [True, False])
@pytest.mark.parametrize("n", [62, 63, 64, 65, 66, 67, 159, 160, 161, 400, 1023, 1024, 1025, 3000])
def test_a_key_is_read_whole_whatever_its_length(n, last, lead, mark):
    key = _long_key("clientsecret", n, last)
    assert len(key) == n
    assert PW not in redact(f"{lead}{key}={mark.format(PW)}")


@pytest.mark.parametrize("n", [63, 64, 65, 161, 400, 900])
def test_a_long_ordinary_key_keeps_the_file_name(n):
    assert PW in redact(f"run --{_long_key('config', n)}={PW}.pdf")


# The same key and the same "=", written another way.
ENCODED_KEYS = [
    "PGPASSWORD%3D",
    "PGPASSWORD%3d",
    "PGPASSWORD%253D",
    "PGPASSWORD%25253d",
    "PGPASS%57ORD=",
    "PGPASS%57ORD%3D",
    "pgpass%77ord=",
    "%50%47%50%41%53%53%57%4F%52%44=",
    "PGPASS%2557ORD=",
    "PGPASS%252557ORD=",
    "PGPASS%25252525252557ORD=",
    "PGPASS\\u0057ORD=",
    "PGPASS\\x57ORD=",
    "PGPASS\\\\u0057ORD=",
    "db%50ass=",
    "user%5Bdbpassword%5D=",
    "a%3D1%26PGPASSWORD%3D",
    "foo%3DPGPASSWORD=",
    "foo%253DPGPASSWORD=",
    "foo%25253dPGPASSWORD=",
    "foo%253DPGPASSWORD%253D",
    # encoded again, its digits too
    "%25%37%30assword=",
    "client%25%37%33ecret=",
    "client%2525%2537%2533ecret%3D",
    "client%25%32%35%25%33%37%25%33%33ecret=",
    "client%5Cu0073ecret=",
    "client%5Cx73ecret=",
    "client\\u002573ecret=",
    # no secret's word shows before the one escape is read
    "client\\x73ecret=",
    "client\\u0073ecret=",
    "clientse\\\\x63ret=",
    "client%73ecret=",
    "client%2573ecret=",
]


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes", "src/{}", "pre%2F{}.pdf", "pre%2F{}/notes"])
@pytest.mark.parametrize("lead", ["", "--", "?", "&", "run --"])
@pytest.mark.parametrize("key", ENCODED_KEYS)
def test_a_key_is_read_in_its_encoded_form(key, lead, mark):
    assert PW not in redact(f"{lead}{key}{mark.format(PW)}")


def _in_layers(before, char, after, n):
    """``char`` percent-encoded, and then ``n - 1`` times the last digit of that: each layer shows only the next."""
    out = f"%{ord(char):02X}"
    for _ in range(n - 1):
        out = f"{out[:-1]}%{ord(out[-1]):02X}"
    return before + out + after


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes", "src/{}"])
@pytest.mark.parametrize("n", [1, 2, 3, 7, 8, 9, 10, 40])
def test_a_secret_key_is_read_through_every_layer_of_encoding(n, mark):
    key = _in_layers("client", "s", "ecret", n)
    assert PW not in redact(f"run --{key}={mark.format(PW)}")


@pytest.mark.parametrize(
    "n, kept", [(1, True), (2, True), (3, True), (7, True), (8, True), (9, False), (40, False)]
)
def test_an_ordinary_key_in_layers_keeps_the_name_as_long_as_it_can_be_read(n, kept):
    key = _in_layers("con", "f", "ig", n)
    assert (PW in redact(f"run --{key}={PW}.pdf")) is kept


@pytest.mark.parametrize("first", ["token=abc", "token='a b'", "PGPASSWORD=", "cookie=abc&b=c"])
@pytest.mark.parametrize("second", ["PGPASSWORD={}", "--client-secret={}", 'auth="x {}"'])
def test_the_value_of_a_later_secret_is_held_to_its_own_end(first, second):
    """The path before the run is long, so that no word close to it gives the secret away."""
    value = f"src/{'abc/' * 12}{PW}"
    assert PW not in redact(f"{first} and {second.format(value)}")


@pytest.mark.parametrize("escape", ["\\u{:04x}", "\\x{:02x}"])
def test_an_ordinary_key_with_every_letter_encoded_keeps_the_name(escape):
    """One layer, however many escapes: they are all read in one round. Percent escapes fall to another rule."""
    key = "".join(escape.format(ord(c)) for c in "configuration")
    assert PW in redact(f"run --{key}={PW}.pdf")


@pytest.mark.parametrize("unit", ["%5C", "%255C", "\\u005c", "%5Cu00"])
def test_a_key_that_decodes_to_a_long_run_of_backslashes_is_read_in_linear_time(
    unit, scales_linearly
):
    scales_linearly(lambda n: "run --" + unit * n + f"config={PW}.pdf", redact, n=2_000)


WRITTEN = [
    "[redacted token sha256:74881d43]",
    "[redacted jwt sha256:74881d43]",
    "[redacted code]",
    "[redacted custom]",
    "[redacted vault client-secret]",
]


@pytest.mark.parametrize("name", ["--config={}.pdf", "artifact={}/notes", "--config%3D{}.pdf"])
@pytest.mark.parametrize("gap", ["\n", " ", " and "])
@pytest.mark.parametrize("other", ["A7bC9dE2fG4hJ6kL8mN0pQ", *WRITTEN])
def test_a_placeholder_does_not_name_a_secret(other, gap, name):
    """Else a second call, over text that one call has been through, takes a name that the first one kept."""
    for text in (f"{name.format(PW)}{gap}{other}", f"{other}{gap}{name.format(PW)}"):
        once = redact(text)
        # in one clause with the word "token" a name is taken by the rule for clauses, and by the first call already
        assert PW in once or gap != "\n"
        assert redact(once) == once


@pytest.mark.parametrize("name", ["config={}\\n", "x={}\\n", "https://h/p?x={}\\n"])
@pytest.mark.parametrize("secret", ["PGPASSWORD is set", "clientsecret=3"])
def test_a_written_line_break_after_a_whole_value_is_no_mark_beside_a_secret(secret, name):
    """The backslash counts as a file's mark, but not right after the "=" of a key that names no file."""
    for text in (f"{secret}\n{name}", f"{name}\n{secret}"):
        assert PW not in redact(text.format(PW))
    assert PW in redact(name.format(PW))


@pytest.mark.parametrize("text", ["[redacted token]", "[redacted token sha256:", "redacted token"])
def test_what_only_looks_like_a_placeholder_still_names_one(text):
    assert PW not in redact(f"{text} --config={PW}.pdf")


@pytest.mark.parametrize("other", WRITTEN)
def test_a_secret_beside_a_placeholder_still_counts(other):
    for secret in ("PGPASSWORD is set", "clientsecret=3"):
        assert PW not in redact(f"{other} {secret} --config={PW}.pdf")
        assert PW not in redact(f"{secret} {other} --config={PW}.pdf")
    # where the value is must not shift by what stands before it
    assert PW not in redact(f"{other}\nclientsecret=src/{PW}.pdf")


@pytest.mark.parametrize(
    "text",
    [
        "[redacted PGPASSWORD is set]\n--config={}.pdf",
        "--config={}.pdf\n[redacted PGPASSWORD is set]",
        "[redacted clientsecret=3\n--config={}.pdf",
        "[redacted clientsecret=src/" + "abc/" * 12 + "{}.pdf]",
    ],
)
def test_what_only_opens_like_a_placeholder_is_read(text):
    """Only the forms a call writes are blanks: anyone can type the bracket and the first word."""
    assert PW not in redact(text.format(PW))


@pytest.mark.parametrize(
    "text",
    [
        "--config%3D{}.pdf",
        "--con%66ig={}.pdf",
        "--con\\u0066ig={}.pdf",
        # more "25"s than the layers a key is read through: they are read at once
        "run --con%" + "25" * 13 + "%36%36ig={}.pdf",
        "--100%={}.pdf",
        "open%3Fdoc%3Dsrc%2F{}.pdf",
        "see a%20b/{}.pdf",
        "PGUSERTOKENS\\nline={}.pdf",
        "PGUSERTOKENS\\tout={}.pdf",
    ],
)
def test_an_ordinary_key_in_an_encoded_form_keeps_the_file_name(text):
    assert PW in redact(text.format(PW))


@pytest.mark.parametrize("sep", ["=", "%3D", "%253D", "%25253D"])
def test_a_secret_key_after_another_pair_takes_the_value(sep):
    assert PW not in redact(f"foo{sep}clientsecret=x&config={PW}.pdf")
    assert PW not in redact(f"foo{sep}clientsecret{sep}x&config={PW}.pdf")


@pytest.mark.parametrize("name", ["--config={}.pdf", "config={}/notes", "src/{}", "{}.pdf"])
@pytest.mark.parametrize("n", [1, 50, 70, 79, 80, 81, 82, 600, 40000])
@pytest.mark.parametrize("quote", ["'", '"'])
def test_a_quoted_value_is_a_secrets_to_its_end_however_long(quote, n, name):
    text = f"run clientsecret={quote}{'a ' * n}{name.format(PW)}{quote} b=1"
    assert PW not in redact(text)
    after = f"run clientsecret={quote}{'a ' * n}{quote} {name.format(PW)}"
    # after an "=" it is taken: the end of a secret's value is not trusted there
    assert (PW in redact(after)) is ("=" not in name)


@pytest.mark.parametrize("name", ["src/{}", "{}.pdf", "--config=src/{}", "--config={}.pdf"])
@pytest.mark.parametrize("quote", ['"""', "'''"])
def test_a_value_in_triple_quotes_goes_on_past_the_line(quote, name):
    """The lines before the run are long, so that no word close to it gives the secret away."""
    value = "a line of the value\n" * 4 + name.format(PW)
    assert PW not in redact(f"clientsecret={quote}{value}{quote}")
    assert PW not in redact(f"clientsecret={quote}{value}\nand no end")


@pytest.mark.parametrize("name", ["--config={}.pdf", "&config={}/notes", "/{}", "/{}.pdf"])
@pytest.mark.parametrize("n", [1, 30, 39, 40, 41, 300, 20000])
def test_an_unquoted_value_is_a_secrets_to_the_next_blank_however_long(n, name):
    assert PW not in redact(f"run clientsecret={'dir/' * n}{name.format(PW)}")


@pytest.mark.parametrize("n", [1, 30, 300])
@pytest.mark.parametrize("first", ["dbpw=3", "clientsecret='3'"])
def test_an_unquoted_value_reaches_to_its_own_blank_not_an_earlier_ones(first, n):
    assert PW not in redact(f"run {first} PGPASSWORD={'dir/' * n}{PW}.pdf")
    assert PW in redact(f"run {first} PGPASSWORD={'dir/' * n}x\n{PW}.pdf")


@pytest.mark.parametrize("n", [1, 41, 300])
def test_a_long_ordinary_value_keeps_the_file_name(n):
    assert PW in redact(f"run artifact={'dir/' * n}{PW}.pdf")
    assert PW in redact(f'run artifact="{"a " * n}{PW}.pdf"')


QUOTES = [
    *((f"{p}{q}", q) for p in ("", "$", "b", "rb") for q in ("'", '"')),
    *((q, q) for q in ("`", '"""', "'''", '\\"', '\\\\\\"')),
]


@pytest.mark.parametrize("n", [1, 90])
@pytest.mark.parametrize("opening, closing", QUOTES)
def test_a_value_in_any_quotes_is_a_secrets_to_its_end(opening, closing, n):
    lead = f"clientsecret={opening}{'a ' * n}"
    assert PW not in redact(f"{lead}--config={PW}.pdf{closing}")
    assert PW in redact(f"{lead}{closing} {PW}.pdf")


# A name with no "=" before it: only the reach of the quoted value tells that it is the secret's. (One after an "=" is
# taken wherever a secret's key comes before it, so the test above does not show that the opening was read.)
@pytest.mark.parametrize("name", ["{}.pdf", "see {}/notes"])
@pytest.mark.parametrize(
    "opening, closing", [*QUOTES, *((f"{p}'", "'") for p in ("Rb", "bR", "fr", "RF", "U"))]
)
def test_a_name_without_an_equals_sign_in_a_quoted_value_is_the_secrets(opening, closing, name):
    lead = f"clientsecret={opening}a b "
    assert PW not in redact(f"{lead}{name.format(PW)}{closing}")
    assert PW in redact(f"{lead}{closing} {name.format(PW)}")


@pytest.mark.parametrize("name", ["{}.pdf", "see {}/notes"])
@pytest.mark.parametrize("inner", ["PGPASSWORD=x", "PGPASSWORD='x y'", "PGPASSWORD='x y' b"])
def test_a_second_secret_inside_a_quoted_value_does_not_end_the_first(inner, name):
    assert PW not in redact(f'clientsecret="run {inner} {name.format(PW)}"')
    assert PW in redact(f'clientsecret="run {inner}" {name.format(PW)}')


@pytest.mark.parametrize("n", [1, 90])
@pytest.mark.parametrize("inner", ['\\"', '\\" b \\"', "'", "`"])
def test_a_quote_inside_a_quoted_value_does_not_end_it(inner, n):
    assert PW not in redact(f'clientsecret="{"a " * n}{inner} --config={PW}.pdf"')


def test_a_triple_quoted_value_goes_on_past_the_line():
    assert PW not in redact(f'clientsecret="""a\nb --config={PW}.pdf"""')


def test_a_quoted_value_ends_at_the_line():
    assert PW in redact(f'clientsecret="{"a " * 90}\n{PW}.pdf"')


@pytest.mark.parametrize(
    "text",
    [
        "PGUSERTOKENS=3 {}",
        "PGUSERTOKENS='3' {}",
        'PGUSERTOKENS="3" {}',
        "PGUSERTOKENS=3\n{}",
        "PGUSERTOKENS='3\n{}",
        'PGUSERTOKENS="3\n{}',
    ],
)
def test_the_key_of_an_earlier_value_does_not_reach_the_next_one(text):
    name = "ReleaseNotes2026_Draft-v2.md"
    assert name in redact(text.format(name))


# A value can end in more ways than a reader of the text can know: quotes, brackets, a backslash before the blank, a
# heredoc. So a name after an "=" is kept only where nothing before it, however far, gives a secret a value.
LONG_KEY = "application" * 6
FAR_VALUES = [
    *(
        f"{lead}user_token={q}{fill}"
        for lead in ("", "?", "--", "a.b_", "x\\n", "'")
        for q in ('b"', "$'", "`", '"""', "'''")
        for fill in ("a " * 60, "word " * 90, "x=1 " * 60, "it\\'s " * 60, "--opt=v " * 400)
    ),
    *(
        f"{key}{fill}"
        for key in (
            f'{LONG_KEY}PGPASSWORD=\\"',
            f"{LONG_KEY}PGPASSWORD=$'",
            f"{LONG_KEY}user_token=`",
            f'foo%3Drun {LONG_KEY * 3}PGPASSWORD=\\"',
            f'foo%253D{LONG_KEY}clientsecret%3d\\"',
        )
        for fill in ("a " * 60, "word " * 60, "a " * 400)
    ),
    "x\\nuse\\u0072_token=$'" + "a " * 60,
    "x-" * 20 + 'PGPASSWORD%3D"""',
    LONG_KEY * 20 + 'PGPASSWORD%3D\\"word ',
    "a%3D1%26a=1 user_token=`" + "it\\'s " * 60,
    'https://h/p?q=1&{"cmd":"user_token=b"' + "--opt=v " * 400,
]


@pytest.mark.parametrize(
    "name", ["--config={}.pdf", "&f={}/notes", "config={}.v2.md", "--config%3D{}.md", "x={}\\n"]
)
@pytest.mark.parametrize("value", FAR_VALUES)
def test_a_name_far_into_a_secrets_value_is_taken(value, name):
    assert PW not in redact(value + name.format(PW))


@pytest.mark.parametrize("name", ["--config={}.pdf", "config={}/notes", "--config%3D{}.pdf"])
@pytest.mark.parametrize(
    "value",
    [
        # text glued to a closing quote is part of the same value
        'clientsecret="abc"',
        "clientsecret='abc'",
        "clientsecret=\"abc\"'d e'",
        'clientsecret=x"y z"',
        "clientsecret=x' y z'",
        # the value goes on past a blank or a line
        "clientsecret=a\\ b ",
        "clientsecret=$(cmd a b)",
        "clientsecret=(a b)",
        "clientsecret=${x:-a b}",
        'clientsecret="a\nb ',
        "clientsecret='a\nb ",
        "clientsecret=a\\\n",
        "clientsecret=$(cat <<EOF\na\n",
        # a key that is assigned in another way
        "clientsecret = ",
        'clientsecret = "a b ',
        'clientsecret: "a b ',
        '{"clientsecret": "a b ',
        '{\\"clientsecret\\": \\"a b ',
        'env["clientsecret"]="a b ',
        "clientsecret => a b ",
        "clientsecret+=a b ",
        "clientsecret += 'a b ",
        "clientsecret?=a b ",
        "clientsecret:=a b ",
        "clientsecret||=a b ",
        "clientsecret%3A%20a ",
        "clientsecret\\u003da ",
        "clientsecret&#61;a ",
        "<clientsecret>a ",
        "--clientsecret a b ",
        "-clientsecret 'a b ",
        # and a complete one earlier in the text: the name is taken as it was before this rule
        "clientsecret='3' ",
        "clientsecret=3 run ",
        "clientsecret=3\n" + "word " * 2000,
    ],
)
def test_a_name_after_an_equals_sign_is_taken_once_a_secret_has_a_value(value, name):
    assert PW not in redact(f"run {value}{name.format(PW)}")


@pytest.mark.parametrize(
    "text",
    [
        "{}.pdf",
        "see src/{} now",
        "out={}",
        "line={}",
        "out={}.pdf",
        "config=src/{}",
        "config%3D{}/notes",
    ],
)
def test_names_that_stand_alone_are_kept_after_a_secrets_value(text):
    """Nothing ties such a name to the secret: no "=" stands before it, or the key names a file or a line, or the
    name has a slash of its own beside it."""
    name = "ReleaseNotes2026_Draft-v2"
    assert name in redact(f"clientsecret=3 run\n{text.format(name)}")


@pytest.mark.parametrize(
    "text",
    [
        "the release has gone, see --config={}.pdf",
        "--config={}.pdf artifact=3",
        "artifact='3' config={}.pdf",
        "a good plan; --config={}.pdf",
        "https://h/p?q=1&f={}.pdf",
    ],
)
def test_a_name_after_an_equals_sign_is_kept_while_no_secret_is_named(text):
    assert PW in redact(text.format(PW))


@pytest.mark.parametrize("name", ["--config={}.pdf", "config={}/notes", "--config%3D{}.pdf"])
@pytest.mark.parametrize(
    "text",
    [
        "PGPASSWORD is {}",
        "the clientsecret we use is {}",
        "here is the new PGPASSWORD.\n{}",
        "PG%50ASSWORD is {}",
        "PGPASS\\u0057ORD is {}",
        # the name first
        "{} is the PGPASSWORD",
        "{}\nThat is our clientsecret.",
        "{} clientsecret=3",
        # a plain word, out of reach of the clause rule
        "the password is below; " + "word " * 40 + "\n{}",
        "{}\n" + "word " * 40 + "is the password",
    ],
)
def test_a_name_after_an_equals_sign_is_taken_where_a_secret_is_only_named(text, name):
    assert PW not in redact(text.format(name.format(PW)))


NAMES_KEPT_BEFORE = [
    *(
        "{}.pdf",
        "src/{}",
        "out={}.pdf",
        "--out={}.pdf",
        "config=src/{}",
        "--config=src/{}",
        "config={}.pdf",
    ),
    *("config={}.md", "config%3D{}.pdf", "a=1 b={}.pdf", "(f={}.pdf)"),
]


@pytest.mark.parametrize("gap", ["\n", "\\n", "\\t", "%20", " "])
@pytest.mark.parametrize("name", NAMES_KEPT_BEFORE)
def test_naming_a_secret_does_not_cost_a_name_that_was_kept_before(name, gap):
    """These never needed the keep for a name after an option, so a secret's word elsewhere does not take them."""
    assert PW in redact(f"PGPASSWORD is set.{gap}{name.format(PW)}")


def test_a_name_taken_in_one_place_is_taken_in_every_place():
    assert PW not in redact(f"see {PW}.pdf\nclientsecret=src/{PW}.pdf")
    assert PW not in redact(f"clientsecret=src/{PW}.pdf\nsee {PW}.pdf")


def test_a_name_between_two_secrets_is_taken():
    assert PW not in redact(f"clientsecret=3 --config={PW}.pdf\nuser_token=4")


def test_a_run_the_text_did_not_hold_is_no_file_name():
    names = _FileNames(f"see {PW}.pdf")
    assert names.allow(PW)
    assert not names.allow(PW[1:])


def test_what_is_glued_before_a_far_name_goes_with_it():
    out = redact(f"user_token=`{'a ' * 60}config=Zq%2F{PW}.pdf`")
    assert PW not in out and "Zq" not in out


@pytest.mark.parametrize("value", FAR_VALUES[::9])
def test_taking_a_far_name_is_settled_in_one_call(value):
    once = redact(f"{value}--config={PW}.pdf and src/{PW}x/notes")
    assert redact(once) == once


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes", "src/{}.md", "{}"])
@pytest.mark.parametrize(
    "left", ["88osxydhKYq7", "x=88osxydhKYq7", "--config=88osxydhKYq7", "7fGk2LmPq9RsTv4X"]
)
def test_random_text_before_the_equals_sign_goes_whatever_follows(left, mark):
    """Only a name or an option before the "=" makes the value's surroundings count; random text there is a value."""
    out = redact(f"see {left}={mark.format('LeaseRenewal2026_SignedCopy-v3')}")
    assert left.split("=")[-1] not in out


@pytest.mark.parametrize("mark", ["{}.pdf", "{}/notes", "src/{}", "--config={}.pdf", "out={}"])
def test_random_text_in_a_file_context_is_no_file_name(mark):
    """An extension or a slash keeps a name; it does not turn random text into one."""
    value = "88osxydhKYq7_9RsTv4XbW2"
    assert value not in redact(f"see {mark.format(value)}")


def test_random_text_before_the_equals_sign_goes_with_a_value_the_clause_gives_away():
    """The encoded pass takes the whole run when its left side is no name. If it kept the value as a file name
    without looking for the credential word, the shape pass would take the value alone and leave the left side."""
    head = "88osxydhKYq7"
    out = redact(f"the password we picked is {head}=LeaseRenewal2026_SignedCopy-v3.pdf")
    assert head not in out and "LeaseRenewal2026" not in out


@pytest.mark.parametrize(
    "secret",
    [
        "-----"
        + "BEGIN "
        + "PRIVATE KEY-----"
        + "MIIEvQIBADANBgkq" * 6
        + "-----END "
        + "PRIVATE KEY-----",
        "sk-" + "ant-api03-key" + "a1B2c3D4e5" * 4,
    ],
)
def test_the_encoded_pass_judges_a_name_on_the_text_before_any_rule_changed_it(secret):
    """An earlier rule takes the whole secret, and with it the one word that names one. Judged on what is left, the
    encoded pass would keep the option's value, and the shape pass would then cut the name alone out of it."""
    out = redact(f"{secret}\n--config={PW}/notes")
    assert PW not in out and "notes" not in out


# The digest-key probes stay taken.
@pytest.mark.parametrize("label", ["voicemail PIN's sha256:", "PIN, sha256:", "PIN sha256:"])
def test_pin_digest_stays_taken(label):
    hexv = "9f2c4e6a8b0d1f3e5a7c9b2d4f6e8a0c1e3b5d7f9a2c4e6b8d0f1a3c5e7b9d2f"
    assert hexv not in redact(f"{label} {hexv}")


# Every credential cue with every file or path mark the keep accepts, in both orders, is taken; the same marks with no
# credential word stay kept. (A PIN word is left out: a PIN's value is digits, which the PIN rules cover.)
CUES_BEFORE = [
    "the password is",
    "password:",
    "my passphrase =",
    "login for the box is",
    "the wifi key is",
    "psk:",
    "ssid and secret:",
    "api token:",
]
CUES_AFTER = [
    "is the password",
    "is the passphrase",
    "is the wifi key",
    "is my login",
    "is the api token",
]
# how a value carries a file or path mark: (mark, kept without a cue)
MARKS = [
    ("{}.pdf", True),
    ("{}.v2", False),
    ("{}.01", False),
    ("{}/notes", True),
    ("src/{}", True),
    ("out={}", True),
    ("`{}.md`", True),
]
GENERATED = [(f"{cue} {mark.format(PW)}", PW) for cue in CUES_BEFORE for mark, _ in MARKS] + [
    (f"{mark.format(PW)} {cue}", PW) for cue in CUES_AFTER for mark, _ in MARKS
]


@pytest.mark.parametrize("text, gone", GENERATED)
def test_every_cue_with_every_file_mark_is_taken(text, gone):
    assert gone not in redact(text)


@pytest.mark.parametrize("mark", [m for m, kept in MARKS if kept])
def test_the_same_marks_with_no_cue_stay_kept(mark):
    assert PW in redact(f"see {mark.format(PW)} for the notes")


# A shape check over every output above: no joined run the file-name keep would pass is left visible, and an output
# that holds a PIN word has no run of 2+ digits left visible.
_JOINED = __import__("re").compile(r"[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)+")
_PIN = __import__("re").compile(
    r"(?i)(?<![A-Za-z])(?:pin(?:\s*(?:number|code|no\.?|#))?|passcode)(?![A-Za-z])"
)


@pytest.mark.parametrize("text", [t for t, _ in TAKEN + STILL_TAKEN + GENERATED])
def test_no_kept_shape_left_visible(text):
    from mempalace.redact import _is_file_name

    re = __import__("re")
    out = re.sub(r"\[redacted [^\]]*\]", " ", redact(text))
    assert not any(_is_file_name(m.group(0)) for m in _JOINED.finditer(out))
    if _PIN.search(out):
        assert not re.search(r"[0-9]{2,}", out)
