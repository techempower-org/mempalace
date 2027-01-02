"""A short value after a glued key name is redacted like one after a separated name.

The assignment pass read a key as naming a secret only when the secret word starts it, follows "_", "." or "-", or
starts a camelCase hump, so "bypass" is not one. A name with the word glued on, with no separator before it, was left
to the shape rules, which do not take short values, so such a value was stored as written. The long secret words now
count glued too; a "no" before the word makes a switch, not a secret. Fake values only.
"""

import pytest

from mempalace.redact import ASSIGNMENT_PLACEHOLDER, redact

# short fake values, of lengths the shape rules do not take
SHORT = ["hunter22", "Tulip7Harbor", "Tulip7-Harbor-Quill"]


@pytest.mark.parametrize("value", SHORT, ids=lambda v: f"len{len(v)}")
@pytest.mark.parametrize(
    "key",
    [
        "PGPASSWORD",
        "MYSQLPASSWORD",
        "DBPASSWD",
        "GPGPASSPHRASE",
        "APPSECRET",
        "dbpassword",
        "Pgpassword",
    ],
)
@pytest.mark.parametrize("line", ["{k}={v}", "export {k}={v}", "  {k}={v} # local", '{k}="{v}"'])
def test_a_short_value_after_a_glued_secret_name_is_redacted(key, value, line):
    text = line.format(k=key, v=value)
    out = redact(text)
    assert value not in out, out
    assert f"{key}=" in out and ASSIGNMENT_PLACEHOLDER in out, (
        "the name is kept, the value replaced"
    )
    assert redact(out) == out


@pytest.mark.parametrize(
    "text",
    [
        "BYPASS=yes",  # "pass" glued stays a word: bypass, compass
        "COMPASS=north",
        "NOPASSWORD=true",  # a boolean is not a value
        "PASSWORD_FILE=/run/secrets/db",  # the secret word must end the name
        "max_tokens=4096",
        "MAXTOKEN=4096",  # "token" glued stays a word: a max-token count
        "SECRETARY=Avery",  # the secret word must end the name
        "UNDERSECRETARY=Avery",  # glued, and still not at the end
        "USE_SSHPASS=yes",  # a flag about the tool; only its variable's exact name counts
    ],
)
def test_a_name_that_only_holds_a_secret_word_still_keeps_its_value(text):
    assert redact(text) == text


def test_the_separated_forms_are_unchanged():
    for key in ("DB_PASSWORD", "db.password", "dbPassword", "PASSWORD", "client-secret"):
        text = f"{key}=Tulip7Harbor"
        assert redact(text) == f"{key}={ASSIGNMENT_PLACEHOLDER}", key


@pytest.mark.parametrize(
    "line",
    [
        "deploy ALL=(ALL) NOPASSWD: /usr/bin/systemctl restart app",
        "deploy ALL=(ALL) NOPASSWD:/usr/bin/apt-get",
        "deploy ALL=(root) NOPASSWD:SETENV: /opt/app/bin/deploy-release",
        "deploy ALL=(ALL) nopasswd: /usr/local/bin/backup-database",
        "%admin ALL=(ALL) NOPASSWD: SERVICES",
        "deploy ALL=(ALL) NOPASSWD: ALL",
    ],
)
def test_a_no_password_switch_keeps_what_follows(line):
    """A tag that lets a command run without a password names no secret: the command after it stays."""
    assert redact(line) == line


@pytest.mark.parametrize(
    "key",
    [
        "db2password",  # a digit before the glued word
        "CASINOPASSWORD",  # a longer word that holds the tag's letters is still a glued name
        "SSHPASS",  # the sshpass tool's own variable, as an exact name
        "sshpass",
    ],
)
def test_more_names_that_take_their_value(key):
    out = redact(f"{key}=Tulip7Harbor")
    assert out == f"{key}={ASSIGNMENT_PLACEHOLDER}", out
