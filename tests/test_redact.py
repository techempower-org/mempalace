"""Secrets are replaced by a placeholder before any backend stores a drawer (#596)."""

from __future__ import annotations

import hashlib
import json
import os
import random as _random
import string as _string

import pytest

from mempalace.redact import SecretPatternsUnavailable, redact, redact_metadatas

# Built at run time so the file itself holds no credential-shaped literal.
FAKE = {
    "anthropic": "sk-" + "ant-api03-" + "A1b2" * 10,
    "openai": "sk-" + "proj-" + "Zz9" * 16,
    "github": "gh" + "p_" + "Q" * 36,
    "slack": "xo" + "xp-1234-5678-" + "abcd" * 6,
    "aws": "AK" + "IA" + "Q7" * 8,
    "google": "AI" + "za" + "x" * 35,
    "notion": "nt" + "n_" + "N0" * 23,
    # A LiteLLM virtual key: "sk-" and token_urlsafe(16), 22 characters.
    "litellm": "sk-" + "Xq7" * 7 + "B",
    # A DigitalOcean GenAI key ("sk-do-"); one-case letters, which the litellm shape alone leaves raw.
    "digitalocean": "sk-" + "do-" + "qz" * 24,
    # A bcrypt hash: "$2b$12$" and 53 characters of its alphabet (a fake, built in pieces).
    "bcrypt": "$2" + "b$12$" + ("Ab3./Xy9Qe" * 6)[:53],
}


def _placeholder(kind, value):
    return f"[redacted {kind} sha256:{hashlib.sha256(value.encode()).hexdigest()[:8]}]"


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir()
    monkeypatch.setenv("MEMPALACE_CONFIG_DIR", str(cfg))
    return cfg


@pytest.mark.parametrize("kind", sorted(FAKE))
def test_each_default_shape_becomes_its_placeholder(kind):
    value = FAKE[kind]
    out = redact(f"export TOKEN={value}\nnext line")
    assert value not in out
    assert out == f"export TOKEN={_placeholder(kind, value)}\nnext line"


def test_a_token_after_a_literal_newline_escape_is_found():
    # A raw JSONL line: the token follows "\n" with no word boundary.
    value = FAKE["notion"]
    assert value not in redact('{"text": "env:\\n' + value + '"}')


def test_text_without_secrets_is_returned_unchanged():
    text = "disk-usage task-list AKIA is a prefix, sk- alone too"
    assert redact(text) is text


def test_config_patterns_extend_the_defaults(_config):
    (_config / "config.json").write_text('{"secret_patterns": ["acme_[0-9]{8}"]}')
    # No hash for a configured pattern: its value may be guessable.
    assert redact("key acme_12345678 end") == "key [redacted custom] end"


@pytest.mark.parametrize(
    "body", ['{"secret_patterns": ["("]}', '{"secret_patterns": "x"}', "{not json"]
)
def test_a_bad_pattern_or_an_unreadable_config_fails_closed(_config, body):
    (_config / "config.json").write_text(body)
    with pytest.raises(SecretPatternsUnavailable):
        redact("anything")


def test_metadata_strings_are_redacted_without_touching_the_callers_dict():
    meta = {"aaak_source": "TOKEN=" + FAKE["notion"], "chunk_index": 3}
    (out,) = redact_metadatas([meta])
    assert FAKE["notion"] not in out["aaak_source"] and out["chunk_index"] == 3
    assert FAKE["notion"] in meta["aaak_source"]


def test_every_backend_write_redacts_before_the_backend_runs():
    from mempalace.backends.base import BaseCollection

    seen = []

    class _Store(BaseCollection):
        def add(self, *, documents, ids, metadatas=None, embeddings=None):
            seen.append(("add", documents, metadatas))

        def upsert(self, *, documents, ids, metadatas=None, embeddings=None):
            seen.append(("upsert", documents, metadatas))

        def update(self, *, ids, documents=None, metadatas=None, embeddings=None):
            seen.append(("update", documents, metadatas))

        query = get = delete = count = lambda self, **kw: None

    class _Subclass(_Store):
        def upsert(self, *, documents, ids, metadatas=None, embeddings=None):
            seen.append(("sub-upsert", documents, metadatas))

    secret = FAKE["github"]
    s = _Store()
    s.add(documents=[f"a {secret}"], ids=["1"], metadatas=[{"m": secret}])
    s.upsert(documents=[f"b {secret}"], ids=["1"])
    s.update(ids=["1"], metadatas=[{"m": secret}])
    _Subclass().upsert(documents=f"c {secret}", ids=["1"])
    assert len(seen) == 4
    assert secret not in repr(seen)
    assert seen[0][1] == [f"a {_placeholder('github', secret)}"]


def test_a_real_backend_stores_the_placeholder(tmp_path):
    from mempalace.palace import get_collection

    col = get_collection(str(tmp_path / "palace"), create=True)
    value = FAKE["anthropic"]
    col.upsert(
        documents=[f"the key was {value} yesterday"],
        ids=["d1"],
        metadatas=[{"wing": "w", "room": "r", "aaak_source": value}],
    )
    got = col.get(ids=["d1"], include=["documents", "metadatas"])
    assert got["documents"] == [f"the key was {_placeholder('anthropic', value)} yesterday"]
    assert value not in repr(got["metadatas"])


def test_an_unchanged_record_holding_a_secret_is_still_skipped(tmp_path):
    from mempalace.palace import get_collection
    from mempalace.sources.context import _stored_matches

    col = get_collection(str(tmp_path / "palace"), create=True)
    content = f"config dump: {FAKE['slack']}"
    meta = {"wing": "w", "room": "r", "note": FAKE["slack"]}
    col.upsert(documents=[content], ids=["d1"], metadatas=[meta])
    assert _stored_matches(col, "d1", content, meta)


def test_openai_project_keys_with_punctuation_are_fully_redacted():
    for value in ("sk-" + "proj-" + "Ab_9-" * 12, "sk-" + "svcacct-" + "x-Y_z" * 10):
        out = redact(f"key={value} end")
        assert value not in out and out == f"key={_placeholder('openai', value)} end"


def test_placeholders_survive_a_pattern_matching_their_hex(_config):
    # A configured pattern that would match the digest must not rewrite a placeholder.
    (_config / "config.json").write_text('{"secret_patterns": ["[0-9a-f]{8}"]}')
    once = redact("tok " + FAKE["github"])
    assert redact(once) == once


def test_nested_metadata_values_are_redacted():
    meta = {"details": {"token": FAKE["aws"]}, "tokens": [FAKE["google"], 1]}
    (out,) = redact_metadatas([meta])
    assert FAKE["aws"] not in repr(out) and FAKE["google"] not in repr(out)
    assert out["tokens"][1] == 1 and FAKE["aws"] in meta["details"]["token"]


def test_a_write_with_nothing_to_scan_still_fails_on_a_broken_config(_config):
    from mempalace.backends.base import BaseCollection

    class _Store(BaseCollection):
        def update(self, *, ids, documents=None, metadatas=None, embeddings=None):
            pass

        add = upsert = query = get = delete = count = lambda self, **kw: None

    (_config / "config.json").write_text('{"secret_patterns": ["("]}')
    with pytest.raises(SecretPatternsUnavailable):
        _Store().update(ids=["1"], embeddings=[[0.0]])


def test_positional_arguments_and_mixin_writes_are_redacted():
    from mempalace.backends.base import BaseCollection

    seen = []

    class _Mixin:
        def add(self, documents, ids, metadatas=None, embeddings=None):
            seen.append(documents)

    class _Store(_Mixin, BaseCollection):
        upsert = query = get = delete = count = lambda self, **kw: None

    _Store().add([FAKE["slack"]], ["1"])
    assert seen and FAKE["slack"] not in repr(seen)


def test_every_backend_class_wraps_its_writes():
    import importlib
    import pkgutil

    import mempalace.backends as backends
    from mempalace.backends.base import BaseCollection

    for info in pkgutil.iter_modules(backends.__path__):
        try:
            importlib.import_module(f"mempalace.backends.{info.name}")
        except ImportError:
            continue  # an optional client library is not installed

    def subclasses(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from subclasses(sub)

    found = [c for c in subclasses(BaseCollection) if c.__module__.startswith("mempalace.")]
    assert len(found) >= 3
    for cls in found:
        for name in ("add", "upsert", "update"):
            fn = getattr(cls, name)
            if not getattr(fn, "__isabstractmethod__", False):
                assert getattr(fn, "__redacts_secrets__", False), f"{cls.__name__}.{name}"


def test_writes_through_var_keyword_arguments_are_redacted():
    from mempalace.backends.base import BaseCollection

    seen = []

    class _Store(BaseCollection):
        def add(self, ids, **kwargs):
            seen.append(kwargs)

        upsert = query = get = delete = count = lambda self, **kw: None

    _Store().add(["1"], documents=[FAKE["aws"]], metadatas=[{"k": FAKE["aws"]}])
    assert seen and FAKE["aws"] not in repr(seen)


def test_a_placeholder_just_written_is_not_rewritten_by_a_later_pattern(_config):
    import re

    (_config / "config.json").write_text('{"secret_patterns": ["[0-9a-f]{8}", "redacted"]}')
    once = redact("id " + FAKE["aws"] + " end")
    assert once == f"id {_placeholder('aws', FAKE['aws'])} end"
    assert redact(once) == once
    assert re.fullmatch(r"id \[redacted aws sha256:[0-9a-f]{8}\] end", once)


def test_a_namedtuple_holding_a_secret_comes_back_as_a_plain_tuple():
    from collections import namedtuple

    Pair = namedtuple("Pair", "a b")
    (out,) = redact_metadatas([{"pair": Pair("x", FAKE["notion"])}])
    assert out["pair"] == ("x", _placeholder("notion", FAKE["notion"]))


def test_a_global_inline_flag_in_a_configured_pattern_fails_closed(_config):
    (_config / "config.json").write_text('{"secret_patterns": ["(?i)acme_[0-9]{8}"]}')
    with pytest.raises(SecretPatternsUnavailable):
        redact("anything")


def test_a_configured_pattern_cannot_take_only_part_of_a_provider_token(_config):
    (_config / "config.json").write_text('{"secret_patterns": ["TOKEN=[A-Za-z0-9_-]{10}"]}')
    value = "sk-" + "proj-" + "A" * 40
    out = redact("TOKEN=" + value)
    assert "AAAA" not in out and _placeholder("openai", value) in out


def test_a_default_argument_is_redacted():
    from mempalace.backends.base import BaseCollection

    seen = []
    secret = FAKE["google"]

    class _Store(BaseCollection):
        def add(self, documents=(secret,), ids=("1",), metadatas=None, embeddings=None):
            seen.append(documents)

        upsert = query = get = delete = count = lambda self, **kw: None

    _Store().add()
    assert seen and secret not in repr(seen)


def test_a_catch_all_named_documents_is_not_taken_for_the_documents_argument():
    from mempalace.backends.base import BaseCollection

    seen = []

    class _Store(BaseCollection):
        def add(self, **documents):
            seen.append(documents)

        upsert = query = get = delete = count = lambda self, **kw: None

    _Store().add(ids=["1"], documents=[FAKE["slack"]])
    assert seen[0]["ids"] == ["1"] and FAKE["slack"] not in repr(seen)


def test_configured_patterns_may_share_a_group_name(_config):
    (_config / "config.json").write_text(
        '{"secret_patterns": ["(?P<t>foo_[0-9]{6})", "(?P<t>bar_[0-9]{6})"]}'
    )
    assert redact("foo_123456 bar_654321") == "[redacted custom] [redacted custom]"


@pytest.mark.parametrize(
    "pattern",
    [r"(api_key)(=)(['\"])[^'\"]+\3", r"(a)?(?(1)b|c)", r"(k=)(?(+1)x|y)", "(a)?(?( \u0661)b|c)"],
)
def test_a_numbered_group_reference_fails_closed(_config, pattern):
    # "(?(+1)" and a non-ASCII digit compile only on Python <= 3.11; the guard rejects them first.
    import json

    (_config / "config.json").write_text(json.dumps({"secret_patterns": [pattern]}))
    with pytest.raises(SecretPatternsUnavailable):
        redact("api_key='bare-secret-value'")


# --- Values named as secrets (2026-11-07: a calcom env dump printed in a session) -------------

# A bare random value with no provider prefix, built at run time like FAKE.
BARE = "Q" + "w3rTy9Zx" * 3 + "Ab1Cd2Ef"
# Masked-looking secrets, also built at run time so a scanner reads no literal.
MASKED = "x" * 4 + "Actual" + "Secret" + "123"
A = "[redacted assignment]"


@pytest.mark.parametrize(
    "template",
    [
        "NEXTAUTH_SECRET={v}",
        "export EMAIL_SERVER_PASSWORD='{v}'",
        "  NEXTAUTH_SECRET: '{v}',",  # a JS object, as `node -e 'console.log(process.env)'` prints
        '{{"client_secret": "{v}"}}',
        '{{\\"password\\": \\"{v}\\"}}',  # a raw JSONL line: the quotes are escaped
        "db:\n  password: {v}\n",
        'connect(password="{v}")',
        "mysql --password={v} calcom",
        '"apiKey": "{v}"',
        "CALENDSO_ENCRYPTION_KEY = {v}",
        "GOOGLE_API_CREDENTIALS={v}",
        "DATABASE_URL: 'postgresql://calcom:{v}@localhost:5432/calcom'",
        "redis://default:{v}@cache:6379/0",
    ],
)
def test_a_value_named_as_a_secret_is_replaced_and_its_name_kept(template):
    out = redact(template.format(v=BARE))
    assert BARE not in out
    assert out == template.format(v=A)


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens=128000 bypass=Abcdef12345 SECRET_FILE=/run/secrets/calcom",
        'password = getpass()  token = os.environ["X"]  secret = self.secret',
        "NEXTAUTH_SECRET: rotated, password: compromised, PASSWORD=${DB_PASSWORD}",
        "api_key=<your key> token=*** password: changeme PASSWORD=$(bw get password db)",
        "password: authenticationrequired  credentials = default_credentials_provider",
        '{{"password": "{{{{ vault_db_password }}}}"}}'.format(),
        "postgres://palace:${PW}@db  https://example.org:8443/path",
        "the passwords: we rotated all of them at 06:15",
    ],
)
def test_references_placeholders_prose_and_other_names_are_left_alone(text):
    assert redact(text) is text


def test_a_key_naming_no_secret_does_not_swallow_one_that_follows():
    assert redact(f"user: password={BARE}") == f"user: password={A}"


def test_a_provider_token_keeps_its_own_placeholder_and_a_second_pass_changes_nothing():
    value = FAKE["github"]
    once = redact(f"GITHUB_TOKEN={value} NEXTAUTH_SECRET={BARE}")
    assert once == f"GITHUB_TOKEN={_placeholder('github', value)} NEXTAUTH_SECRET={A}"
    assert redact(once) is once


def test_a_real_backend_stores_an_assignment_placeholder(tmp_path):
    from mempalace.palace import get_collection

    col = get_collection(str(tmp_path / "palace"), create=True)
    col.upsert(
        documents=[f"env dump:\nNEXTAUTH_SECRET={BARE}\nNODE_ENV=production"],
        ids=["d1"],
        metadatas=[{"wing": "w", "room": "r", "note": f"DATABASE_URL=postgres://u:{BARE}@h/db"}],
    )
    got = col.get(ids=["d1"], include=["documents", "metadatas"])
    assert got["documents"] == [f"env dump:\nNEXTAUTH_SECRET={A}\nNODE_ENV=production"]
    assert BARE not in repr(got["metadatas"])


def test_a_key_inside_a_value_already_replaced_is_not_redacted_twice():
    text = f"PASSWORD={BARE}:token={BARE[::-1]} next"
    assert redact(text) == f"PASSWORD={A} next"


# Strong forms (a quoted value, or KEY=value with nothing around the "=") redact whatever the value
# looks like; the cases a cross-model review found leaking (2026-11-07).
@pytest.mark.parametrize(
    "text, expected",
    [
        ("PASSWORD=12345678901234567890", f"PASSWORD={A}"),
        ("password=hunter2", f"password={A}"),
        ("NEXTAUTH_SECRET=abcdefghijklmnopqrs", f"NEXTAUTH_SECRET={A}"),
        (f"PASSWORD={MASKED}", f"PASSWORD={A}"),
        ("PASSWORD=$ecr3t!x", f"PASSWORD={A}"),
        ("PASSWORD=Abcd1234;Efgh5678 next", f"PASSWORD={A} next"),
        ("PASSWORD=Abcd1234,Efgh5678 next", f"PASSWORD={A} next"),
        ("PASSWORD=Abcd1234(Efgh5678) next", f"PASSWORD={A} next"),
        ('password="Abcd1234\'xyz" next', f'password="{A}" next'),
        ('{"password":"Abcd1234\\u0041"}', f'{{"password":"{A}"}}'),
        ("PASSWORD=" + "Ab1" * 400 + " next", f"PASSWORD={A} next"),
        ('PASSWORD="' + "Ab1" * 400 + '" next', f'PASSWORD="{A}" next'),
        ("postgres://u:Abcd1234'xyz@db/app", f"postgres://u:{A}@db/app"),
        (f"postgres://u:{MASKED}@db/app", f"postgres://u:{A}@db/app"),
        ("postgres://u:" + "Ab1" * 100 + "@db/app", f"postgres://u:{A}@db/app"),
        (
            "db:\n  password: |\n    Abcd1234Efgh5678\n    more\n  user: x\n",
            f"db:\n  password: |\n{A}\n  user: x\n",
        ),
    ],
)
def test_strong_forms_redact_whatever_the_value_looks_like(text, expected):
    assert redact(text) == expected


def test_a_long_dotted_run_is_scanned_in_linear_time(scales_linearly):
    scales_linearly(lambda n: "a." * n + "=", redact, n=25_000)


@pytest.mark.parametrize(
    "text, expected",
    [
        ('password="Abcd1234\nEfgh5678" next', f'password="{A}" next'),
        ("password='Abcd1234\nEfgh5678' next", f"password='{A}' next"),
        (f"PASSWORD=${{VAR}}{MASKED} next", f"PASSWORD={A} next"),
        (f"PASSWORD=[redacted assignment]{MASKED} next", f"PASSWORD={A} next"),
        (f"PASSWORD=$(printf x){MASKED} next", f"PASSWORD={A} next"),
        (f"PASSWORD=${{VAR}},{MASKED} next", f"PASSWORD={A} next"),
        (f"PASSWORD=[redacted assignment];{MASKED} next", f"PASSWORD={A} next"),
        (f"PASSWORD=$(printf x)){MASKED} next", f"PASSWORD={A} next"),
        ('{\\"password\\":\\"Abcd1234\\\\\\"Efgh5678\\"}', '{\\"password\\":\\"' + A + '\\"}'),
        ('{\\"password\\":\\"Abcd\\\\\\\\1234\\"}', '{\\"password\\":\\"' + A + '\\"}'),
        (f'PASSWORD="[{MASKED}]"', f'PASSWORD="{A}"'),
        ("postgres://o'connor:Abcd1234Efgh5678@db/app", f"postgres://o'connor:{A}@db/app"),
        (
            f'password="{MASKED} and the quote never closes',
            f'password="{A} and the quote never closes',
        ),
    ],
)
def test_round_two_review_cases(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "unit",
    ["PASSWORD=${ ", 'password="x ', '\\"password\\":\\"x ', "PASSWORD=$("],
)
def test_adversarial_runs_of_keys_scan_in_linear_time(unit, scales_linearly):
    # Flow fbc43bb9: growth, not a wall-clock bound (the old 2 s bound failed under load and under coverage's tracer).
    scales_linearly(lambda n: unit * n, redact, n=6_250)


def test_references_and_masks_that_are_the_whole_value_are_kept():
    for text in (
        "PASSWORD=${DB_PASSWORD:-x} next",
        "PASSWORD=$(bw get password db) next",
        "PASSWORD=[REDACTED]",
        'PASSWORD="[redacted github sha256:0123abcd]"',
        "PASSWORD=<your key>",
    ):
        assert redact(text) is text, text


# The security-guidance review of the round-4 commit (2026-11-07).
@pytest.mark.parametrize(
    "text, expected",
    [
        ("postgres://u:p@ss/w0rd@db/app", f"postgres://u:{A}@db/app"),
        (
            "smtp://jp@example.org:Abcd1234Efgh@mail.example.org:587",
            f"smtp://jp@example.org:{A}@mail.example.org:587",
        ),
        ("postgres://u:changeme@db/app", f"postgres://u:{A}@db/app"),
        ("PASSWORD=$ecr3tValue next", f"PASSWORD={A} next"),
        (f'PASSWORD="[redacted {MASKED}]" next', f'PASSWORD="{A}" next'),
        (f"PASSWORD=[redacted-{MASKED}] next", f"PASSWORD={A} next"),
        ("PASSWORD=abc'def123 next", f"PASSWORD={A} next"),
        (
            "PASSWORD=Abcd\\\\1234\\nnext",
            f"PASSWORD={A}\\nnext",
        ),  # raw JSONL: a literal backslash, then \n
        ("PASSWORD=Abcd\\x1234 next", f"PASSWORD={A} next"),
        (f"PASSWORD=${{VAR}}'{MASKED} next", f"PASSWORD={A} next"),
        ("PASSWORD=Abcd1234'\\xSecret next", f"PASSWORD={A} next"),
        ("PASSWORD=Abcd1234''Secret next", f"PASSWORD={A} next"),
        ("PASSWORD=${VAR}'\\xSecret next", f"PASSWORD={A} next"),
        ("postgres://u:pa\\ss1234@db/app", f"postgres://u:{A}@db/app"),
        ("postgres://u:pa\\\\ss1234@db/app", f"postgres://u:{A}@db/app"),  # raw JSONL backslash
        ("smb://CORP\\jp:Secret1234@files/share", f"smb://CORP\\jp:{A}@files/share"),
        ("env X='PASSWORD=Abcd1234' next", f"env X='PASSWORD={A}' next"),
    ],
)
def test_security_review_cases(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "make",
    [
        lambda n: "a://" + "\\" * (2 * n) + "x",
        lambda n: "a://b:" * n,
        lambda n: "a://b:c" * n + "@",
        lambda n: "x://u:" + "p@" * (2 * n),
    ],
    ids=["backslashes", "heads", "heads-at", "at-runs"],
)
def test_runs_of_url_heads_scan_in_linear_time(make, scales_linearly):
    scales_linearly(make, redact, n=6_250)


def test_url_references_and_quoted_urls_keep_their_shape():
    assert redact("postgres://palace:${PW}@db postgres://u:$DB_PASS@db") == (
        "postgres://palace:${PW}@db postgres://u:$DB_PASS@db"
    )
    assert redact(f"'postgresql://calcom:{BARE}@localhost:5432/calcom',\\n") == (
        f"'postgresql://calcom:{A}@localhost:5432/calcom',\\n"
    )


def test_a_google_oauth_client_secret_is_redacted_and_a_bare_prefix_is_not():
    value = "GOC" + "SPX-" + "Ab3_" * 7
    assert redact(f"client secret {value} copied") == (
        f"client secret {_placeholder('google', value)} copied"
    )
    text = 'search for "GOCSPX-" with grep -F'
    assert redact(text) is text


@pytest.mark.parametrize(
    "value",
    [
        "xo" + "xb-1234-5678-" + "abcd" * 6,
        "xa" + "pp-1-A0B1C2D3E4-5678-" + "ab12" * 16,
        "xo" + "xe-1-" + "Zz09" * 10,
        "xo" + "xe.xoxp-1-" + "Qq77" * 10,
    ],
)
def test_every_slack_token_class_is_redacted(value):
    assert redact(f"token {value} end") == f"token {_placeholder('slack', value)} end"


def test_slack_placeholders_in_docs_are_left_alone():
    text = "paste the xoxb-your-token or the xapp-... from the app page"
    assert redact(text) is text


# --- 2026-11-11: the shapes queued after the 11-07..11-09 leaks -------------------------------
GOCSPX = "GOC" + "SPX-"


@pytest.mark.parametrize("tail", [24, 28, 29, 32])
def test_a_google_client_secret_of_any_tail_from_24_is_redacted(tail):
    value = GOCSPX + ("Ab3_9" * 8)[:tail]
    assert redact(f"secret {value} end") == f"secret {_placeholder('google', value)} end"


def test_a_google_client_secret_prefix_with_a_short_tail_is_left():
    text = "see " + GOCSPX + "abc in the docs"
    assert redact(text) is text


def _jwt():
    return "ey" + "JhbGciOiJIUzI1NiJ9" + ".ey" + "JzdWIiOiI0MmMxIiwiaWF0IjoxfQ" + "." + "s1G" * 14


@pytest.mark.parametrize("prefix", ["HA_TOKEN ", "Bearer ", "\\n", "token="])
def test_a_bare_jwt_is_redacted_wherever_it_is_printed(prefix):
    value = _jwt()
    out = redact(f"{prefix}{value} end")
    assert value not in out
    assert "[redacted jwt sha256:" in out or "[redacted assignment]" in out


def test_a_base64_json_blob_is_redacted_and_a_short_one_is_not():
    value = "ey" + "JpZCI6" + "IkFiYzEyMyIs" * 9
    assert redact(f"echo {value} | bw edit item x") == (
        f"echo {_placeholder('blob', value)} | bw edit item x"
    )
    text = "cursor eyJwYWdlIjoyfQ next"
    assert redact(text) is text


def test_an_otpauth_uri_is_redacted_whole():
    value = "otp" + "auth://totp/Acme:jp?secret=" + "JBSWY3DPEHPK3PXP" + "&issuer=Acme"
    assert redact(f"uri {value} done") == f"uri {_placeholder('otpauth', value)} done"


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "G-482913 is your Google verification code.",
            "G-[redacted code] is your Google verification code.",
        ),
        (
            "\\nG-482913 is your Google verification code.",
            "\\nG-[redacted code] is your Google verification code.",
        ),
        ("482913 is your Acme sign-in code", "[redacted code] is your Acme sign-in code"),
        ("Your verification code is 482913.", "Your verification code is [redacted code]."),
        ("Verification code: 4829", "Verification code: [redacted code]"),
    ],
)
def test_a_one_time_code_beside_its_words_is_redacted_without_a_hash(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "build 482913 is your build number",
        "in 2026 we shipped 123456 items",
        "a [redacted code] stays as it is",
    ],
)
def test_digits_without_code_words_are_left(text):
    assert redact(text) is text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Support PIN: 4821 thanks", "Support PIN: [redacted assignment] thanks"),
        ('{"pin": "4821"}', '{"pin": "[redacted assignment]"}'),
        ("PIN_CODE=123456", "PIN_CODE=[redacted assignment]"),
        ("accountPasscode: 90210", "accountPasscode: [redacted assignment]"),
    ],
)
def test_a_pin_of_digits_is_redacted(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text", ["pin=numpy", "pin: true", '{"pin": "latest"}', "spin: 1234", "pinned: 1234"]
)
def test_a_pin_name_without_digits_or_a_word_merely_containing_pin_is_left(text):
    assert redact(text) is text


def _bw_item():
    return {
        "object": "item",
        "id": "0f0f",
        "name": "Registrar",
        "notes": "recovery 1234-5678 and the old pw",
        "fields": [
            {"name": "API Key", "value": "k3yv4lu3", "type": 0},
            {"name": "Color", "value": "blue", "type": 0},
            {"name": "Recovery", "value": "rc0d3s", "type": 1},
            {"name": "Support PIN", "value": "4821", "type": 0},
            {"name": "Unset", "value": None, "type": 1},
        ],
        "login": {"username": "jp", "password": "pw", "totp": "JBSWY3DPEHPK3PXP"},
    }


def _assert_bw_item_redacted(out):
    for secret in ("recovery 1234-5678", "k3yv4lu3", "rc0d3s", "4821", "JBSWY3DPEHPK3PXP"):
        assert secret not in out
    assert "blue" in out and "Registrar" in out and '"jp"' in out.replace('\\"', '"')


def test_a_vault_item_has_its_notes_secret_fields_and_totp_redacted():
    import json

    out = redact(json.dumps(_bw_item()))
    _assert_bw_item_redacted(out)
    assert '"value": null' in out


def test_a_vault_item_inside_a_raw_jsonl_line_is_redacted_too():
    import json

    out = redact(json.dumps({"type": "tool_result", "content": json.dumps(_bw_item())}))
    _assert_bw_item_redacted(out)


def test_notes_outside_a_vault_item_are_left():
    text = '{"notes": "meeting notes are fine", "object": "page"}'
    assert redact(text) is text


def test_a_field_named_as_nothing_secret_and_not_hidden_is_left():
    text = '[{"name": "Color", "value": "blue", "type": 0}]'
    assert redact(text) is text


@pytest.mark.parametrize(
    "make",
    [
        lambda n: "eyJ-" * (8 * n),
        lambda n: "eyJaaaaaaaa." * (8 * n),
        lambda n: ("123456 is your " + "a" * 50 + " ") * (2 * n // 5),
        lambda n: '"name":"API Key","value":' * n,
        lambda n: "otpauth://" * (8 * n),
        lambda n: '\\"object\\":\\"item\\",\\"notes\\":' * n,
    ],
    ids=["jwt-heads", "jwt-dots", "code-phrases", "name-values", "otpauth", "escaped-items"],
)
def test_the_new_shapes_scan_long_adversarial_runs_in_linear_time(make, scales_linearly):
    # Flow fbc43bb9: growth from n to 8n (8n reaches the old fixed inputs), not a 2 s wall-clock bound
    scales_linearly(make, redact, n=625)


def test_a_second_pass_over_the_new_placeholders_changes_nothing():
    import json

    once = redact(json.dumps(_bw_item()) + " G-482913 is your Google verification code " + _jwt())
    assert redact(once) == once


# --- 2026-11-11 security review of #604 --------------------------------------------------------
def test_a_pretty_printed_vault_item_is_redacted_plain_and_in_a_jsonl_line():
    import json

    pretty = json.dumps(_bw_item(), indent=2)
    _assert_bw_item_redacted(redact(pretty))
    _assert_bw_item_redacted(redact(json.dumps({"type": "tool_result", "content": pretty})))


def test_a_hidden_field_with_type_before_value_is_redacted():
    text = '[{"name": "Recovery", "type": 1, "value": "rc0d3s"}]'
    assert redact(text) == '[{"name": "Recovery", "type": 1, "value": "[redacted assignment]"}]'
    shown = '[{"name": "Color", "type": 0, "value": "blue"}]'
    assert redact(shown) is shown


@pytest.mark.parametrize(
    "text, expected",
    [
        ("PIN: 1234 5678 thanks", "PIN: [redacted assignment] thanks"),
        ('{"pin": "12-34-56"}', '{"pin": "[redacted assignment]"}'),
        ("pin=4821-9930", "pin=[redacted assignment]"),
    ],
)
def test_a_grouped_pin_is_redacted_whole(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "make",
    [
        lambda n: ("eyJaaaa" * 57 + ".eyJ" + "b" * 7990 + " ") * (n // 1000),
        lambda n: '"name":' + "\\n " * n,
        lambda n: '"name": "x"' + " ," * n,
        lambda n: '\\"object\\":' + "\\t" * n,
    ],
    ids=["jwt-blocks", "escaped-newlines", "commas", "escaped-tabs"],
)
def test_review_adversarial_runs_scan_in_linear_time(make, scales_linearly):
    scales_linearly(make, redact, n=5_000)


# --- 2026-11-11 cross-model review of #604 (gpt-6.1-sol, round 1) -----------------------------
@pytest.mark.parametrize(
    "text, expected",
    [
        ("Your sign-in code is 482913.", "Your sign-in code is [redacted code]."),
        ("Your security code is 482913.", "Your security code is [redacted code]."),
        ("Your verification code:482913", "Your verification code:[redacted code]"),
        ("482913 IS YOUR VERIFICATION CODE", "[redacted code] IS YOUR VERIFICATION CODE"),
        ("Login code = 4829", "Login code = [redacted code]"),
    ],
)
def test_one_time_codes_in_either_order_and_any_case(text, expected):
    assert redact(text) == expected


def test_a_jwt_whose_payload_is_not_compact_json_is_redacted():
    value = "ey" + "JhbGciOiJIUzI1NiJ9" + ".e30." + "s1G" * 14
    assert redact(f"token {value} end") == f"token {_placeholder('jwt', value)} end"


def test_a_pretty_json_blob_is_redacted_and_a_long_path_is_not():
    import base64
    import json

    blob = base64.b64encode(json.dumps(_bw_item(), indent=2).encode()).decode()
    assert blob.startswith("ew")
    assert redact(f"echo {blob} | bw edit item x") == (
        f"echo {_placeholder('blob', blob)} | bw edit item x"
    )
    path = "see /var/n" + "ews/" + "abcd/" * 30 + " end"
    assert redact(path) is path


@pytest.mark.parametrize(
    "obj",
    [
        '{"type": 1, "name": "Recovery", "value": "rc0d3s"}',
        '{"value": "rc0d3s", "name": "Recovery", "type": 1}',
        '{"value": "rc0d3s", "type": 0, "name": "Backup Password"}',
        '{\\"type\\": 1, \\"name\\": \\"Recovery\\", \\"value\\": \\"rc0d3s\\"}',
    ],
)
def test_a_field_is_judged_by_its_siblings_in_any_order(obj):
    assert "rc0d3s" not in redact(f"[{obj}]")


@pytest.mark.parametrize(
    "text",
    [
        '[{"type": 0, "value": "blue", "name": "Color"}]',
        '{"type": 1, "value": "x1"}',
        '{"value": "abc", "type": 1} and later {"name": "Password"}',
    ],
)
def test_a_value_without_a_secret_sibling_in_its_own_object_is_left(text):
    assert redact(text) is text


def test_notes_after_a_sorted_item_object_key_are_redacted():
    import json

    out = redact(json.dumps(_bw_item(), sort_keys=True))
    _assert_bw_item_redacted(out)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("PIN: 4 8 2 1", "PIN: [redacted assignment]"),
        ("PIN: 4-8-2-1.", "PIN: [redacted assignment]."),
    ],
)
def test_a_pin_spelled_digit_by_digit_is_redacted(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("pin: 1234 5678 9012 3456 end", "pin: [redacted assignment] end"),
        ("pin=12345678901234", "pin=[redacted assignment]"),
    ],
)
def test_a_digit_run_longer_than_a_pin_is_replaced_whole(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "unit",
    [
        "eyJ-",
        "eyJaaaaaaaa.e",
        '{"value": "x", ',
        '"name": "a", "value": "b"} ',
        "is your " * 3 + "code ",
        "security code 1",
        "pin: 1 ",
    ],
)
def test_review_runs_scale_linearly(unit, scales_linearly):
    # Eight times the input; a quadratic scan would take ~64x (CPU time, Flow fbc43bb9)
    scales_linearly(lambda n: unit * n, redact, n=5_000)


# --- 2026-11-11 cross-model review of #604 (round 2) -------------------------------------------
@pytest.mark.parametrize(
    "build",
    [
        lambda n: "security code" + " " * n + "x",
        lambda n: "security code is" + " " * n + ":" + " " * n + "x",
        lambda n: "482913" + " is your" + " " * n + "x",
        lambda n: '{"value": "v"' + " " * n + "}",
    ],
)
def test_long_whitespace_runs_with_a_failing_suffix_scale_linearly(build, scales_linearly):
    scales_linearly(build, redact, n=5_000)


def test_notes_brought_near_their_item_by_a_shortened_password_are_redacted_in_one_pass():
    text = '{"object":"item","password":"' + "a" * 5000 + '","notes":"recovery material"}'
    once = redact(text)
    assert "recovery material" not in once
    assert redact(once) == once


# --- 2026-11-11 automated security review of e90f8f26 ------------------------------------------
@pytest.mark.parametrize(
    "text, secret",
    [
        ('[{"name": "API {Key}", "value": "k3yv4l", "type": 0}]', "k3yv4l"),
        ('[{"name": "Recovery", "value": "rc0d3s", "note": "a}b", "type": 1}]', "rc0d3s"),
        ('{"name": "API Key", "value": "trunc4ted"', "trunc4ted"),
        ('{\\"name\\": \\"API {Key}\\", \\"value\\": \\"k3yv4l\\"}', "k3yv4l"),
    ],
)
def test_a_brace_in_a_string_or_a_missing_brace_does_not_hide_a_field(text, secret):
    assert secret not in redact(text)


def test_a_blob_after_a_slash_is_redacted():
    value = "ey" + "JpZCI6" + "IkFiYzEyMyIs" * 9
    assert value not in redact(f"GET /api/{value} 200")


def test_a_field_cut_from_its_braces_still_finds_a_name_after_its_value():
    assert "x9y8z7" not in redact('..."value": "x9y8z7", "name": "API Key", "type": 0')


@pytest.mark.parametrize(
    "unit",
    [
        '"value": "a", "s": "{{{{{{{{{{{{", ',
        '"value": "a", "s": "}}}}}}}}}}}}", ',
        '"s": "{", "value": "b", "t": "}", ',
    ],
)
def test_braces_inside_strings_near_many_values_scale_linearly(unit, scales_linearly):
    scales_linearly(lambda n: unit * n, redact, n=1_000)


# --- 2026-11-11 cross-model review of #604 (round 3) and security review of db2ba399 ----------
def test_a_notes_cascade_past_the_pass_cap_fails_closed_and_is_a_fixed_point():
    text = '{"object":"item",' + ",".join('"notes":"' + "a" * 5000 + '"' for _ in range(10)) + "}"
    once = redact(text)
    assert "a" * 5000 not in once
    assert redact(once) == once


def test_a_field_brought_within_reach_by_shortened_siblings_is_redacted_in_one_call():
    tokens = ",".join('"token":"' + "b" * 1500 + '"' for _ in range(12))
    text = '{"name":"API Key",' + tokens + ',"value":"k3yv4l"}'
    once = redact(text)
    assert "k3yv4l" not in once
    assert redact(once) == once


def test_the_wide_pass_redacts_a_field_out_of_reach():
    cascade = (
        '{"object":"item",' + ",".join('"notes":"' + "a" * 5000 + '"' for _ in range(10)) + "}"
    )
    far = '{"name":"API Key",' + ",".join(f'"x{i}":"' + "c" * 200 + '"' for i in range(8))
    text = cascade + " " + far + ',"value":"k3yv4l"}'
    once = redact(text)
    assert "k3yv4l" not in once
    assert redact(once) == once


@pytest.mark.parametrize("escaped", [False, True])
def test_an_escaped_backslash_before_a_closing_quote_does_not_hide_a_field(escaped):
    import json

    obj = json.dumps({"name": "API Key", "note": "a" * 400 + "\\", "value": "k3yv4l", "type": 0})
    text = json.dumps({"content": obj}) if escaped else obj
    assert "k3yv4l" not in redact(text)


def test_any_secret_name_among_the_siblings_counts():
    text = '{"name": "Color", "label": "x", "name": "Password", "value": "s3cr3tv"}'
    assert "s3cr3tv" not in redact(text)


# --- 2026-11-11 cross-model review of #604 (round 4) -------------------------------------------
def test_the_wide_pass_finds_the_item_marker_once_not_per_notes_key(scales_linearly):
    cascade = (
        '{"object":"item",' + ",".join('"notes":"' + "a" * 5000 + '"' for _ in range(10)) + "}"
    )

    def run(text):
        out = redact(text)
        assert "a" * 5000 not in out

    scales_linearly(lambda n: '{"notes":"x"},' * n + cascade, run, n=2_000)


@pytest.mark.parametrize("escaped", [False, True])
def test_an_odd_escaped_quote_and_a_brace_in_a_string_do_not_hide_a_field(escaped):
    import json

    # The name sits beyond the 300-character fallback, so only a correct quote count finds it.
    obj = json.dumps(
        {"name": "API Key", "pad": "p" * 400, "note": 'say " then {', "value": "k3yv4l"}
    )
    text = json.dumps({"content": obj}) if escaped else obj
    assert "k3yv4l" not in redact(text)


@pytest.mark.parametrize(
    "body",
    [
        "Xq7" * 7 + "B",  # alphanumeric, as the key leaked on 2026-11-14 was
        "aB3_" * 5 + "c-D",  # token_urlsafe may use "_" and "-"
        "Mk" + "9z" * 30,  # a longer master key
        "q4" * 11,  # lower case and digits only
        "Q4" * 11,  # upper case and digits only
        "aB3_" * 30 + "x",  # past 100 characters
    ],
)
@pytest.mark.parametrize("before", ["api_key ", "Bearer ", "\\n", '"', "key: ", "KEY="])
@pytest.mark.parametrize("after", [" end", "@proxy.example:4000/v1", "@openssh.com.evil/v1"])
def test_a_litellm_key_is_redacted_wherever_it_is_printed(body, before, after):
    value = "sk-" + body
    out = redact(f"{before}{value}{after}")
    assert value not in out
    assert body[:8] not in out


@pytest.mark.parametrize(
    "text",
    [
        "pip install sk-learn-compatible-estimators-for-x",  # one case only: a kebab name
        "the task-ManagementDashboardOverview page",  # "sk-" inside a word
        "SK-" + "Q7" * 12,  # not the lower-case prefix
        "sk-" + "Ab1" * 6,  # 18 characters: shorter than any key
        "sk-" + "abcdefghij" * 3,  # letters of one case: a name, not a key
        "PubkeyAcceptedAlgorithms sk-ecdsa-sha2-nistp256@openssh.com,"
        "sk-ssh-ed25519-cert-v01@openssh.com",  # SSH key types
    ],
)
def test_text_that_only_resembles_a_litellm_key_is_left(text):
    assert redact(text) is text


def test_a_provider_key_keeps_its_own_kind_before_the_litellm_shape():
    for kind in ("anthropic", "openai"):
        value = FAKE[kind]
        assert redact(value) == _placeholder(kind, value)


@pytest.mark.parametrize(
    "value",
    [
        "sk-" + "A1" * 20 + "_" + "b2C" * 10,
        "sk-" + "A" * 40 + "_",  # letters of one case: only the openai shape takes it
        "sk-" + "Ab1" * 334 + "_",  # past the litellm shape's 1000
    ],
)
def test_a_long_key_with_punctuation_is_redacted_to_the_end_of_its_token(value):
    # The bare openai shape once stopped at "_" and left the rest of the key.
    out = redact(f"key {value} end")
    assert out == f"key {_placeholder('openai', value)} end"


def test_a_key_inside_a_longer_word_is_still_redacted():
    value = "sk-" + "Ab1" * 20 + "_"
    out = redact(f"prefix-{value} end")
    assert value not in out and "Ab1Ab1" not in out


@pytest.mark.parametrize(
    "make",
    [
        lambda n: " sk-" * n,
        lambda n: (" sk-" + "aB3-" * 400) * (n // 500),
        lambda n: "sk-" + "a" * (5 * n),
        lambda n: ("sk-" + "A" * 999 + "_") * (n // 333),
    ],
    ids=["sk-heads", "sk-dashed", "sk-long", "sk-blocks"],
)
def test_adversarial_sk_runs_scan_in_linear_time(make, scales_linearly):
    scales_linearly(make, redact, n=2_500)


# --- #619 slice 1: shapes without a vendor prefix, and vault-item needles -------------------------
# Synthetic values, built at run time (the issue's recipe); nothing here is a real credential.
SHAPE_TOKEN = "".join(_random.Random(619).sample(_string.ascii_letters + _string.digits, 32))
assert (
    any(c.isupper() for c in SHAPE_TOKEN)
    and any(c.islower() for c in SHAPE_TOKEN)
    and any(c.isdigit() for c in SHAPE_TOKEN)
)


def _ph(kind, value):
    return f"[redacted {kind} sha256:{hashlib.sha256(value.encode()).hexdigest()[:8]}]"


@pytest.mark.parametrize(
    "template",
    [
        "why: the key {t} looks live",  # a judge's free-text why
        "token={t}",
        "bare on a line\n{t}\nnext",
        '{{"type":"text","text":"x\\n{t}"}}',  # raw JSONL: right after a literal \n escape
    ],
)
def test_619_bare_mixed_token_is_redacted(template):
    out = redact(template.format(t=SHAPE_TOKEN))
    assert SHAPE_TOKEN not in out
    assert "[redacted" in out


def test_619_hex_runs_of_32_or_more_but_not_a_git_sha():
    rnd = _random.Random(32)
    h32 = "".join(rnd.choice("0123456789abcdef") for _ in range(32))
    h64 = "".join(rnd.choice("0123456789abcdef") for _ in range(64))
    sha1 = "".join(rnd.choice("0123456789abcdef") for _ in range(40))
    out = redact(f"k {h32} and {h64} and commit {sha1}")
    assert h32 not in out and h64 not in out
    assert _ph("hex", h32) in out and _ph("hex", h64) in out
    assert sha1 in out  # exactly 40 hex: a git sha, kept for recall


def test_619_quoted_secret_alphabet_is_redacted_but_paths_urls_times_are_not():
    q = "Ab3dEf+hJkLmNoP/q9"  # 18 chars, base64 alphabet, 3 classes
    out = redact(f'cfg "{q}" end')
    assert q not in out
    kept = [
        '"/home/jp/Projects/memorypalace/mempalace"',
        '"https://example.org/a/b/c/d/e"',
        '"2026-11-15T13:21:02.179Z"',
        '"mempalace.backends.postgres"',
        '"2026-11-12-plan-design.md"',
        '"just_a_long_snake_case_name"',
    ]
    for s in kept:
        assert redact(f"x {s} y") == f"x {s} y", s


def test_619_url_encoded_dsn_password_is_redacted():
    pw = "Ab%2Bcd%2F" + "1234xyzQ" * 2
    out = redact(f"DSN postgresql://palace:{pw}@localhost:5433/db")
    assert pw not in out and "Ab%2B" not in out


@pytest.mark.parametrize(
    "plain",
    [
        "drawer_palace_nemotron_references_d6daffa975cc887fcae92963",
        "see 2026-11-12-plan-design.md and /home/jp/Projects/memorypalace/tests",
        "SecretPatternsUnavailableErrorHandler raised",  # CamelCase, no digit
        "uuid 2ca17ab7-9efe-4c37-bc71-2a23568bc11c here",
        "Ordinary prose stays exactly as it was written, with no tokens in it.",
    ],
)
def test_619_negative_controls_unchanged(plain):
    assert redact(plain) == plain


def test_619_idempotent_on_new_kinds():
    rnd = _random.Random(7)
    hexrun = "".join(rnd.choice("0123456789abcdef") for _ in range(32))
    once = redact(f"a {SHAPE_TOKEN} b {hexrun}")
    assert SHAPE_TOKEN not in once and hexrun not in once
    assert redact(once) == once


# #619's own repetitive sample (Flow 5d700cc1), built at run time: a head and a repeated unit, 7 distinct
# characters. A person types a key like this; it is not a mask.
REPETITIVE = "Zx9" + "qW3e" * 8


@pytest.mark.parametrize(
    "template",
    [
        "why: the key {t} looks live",
        "bare on a line\n{t}\nnext",
        'cfg "{t}" end',
        '{{"type":"text","text":"x\\n{t}"}}',
    ],
)
def test_619_the_issues_repetitive_sample_is_redacted(template):
    out = redact(template.format(t=REPETITIVE))
    assert REPETITIVE not in out and "qW3eqW3e" not in out
    assert "[redacted" in out
    assert redact(out) == out


@pytest.mark.parametrize(
    "plain",
    [
        "mask " + "Ab1" * 8 + " here",  # one unit repeated from the start: a mask
        'cfg "' + "xX1" * 7 + '" end',
        # one letter is most of it: zero-heavy base64
        'blob "' + "A" * 12 + "Qb1" + "A" * 6 + "z9" + '" end',
        "filler " + "x" * 12 + "X1" * 4 + " end",
        "Ordinary prose with Version2 and HTTPServer3 and a 2026-12-22 date stays as written.",
    ],
)
def test_619_masks_and_prose_with_few_distinct_characters_are_kept(plain):
    assert redact(plain) == plain


# Review round 1 on #784: a WPA/WPA2 raw PSK is any 64 hex characters, and a person may choose one unit repeated.
# Repetition is not evidence of a mask: a run of 5+ distinct characters is taken whatever its period (a repeat of
# a unit of 4 or fewer characters has 4 or fewer distinct ones, which the distinct floor keeps, but for 64 hex).
WPA_REPEAT = ("dead" + "beef") * 8


@pytest.mark.parametrize(
    "value",
    [WPA_REPEAT, "Ab1Cd" * 5, "xY2zW7" * 4, "sk-" + "Ab1x9" * 6],
    ids=["wpa-psk-64-hex", "unit-5", "unit-6", "vendor-prefix-8-distinct"],
)
@pytest.mark.parametrize(
    "template",
    [
        "seen in the old router log: {v} yesterday",
        "bare on a line\n{v}\nnext",
        'cfg "{v}" end',
    ],
)
def test_784_a_repeated_unit_of_five_or_more_distinct_characters_is_redacted(value, template):
    out = redact(template.format(v=value))
    assert value not in out and "[redacted" in out
    assert redact(out) == out


# Oracle r2 on #784: a 64-hex raw PSK of 4 or fewer distinct characters is still a key a person may choose. At
# exactly 64 hex characters only a run of 1 or 2 distinct ones is a fill; every other run keeps the floor of 5.
IN_CONTEXT = pytest.mark.parametrize(
    "template",
    [
        "seen in the old router log: {v} yesterday",
        "bare on a line\n{v}\nnext",
        'cfg "{v}" end',
    ],
)


@pytest.mark.parametrize(
    "value",
    ["beef" * 16, "f00d" * 16, "a1b2" * 16, ("c0ffee" * 11)[:64]],
    ids=["3-distinct", "f00d", "4-distinct", "c0ffee"],
)
@IN_CONTEXT
def test_784_a_64_hex_key_of_three_or_four_distinct_characters_is_redacted(value, template):
    out = redact(template.format(v=value))
    assert value not in out and "[redacted" in out
    assert redact(out) == out


@pytest.mark.parametrize(
    "value",
    ["f" * 64, "ab" * 32, "a1b2" * 8, "a1b2" * 17, "Aa1b" * 6],
    ids=["one-character", "two-characters", "32-hex", "68-hex", "not-hex"],
)
@IN_CONTEXT
def test_784_fills_and_other_runs_under_five_distinct_characters_are_kept(value, template):
    plain = template.format(v=value)
    assert redact(plain) == plain


@IN_CONTEXT
def test_784_a_64_hex_key_that_is_exactly_half_one_character_is_redacted(template):
    value = "0" * 32 + ("dead" + "beef") * 4
    out = redact(template.format(v=value))
    assert value not in out and "[redacted" in out
    assert redact(out) == out


# Review on #784 (CodeRabbit at f3fc2ba1): a run with a short prefix is judged by the body after it alone. A
# prefix of the body's most common letter must not make the whole run read as filler, and a prefix before a mask
# keeps the mask. Neither value has 8 distinct characters, so the prefix check decides both (no vendor prefix).
PREFIX_HIDES_BODY = "a" * 8 + "-" + "a" * 9 + "B1cd" * 3
PREFIX_BEFORE_MASK = "ab-" + "Ab1" * 7


@pytest.mark.parametrize(
    "template",
    [
        "seen in the old router log: {v} yesterday",
        "bare on a line\n{v}\nnext",
        'cfg "{v}" end',
    ],
)
def test_784_a_prefixed_run_is_judged_by_its_body_alone(template):
    out = redact(template.format(v=PREFIX_HIDES_BODY))
    assert PREFIX_HIDES_BODY not in out and "[redacted" in out
    assert redact(out) == out
    kept = template.format(v=PREFIX_BEFORE_MASK)
    assert redact(kept) == kept


# The limits of the few-distinct rule, one case on each side (Oracle r2 on #784). No value is 64 hex characters.
@pytest.mark.parametrize(
    "kept, taken",
    [
        # one character is exactly half of a run of 5 distinct: kept; one less than half: taken
        ("A" * 12 + "Qb1z" * 3, "A" * 11 + "Qb1z" * 3),
        # a prefix has at most 8 letters: with 9 the whole run is judged, and it is no mask
        ("abcdabcd-" + "Ab1" * 7, "abcdabcda-" + "Ab1" * 7),
        # a prefix ends in "-" or "_": without one the whole run is judged
        ("abcdabcd_" + "1bA" * 5, "abcdabcd" + "1bA" * 5),
        # 7 distinct characters can read as filler (one is half the run); 8 never do
        ("A" * 14 + "Qb1z9x", "A" * 14 + "Qb1z9xw"),
    ],
    ids=["exactly-half", "prefix-length", "prefix-separator", "seven-distinct"],
)
def test_784_the_limits_of_the_few_distinct_rule(kept, taken):
    assert len(set(kept)) < 8
    plain = f"seen in the old router log: {kept} yesterday"
    assert redact(plain) == plain
    out = redact(f"seen in the old router log: {taken} yesterday")
    assert taken not in out and "[redacted token" in out


def test_619_long_low_distinct_runs_are_judged_in_linear_time(scales_linearly):
    out = redact("a " + "Zx9" + "qW3e" * 5000 + " b")
    assert "qW3eqW3e" not in out
    scales_linearly(lambda n: "Zx9" + "qW3e" * n, redact, n=5_000)  # taken: head, then a unit
    # taken: 8 distinct, the floor decides
    scales_linearly(lambda n: "sk-" + "Ab1x9" * n, redact, n=5_000)
    # kept: the prefix check judges the body
    scales_linearly(lambda n: "ab-" + "Ab1" * n, redact, n=5_000)


# The vault needle: config names vault item ids; the values are fetched in process, never on disk.
VAULT_VALUE = "hunt" + "erpass"  # lower case only: no shape rule can catch it


@pytest.fixture(autouse=True)
def _fresh_vault_cache(monkeypatch):
    """Each test starts with no last-good vault value and no refresher thread, and leaves none. Item
    revisions never come from a real vault CLI copy: each read reports new ones, so every refresh here
    fetches every item (the revision gate itself: test_redact_needle_seed.py)."""
    import itertools

    import mempalace.redact as R

    reads = itertools.count()

    def revisions(ids):
        n = next(reads)
        return {i: f"rev-{n}" for i in ids}

    monkeypatch.setattr(R, "_vault_revisions", revisions)
    R.stop_vault_refresher()
    R._vault_values.clear()
    R._seeded.clear()
    R._rev_seen.clear()
    yield
    R.stop_vault_refresher()
    R._vault_values.clear()
    R._seeded.clear()
    R._rev_seen.clear()
    R._cache["key"] = None
    R._cache["expires_at"] = None


@pytest.fixture
def _vault(_config, monkeypatch):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "item-0001", "label": "example-shared"}]})
    )
    calls = []

    def fake_fetch(item_id):
        calls.append(item_id)
        return VAULT_VALUE

    monkeypatch.setattr(R, "_vault_fetch", fake_fetch)
    R._cache["key"] = None
    return calls


def test_619_vault_needle_redacts_the_value_on_word_boundaries(_vault, _config):
    out = redact(f"wifi pw {VAULT_VALUE}, and {VAULT_VALUE}1 and x{VAULT_VALUE}x")
    assert out.startswith("wifi pw [redacted vault example-shared],")
    assert f"x{VAULT_VALUE}x" in out  # inside a longer word: not this value
    assert _vault == ["item-0001"]
    assert VAULT_VALUE not in (_config / "config.json").read_text()


def test_619_vault_needle_fails_closed(_config, monkeypatch):
    import mempalace.redact as R

    (_config / "config.json").write_text(
        '{"secret_vault_items": [{"id": "item-0001", "label": "x"}]}'
    )

    def broken(item_id):
        raise SecretPatternsUnavailable("vault locked")

    monkeypatch.setattr(R, "_vault_fetch", broken)
    R._cache["key"] = None
    with pytest.raises(SecretPatternsUnavailable):
        redact("anything")


@pytest.mark.parametrize(
    "body",
    [
        '{"secret_vault_items": "x"}',
        '{"secret_vault_items": [{"id": "a"}]}',
        '{"secret_vault_items": [{"id": "a", "label": "Bad Label!"}]}',
    ],
)
def test_619_vault_items_config_must_be_well_formed(_config, body):
    import mempalace.redact as R

    (_config / "config.json").write_text(body)
    R._cache["key"] = None
    with pytest.raises(SecretPatternsUnavailable):
        redact("anything")


def test_619_long_runs_are_redacted_whole_and_fast(scales_linearly):
    rnd = _random.Random(5000)
    alpha = _string.ascii_letters + _string.digits
    long_tok = "".join(rnd.choice(alpha) for _ in range(5000))
    long_hex = "".join(rnd.choice("0123456789abcdef") for _ in range(3000))
    out = redact(f"a {long_tok} b {long_hex} c")
    assert long_tok[:50] not in out and long_tok[-50:] not in out
    assert long_hex[:50] not in out
    # 300 KB of prose and one long single-class run at 8n; growth, not a 5 s wall clock (Flow fbc43bb9)
    scales_linearly(lambda n: ("word " * n) + "x" * (5 * n // 2), redact, n=5_000)


def test_619_a_git_sha_in_any_case_is_kept():
    rnd = _random.Random(40)
    sha = "".join(rnd.choice("0123456789abcdefABCDEF") for _ in range(40))
    assert redact(f"commit {sha} and '{sha}'") == f"commit {sha} and '{sha}'"


def test_619_vault_value_whitespace_is_kept_exactly(_config, monkeypatch):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "sp"}]})
    )
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: " " + VAULT_VALUE + " ")
    R._cache["key"] = None
    out = redact(f"pw: {VAULT_VALUE} done")  # the stored value has spaces round it
    assert "[redacted vault sp]" in out and VAULT_VALUE not in out


def test_619_vault_fetch_keeps_inner_and_edge_spaces(monkeypatch):
    import subprocess as _sp

    import mempalace.redact as R

    class Done:
        returncode, stdout = 0, b"  two words  \n"

    monkeypatch.setattr(_sp, "run", lambda *a, **k: Done())
    assert R._vault_fetch("i") == "  two words  "


def test_619_vault_values_refresh_after_the_ttl_and_a_failed_refresh_keeps_the_last_good(
    _config, monkeypatch
):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "rot"}]})
    )
    state = {"value": VAULT_VALUE, "now": 1000.0}
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: state["value"])
    monkeypatch.setattr(R.time, "monotonic", lambda: state["now"])
    R._cache["key"] = None
    assert "[redacted vault rot]" in redact(f"a {VAULT_VALUE} b")
    rotated = "rotat" + "edpass"
    state["value"] = rotated
    state["now"] += R._VAULT_TTL + 1  # no config change: only the TTL
    assert "[redacted vault rot]" in redact(f"a {rotated} b")

    def locked(_i):
        raise SecretPatternsUnavailable("vault answered rc 1, empty")

    # Sen 00:26 Tue (0ce300be): one bw timeout must not refuse every write. The refresh fails, the
    # last good value stays, and it is still matched, on this call and the next.
    monkeypatch.setattr(R, "_vault_fetch", locked)
    state["now"] += R._VAULT_TTL + 1
    assert redact(f"a {rotated} b") == "a [redacted vault rot] b"
    state["now"] += 3 * R._VAULT_TTL
    assert redact(f"a {rotated} b") == "a [redacted vault rot] b"
    assert R.vault_status() == [("rot", pytest.approx(4 * R._VAULT_TTL + 1))]

    # Kept only for _VAULT_MAX_KEEP after the last good fetch: a day-long outage fails closed again.
    state["now"] += R._VAULT_MAX_KEEP
    with pytest.raises(SecretPatternsUnavailable, match="past the 86400 s limit"):
        redact("anything")
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: rotated)  # the vault answers again
    assert redact(f"a {rotated} b") == "a [redacted vault rot] b"
    monkeypatch.setattr(R, "_vault_fetch", locked)

    # An item with no good value still fails closed, and so does every write while it is listed.
    (_config / "config.json").write_text(
        _json.dumps(
            {"secret_vault_items": [{"id": "i", "label": "rot"}, {"id": "j", "label": "new"}]}
        )
    )
    with pytest.raises(SecretPatternsUnavailable, match="vault item new"):
        redact("anything")
    with pytest.raises(SecretPatternsUnavailable):
        redact("anything")

    # An item taken out of the config leaves the cache: listed again, it needs a good fetch first.
    (_config / "config.json").write_text(_json.dumps({"secret_vault_items": []}))
    assert redact(f"a {rotated} b") == f"a {rotated} b"
    assert R._vault_values == {}
    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "rot"}]})
    )
    with pytest.raises(SecretPatternsUnavailable, match="vault item rot"):
        redact("anything")


def test_619_refresh_vault_needles_reports_ok_kept_and_none(_config, monkeypatch):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps(
            {"secret_vault_items": [{"id": "a", "label": "good"}, {"id": "b", "label": "flaky"}]}
        )
    )
    answers = {"a": VAULT_VALUE, "b": "flaky" + "secret"}
    monkeypatch.setattr(R, "_vault_fetch", lambda i: answers[i])
    assert R.refresh_vault_needles() == {"good": "ok", "flaky": "ok"}

    def flaky(i):
        if i == "b":
            raise SecretPatternsUnavailable("vault unreachable (TimeoutExpired)")
        return answers[i]

    monkeypatch.setattr(R, "_vault_fetch", flaky)
    report = R.refresh_vault_needles()
    assert report["good"] == "ok"
    assert report["flaky"].startswith("kept (") and "TimeoutExpired" in report["flaky"]
    assert "flakysecret" not in repr(report)
    assert redact("x flakysecret y") == "x [redacted vault flaky] y"

    R._vault_values.clear()
    report = R.refresh_vault_needles()
    assert report["flaky"].startswith("none: ") and report["good"] == "ok"

    R._vault_values["b"] = ("flaky" + "secret", R.time.monotonic() - R._VAULT_MAX_KEEP - 5)
    report = R.refresh_vault_needles()
    assert report["flaky"].startswith("expired (")


def test_619_compiled_patterns_never_serve_a_needle_past_the_max_keep(_config, monkeypatch):
    """xreview r1 #1, #6: a refresher that keeps failing, and nothing invalidates the compiled patterns
    (no config change, no new value): crossing _VAULT_MAX_KEEP alone must fail the write closed."""
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "old"}]})
    )
    clock = {"now": 1000.0}
    calls = []

    def fetch(_i):
        calls.append(clock["now"])
        if len(calls) > 1:
            raise SecretPatternsUnavailable("vault unreachable (TimeoutExpired)")
        return VAULT_VALUE

    monkeypatch.setattr(R, "_vault_fetch", fetch)
    monkeypatch.setattr(R.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(R, "_refresher_alive", lambda: True)  # running, and failing every fetch
    R._cache["key"] = None
    assert redact(f"pw {VAULT_VALUE}") == "pw [redacted vault old]"
    clock["now"] += R._VAULT_MAX_KEEP - 1  # inside the cap: compiled patterns, no fetch
    assert redact(f"pw {VAULT_VALUE}") == "pw [redacted vault old]"
    assert len(calls) == 1
    clock["now"] += 2  # past it; the config and the cache are untouched
    with pytest.raises(SecretPatternsUnavailable, match="past the 86400 s limit"):
        redact("anything")


def test_619_a_failing_fetch_that_crosses_the_max_keep_fails_closed(_config, monkeypatch):
    """xreview r1 #2: the age is measured after the failed fetch, not before it."""
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "slow"}]})
    )
    clock = {"now": 1000.0}
    monkeypatch.setattr(R.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: VAULT_VALUE)
    R._cache["key"] = None
    assert redact(f"pw {VAULT_VALUE}") == "pw [redacted vault slow]"

    def slow_timeout(_i):
        clock["now"] += 30  # bw's 30 s timeout runs out
        raise SecretPatternsUnavailable("vault unreachable (TimeoutExpired)")

    monkeypatch.setattr(R, "_vault_fetch", slow_timeout)
    clock["now"] += R._VAULT_MAX_KEEP - 10  # 10 s inside the cap when the fetch starts
    with pytest.raises(SecretPatternsUnavailable, match="past the"):
        redact("anything")


def test_619_a_slow_fetch_cannot_carry_another_needle_past_the_max_keep(_config, monkeypatch):
    """xreview r2 #1: item A is accepted 10 s inside the cap, then item B's first fetch takes 30 s.
    The finished set holds an over-age needle: this write fails closed, and the next fetches A again."""
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps(
            {"secret_vault_items": [{"id": "a", "label": "aged"}, {"id": "b", "label": "fresh"}]}
        )
    )
    clock = {"now": 100000.0}
    fetched = []

    def fetch(i):
        fetched.append(i)
        if i == "b":
            clock["now"] += 30  # a slow but good answer
            return "fresh" + "secret"
        raise SecretPatternsUnavailable("vault unreachable (TimeoutExpired)")

    monkeypatch.setattr(R.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(R, "_vault_fetch", fetch)
    monkeypatch.setattr(R, "_refresher_alive", lambda: True)
    R._vault_values["a"] = (VAULT_VALUE, clock["now"] - R._VAULT_MAX_KEEP + 10)
    R._cache["key"] = None
    with pytest.raises(SecretPatternsUnavailable, match="while the needles reloaded"):
        redact("anything")
    assert fetched == ["b"]  # A was accepted from the cache, then aged out during B's fetch
    with pytest.raises(SecretPatternsUnavailable, match="vault item aged"):
        redact("anything")  # the next write fetches A, and A's vault is down: still closed
    assert fetched[-1] == "a"


def test_619_a_refresh_stopped_while_it_waits_to_publish_keeps_nothing(_config, monkeypatch):
    """xreview r2 #2: the refresh has its values and waits for _lock; the stop lands meanwhile."""
    import json as _json
    import threading as _threading

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "late"}]})
    )
    fetched = _threading.Event()

    def fetch(_i):
        fetched.set()
        return VAULT_VALUE

    monkeypatch.setattr(R, "_vault_fetch", fetch)
    stop = _threading.Event()
    out = {}
    with R._lock:  # the write lock is busy
        t = _threading.Thread(target=lambda: out.update(R.refresh_vault_needles(stop)))
        t.start()
        assert fetched.wait(5)
        t.join(0.2)  # it has its value and is waiting for the lock
        assert t.is_alive()
        stop.set()  # as stop_vault_refresher() does, under _lock
    t.join(5)
    assert R._vault_values == {}
    assert out == {"late": "not kept: the refresher was stopped"}


def test_619_an_older_fetch_never_replaces_a_newer_one():
    """xreview r1 #3: publication keeps the newest fetch, whatever order the fetches finish in."""
    import mempalace.redact as R

    with R._lock:
        assert R._publish("i", "newer" + "value", 200.0) is True
        assert R._publish("i", "older" + "value", 100.0) is False
        assert R._vault_values["i"] == ("newer" + "value", 200.0)


def test_619_a_stopped_refresher_stays_tracked_and_keeps_nothing(_config, monkeypatch):
    """xreview r1 #4: a stop that times out leaves the thread tracked (no second one starts), and the
    fetch it was stuck in is not kept when it returns."""
    import json as _json
    import threading as _threading
    import time as _time

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "late"}]})
    )
    entered, release = _threading.Event(), _threading.Event()

    def stuck(_i):
        entered.set()
        release.wait(10)
        return VAULT_VALUE

    monkeypatch.setattr(R, "_vault_fetch", stuck)
    try:
        assert R.start_vault_refresher(interval=3600) is True
        assert entered.wait(5)
        assert R.stop_vault_refresher(timeout=0.1) is False
        assert R._refresher_alive() is False  # told to stop: writes no longer trust it
        assert R.start_vault_refresher(interval=3600) is False  # still tracked
        release.set()
        assert R.stop_vault_refresher(timeout=5) is True
        assert R._vault_values == {}
        assert R.start_vault_refresher(interval=3600) is True
        deadline = _time.monotonic() + 5
        while "i" not in R._vault_values and _time.monotonic() < deadline:
            _time.sleep(0.01)
        assert R._vault_values["i"][0] == VAULT_VALUE
    finally:
        release.set()
        R.stop_vault_refresher()


def test_619_a_vault_failure_carries_no_chained_exception(monkeypatch):
    """xreview r1 #5: an undecodable answer's UnicodeDecodeError holds the answer's bytes, and a
    TimeoutExpired the CLI's output; neither may ride along as __cause__ or __context__."""
    import subprocess as _sp

    import mempalace.redact as R

    class Undecodable:
        returncode, stdout = 0, b"\xffsecret-bytes"

    monkeypatch.setattr(_sp, "run", lambda *a, **k: Undecodable())
    for fn in (R._vault_fetch, lambda i: R._fetch_checked(i, "x")):  # each layer on its own
        with pytest.raises(SecretPatternsUnavailable) as e1:
            fn("i")
        assert e1.value.__cause__ is None and e1.value.__context__ is None

    def timeout(*a, **k):
        raise _sp.TimeoutExpired(a[0], 30, output=b"partial-secret")

    monkeypatch.setattr(_sp, "run", timeout)
    for fn in (R._vault_fetch, lambda i: R._fetch_checked(i, "x")):
        with pytest.raises(SecretPatternsUnavailable, match=r"TimeoutExpired") as e2:
            fn("i")
        assert e2.value.__cause__ is None and e2.value.__context__ is None
    assert "secret" not in str(e1.value) + str(e2.value)


def test_619_with_the_refresher_running_a_write_never_waits_on_the_vault(_config, monkeypatch):
    import json as _json
    import threading as _threading
    import time as _time

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "fast"}]})
    )
    release = _threading.Event()
    calls = {"n": 0, "threads": set()}

    def fetch(_i):
        calls["n"] += 1
        calls["threads"].add(_threading.current_thread().name)
        if calls["n"] > 1:
            release.wait(10)  # every fetch after the first hangs, like a stuck bw
        return VAULT_VALUE

    monkeypatch.setattr(R, "_vault_fetch", fetch)
    try:
        assert R.start_vault_refresher(interval=0.05) is True
        assert R.start_vault_refresher(interval=0.05) is False  # one per process
        deadline = _time.monotonic() + 5
        while not R._vault_values and _time.monotonic() < deadline:
            _time.sleep(0.01)
        while calls["n"] < 2 and _time.monotonic() < deadline:
            _time.sleep(0.01)
        assert calls["n"] >= 2  # the refresher is now stuck inside a fetch
        # far past the TTL: without the refresher this write would fetch, and hang
        real = _time.monotonic
        monkeypatch.setattr(R.time, "monotonic", lambda: real() + 10 * R._VAULT_TTL)
        R._cache["key"] = None
        t0 = real()
        assert redact(f"pw {VAULT_VALUE}") == "pw [redacted vault fast]"
        assert real() - t0 < 2
        assert calls["threads"] == {"mempalace-vault-refresh"}
    finally:
        release.set()
        R.stop_vault_refresher()


def test_619_vault_needle_in_raw_jsonl_and_json_escaped(_config, monkeypatch):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "js"}]})
    )
    tricky = 'hunt"er\\pass'  # a quote and a backslash: JSON escapes them
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: tricky)
    R._cache["key"] = None
    raw_jsonl = '{"text": "line one\\n' + VAULT_VALUE + '"}'
    for text in (
        "plain " + tricky + " end",
        _json.dumps({"text": "pw " + tricky}),  # JSON-escaped once
        _json.dumps({"line": _json.dumps({"text": "pw " + tricky})}),  # twice
    ):
        out = redact(text)
        assert "[redacted vault js]" in out, text
        assert "hunt" not in out
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: VAULT_VALUE)
    R._cache["key"] = None
    assert VAULT_VALUE not in redact(raw_jsonl)  # right after a literal \n escape


def test_619_vault_value_with_too_short_a_core_fails_closed(_config, monkeypatch):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "pad"}]})
    )
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: "   abc   ")
    R._cache["key"] = None
    with pytest.raises(SecretPatternsUnavailable):
        redact("abc")


def test_619_vault_fetch_keeps_carriage_returns_through_a_real_subprocess(tmp_path, monkeypatch):
    import mempalace.redact as R

    fake = tmp_path / "bw"
    fake.write_text("#!/bin/sh\nprintf 'alpha\\rbeta\\n'\n")
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert R._vault_fetch("i") == "alpha\rbeta"


def test_619_vault_needle_matches_utf8_kept_json(_config, monkeypatch):
    import json as _json

    import mempalace.redact as R

    (_config / "config.json").write_text(
        _json.dumps({"secret_vault_items": [{"id": "i", "label": "u8"}]})
    )
    value = "\u00e9" + '"passw'
    monkeypatch.setattr(R, "_vault_fetch", lambda _i: value)
    R._cache["key"] = None
    for text in (
        _json.dumps({"text": value}, ensure_ascii=False),
        _json.dumps({"text": value}),
        _json.dumps({"line": _json.dumps({"text": value}, ensure_ascii=False)}, ensure_ascii=False),
    ):
        out = redact(text)
        assert "[redacted vault u8]" in out and "passw" not in out, text


def test_619_an_all_digit_run_is_a_number_not_hex():
    digits = "0123456789" * 6
    assert redact(f"n {digits} m") == f"n {digits} m"


def test_619_metadata_hash_and_id_fields_keep_their_value_but_text_fields_do_not():
    rnd = _random.Random(64)
    h = "".join(rnd.choice("0123456789abcdef") for _ in range(64))
    meta = {
        "content_hash": h,
        "source_dir_ino": h,
        "drawer_id": SHAPE_TOKEN,
        "aaak_source": f"cfg {SHAPE_TOKEN} and {h}",
        "entities": [SHAPE_TOKEN],
    }
    out = redact_metadatas(meta)
    assert out["content_hash"] == h and out["source_dir_ino"] == h
    # an identifier under an id key keeps its value against the broad shapes (2026-11-17: identity
    # fields are judged by the strong passes only)
    assert out["drawer_id"] == SHAPE_TOKEN
    assert SHAPE_TOKEN not in out["aaak_source"] and h not in out["aaak_source"]
    assert SHAPE_TOKEN not in out["entities"][0]  # an extracted entity is not an id field


def test_619_the_id_field_exemption_is_narrow():
    out = redact_metadatas(
        {
            "hashtag_notes": SHAPE_TOKEN,  # "hash" inside a word, not a suffix
            "content_hash": {"nested": SHAPE_TOKEN},  # nested under an id-named key
            "drawer_id": f"free text {SHAPE_TOKEN}",  # whitespace: free text, not an id
            "row_ids": [SHAPE_TOKEN],  # a list under an id-named key
        }
    )
    for k in out:
        assert SHAPE_TOKEN not in str(out[k]), k


def test_619_the_exemption_never_reaches_nested_values_or_lookalike_keys():
    rnd = _random.Random(65)
    h = "".join(rnd.choice("0123456789abcdef") for _ in range(64))
    out = redact_metadatas(
        {
            "recipe": {"aaak_source": SHAPE_TOKEN, "entities": [SHAPE_TOKEN], "inner_hash": h},
            "shadow": SHAPE_TOKEN,
            "hashtags": h,
            "drawer_id": SHAPE_TOKEN,
        }
    )
    assert out["drawer_id"] == SHAPE_TOKEN  # an identity field: strong passes only (2026-11-17)
    s = str({k: v for k, v in out.items() if k != "drawer_id"})
    assert SHAPE_TOKEN not in s
    assert out["hashtags"] != h  # "hashtags" is not a digest field
    assert out["recipe"]["inner_hash"] == h  # a whole-hex value under a digest key, at any depth


def test_619_a_list_of_digests_under_a_digest_key_is_kept():
    rnd = _random.Random(66)
    hs = ",".join("".join(rnd.choice("0123456789abcdef") for _ in range(64)) for _ in range(3))
    assert redact_metadatas({"content_hash": hs})["content_hash"] == hs
    assert (
        redact_metadatas({"content_hash": hs + "," + SHAPE_TOKEN})["content_hash"]
        != hs + "," + SHAPE_TOKEN
    )


def test_619_a_key_with_a_trailing_newline_is_not_a_digest_field():
    h = "0123456789abcdef" * 4
    assert redact_metadatas({"content_hash\n": h})["content_hash\n"] != h


# --- PEM private keys (2026-11-17: 4 distinct OpenSSH private keys found in drawers; no rule took them)

_HEAD = "-----" + "BEGIN OPENSSH " + "PRIVATE KEY-----"
_END = "-----" + "END OPENSSH " + "PRIVATE KEY-----"


def _pem_lines(seed=7, n=6):
    rnd = _random.Random(seed)
    alpha = _string.ascii_letters + _string.digits + "+/"
    return ["".join(rnd.choice(alpha) for _ in range(70)) for _ in range(n)]


@pytest.mark.parametrize(
    "sep",
    ["\n", "\\n", "\\\\n", "\r\n", "\\r\\n", "\\\\r\\\\n"],
    ids=["newlines", "json-escaped", "json-escaped-twice", "crlf", "crlf-json", "crlf-json-twice"],
)
def test_a_pem_private_key_block_becomes_one_placeholder(sep):
    lines = _pem_lines()
    block = sep.join([_HEAD, *lines, _END])
    out = redact(f"cat key{sep}{block}{sep}next")
    assert all(ln not in out for ln in lines) and "BEGIN OPENSSH" not in out
    assert out.startswith(f"cat key{sep}[redacted pem sha256:") and out.endswith(f"]{sep}next")
    assert redact(out) == out


def test_a_pem_key_without_its_end_line_is_still_taken_and_the_prose_after_it_stays():
    lines = _pem_lines(seed=8)
    prose = "Please keep this paragraph intact\nand this second line too"
    out = redact("\n".join([_HEAD, *lines]) + "\n" + prose)
    assert all(ln[:20] not in out for ln in lines)
    assert out.startswith("[redacted pem sha256:") and out.endswith("\n" + prose)


def test_a_traditional_encrypted_key_is_taken_with_its_preamble():
    lines = _pem_lines(seed=9, n=4)
    head = "-----" + "BEGIN RSA " + "PRIVATE KEY-----"
    end = "-----" + "END RSA " + "PRIVATE KEY-----"
    block = "\n".join(
        [head, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC,0123ABCD", "", *lines, end]
    )
    out = redact(block + "\nafter")
    assert all(ln not in out for ln in lines) and "DEK-Info" not in out
    assert out.startswith("[redacted pem sha256:") and out.endswith("]\nafter")


def test_pkcs8_encrypted_and_narrow_wrapping_are_taken():
    head = "-----" + "BEGIN ENCRYPTED " + "PRIVATE KEY-----"
    end = "-----" + "END ENCRYPTED " + "PRIVATE KEY-----"
    rnd = _random.Random(10)
    alpha = _string.ascii_letters + _string.digits + "+/"
    lines = ["".join(rnd.choice(alpha) for _ in range(32)) for _ in range(8)]  # wrapped at 32
    out = redact("\n".join([head, *lines, end]))
    assert all(ln not in out for ln in lines)
    assert out.startswith("[redacted pem sha256:") and out.endswith("]")


def test_a_provider_shaped_run_inside_a_key_body_is_part_of_the_key():
    lines = _pem_lines(seed=11)
    lines[2] = FAKE["aws"] + lines[2][: 70 - len(FAKE["aws"])]
    out = redact("\n".join([_HEAD, *lines, _END]))
    assert "[redacted aws" not in out and FAKE["aws"] not in out
    assert out.startswith("[redacted pem sha256:") and out.count("[redacted") == 1


def test_a_mention_of_the_header_alone_is_left_as_it_is():
    text = f"The file starts with {_HEAD} and then the key body."
    assert redact(text) == text


def test_a_line_numbered_view_of_a_key_is_taken():
    lines = _pem_lines(seed=12)
    rows = [_HEAD, *lines, _END]
    for fmt in ("{n:>6}\t{row}", "{n:>6}→{row}"):
        text = "\n".join(fmt.format(n=n, row=row) for n, row in enumerate(rows, 1))
        out = redact(text)
        assert all(ln not in out for ln in lines), fmt


def test_a_pgp_private_key_block_is_taken():
    lines = _pem_lines(seed=13, n=5)
    head = "-----" + "BEGIN PGP " + "PRIVATE KEY BLOCK-----"
    end = "-----" + "END PGP " + "PRIVATE KEY BLOCK-----"
    out = redact("\n".join([head, "Version: GnuPG v2", "", *lines, "=AbCd", end]))
    assert all(ln not in out for ln in lines) and out.startswith("[redacted pem sha256:")


def test_a_putty_key_files_private_lines_are_taken_and_its_public_lines_stay():
    pub = _pem_lines(seed=14, n=2)
    priv = _pem_lines(seed=15, n=1)
    text = "\n".join(
        [
            "PuTTY-User-" + "Key-File-3: ssh-ed25519",
            "Encryption: none",
            "Comment: k",
            "Public-Lines: 2",
            *pub,
            "Private-Lines: 1",
            *priv,
            "Private-MAC: 00ff",
        ]
    )
    out = redact(text)
    assert priv[0] not in out and "[redacted ppk sha256:" in out
    assert "Private-MAC: 00ff" in out and "Encryption: none" in out


def test_a_key_shown_on_one_line_and_elided_is_taken():
    lines = _pem_lines(seed=16, n=1)
    for tail in ("...", "…"):
        out = redact(f"{_HEAD} {lines[0][:52]}{tail} rest of the line")
        assert lines[0][:52] not in out and out.endswith(f"]{tail} rest of the line")


@pytest.mark.parametrize("sep", ["\n", "\r\n", "\\n", "\\\\n"], ids=["lf", "crlf", "json", "json2"])
def test_trailing_blanks_on_key_lines_do_not_stop_the_key(sep):
    lines = _pem_lines(seed=17)
    rows = [_HEAD, *(ln + (" " if k % 2 else "\t") for k, ln in enumerate(lines)), _END]
    out = redact(sep.join(rows) + sep + "after")
    assert all(ln not in out for ln in lines) and out.endswith(f"]{sep}after")


def test_header_lines_with_a_backslash_or_a_long_value_go_with_the_key():
    lines = _pem_lines(seed=18, n=3)
    head = "-----" + "BEGIN PGP " + "PRIVATE KEY BLOCK-----"
    end = "-----" + "END PGP " + "PRIVATE KEY BLOCK-----"
    text = "\n".join([head, "Comment: C:\\keys\\mine", "Comment: " + "x" * 300, "", *lines, end])
    out = redact(text)
    assert all(ln not in out for ln in lines) and out.startswith("[redacted pem sha256:")


def test_short_prose_lines_after_a_truncated_key_stay():
    lines = _pem_lines(seed=19)
    out = redact("\n".join([_HEAD, *lines, "Thanks", "Alice"]))
    assert all(ln[:20] not in out for ln in lines) and out.endswith("]\nThanks\nAlice")


def test_a_putty_private_section_stops_before_prose():
    priv = _pem_lines(seed=20, n=2)
    text = "\n".join(["Private-Lines: 2", *priv, "Thanks", "Alice"])
    out = redact(text)
    assert all(p not in out for p in priv) and out.endswith("]\nThanks\nAlice")


def test_a_pgp_short_last_data_line_before_its_checksum_is_taken():
    head = "-----" + "BEGIN PGP " + "PRIVATE KEY BLOCK-----"
    end = "-----" + "END PGP " + "PRIVATE KEY BLOCK-----"
    full = _pem_lines(seed=21, n=2)
    out = redact("\n".join([head, "", *full, "QUJD", "=AbCd", end]))
    assert all(ln not in out for ln in full) and "QUJD" not in out
    assert out.startswith("[redacted pem sha256:") and out.endswith("]")


@pytest.mark.parametrize(
    "tail",
    [
        "\n" * 5000 + "!",
        " \n" * 5000 + "!",
        "\t \n" * 5000 + "!",
        " \\n" * 5000 + "!",
        # A line number read as a short last body line is a quadratic walk (25 s at 8000 lines):
        # 20000 lines keep that far past the limit, where 5000 sat right at it.
        "  7\t \n" * 20000 + "!",
        " \r\n" * 5000 + "!",
        " \\r\\n" * 5000 + "!",
        " %0D%0A" * 5000 + "!",
        "> \n" * 5000 + "!",
        " " * 5000 + "!",
        "%20" * 3000 + "!",
    ],
    ids=[
        "bare-line-breaks",
        "blank-lines",
        "tab-blank-lines",
        "escaped-blank-lines",
        "numbered-blank-lines",
        "crlf-blank-lines",
        "escaped-crlf-blank-lines",
        "url-crlf-blank-lines",
        "quoted-blank-lines",
        "one-long-blank-run",
        "one-long-url-blank-run",
    ],
)
@pytest.mark.parametrize("where", ["after-header", "after-a-body-line", "after-a-flattened-run"])
def test_runs_of_blank_lines_cannot_stall_the_matcher(tail, where):
    # A subprocess with a hard limit: an exponential split would never return. Each rule gets its
    # own input, so the tail really is walked by both. The flattened case ends on a short run, so
    # the walk is the short run's search for a closer on a later line.
    import subprocess
    import sys

    body = {
        "after-header": "\n",
        "after-a-body-line": "\n" + "A" * 64 + "\n",
        "after-a-flattened-run": " " + "A" * 64 + " QUJD",
    }[where]
    code = (
        "import re, sys; from mempalace.redact import _PEM, _PPK; "
        "t = sys.stdin.read(); a, b = t.split('\\x00'); "
        "re.search(_PEM, a); re.search(_PPK, b)"
    )
    pem_text = _HEAD + body + tail
    ppk_text = "Private-Lines: 3" + body + tail
    r = subprocess.run(
        [sys.executable, "-c", code], input=pem_text + "\x00" + ppk_text, text=True, timeout=10
    )
    assert r.returncode == 0


@pytest.mark.parametrize("nl", ["\n", "\\n"], ids=["raw", "json"])
@pytest.mark.parametrize("blank", [" ", "\t", " \t "], ids=["space", "tab", "mixed"])
def test_blanks_after_the_begin_and_count_lines_do_not_stop_the_key(nl, blank):
    line = "Ab+/" * 16
    out = redact(f"{_HEAD}{blank}{nl}{line}{nl}{_END}")
    assert line not in out and out.startswith("[redacted pem sha256:")
    out = redact(f"Private-Lines: 1{blank}{nl}{line}{nl}Private-MAC: 00ff")
    assert line not in out and out.endswith(f"]{nl}Private-MAC: 00ff")


@pytest.mark.parametrize("nl", ["\n", "\\n"], ids=["raw", "json"])
@pytest.mark.parametrize("blank", [" ", "\t", " \t "], ids=["space", "tab", "mixed"])
def test_blanks_after_begin_then_header_lines_still_take_the_key(nl, blank):
    head = "-----" + "BEGIN RSA " + "PRIVATE KEY-----"
    end = "-----" + "END RSA " + "PRIVATE KEY-----"
    line = "Ab+/" * 16
    text = nl.join(
        [head + blank, "Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC,0123ABCD", "", line, end]
    )
    out = redact(text)
    assert line not in out and "DEK-Info" not in out and out.startswith("[redacted pem sha256:")


@pytest.mark.parametrize("width", [128, 2000], ids=["128-columns", "unwrapped"])
def test_wide_and_unwrapped_key_bodies_are_taken(width):
    rnd = _random.Random(22)
    alpha = _string.ascii_letters + _string.digits + "+/"
    data = "".join(rnd.choice(alpha) for _ in range(2000))
    lines = [data[i : i + width] for i in range(0, len(data), width)]
    out = redact("\n".join([_HEAD, *lines, _END]) + "\nafter")
    assert all(ln[:40] not in out for ln in lines) and out.endswith("]\nafter")


@pytest.mark.parametrize("nl", ["\n", "\\n"], ids=["raw", "json"])
def test_a_header_line_of_any_length_does_not_hide_the_key(nl):
    head = "-----" + "BEGIN PGP " + "PRIVATE KEY BLOCK-----"
    end = "-----" + "END PGP " + "PRIVATE KEY BLOCK-----"
    lines = _pem_lines(seed=23, n=3)
    out = redact(nl.join([head, "Comment: " + "x" * 5000, "", *lines, end]))
    assert all(ln not in out for ln in lines) and out.startswith("[redacted pem sha256:")


@pytest.mark.parametrize("body", ["qz" * 24, "Ab3_" * 12, "0f" * 32])
def test_a_digitalocean_key_is_named_and_never_left_raw(body):
    """2026-11-17: a DigitalOcean GenAI key was printed into a session by jq. Every body shape is caught as its own
    kind, in the contexts a transcript holds. Before this kind the one-case body leaked raw; the other two were
    caught under the litellm label."""
    value = "sk-" + "do-" + body
    for text in (
        f"key {value} end",
        '{"api_key": "' + value + '"}',
        f"Authorization: Bearer {value}",
        "line one\\n" + value + "\\nline two",  # a raw JSONL escape right before and after the key
        f"DO_KEY={value}",
        f"token: {value}",
        f"https://example.invalid/v1?api_key={value}&next=1",
    ):
        out = redact(text)
        assert value not in out
        if (
            "api_key=" not in text
        ):  # a named query value goes whole to the assignment rule, which is redacted too
            assert _placeholder("digitalocean", value) in out


# Real bcrypt encodings: public crypt_blowfish test vectors (passwords "U*U", "U*U*", and the 8-bit "\xa3"
# under the $2x$ and $2y$ variants), built in pieces like the samples above. Plus a historical $2$ shape.
BCRYPT_VECTORS = [
    "$2" + "a$05$" + "CCCCCCCCCCCCCCCCCCCCC." + "E5YPO9kmyuRGyh0XouQYb4YMJKvyOeW",
    "$2" + "a$05$" + "CCCCCCCCCCCCCCCCCCCCC." + "VGOzA784oUp/Z0DY336zx7pLYAy0lwK",
    "$2" + "x$05$" + "/OK.fbVrR/bpIqNJ5ianF." + "CE5elHaaO4EbggVDjb8P19RukzXSM3e",
    "$2" + "y$05$" + "/OK.fbVrR/bpIqNJ5ianF." + "Sa7shbm4.OzKpvFnX1pQLmQW96oUlCq",
    "$2" + "b$31$" + "abcdefghijklmnopqrstuu" + "5s2v8.iXieOjg/.AySBTTZIIVFJeBui",
    "$2" + "$04$" + "abcdefghijklmnopqrstuu" + "5s2v8.iXieOjg/.AySBTTZIIVFJeBui",
]


@pytest.mark.parametrize("value", BCRYPT_VECTORS)
def test_a_bcrypt_hash_is_named_and_never_left_raw(value):
    """2026-11-24: Caddy basic_auth lines and an app's admin user row put bcrypt hashes into 14 drawers, and no
    rule took them. Every variant is caught as its own kind, in the contexts a transcript holds."""
    assert len(value) in (59, 60)  # "$2$" is one shorter
    for text in (
        f"    alice {value}",  # a Caddyfile basic_auth line
        f"admin:{value}",  # an htpasswd line
        "INSERT INTO users VALUES ('admin', '" + value + "');",
        "line one\\n" + value + "\\nline two",  # a raw JSONL escape right before and after
        f"the hash was {value}.",  # a sentence ends on it: "." is in its alphabet
        f"see {value}/ and {value}, then {value}",  # several, and "/" right after one
        repr({"hash": value}),  # a Python repr
    ):
        out = redact(text)
        assert value not in out, text
        assert _placeholder("bcrypt", value) in out, text
        assert redact(out) == out, text  # idempotent


@pytest.mark.parametrize("value", BCRYPT_VECTORS[:4])
def test_a_bcrypt_hash_in_an_encoded_spelling_is_taken(value):
    """xreview r1/r2 on #661: JSON may write "$" as \\u0024 and "/" as \\/; a URL component writes "$" as %24
    and "/" as %2F (or %2f)."""
    import urllib.parse

    for encoded in (
        value.replace("$", "\\u0024"),
        value.replace("/", "\\/"),
        value.replace("$", "%24"),
        value.replace("$", "\\u0024").replace("/", "\\/"),
        urllib.parse.quote(value, safe=""),  # a URL component: %24 and %2F
        urllib.parse.quote(value, safe="").replace("%2F", "%2f"),
    ):
        out = redact(f"x {encoded} y")
        assert "[redacted bcrypt sha256:" in out, encoded
        assert value[-31:] not in out and value[7:29] not in out, (
            encoded
        )  # neither salt nor digest left


def test_a_bcrypt_hash_beside_a_secret_name_is_redacted_either_way():
    """Where the assignment rule also wants the value, whichever takes it, nothing of the hash is left and a
    second pass changes nothing."""
    value = BCRYPT_VECTORS[0]
    for text in ('{"password": "' + value + '"}', f"password={value}", f"PASSWORD_HASH: {value}"):
        out = redact(text)
        assert value[7:29] not in out and value[29:] not in out, text
        assert ("[redacted bcrypt sha256:" in out) or ("[redacted assignment]" in out), out
        assert redact(out) == out, text


def test_bcrypt_lookalikes_are_left():
    body = BCRYPT_VECTORS[0][7:]
    for text in (
        "the $2a$ prefix marks bcrypt",
        "$2b$12$" + body[:52] + " short by one",
        "$2b$12$" + body + "Q",  # one more letter: a longer token, not a bcrypt hash
        "$2c$12$" + body,  # not a bcrypt variant
        "$2b$1$" + body,  # one cost digit
        "$2b$03$" + body,  # cost below 4
        "$2b$32$" + body,  # cost above 31
        "$2b$" + "\u0661\u0662" + "$" + body,  # Arabic-Indic digits are not a cost
    ):
        assert "[redacted bcrypt" not in redact(text), text


def test_bcrypt_scanning_stays_linear(scales_linearly):
    scales_linearly(
        lambda n: "$2b$12$" * n + "A" * (5 * n) + "$2b$12$" + ("\\/" * 60), redact, n=2_500
    )


def test_identity_fields_are_never_rewritten_but_content_fields_still_are():
    # 2026-11-17: the broad token shape rewrote a project directory segment inside source_file; a re-mine
    # then looked for the real path, saw none of the file's drawers, and collided with them.
    from mempalace.redact import redact_metadatas

    path = "/home/user/.claude/projects/-home-user-Projects-box0/0a1b2c3d-chat.jsonl"
    token = "-home-user-Projects-box0"
    assert redact(token) != token, "precondition: the broad shape takes this segment"
    meta = {
        "source_file": path,
        "source_path": path,
        "drawer_id": "drawer_" + token,
        "id": token,
        "topic": token,
    }
    out = redact_metadatas([meta])[0]
    for key in ("source_file", "source_path", "drawer_id", "id"):
        assert out[key] == meta[key], key
    assert out["topic"] != token, "a content field is still redacted"


def test_a_strong_secret_in_an_identity_field_is_still_redacted():
    key = "AKIA" + "".join(
        _random.Random(7).choice(_string.ascii_uppercase + _string.digits) for _ in range(16)
    )
    assert redact(key) != key, "precondition: the aws shape takes it"
    out = redact_metadatas({"source_file": f"/x/{key}/chat.jsonl"})
    assert key not in out["source_file"]


def test_a_named_assignment_in_an_identity_field_is_still_redacted():
    # xreview r1: identity fields skip only the broad shapes, never the assignment rules
    value = "correct-horse-battery-staple-" + SHAPE_TOKEN[:6]
    out = redact_metadatas({"drawer_id": "password=" + value})
    assert value not in out["drawer_id"]


def test_the_identity_list_is_explicit_not_a_suffix_rule():
    out = redact_metadatas({"credential_id": SHAPE_TOKEN, "session_ids": SHAPE_TOKEN})
    assert SHAPE_TOKEN not in str(out)


# W9 (2026-12-03): a bare "key" / "access" name with a long random-looking value. Three such values in a
# live transcript were redacted from their drawers by PATCH and re-filed by the next incremental mine;
# the rule exists so the write path takes them. Values are built by concatenation so no line of this file
# reads as a credential to a secret scanner.
_SLUG = "bright" + "-otter-river" + "-a1234" + "5678901"
_UUID = "4f2a9c1e" + "-7b3d-4e8f" + "-9a1b-2c3d4e5f6a7b"
_ASSIGN = "[redacted assignment]"


def _bare_key_cases():
    for name in ("key", "KEY", "api_key", "access_token", "access"):
        for sep in ("=", ": "):
            for quote in ("", '"'):
                for value in (_SLUG, _UUID):
                    yield f"before {name}{sep}{quote}{value}{quote} after"


@pytest.mark.parametrize("text", list(_bare_key_cases()))
def test_a_long_value_after_a_key_or_access_name_is_redacted_quoted_or_not(text):
    out = redact(text)
    assert _SLUG not in out and _UUID not in out
    assert _ASSIGN in out
    assert out.startswith("before ") and out.endswith(" after")
    assert redact(out) == out


@pytest.mark.parametrize(
    "text",
    [
        "realm.watch spire  key=" + _SLUG + "\n→ e",
        "https://share.example.invalid/view?access=" + _UUID + "\nThat link",
    ],
)
def test_the_two_w9_shapes_are_redacted(text):
    out = redact(text)
    assert _SLUG not in out and _UUID not in out and _ASSIGN in out


def test_redacted_json_still_parses():
    out = redact(json.dumps({"key": _SLUG, "access": _UUID, "n": 1}))
    assert json.loads(out) == {"key": _ASSIGN, "access": _ASSIGN, "n": 1}


def test_redacted_escaped_json_inside_a_jsonl_line_still_parses():
    line = json.dumps({"type": "tool_result", "text": json.dumps({"key": _SLUG, "note": "ok"})})
    assert '\\"key\\"' in line, "precondition: the inner object is escaped"
    out = redact(line)
    assert json.loads(json.loads(out)["text"]) == {"key": _ASSIGN, "note": "ok"}


_HEX40_DISTINCT = "0123456789abcdef" + "fedcba9876543210" + "a1b2c3d4"  # 40 hex, 16 distinct


@pytest.mark.parametrize(
    "text",
    [
        "[raven 01M8W023GE7Q9H7X54E7779C2S] Sen 10:2x: hold the commit",  # a raven ULID after its label
        "session " + _UUID + " ended at 23:15",  # a uuid outside an access context
        "id=" + _UUID,
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ",  # base64 image data
        "key=" + _HEX40_DISTINCT,  # a git sha with 8+ distinct characters
        "rows.sort(key=lambda r: r.created_at_timestamp_value_long)",
        "key=" + "a" * 4 + "-" + "b" * 30,  # fewer than 8 distinct characters
        "monkey=" + _SLUG,  # the name must stand alone
        "api.key: see the docs for the full description here",
        "access=granted-for-the-whole-team-until-friday",  # no digit
        "key=" + _SLUG[:27],  # 27: shorter than the rule
        "key=" + _SLUG + "x1y2z3w4v5",  # 41: longer than the rule
    ],
)
def test_text_the_bare_key_rule_must_leave(text):
    from mempalace.redact import _redact_bare_key_values

    assert _redact_bare_key_values(text) == text
    assert _ASSIGN not in redact(text)


def test_the_length_bounds_are_28_and_40():
    assert len(_SLUG) == 31 and len(_SLUG + "x1y2z3w4v5") == 41 and len(_SLUG[:27]) == 27


def test_the_sha_exclusion_is_what_keeps_a_distinct_40_hex():
    assert len(set(_HEX40_DISTINCT)) >= 8 and len(_HEX40_DISTINCT) == 40
    assert redact("key=" + _HEX40_DISTINCT) == "key=" + _HEX40_DISTINCT
    # one hex digit fewer and the same run is a 39-char value the rule takes
    assert _ASSIGN in redact("key=" + _HEX40_DISTINCT[:39])


def _mine_and_read(tmp_path, body: str) -> list:
    from mempalace.convo_miner import mine_convos
    from mempalace.palace import get_collection

    src = tmp_path / "convos"
    src.mkdir(exist_ok=True)
    (src / "chat.txt").write_text(body)
    palace_path = str(tmp_path / "palace")
    mine_convos(str(src), palace_path, wing="w9")
    col = get_collection(palace_path, create=False)
    return col.get(include=["documents"])["documents"]


def _w9_chat(value_text: str) -> str:
    turns = [
        "> Which key does the spire use for the realm.watch handoff?\n"
        f"The spire was started with this line: realm.watch spire  key={value_text}\nThen it answered.\n\n",
        "> And the shared link?\n"
        f"The link was https://share.example.invalid/view?access={value_text if len(value_text) == 36 else _UUID}\n"
        "and it opened the board for the whole lane.\n\n",
        "> Anything else to record?\nOnly that the handoff landed at 16:02 and the gate stayed green.\n\n",
    ]
    return "".join(turns)


def test_mining_an_unscrubbed_source_stores_the_marker_never_the_value(tmp_path):
    docs = _mine_and_read(tmp_path, _w9_chat(_SLUG))
    joined = "\n".join(docs)
    assert docs, "precondition: the mine filed drawers"
    assert _SLUG not in joined and _UUID not in joined
    assert _ASSIGN in joined


def test_re_mining_a_grown_unscrubbed_source_still_stores_no_value(tmp_path):
    # The W9 regression: an incremental mine re-filed drawers whose value a PATCH had removed.
    _mine_and_read(tmp_path, _w9_chat(_SLUG))
    grown = (
        _w9_chat(_SLUG) + "> One more?\nThe spire key=" + _SLUG + " came up again in the recap.\n\n"
    )
    os.utime(tmp_path / "convos", None)
    docs = _mine_and_read(tmp_path, grown)
    joined = "\n".join(docs)
    assert _SLUG not in joined and _UUID not in joined
    assert _ASSIGN in joined


def test_mining_a_scrubbed_source_stays_clean(tmp_path):
    scrubbed = "REDACTED-" + "x" * (
        len(_SLUG) - 9
    )  # same-length filler, as the in-place scrub writes
    docs = _mine_and_read(tmp_path, _w9_chat(scrubbed).replace(_UUID, "REDACTED-ACCESS"))
    joined = "\n".join(docs)
    assert docs
    assert _SLUG not in joined and _UUID not in joined
    assert _ASSIGN not in joined
    assert "REDACTED-" in joined


# Canvas LMS access tokens: a numeric id, "~", 64 alphanumerics (Sen 2026-12-11: one was pasted into a
# session). Fakes built from a prefix and filler at run time.
def _canvas(body_len=64, prefix="1013", fill="aB3"):
    return prefix + "~" + (fill * body_len)[:body_len]


@pytest.mark.parametrize(
    "fill",
    ["aB3", "ab3", "AB3", "aBc", "000"],
    ids=["mixed", "lower", "upper", "letters", "digits"],
)
@pytest.mark.parametrize(
    "wrap",
    [
        "{}",
        "Authorization: Bearer {}",
        '{{"token": "{}"}}',
        "see {} for access",
        "line\\n{}",
        "line\\r{}",
        "line\\t{}",
        "line%0A{}",
        "line%0a{}",
        "line%0D{}",
        "line%09{}",
        "line%20{}",
        "access_token%3D{}%26x%3D1",
        "%22{}%22",
    ],
    ids=[
        "bare",
        "bearer",
        "json",
        "prose",
        "json-lf",
        "json-cr",
        "json-tab",
        "url-lf",
        "url-lf-lower",
        "url-cr",
        "url-tab",
        "url-space",
        "url-query",
        "url-quoted",
    ],
)
def test_a_canvas_token_becomes_one_canvas_placeholder(fill, wrap):
    tok = _canvas(fill=fill)
    assert redact(wrap.format(tok)) == wrap.format(_placeholder("canvas", tok))


@pytest.mark.parametrize("digits", [1, 20], ids=["1-digit-id", "20-digit-id"])
def test_a_canvas_id_of_one_to_twenty_digits_is_taken(digits):
    tok = _canvas(prefix="7" * digits)
    assert redact("x " + tok) == "x " + _placeholder("canvas", tok)


def test_a_canvas_token_in_an_assignment_is_gone():
    tok = _canvas(fill="aBc")
    assert tok.split("~")[1][:16] not in redact("token=" + tok + "&x=1")


@pytest.mark.parametrize(
    "text",
    [
        _canvas(63),
        _canvas(65),
        _canvas() + "7",
        "~" + "aB3" * 21 + "a",
        "path/x" + _canvas(),
        "~" + _canvas(),
        _canvas(prefix="7" * 21),
    ],
    ids=[
        "63-char-body",
        "65-char-body-letter",
        "digit-after",
        "no-id",
        "letter-before",
        "tilde-before",
        "21-digit-id",
    ],
)
def test_near_canvas_shapes_are_not_named_canvas(text):
    assert "[redacted canvas" not in redact(text)


# Flow 7701e0f6 (parity corpus of row ac5381cf): layouts the guard's VENDOR pem/ppk caught and palace missed,
# and separators both missed. Fake base64 only.
_RSA_HEAD = "-----" + "BEGIN RSA " + "PRIVATE KEY-----"
_RSA_END = "-----" + "END RSA " + "PRIVATE KEY-----"


@pytest.mark.parametrize(
    "sep",
    ["\r", "\\r", "\\\\r", "%0A", "%0a", "%0D%0A"],
    ids=["lone-cr", "json-lone-r", "json-lone-r-twice", "url-lf", "url-lf-lower", "url-crlf"],
)
def test_a_pem_block_with_other_line_breaks_becomes_one_placeholder(sep):
    lines = _pem_lines(seed=21)
    out = redact(f"key{sep}" + sep.join([_RSA_HEAD, *lines, _RSA_END]) + f"{sep}next")
    assert all(ln[:20] not in out for ln in lines), out
    assert "[redacted pem sha256:" in out and out.endswith(f"]{sep}next")


@pytest.mark.parametrize("sep", ["\r", "%0A"], ids=["lone-cr", "url-lf"])
def test_a_ppk_with_other_line_breaks_is_taken(sep):
    priv = _pem_lines(seed=22, n=2)
    out = redact(sep.join(["Private-Lines: 2", *priv, "Private-MAC: " + "ab" * 32]))
    assert all(p[:20] not in out for p in priv) and "[redacted ppk sha256:" in out


def test_a_pem_body_glued_to_its_header_is_taken():
    lines = _pem_lines(seed=23, n=2)
    out = redact(f"key={_RSA_HEAD}{lines[0]}{lines[1]} rest of note")
    assert lines[0][:20] not in out and lines[1][-20:] not in out and out.endswith(" rest of note")
    assert out.startswith("key=[redacted pem sha256:"), out


def test_a_pem_flattened_onto_one_line_with_blanks_is_taken():
    lines = _pem_lines(seed=24, n=3)
    out = redact(f"{_RSA_HEAD} {' '.join(lines)} {_RSA_END} after")
    assert (
        out.startswith("[redacted pem sha256:")
        and out.endswith("] after")
        and out.count("[redacted") == 1
    ), out


def test_a_pem_first_line_followed_by_prose_is_taken_and_the_prose_stays():
    line = _pem_lines(seed=25, n=1)[0]
    out = redact(_RSA_HEAD + "\\n" + line + " and then some prose")
    assert line[:20] not in out and out.endswith(" and then some prose")
    assert out.startswith("[redacted pem sha256:"), out


def test_a_ppk_line_followed_by_prose_is_taken_and_the_prose_stays():
    line = _pem_lines(seed=26, n=1)[0][:40] + "+" + _pem_lines(seed=26, n=1)[0][40:]
    out = redact("Private-Lines: 14\\n" + line + " trailing words")
    assert line[:20] not in out and out.endswith(" trailing words")
    assert out.startswith("[redacted ppk sha256:"), out


@pytest.mark.parametrize(
    "head",
    [
        "-----BEGIN%20RSA%20PRIVATE%20KEY-----",
        "%2D%2D%2D%2D%2DBEGIN%20RSA%20PRIVATE%20KEY%2D%2D%2D%2D%2D",
        "%2d%2d%2d%2d%2dBEGIN+RSA+PRIVATE+KEY%2d%2d%2d%2d%2d",
    ],
    ids=["spaces", "dashes-and-spaces", "lower-plus"],
)
def test_a_url_escaped_pem_is_taken(head):
    lines = [ln.replace("+", "%2B").replace("/", "%2F") for ln in _pem_lines(seed=27, n=3)]
    out = redact("u=" + head + "%0A" + "%0A".join(lines) + "&next=1")
    assert all(ln[:20] not in out for ln in lines), out
    assert (
        out.startswith("u=[redacted pem sha256:")
        and out.endswith("]&next=1")
        and out.count("[redacted") == 1
    ), out


def test_a_header_mentioned_in_prose_is_left_alone():
    text = f"Paste the {_RSA_HEAD} block here, then the rest of the instructions follow."
    assert redact(text) == text


def test_a_pem_wrapped_at_a_short_width_is_taken_when_its_end_line_closes_it():
    body = ["MIIEA1b+"] * 12
    out = redact("\n".join([_RSA_HEAD, *body, _RSA_END]) + "\nafter")
    assert (
        out.startswith("[redacted pem sha256:")
        and out.endswith("]\nafter")
        and "MIIEA1b+" not in out
    )


def test_short_lines_after_a_header_without_an_end_line_are_left_alone():
    text = _RSA_HEAD + "\nshort\nlines\nof prose"
    assert "short\nlines\nof prose" in redact(text)


def test_a_quoted_pem_is_taken():
    lines = _pem_lines(seed=28, n=2)
    out = redact("> " + "\n> ".join([_RSA_HEAD, *lines, _RSA_END]) + "\n> after")
    assert (
        all(ln[:20] not in out for ln in lines)
        and "[redacted pem sha256:" in out
        and out.endswith("\n> after")
    )


def test_a_quoted_ppk_is_taken():
    priv = _pem_lines(seed=29, n=1)[0]
    out = redact("> Private-Lines: 1\n> " + priv + "\n> Private-MAC: " + "0" * 40)
    assert priv[:20] not in out and "[redacted ppk sha256:" in out


@pytest.mark.parametrize("gap", ["", " "], ids=["glued", "blank"])
def test_a_ppk_line_on_the_count_line_is_taken(gap):
    priv = _pem_lines(seed=30, n=1)[0]
    out = redact("Private-Lines: 1" + gap + priv)
    assert priv[:20] not in out and out.startswith("[redacted ppk sha256:")


@pytest.mark.parametrize("esc", ["%0A", "%0a", "%0D", "%09", "%20"])
@pytest.mark.parametrize(
    "kind,value",
    [("digitalocean", "sk-do-" + "A1b2" * 10), ("blob", "eyJ" + "A1b2" * 25)],
    ids=["digitalocean", "blob"],
)
def test_a_key_after_a_url_escaped_break_is_taken(esc, kind, value):
    out = redact("line" + esc + value)
    assert (
        value[:12] not in out
        and f"[redacted {kind} sha256:" in out
        and out.startswith("line" + esc)
    )


# xreview round 1 on #686: escapes are never taken from inside, encoded blanks have one owner, prose after a
# header stays, glued bodies of letters and digits only are keys when a line end follows.
_HEX64 = "".join(_random.Random(64).choices("0123456789abcdef", k=64))
_SHA40 = "".join(_random.Random(40).choices("0123456789abcdef", k=40))


@pytest.mark.parametrize("esc", ["%0A", "%0D", "%09", "%20", "%2F", "%3D"])
def test_a_git_sha_after_a_url_escape_is_left_whole(esc):
    text = "line" + esc + _SHA40
    assert redact(text) == text


@pytest.mark.parametrize("esc", ["%0A", "%20", "%3D"])
@pytest.mark.parametrize(
    "kind,value",
    [
        ("hex", _HEX64),
        ("token", SHAPE_TOKEN),
        ("litellm", FAKE["litellm"]),
        ("digitalocean", FAKE["digitalocean"]),
        ("blob", "eyJ" + "A1b2" * 25),
    ],
    ids=["hex", "token", "litellm", "digitalocean", "blob"],
)
def test_a_value_after_a_url_escape_is_taken_and_the_escape_stays(esc, kind, value):
    assert redact("line" + esc + value) == "line" + esc + _placeholder(kind, value)


# A literal "%" is no escape before these heads ("s" and "e" then "w"/"y" are never "%XX"), so a key after it is
# taken (the guard's review of #686, claude-config#232: the "%" in their left classes had lost these).
@pytest.mark.parametrize(
    "lead", ["%", "50%", "line %"], ids=["bare", "after-digits", "after-blank"]
)
@pytest.mark.parametrize(
    "kind,value",
    [
        ("digitalocean", "sk-do-" + "a" * 20),
        ("litellm", "sk-" + "Aa" * 10),
        ("blob", "ey" + "a" * 98),
        ("blob", "ew" + "a" * 98),
    ],
    ids=["digitalocean", "litellm", "blob-ey", "blob-ew"],
)
def test_a_key_after_a_literal_percent_is_taken(lead, kind, value):
    assert redact(lead + value) == lead + _placeholder(kind, value)


def test_a_vault_needle_after_a_url_escape_is_found():
    import re

    from mempalace.redact import _needle_pattern

    rx = re.compile(_needle_pattern("Secr3tValue9"))
    assert rx.search("line%0ASecr3tValue9") and rx.search("q%3DSecr3tValue9&x")
    assert not rx.search("xSecr3tValue9")


@pytest.mark.parametrize("blank", ["%20", "%09"])
@pytest.mark.parametrize("armour", ["raw", "escaped"])
def test_a_pem_flattened_with_url_escaped_blanks_is_taken(blank, armour):
    lines = _pem_lines(seed=31, n=3)
    head, end = _RSA_HEAD, _RSA_END
    if armour == "escaped":
        head, end = head.replace(" ", "%20"), end.replace(" ", "%20")
    out = redact("u=" + head + blank + blank.join(lines) + blank + end + "&n=1")
    assert (
        out.startswith("u=[redacted pem sha256:")
        and out.endswith("]&n=1")
        and out.count("[redacted") == 1
    ), out


def test_a_pem_with_url_escaped_indentation_is_taken():
    lines = _pem_lines(seed=32, n=3)
    out = redact(
        "u=" + _RSA_HEAD + "%0A%20%20" + "%0A%20%20".join(lines) + "%0A%20%20" + _RSA_END + "&n=1"
    )
    assert (
        out.startswith("u=[redacted pem sha256:")
        and out.endswith("]&n=1")
        and out.count("[redacted") == 1
    ), out


@pytest.mark.parametrize("head", [_RSA_HEAD, "Private-Lines: 2"], ids=["pem", "ppk"])
@pytest.mark.parametrize("sep", ["\n", "\\n"], ids=["newline", "json-escaped"])
def test_prose_after_a_header_line_is_left_alone(head, sep):
    text = head + sep + "ImplementationDetails are explained below."
    assert redact(text) == text


def test_a_long_word_glued_to_a_header_with_prose_after_is_left_alone():
    # A glued run with no + or / is a key only when a line end follows it.
    text = _RSA_HEAD + "Implementation" * 4 + "Details and more prose."
    assert redact(text) == text


@pytest.mark.parametrize(
    "end", ["\n" + _RSA_END, " " + _RSA_END, "\n"], ids=["end-line", "end-same-line", "line-end"]
)
def test_a_glued_body_of_letters_and_digits_only_is_taken(end):
    body = "A1b2" * 16
    out = redact(_RSA_HEAD + body + end + "\nafter")
    assert (
        out.startswith("[redacted pem sha256:") and out.endswith("\nafter") and body[:12] not in out
    ), out


def test_a_url_escaped_body_with_encoded_padding_is_taken():
    lines = [ln.replace("+", "%2B").replace("/", "%2F") for ln in _pem_lines(seed=33, n=2)]
    out = redact("u=" + _RSA_HEAD + "%0A" + "%0A".join(lines) + "QUJD%3D%3D%0A" + _RSA_END + "&n=1")
    assert (
        out.startswith("u=[redacted pem sha256:")
        and out.endswith("]&n=1")
        and out.count("[redacted") == 1
    ), out


@pytest.mark.parametrize("n", [1, 3])
def test_a_ppk_flattened_onto_the_count_line_before_its_mac_is_taken(n):
    runs = [
        "".join(_random.Random(70 + i).choices(_string.ascii_letters + _string.digits, k=64))
        for i in range(n)
    ]
    out = redact(f"Private-Lines: {n} " + " ".join(runs) + " Private-MAC: " + "0" * 40)
    assert all(r[:12] not in out for r in runs) and out.count("[redacted ppk") == 1, out
    assert out.endswith(" Private-MAC: " + "0" * 40)


@pytest.mark.parametrize("blank", [" ", "%20", "%09"], ids=["space", "url-space", "url-tab"])
@pytest.mark.parametrize("tail", ["QUJDRA==", "QUJD", "=AbCd", "QUJDREVGR0hJSktM"[:15]])
def test_a_flattened_key_with_a_short_last_run_is_taken_whole(blank, tail):
    body = "".join(_random.Random(80).choices(_string.ascii_letters + _string.digits, k=64))
    head, end = _RSA_HEAD, _RSA_END
    if blank != " ":
        head, end = head.replace(" ", "%20"), end.replace(" ", "%20")
    out = redact("k=" + head + blank + body + blank + tail + blank + end + "&n=1")
    assert (
        out.startswith("k=[redacted pem sha256:")
        and out.endswith("]&n=1")
        and out.count("[redacted") == 1
    ), out
    out = redact(
        "Private-Lines: 2" + blank + body + blank + tail + blank + "Private-MAC: " + "0" * 40
    )
    assert out.startswith("[redacted ppk sha256:") and out.endswith(
        "]" + blank + "Private-MAC: " + "0" * 40
    ), out


@pytest.mark.parametrize(
    "after",
    [" and then some prose", " ok\nNext line", " ok"],
    ids=["prose", "line-end", "text-end"],
)
def test_a_short_word_after_a_flattened_run_without_end_is_left(after):
    # A short last run belongs to the key only when END closes it.
    body = "".join(_random.Random(81).choices(_string.ascii_letters + _string.digits, k=64))
    out = redact(_RSA_HEAD + " " + body + after)
    assert out.endswith(after), out


@pytest.mark.parametrize("sep", ["\n", "\\n", "%0A", "\r\n"], ids=["lf", "json", "url", "crlf"])
@pytest.mark.parametrize("trail", ["", " "], ids=["bare", "trailing-blank"])
@pytest.mark.parametrize("tail", ["QUJD", "QUJDREVGR0hJSktM"[:15]])
def test_a_flattened_key_whose_short_last_run_ends_its_line_is_taken_whole(sep, trail, tail):
    # The flattened body fills one line and END (or Private-MAC) sits on the next.
    body = "".join(_random.Random(82).choices(_string.ascii_letters + _string.digits, k=64))
    out = redact("k=" + _RSA_HEAD + " " + body + " " + tail + trail + sep + _RSA_END + "&n=1")
    assert (
        out.startswith("k=[redacted pem sha256:")
        and out.endswith("]&n=1")
        and out.count("[redacted") == 1
    ), out
    mac = "Private-MAC: " + "0" * 40
    out = redact("Private-Lines: 2 " + body + " " + tail + trail + sep + mac)
    assert out.startswith("[redacted ppk sha256:") and out.endswith("]" + sep + mac), out
    assert body[:12] not in out and tail not in out


@pytest.mark.parametrize("sep", [" ", "\n"], ids=["same-line", "next-line"])
def test_a_short_word_between_a_flattened_run_and_its_closer_is_taken(sep):
    # Accepted on purpose: before END or Private-MAC a short base64-shaped word cannot be told from a
    # short last run, so it goes with the key. Without a closer it stays (the test above).
    body = "".join(_random.Random(83).choices(_string.ascii_letters + _string.digits, k=64))
    out = redact(_RSA_HEAD + " " + body + " ok" + sep + _RSA_END)
    assert out.startswith("[redacted pem sha256:") and "ok" not in out, out
    out = redact("Private-Lines: 2 " + body + " ok" + sep + "Private-MAC: " + "0" * 40)
    assert out.startswith("[redacted ppk sha256:") and " ok" not in out, out


# 2026-12-12: a "pat_" + base64 token (about 90 characters) was pasted into plan-chat and printed
# into a lead's transcript. The token kind stops at "+" and "/", so a base64 key was stored in
# pieces: 637 of these 1600 probes leaked a run of 8+ characters, the longest 72. Fake values only,
# built here from a seeded generator.
def _longest_surviving_run(body, out, floor=8):
    for n in range(len(body), floor - 1, -1):
        if any(body[i : i + n] in out for i in range(len(body) - n + 1)):
            return n
    return 0


def _encoded_probes():
    import base64

    rnd = _random.Random(1212)
    for i in range(400):
        raw = rnd.randbytes(66)  # 88 characters of base64, about 90 with the prefix
        body = (base64.urlsafe_b64encode if i % 2 else base64.b64encode)(raw).decode()
        tok = ("pat_" + body) if i % 4 < 2 else body  # half prefixed, half bare
        for ctx in (
            f"here is the token {tok} thanks",
            json.dumps({"content": f"key:\n{tok}"})[1:-1],  # raw JSONL, right after a \n escape
            f'"{tok}"',
            f"token={tok}",
        ):
            yield body, ctx


def test_base64_secrets_leak_no_run_of_eight():
    runs = [_longest_surviving_run(body, redact(ctx)) for body, ctx in _encoded_probes()]
    leaks = [n for n in runs if n]
    assert len(runs) == 1600
    assert leaks == [], f"{len(leaks)} of 1600 leaked, longest {max(leaks)}"


_ENC_CONTEXTS = {
    "prose": lambda t: f"here is {t} ok",
    "jsonl": lambda t: json.dumps({"c": f"k:\n{t}"})[1:-1],
    "quoted": lambda t: f'"{t}"',
    "assign": lambda t: f"token={t}",
    "json-escaped-slash": lambda t: json.dumps({"c": t})[1:-1].replace("/", "\\/"),
    "url-query": lambda t: (
        "https://x.example/cb?code=" + __import__("urllib.parse").parse.quote(t, safe="") + "&s=1"
    ),
    "after-colon": lambda t: f"host:{t}",
    "sentence-end": lambda t: f"it was {t}.",
}


def _key_has_marker(body):
    return "+" in body or "/" in body or body.endswith("=")


@pytest.mark.parametrize("nbytes", [15, 16, 18, 24, 32, 33, 48, 66, 96])
@pytest.mark.parametrize("variant", ["std", "std-nopad", "url", "url-nopad"])
@pytest.mark.parametrize("prefix", ["pat_", ""], ids=["pat", "bare"])
def test_base64_keys_by_length_context_and_variant(nbytes, variant, prefix):
    """Every pat_ key, and every bare key holding "+", "/", "=" padding or a digit, leaks no run of 8+.

    Not pinned here, and measured instead: a bare key with NONE of those characters and no digit is the
    letters kind's (a249396b; test_a_bare_key_with_no_digit_and_no_marker_is_taken pins its rates); and a "/"-only key fails the
    path gate by chance about 1 in 10,000 (2 of 21,600 measured). Both are below.
    """
    import base64

    enc = base64.urlsafe_b64encode if variant.startswith("url") else base64.b64encode
    rnd = _random.Random(nbytes * 31 + len(variant) * 7 + len(prefix))
    checked = 0
    for _ in range(60):
        body = enc(rnd.randbytes(nbytes)).decode()
        if variant.endswith("nopad"):
            body = body.rstrip("=")
        if not prefix and not _key_has_marker(body) and not any(c.isdigit() for c in body):
            continue  # the token kind's digit rule, measured in the docstring
        for name, wrap in _ENC_CONTEXTS.items():
            text = wrap(prefix + body)
            n = _longest_surviving_run(body, redact(text))
            assert n == 0, f"{name}: a run of {n} survived from {text!r}"
            checked += 1
    assert checked >= 8 * 20


def test_residual_rates_for_bare_keys_are_what_the_docstring_says():
    import base64

    rnd = _random.Random(2026)
    gate_misses = 0
    for _ in range(2000):
        body = base64.b64encode(rnd.randbytes(18)).decode()  # 24 characters, the short end
        if _key_has_marker(body) and _longest_surviving_run(body, redact(f"k {body} k")):
            gate_misses += 1
    assert (
        gate_misses <= 4
    )  # measured 2 in 21,600 across lengths; 4 of 2000 here would be a regression


def test_a_json_escaped_slash_and_url_escapes_do_not_cut_a_key():
    body = "Ab3dEf9hJkLmNoPq/rStUv2xYz+aB4dEfGh/jK"
    assert _longest_surviving_run(body, redact(body.replace("/", "\\/"))) == 0
    q = body.replace("/", "%2F").replace("+", "%2B") + "%3D"
    out = redact("https://x.example/cb?code=" + q + "&s=1")
    assert _longest_surviving_run(body, out) == 0
    assert out.startswith("https://x.example/cb?code=[redacted encoded sha256:") and out.endswith(
        "]&s=1"
    )


def test_a_key_longer_than_any_old_bound_is_taken_whole():
    import base64

    body = base64.b64encode(_random.Random(9).randbytes(4500)).decode()  # 6000 characters
    for tok in (body, "pat_" + body):
        out = redact(f"x {tok} y")
        assert _longest_surviving_run(body, out) == 0
        assert out.count("[redacted ") == 1


@pytest.mark.parametrize(
    "make",
    [
        lambda n: "A/" * (8 * n // 3),
        lambda n: "Ab1+" * (4 * n // 3),
        lambda n: "\\/" * (8 * n // 3),
        lambda n: "%2F" * (16 * n // 9),
        lambda n: ("x" * 19 + "/") * (n // 4),
        lambda n: "pat_" * (4 * n // 3),
    ],
    ids=["slash-runs", "plus-runs", "escaped-slashes", "url-escapes", "near-misses", "pat-heads"],
)
def test_encoded_and_pat_scan_in_linear_time_flat(make, scales_linearly):
    # Flow fbc43bb9: growth from n to 8n (8n reaches the old fixed inputs), not a 2 s wall-clock bound
    scales_linearly(make, redact, n=2_812)


def test_a_pat_token_gets_its_own_kind_and_redaction_is_idempotent():
    import base64

    body = base64.b64encode(_random.Random(5).randbytes(66)).decode()
    out = redact(f"x pat_{body} y")
    assert out == f"x {_ph('pat', 'pat_' + body)} y"
    assert redact(out) == out


def test_a_bare_base64_key_with_slashes_is_one_placeholder():
    import base64

    rnd = _random.Random(11)
    body = next(
        b
        for b in (base64.b64encode(rnd.randbytes(33)).decode() for _ in range(500))
        if "/" in b and "+" in b
    )
    out = redact(f"k {body} k")
    assert out == f"k {_ph('encoded', body)} k"
    assert redact(out) == out


@pytest.mark.parametrize(
    "plain",
    [
        "/home/jp/Projects/memorypalace/mempalace/redact.py",
        "~/.claude/projects/-home-jp-Projects-palace-nemotron/2ca17ab7-9efe-4c37-bc71-2a23568bc11c.jsonl",
        "-home-jp-Projects-palace-nemotron/2ca17ab7-9efe-4c37-bc71-2a23568bc11c",
        "Projects/palace-nemotron/scratch/age-orphans/p95-sweep-20261213",
        "app/src/main/java/in/jphe/storyvox/ui/PlayerScreen2",
        "https://github.com/techempower-org/mempalace/blob/main/mempalace/redact.py",
        "see techempower-org/palace-daemon/pull/385 and jphein/forge-gateway#70",
        "dates 2026/12/12 and 12/12/2026, times 09:43:07, ratio 50/60",
        "origin/main..HEAD on fix/redact-pat-token-2026-12-12",
        "PATH=/usr/local/bin:/usr/bin:/home/jp/.local/bin",
        "x=1+2=3 and C++/Java/Python3 and a/b/c/d/e/f/g/h/i/j/k/l",
        "srv/fleet/transcripts/Katana/2ca17ab7-9efe-4c37-bc71-2a23568bc11c",
        "drawer_palace_nemotron_references_d6daffa975cc887fcae92963/sessions/2026-12-12",
        "SECRET_FILE=/run/secrets/calcom and key=REDACTED-xxxxxxxxxxxxxxxxxxxx",
        "pat_" + "x" * 250 + "A" * 30 + " a pat_ with one case in its first 200 units",
        "compare Claude/OpenAI/Gemini on it",
        "def pat_token_validation_check_name(): pass",
    ],
)
def test_encoded_kind_keeps_paths_urls_and_dates(plain):
    assert redact(plain) == plain


@pytest.mark.parametrize(
    "make",
    [
        lambda n: "pat_/" * n,
        lambda n: "pat_\\/" * n,
        lambda n: "Ab3dEf9hJkLmNoPqRsTu+" + "=" * (5 * n),
        lambda n: "Ab3dEf9hJkLmNoPqRsTu+" + "%3D" * (2 * n),
        lambda n: "k=" * (3 * n),
        lambda n: "A/" * (3 * n),
    ],
    ids=["pat-slash", "pat-escaped-slash", "padding", "url-padding", "assignments", "slash-runs"],
)
def test_encoded_and_pat_time_grows_linearly(make, scales_linearly):
    """xreview r2 of #690: 4x the input must cost about 4x the time, not 16x (CPU time, Flow fbc43bb9)."""
    scales_linearly(make, redact, n=4_000, factor=4)


# 2026-12-13, CHECK palace-secret-drawers: a run with inner "=" signs ("<17>=<5>=<27>@mail.gmail.com>",
# "<8>=<15>=<26>@…") was cut by the token kind, which took only the tail after the last "="; the head
# (value bytes, not a name) stayed in clear and, ending in "=", read as padded base64 on the next
# redact(). Fake values only, built here.
_ANY_PH = __import__("re").compile(r"\[redacted [a-z]+(?: sha256:[0-9a-f]{8})?\]")


def _rand_seg(rnd, n, alphabet=_string.ascii_letters + _string.digits):
    while True:
        s = "".join(rnd.choice(alphabet) for _ in range(n))
        if (
            any(c.isupper() for c in s)
            and any(c.islower() for c in s)
            and any(c.isdigit() for c in s)
        ):
            return s


@pytest.mark.parametrize("lens", [(17, 5, 27), (8, 15, 26), (12, 3, 30)])
def test_a_run_cut_at_inner_equals_is_taken_whole_and_idempotent(lens):
    rnd = _random.Random(sum(lens))
    run = "=".join(_rand_seg(rnd, n) for n in lens)
    for wrap in ("<{}@mail.gmail.com>", "id: {} ok", '"{}"'):
        text = wrap.format(run)
        out = redact(text)
        assert out == wrap.format(_ph("encoded", run)), text  # no byte of the run survives
        assert redact(out) == out


def test_a_run_whose_inner_equals_tail_has_few_distinct_characters_is_taken_whole():
    # #784 CodeRabbit: the tail is #619's repetitive sample (7 distinct), which the shape pass now takes;
    # the inner-equals rule must see it too, or the head stays in clear and a second pass rewrites it.
    head = _rand_seg(_random.Random(784), 18)
    run = head + "=" + REPETITIVE
    out = redact(f"k {run} k")
    assert head not in out and "qW3eqW3e" not in out
    assert out == f"k {_ph('encoded', run)} k"
    assert redact(out) == out


@pytest.mark.parametrize("name", ["SESSION_ID", "x-goog-auth"])
@pytest.mark.parametrize("eq", ["=", "%3D", "%3d"])
def test_a_named_value_with_inner_equals_keeps_the_name_and_no_value_byte(name, eq):
    rnd = _random.Random(len(name) + len(eq))
    value = _rand_seg(rnd, 15) + "=" + _rand_seg(rnd, 26)
    out = redact(f"k {name}{eq}{value} k")
    assert out == f"k {name}{eq}{_ph('encoded', value)} k"
    assert redact(out) == out


@pytest.mark.parametrize("eq", ["=", "%3D", "%3d"])
def test_a_name_that_would_read_as_padding_goes_with_its_value(eq):
    """xreview r1 of #691: "abcdefghijklmnopqRst=" left alone is padded base64 to the next redact(), so
    keeping it broke idempotence; it goes with the value instead."""
    name = "abcdefghijklmnopqRst"
    rnd = _random.Random(len(eq))
    value = _rand_seg(rnd, 15) + "=" + _rand_seg(rnd, 26)
    run = f"{name}{eq}{value}"
    out = redact(f"k {run} k")
    assert out == f"k {_ph('encoded', run)} k"
    assert redact(out) == out


@pytest.mark.parametrize(
    "tail", ["[redacted nonsense", "[redacted token sha256:12345678] k"], ids=["malformed", "valid"]
)
@pytest.mark.parametrize("eq", ["=", "%3D"])
def test_a_literal_placeholder_after_a_run_does_not_keep_it(tail, eq):
    """xreview r2 of #691: what follows a run is the writer's text, so a "[redacted " typed after it must
    not decide that the run is a kept name."""
    run = f"abcdefghijklmnopqRst{eq}"
    assert redact(f"k {run}{tail}") == f"k {_ph('encoded', run)}{tail}"
    assert redact(f"k {run}{tail}", skip_hex=True) == f"k {_ph('encoded', run)}{tail}"


@pytest.mark.parametrize("name", ["token", "apiKey"])
def test_a_credential_name_is_the_assignment_kinds_and_stays_idempotent(name):
    rnd = _random.Random(len(name))
    value = _rand_seg(rnd, 15) + "=" + _rand_seg(rnd, 26)
    out = redact(f"{name}={value} done")
    assert out == f"{name}=[redacted assignment] done"
    assert redact(out) == out


@pytest.mark.parametrize("eq", ["=", "%3D", "%3d"])
def test_a_head_that_is_no_name_goes_with_an_encoded_tail(eq):
    """xreview r1 of #691: the "name=<encoded value>" shortcut kept any head, so a 19-character random
    head stayed in clear and, with its "=", was taken on the next call."""
    head = "aB3cD4eF5gH6jK7mN8p"
    tail = "qR9sT0uV1wX2yZ3aC4dE5fG6hJ7="
    out = redact(f"k {head}{eq}{tail} k")
    assert out == f"k {_ph('encoded', head + eq + tail)} k"
    assert redact(out) == out


def test_a_run_the_later_pass_cuts_in_several_pieces_is_one_placeholder():
    rnd = _random.Random(31)
    run = "=".join([_rand_seg(rnd, 17), _rand_seg(rnd, 25), _rand_seg(rnd, 25)])
    out = redact(f"k {run} k")
    assert out == f"k {_ph('encoded', run)} k"
    assert redact(out) == out


def test_skip_hex_leaves_a_hex_value_and_still_takes_a_cut_token():
    rnd = _random.Random(32)
    head = _rand_seg(rnd, 17)
    hexrun = f"{head}={'0123456789abcdef' * 3}"
    assert redact(f"k {hexrun} k", skip_hex=True) == f"k {hexrun} k"
    run = f"{head}={_rand_seg(rnd, 5)}={_rand_seg(rnd, 27)}"
    out = redact(f"k {run} k", skip_hex=True)
    assert out == f"k {_ph('encoded', run)} k"
    assert redact(out, skip_hex=True) == out


def test_a_stored_head_left_before_a_placeholder_goes_and_a_short_name_stays():
    """Drawers written before this fix hold "<head>=<5>=[redacted token …]": that 20+ unit head ends in
    "=" and is taken as padded base64 on the next redact() (as before), once; a short name stays."""
    rnd = _random.Random(33)
    head = _rand_seg(rnd, 17) + "=" + _rand_seg(rnd, 5) + "="
    tok = _ph("token", "x" * 27)
    out = redact(f"<{head}{tok}@mail.gmail.com>")
    assert out == f"<{_ph('encoded', head)}{tok}@mail.gmail.com>"
    assert redact(out) == out
    kept = f"k SESSION_ID={tok} k"
    assert redact(kept) == kept


@pytest.mark.xfail(
    strict=True,
    reason="residual, Flow 8a08d5b9: a head under 20 units left before a placeholder (a stored pre-fix "
    "drawer, or a vendor pass that took the tail first) is below every shape's floor, and without "
    "provenance no rule tells it from a name (xreview r2 of #691); the same on main",
)
@pytest.mark.parametrize(
    "text",
    [
        "k aB3cD4eF5gH6jK7mN8=[redacted token sha256:12345678] k",
        "k aB3cD4eF5gH6jK7mN8=ghp_" + "A1" * 18 + " k",
    ],
    ids=["stored", "vendor-tail"],
)
def test_a_short_head_before_a_taken_value_is_a_known_residual(text):
    assert "aB3cD4eF5gH6jK7mN8" not in redact(text)


def test_runs_with_inner_equals_are_idempotent_and_leak_no_value_byte():
    """Seeded A=B[=C[=D]] runs (each part mixed case with a digit) in prose. Once any part is taken,
    what is left besides placeholders is exactly the context, plus the first part and its "=" only when
    that part has a name's shape. Among such taken runs, a random first part kept that way is pinned
    at 3% or less (the conditional rate in this sample, not _is_name's rate on any one length)."""
    from mempalace.redact import _is_name

    rnd = _random.Random(1213)
    taken = heads_kept = 0
    for _ in range(2000):
        segs = [_rand_seg(rnd, rnd.randint(3, 30)) for _ in range(rnd.randint(2, 4))]
        run = "=".join(segs)
        text = f"k {run} k"
        out = redact(text)
        assert redact(out) == out, run
        if out == text:
            continue
        taken += 1
        left = _ANY_PH.sub("", out)
        if left == f"k {segs[0]}= k":
            assert _is_name(segs[0]), (run, out)
            heads_kept += 1
        else:
            assert left == "k  k", (run, out)
    assert taken > 1000
    assert heads_kept * 100 <= taken * 3, (heads_kept, taken)


# --- webhook ids beside their name (2026-12-13: an HA error's id, cut to a 22-hex fragment, reached a transcript) ---
_WH_FRAG = "5e1d" + "0c9a7b3f" + "26d4e8a1c0"  # 22 hex: the cut-off shape the hex rule left whole
_WH_FULL = "9c1f" + "4e2a7b3d" * 7 + "0a1b2c3d"[:4]  # 64 hex
_WH_HA = (
    "Rk3x" + "-q9_Tz2" + "mWb8YpL4" + "sN0vJ6hD" + "cA1eG5uF7iK"
)  # 43 urlsafe, an HA automation id's shape


@pytest.mark.parametrize(
    "text,secrets",
    [
        ("Error for call_service at pos 1: Device(s) with webhook id(s) " + _WH_FRAG, [_WH_FRAG]),
        ("Device(s) with webhook id(s) " + _WH_FULL + " not registered", [_WH_FULL]),
        (
            "Device(s) with webhook id(s) " + _WH_FRAG + ", " + _WH_FULL + " are gone",
            [_WH_FRAG, _WH_FULL],
        ),
        ("Received remote request for local webhook " + _WH_HA, [_WH_HA]),
        ("      webhook_id: " + _WH_HA, [_WH_HA]),
        ('      webhook_id: "' + _WH_HA + '"', [_WH_HA]),
        ("WEBHOOK-ID=" + _WH_FRAG, [_WH_FRAG]),
        ("the webhook ids " + _WH_FRAG + ",  " + _WH_HA, [_WH_FRAG, _WH_HA]),
    ],
)
def test_a_webhook_id_beside_its_name_is_redacted(text, secrets):
    out = redact(text)
    assert all(s not in out for s in secrets), out
    assert _ASSIGN in out
    assert redact(out) == out


def test_a_webhook_id_in_json_stays_parseable():
    out = redact(json.dumps({"webhook_id": _WH_HA, "n": 1}))
    assert json.loads(out) == {"webhook_id": _ASSIGN, "n": 1}


# Rule A (an assignment), narrowed by the lead after nine review rounds: a quoted value to its closing quote, an
# unquoted scalar to the next delimiter. The reviewers' scalar counterexamples (r2 decimals and exponents, r3 the
# 64-hex id shaped 111…e222…, r5 short numbers) stay; nested and escaped-JSON values are follow-up design work.
_WH_TAIL = "1" * 8 + "e+" + "2" * 24
_WH_VALUES = [
    "4" + "8213907561",
    "12345678" + ".5",
    "-" + "12345678",
    "12345678" + "e+10",
    "12345678" + ".5e-3",
    "1" * 31 + "e" + "2" * 32,  # r3
    "1" + "e9",
    "1.2345" + "6789",
    "-" + "1234567",
    "0." + "12345678",
    "4217",  # r5
]  # true, false and null under a webhook key are not ids and are kept (test_a_json_literal_under_a_webhook_key_is_kept)


def _wh_json(value, compact):
    return (
        '{"webhook_ids"'
        + (":" if compact else ": ")
        + value
        + (',"n":1}' if compact else ', "n": 1}')
    )


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("value", _WH_VALUES)
def test_any_bare_json_scalar_after_a_webhook_key_is_replaced_whole(compact, value):
    out = redact(_wh_json(value, compact))
    assert json.loads(out) == {"webhook_ids": _ASSIGN, "n": 1}
    assert redact(out) == out


@pytest.mark.parametrize("value", _WH_VALUES)
def test_any_bare_scalar_in_escaped_json_is_replaced_whole(value):
    out = redact(json.dumps({"log": '{"webhook_id": ' + value + ', "n": 2}'}))
    assert json.loads(json.loads(out)["log"]) == {"webhook_id": _ASSIGN, "n": 2}


def test_a_quoted_value_in_escaped_json_is_replaced_to_its_escaped_quote():
    out = redact(json.dumps({"log": '{"webhook_id": "' + _WH_HA + '", "n": 2}'}))
    assert json.loads(json.loads(out)["log"]) == {"webhook_id": _ASSIGN, "n": 2}
    assert _WH_HA not in out


def test_a_quoted_value_is_gone_to_its_closing_quote_past_an_escaped_one():
    out = redact('{"webhook_id":"abc\\"def' + '1234","n":3}')  # xreview r6 item 2
    assert json.loads(out) == {"webhook_id": _ASSIGN, "n": 3}
    assert (
        redact('webhook_id="' + "abcd1234" + '.5e+9" next') == 'webhook_id="' + _ASSIGN + '" next'
    )
    assert redact("webhook_id='" + _WH_TAIL + "' next") == "webhook_id='" + _ASSIGN + "' next"


def test_an_unclosed_quote_goes_to_its_line_end():
    out = redact('webhook_id: "abc' + "def1234\nnext line")
    assert out == 'webhook_id: "' + _ASSIGN + "\nnext line"


@pytest.mark.parametrize(
    "first",
    ["abcd" + "1234", "12345678" + ".5", "-" + "1234567", "1" * 31 + "e" + "2" * 32, "abcd"],
)  # r5: a non-id item first
@pytest.mark.parametrize("later", [_WH_TAIL, "abcd" + "1234.5e+9", "deadbeef" + "+cafe12"])  # r4
def test_an_unquoted_assigned_list_takes_every_digit_bearing_item(first, later):
    out = redact("webhook ids: " + first + ", " + later + " done")
    assert out == "webhook ids: " + _ASSIGN + " done"


# A JSON line is parsed: every string and number at any depth under a webhook key is replaced, and the
# line is written back only when something changed. Values that held the parked text-scanner branch's edge cases.
_WH_ID = "abcd" + "1234"
_WH_NESTED = [
    '["' + _WH_ID + '"]',
    '{"a": "' + _WH_ID + '"}',
    '[[1, 2], ["' + _WH_ID + '"]]',
    '{"a": {}, "b": "' + _WH_ID + '"}',
    '{"x": "}]\\"", "b": "' + _WH_ID + '"}',  # brackets and an escaped quote inside a string
    "[" + "4" + "8213907561" + ', {"deep": [["' + _WH_ID + '"]]}]',
]


def _leaves(value):
    if isinstance(value, dict):
        return [x for v in value.values() for x in _leaves(v)]
    if isinstance(value, list):
        return [x for v in value for x in _leaves(v)]
    return [value]


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("value", _WH_NESTED)
def test_a_list_or_object_under_a_webhook_key_loses_every_id_and_stays_valid(compact, value):
    text = (
        '{"webhook_ids":'
        + ("" if compact else " ")
        + value
        + (',"n":3}' if compact else ', "n": 3}')
    )
    out = redact(text)
    data = json.loads(out)
    assert data["n"] == 3
    assert _WH_ID not in out and "8213907561" not in out
    assert all(leaf == _ASSIGN for leaf in _leaves(data["webhook_ids"])), data
    assert redact(out) == out


def test_the_r3_id_is_gone_unquoted_and_in_prose():
    hex_id = "1" * 31 + "e" + "2" * 32
    for text in ("webhook_id: " + hex_id, "webhook id " + hex_id + " is not registered"):
        out = redact(text)
        assert "1" * 31 not in out and "2" * 32 not in out


def test_prose_takes_the_digit_token_and_a_comma_list_and_leaves_the_sentence():
    assert redact("webhook id " + "4217 failed") == "webhook id " + _ASSIGN + " failed"
    assert redact("webhook id " + _WH_FRAG + ".") == "webhook id " + _ASSIGN + "."
    out = redact("webhook id(s) " + _WH_FRAG + ", " + _WH_TAIL + ", " + _WH_HA + " are gone")
    assert out == "webhook id(s) " + _ASSIGN + " are gone"


def test_a_prose_id_inside_a_json_string_leaves_the_json_valid():
    # xreview r10 #1: the prose token stopped only at a blank, so it took the closing quote and brace with it
    for msg in (
        "webhook id 4217",
        "webhook id(s) " + _WH_FRAG,
        "webhook id " + _WH_FRAG + ", " + _WH_TAIL,
    ):
        out = redact(json.dumps({"message": msg, "n": 1}, separators=(",", ":")))
        assert json.loads(out)["n"] == 1
        assert json.loads(out)["message"].endswith(_ASSIGN)


def test_a_quoted_prose_id_with_a_digit_still_goes():
    assert redact('webhook id "abcd' + '1234" failed') == 'webhook id "' + _ASSIGN + '" failed'


@pytest.mark.parametrize("tail", ["!", "?", ")", ";", ",", ".", "...", "). Next"])
def test_sentence_terminators_after_a_prose_id_stay(tail):
    # xreview r10 #4
    assert redact("(see webhook id " + _WH_FRAG + tail) == "(see webhook id " + _ASSIGN + tail


def test_a_bare_word_after_a_quoted_webhook_key_goes_in_the_keys_quotes():
    # not JSON (YAML-ish), but the placeholder must not leave a bare word behind it
    out = redact('"webhook_id": ' + _WH_HA)
    assert _WH_HA not in out
    assert out == '"webhook_id": "' + _ASSIGN + '"'


@pytest.mark.parametrize(
    "make",
    [
        lambda n: "webhook id" + " " * n + "!",
        lambda n: "webhook_id" + " " * n + ":" + " " * n + "!",
        lambda n: '"webhook_id"' + " " * n + "!",
        lambda n: "local" + " " * n + "webhook" + " " * n + "!",
        lambda n: "webhook id " * (2 * n),
        lambda n: "webhook_id: [" * (2 * n),  # a value that opens a list is not read
        lambda n: '"webhook_id": "' * (2 * n),  # every quoted value runs into the next key
        lambda n: "webhook_id: {" + '"\\' * (5 * n),
        lambda n: '"webhook_id": "' + "\\x" * (5 * n),  # a quoted body of escapes
        lambda n: (
            ('{"webhook_id": ' + "[" * 4_000 + "\n") * (n // 250)
        ),  # deep nesting, each line unbalanced
        lambda n: "webhook_id: [\n" * (n // 2),
    ],
)
def test_adversarial_webhook_separators_scan_in_linear_time(make, scales_linearly):
    """xreview r1 #1 on #692: the old "[ \\t]*[=:]?[ \\t]*" took 6 s on the first input. Flow fbc43bb9: growth from
    n to 8n (8n reaches the old fixed inputs), not a 2 s wall-clock bound."""
    from mempalace.redact import _redact_webhook_json

    scales_linearly(make, _redact_webhook_json, n=1_250)


@pytest.mark.parametrize(
    "text",
    [
        "Device(s) with webhook id(s) are not registered",  # prose: no digit in the next word
        "webhook_id: !secret realm_scry_webhook_id",  # a YAML reference, not a value
        "Received remote request for local webhook <id>",  # already a placeholder
        "the webhook fired at 11:08 for glenn-precision",  # "webhook" alone is not a label
        "mywebhook_id: " + _WH_FRAG,  # the name must stand alone
        "webhook_id_suffix" + "123456",  # no right boundary after the label (xreview r1 #2)
        "webhook identity" + "ABC12345",  # "webhook id" then more word is not the label
        "webhook-ids2" + "024abcd",
        'webhook id "disabled"',  # a quoted prose word without a digit (xreview r10 #2)
        "not-webhook_id: abcd" + "1234",  # "-" before the label (r10 #3)
        "x.webhook_id=abcd" + "1234",  # "." before the label
    ],
)
def test_text_the_webhook_rule_must_leave(text):
    from mempalace.redact import _redact_webhook_json

    assert _redact_webhook_json(text) == text


def test_the_fragment_was_the_gap():
    """The 22-hex fragment alone (no name beside it) is still passed by every other rule: the name is what tells."""
    assert redact("x " + _WH_FRAG + " y") == "x " + _WH_FRAG + " y"


@pytest.mark.parametrize("literal", ["true", "false", "null"])
def test_a_json_literal_under_a_webhook_key_is_kept(literal):
    # not an id; the line is unchanged, byte for byte
    text = '{"webhook_id": ' + literal + ',  "n" :1}'
    assert redact(text) == text


def test_an_unchanged_json_line_is_byte_identical():
    for text in (
        '{ "webhook_id" : true ,"note":"webhook ids are not registered",  "n":1.50 }',
        '[{"webhook_ids": []}, {"webhook_ids": {}}]',
    ):
        assert redact(text) == text


@pytest.mark.parametrize("levels", [1, 2, 4])
def test_escaped_json_in_a_string_is_parsed_and_redacted(levels):
    inner = {"webhook_ids": [12345678, _WH_ID, {"k": _WH_ID}], "n": 2}
    doc = inner
    for _ in range(levels):
        doc = {"log": json.dumps(doc)}
    out = redact(json.dumps(doc))
    assert _WH_ID not in out and "12345678" not in out
    for _ in range(levels):
        out = json.loads(out)["log"] if isinstance(out, str) else out["log"]
    data = json.loads(out) if isinstance(out, str) else out
    assert data["n"] == 2 and all(leaf == _ASSIGN for leaf in _leaves(data["webhook_ids"]))


@pytest.mark.parametrize(
    "key",
    [
        "\\u0077ebhook_id",  # the first letter as a JSON unicode escape
        "webhook\\u005fid",  # the underscore
        "\\u0057\\u0045BHOOK_ID",  # escapes and capitals
        "WEBHOOK_ID",
        "WebhookIds",
        "webhookId",
    ],
)
def test_a_webhook_key_spelled_with_escapes_or_in_any_case_is_found(key):
    text = '{"' + key + '":"' + _WH_ID + '","n":1}'
    out = redact(text)
    assert _WH_ID not in out
    assert json.loads(out)["n"] == 1


def test_duplicate_keys_and_number_texts_survive_a_rewrite():
    text = '{"a":1,"a":2,"x":1.0e5,"big":' + "1234567890" * 3 + ',"webhook_id":"' + _WH_ID + '"}'
    out = redact(text)
    assert _WH_ID not in out
    assert out.startswith('{"a":1,"a":2,"x":1.0e5,"big":' + "1234567890" * 3 + ',"webhook_id":')


def test_a_json_lines_text_is_redacted_line_by_line():
    lines = [json.dumps({"webhook_id": _WH_ID, "i": i}) for i in range(3)]
    out = redact("\n".join(lines) + "\n")
    assert out.endswith("\n") and _WH_ID not in out
    assert [json.loads(ln)["i"] for ln in out.splitlines()] == [0, 1, 2]


def test_a_pretty_printed_document_is_parsed_whole():
    text = json.dumps({"webhook_ids": {"b": _WH_ID, "c": [_WH_ID]}, "n": 3}, indent=2)
    out = redact(text)
    assert _WH_ID not in out
    # both keys under the webhook key are replaced too; the duplicate placeholder keys stay in the text
    assert out.count('"' + _ASSIGN + '":') == 2
    assert out.count("\n") == text.count("\n"), "the document lost its line breaks"
    assert json.loads(out) == {"webhook_ids": {_ASSIGN: [_ASSIGN]}, "n": 3}


def test_a_line_that_does_not_parse_goes_to_the_text_scanner():
    from mempalace.redact import _redact_webhook_json, _scan_webhook_ids

    for text in ('{"webhook_id": "' + _WH_ID + '", ', '{"webhook_id": "' + _WH_ID + '"} trailing'):
        assert _redact_webhook_json(text) == _scan_webhook_ids(text) != text


def test_a_document_past_the_depth_cap_goes_to_the_text_scanner():
    from mempalace.redact import _WEBHOOK_JSON_DEPTH, _redact_webhook_json, _scan_webhook_ids

    deep = (
        '{"webhook_ids": '
        + "[" * (_WEBHOOK_JSON_DEPTH + 2)
        + '"'
        + _WH_ID
        + '"'
        + "]" * (_WEBHOOK_JSON_DEPTH + 2)
        + "}"
    )
    assert _redact_webhook_json(deep) == _scan_webhook_ids(deep)
    shallow = '{"webhook_ids": ' + "[" * 8 + '"' + _WH_ID + '"' + "]" * 8 + "}"
    assert _WH_ID not in _redact_webhook_json(shallow)


def test_a_line_past_the_size_cap_goes_to_the_text_scanner():
    from mempalace.redact import _WEBHOOK_JSON_MAX, _redact_webhook_json, _scan_webhook_ids

    text = '{"webhook_ids": ["' + _WH_ID + '"], "pad": "' + "x" * _WEBHOOK_JSON_MAX + '"}'
    assert _redact_webhook_json(text) == _scan_webhook_ids(text)


def test_a_key_escaped_inside_json_in_a_string_passes_the_prefilter():
    # review of 305287e: the outer escape of an inner \u escape ("\\u0077") left a backslash inside "webhook"
    inner = '{"\\u0077\\u0065bhook_id":"' + _WH_ID + '","n":2}'
    out = redact(json.dumps({"log": inner}))
    assert _WH_ID not in out
    assert json.loads(json.loads(out)["log"])["n"] == 2


@pytest.mark.parametrize("key", ["Device with webhook id", "the webhook ids", "local webhook"])
def test_a_key_that_ends_in_a_webhook_label_names_its_value(key):
    # review of 305287e: the text rules took the value after such a key; the JSON path must too
    out = redact(json.dumps({key: _WH_ID, "n": 1}))
    assert _WH_ID not in out and json.loads(out)["n"] == 1


@pytest.mark.parametrize(
    "key", ["not-webhook_id", "x.webhook_id", "webhook_id_suffix", "mywebhook_id"]
)
def test_a_key_that_only_contains_a_label_does_not(key):
    text = json.dumps({key: _WH_ID})
    assert redact(text) == text


def test_an_escaped_string_beside_a_webhook_id_is_not_spelled_out(_config):
    # review of 305287e: a rewrite wrote "\\u0031" back as "1", after the configured pass had run on the escaped spelling.
    # The escaped spelling stays now, as it does in a line without a webhook id.
    (_config / "config.json").write_text('{"secret_patterns": ["acme_[0-9]{8}"]}')
    text = '{"webhook_id":"' + _WH_ID + '","note":"acme_\\u0031' + "2345678" + '"}'
    out = redact(text)
    assert out == text.replace(_WH_ID, _ASSIGN)
    assert redact(out) == out


# CodeRabbit review 6518626674 on #730.
_WH_PIN_NOTE = (
    "PIN 4821" + "\\u0031a1b2c3d4e5f6"
)  # decoded, the PIN is the head of a hash-like run and is exempt
_WH_SPLIT_TOKEN = (
    "aBcDef0123456789aBcD" + "\\u0065f1234567890AbCdEf12"
)  # decoded, 40 hex: a git sha, exempt


@pytest.mark.parametrize("note", [_WH_PIN_NOTE, _WH_SPLIT_TOKEN])
def test_a_webhook_id_does_not_change_how_the_rest_of_its_line_is_judged(note):
    line = '{"%s":"%s","note":"' + note + '"}'
    alone = redact(line % ("other", "on"))
    assert (
        note not in alone
    )  # positive control: the note is redacted in a line without a webhook id
    out = redact(line % ("webhook_id", _WH_ID))
    assert out == alone.replace('"other":"on"', '"webhook_id":"' + _ASSIGN + '"')


def test_an_exempt_identifier_field_keeps_the_escapes_of_its_text():
    # skip_shapes is the identity-metadata exemption: it may leave a value as it was, never spell it out
    text = '{"webhook_id":"' + _WH_ID + '","note":"' + _WH_SPLIT_TOKEN + '"}'
    assert redact(text, skip_shapes=True) == text.replace(_WH_ID, _ASSIGN)


@pytest.mark.parametrize(
    "text",
    [
        '{ "a" : "\\u00e9\\/x",\t"webhook_id" :"' + _WH_ID + '" , "n":1.50e3,"n": [ ] }',
        '{\n  "webhook_ids": [\n    "' + _WH_ID + '"\n  ],\n  "s": "\\ud83d\\ude00 \\ud800"\n}\n',
        # inside JSON in a string, after escapes of one and two characters
        '{"log": "\\ud83d\\ude00 \\u0077ebhook id ' + _WH_ID + ' \\u0031"}',
        r'{"log": "{ \"s\" : \"\\u0031\ud83d\ude00\",  \"webhook_id\":\"'
        + _WH_ID
        + r'\" }", "k": "\u0031"}',
    ],
)
def test_only_the_id_itself_is_replaced(text):
    assert redact(text) == text.replace(_WH_ID, _ASSIGN)


def test_a_number_inside_json_in_a_string_keeps_the_string_valid():
    out = redact(json.dumps({"log": json.dumps({"log": json.dumps({"webhook_id": 12345678})})}))
    assert json.loads(json.loads(json.loads(out)["log"])["log"]) == {"webhook_id": _ASSIGN}


@pytest.mark.parametrize(
    "first",
    [
        '"api_key":[1,2,3,4,5,6,7,8]',  # the byte-array placeholder is not a JSON value
        '"note":"your verification code is below","code":482913',
        '"note":"acct","n":' + "77" * 5,  # a configured pattern takes a bare number
    ],
)
def test_a_placeholder_that_breaks_the_json_does_not_hide_a_webhook_id(first, _config):
    (_config / "config.json").write_text('{"secret_patterns": ["(?:77){5}"]}')
    out = redact("{" + first + ',"webhook_ids":["' + _WH_ID + '",{"k":"' + _WH_ID + '"}]}')
    assert _WH_ID not in out
    assert redact(out) == out


@pytest.mark.parametrize("wrap", ["%s", '{"log": "%s"}'])
def test_the_early_walk_does_not_cut_a_longer_secret_short(wrap):
    # the text rule for an unquoted value stops at the comma; the URL rule takes the whole password, so it goes first
    out = redact(wrap % ("webhook_id=postgres://u:ab1" + ",xYzfakepassword@db.example/x"))
    assert "xYzfakepassword" not in out


@pytest.mark.parametrize("nested", [1, 2, 3, 4])
@pytest.mark.parametrize(
    "key",
    [
        "\\u005cu0077ebhook_id",  # the backslash of the inner escape is itself an escape
        "\\u005c\\u0075\\u0030077ebhook_id",  # and its "u" and a digit
        "\\\\u0077ebhook_id",
    ],
)
def test_a_label_whose_escape_is_escaped_passes_the_prefilter(key, nested):
    text = '{"log":"{\\"' + key + '\\":\\"' + _WH_ID + '\\"}"}'
    assert list(json.loads(json.loads(text)["log"])) == [
        "webhook_id"
    ]  # the fixture is what it claims
    for _ in range(nested - 1):
        text = json.dumps({"log": text})
    assert _WH_ID not in redact(text)


@pytest.mark.parametrize("outer", ["Device with webhook ids", "webhook_ids"])
def test_a_labelled_key_under_a_webhook_key_is_replaced(outer):
    # review of 1e7d478: keys under a webhook key were skipped; the text rules on main redact these
    out = redact(json.dumps({outer: {"webhook id " + _WH_ID: True}, "n": 1}))
    assert _WH_ID not in out
    doc = json.loads(out)
    assert doc["n"] == 1 and list(doc[outer].values()) == [True]


def test_an_id_as_a_key_under_a_webhook_key_is_replaced():
    # pre-existing: main's text rules leave this key too; every key under a webhook key is now replaced
    out = redact(json.dumps({"webhook_ids": {_WH_ID: "name"}}))
    assert _WH_ID not in out
    assert json.loads(out) == {"webhook_ids": {_ASSIGN: _ASSIGN}}


def test_a_nested_object_whose_keys_are_ids_loses_every_key():
    ids = ["abcd" + str(1000 + i) for i in range(3)]
    out = redact(json.dumps({"webhook_ids": {"group": {ids[0]: 1, ids[1]: [ids[2]]}}, "n": 2}))
    assert not any(i in out for i in ids)
    assert out.count('"' + _ASSIGN + '":') == 3  # duplicate placeholder keys are kept in the text
    assert json.loads(out)["n"] == 2


def test_keys_outside_a_webhook_key_are_kept():
    text = json.dumps({"settings": {"primary": "on", "backup": "off"}, "webhook_id": _WH_ID})
    out = redact(text)
    assert _WH_ID not in out
    assert json.loads(out)["settings"] == {"primary": "on", "backup": "off"}


@pytest.mark.parametrize(
    "text",
    [
        '{"webhook_id": "' + _ASSIGN + '",  "n" :1}',
        '{ "webhook_ids" : { "' + _ASSIGN + '" :  "' + _ASSIGN + '" } }',
    ],
)
def test_a_placeholder_already_present_with_odd_spacing_is_byte_identical(text):
    # review of 1e7d478: a placeholder counted as a change, so the line's whitespace was rewritten
    assert redact(text) == text


# CodeRabbit 6520904700 on #730: the walk hands the text rules a decoded string, where the escaped newline is a real one,
# and a quoted value ended there. The raw line has no newline in it, so the rules alone took the whole value.
@pytest.mark.parametrize(
    "line, ids",
    [
        (r"""{"message": "webhook_id=\"ab12\ncd34\""}""", ["ab12", "cd34"]),
        (r"""{"message": "webhook_id: \"\nQ7k2x9\""}""", ["Q7k2x9"]),
        (r"""{"message": "webhook_id='ab12\ncd34'"}""", ["ab12", "cd34"]),
        (
            r"""{"msg": "Device with webhook id=\"k3y9\nz8w7\" failed", "level": "error"}""",
            ["k3y9", "z8w7"],
        ),
    ],
)
def test_an_escaped_newline_does_not_end_a_quoted_webhook_id(line, ids):
    before = json.loads(line)
    out = redact(line)
    after = json.loads(out)
    assert not [i for i in ids if i in out], out
    assert _ASSIGN in out and after.keys() == before.keys()
    assert redact(out) == out


@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize("escape", ["\n", "\r", "\t", "\r\n", "\\\n", "\n\n", "\n" * 40, "\u000b"])
@pytest.mark.parametrize(
    "wrap", [lambda s: {"m": s}, lambda s: {s: 1}, lambda s: {"o": json.dumps({"m": s})}]
)
def test_an_escape_inside_a_quoted_webhook_id_is_part_of_it(quote, escape, wrap):
    text = "at webhook_id=" + quote + "ab12" + escape + "cd34" + quote + " end\nnext"
    want = "at webhook_id=" + quote + _ASSIGN + quote + " end\nnext"
    assert redact(json.dumps(wrap(text))) == json.dumps(wrap(want))


@pytest.mark.parametrize(
    "text, want",
    [
        ("WEBHOOK_ID=ab12\nOTHER=foo7\nLAST=1", "WEBHOOK_ID=" + _ASSIGN + "\nOTHER=foo7\nLAST=1"),
        ("webhook_id: ab12, cd34\nport: 81", "webhook_id: " + _ASSIGN + "\nport: 81"),
        ("webhook id ab12\ncd34", "webhook id " + _ASSIGN + "\ncd34"),
        (
            "webhook_id:\n  name: door7",
            "webhook_id:\n  name: door7",
        ),  # the value is on the next line: not read
    ],
)
def test_an_escaped_newline_still_ends_an_unquoted_webhook_id(text, want):
    # as in the raw line, where the escape's backslash ends it: the lines after it are not the id's
    assert redact(json.dumps({"m": text})) == json.dumps({"m": want})
    assert redact(text) == want


# Three choices nothing pinned (Oracle's read of #730, mutants G4, G10 and G11).
def test_an_empty_string_under_a_webhook_key_is_kept():
    for text in ('{"webhook_id": ""}', '{"webhook_ids": ["",  ""], "n": {"webhook_id" :""}}'):
        assert redact(text) == text


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_line_with_a_constant_json_lacks_goes_to_the_text_rules(constant):
    # not JSON, so the walk, which keeps true, must not read it; the text rules take any scalar after the label
    line = '{"webhook_id": true, "n": ' + constant + ', "webhook_ids": "ab12"}'
    want = (
        '{"webhook_id": "' + _ASSIGN + '", "n": ' + constant + ', "webhook_ids": "' + _ASSIGN + '"}'
    )
    assert redact(line) == want


def test_json_inside_a_key_is_read_by_the_text_rules_only():
    line = json.dumps({'{"webhook_id": "ab12"}': 1, '{"webhook_ids": ["cd34"]}': 2})
    want = json.dumps({'{"webhook_id": "' + _ASSIGN + '"}': 1, '{"webhook_ids": ["cd34"]}': 2})
    assert redact(line) == want


def test_a_placeholder_under_a_webhook_key_is_not_a_change():
    from mempalace.redact import _redact_webhook_json

    out = redact(json.dumps({"webhook_ids": [_WH_ID, {"a": _WH_ID}], "n": 1}))
    assert _redact_webhook_json(out) == out


@pytest.mark.parametrize(
    "make",
    [
        lambda n: '{"webhook_ids": [' + '"abcd1234", ' * n + "1]}",
        lambda n: ('{"webhook_id": "abcd1234", "s": "\\u00e9"}\n') * (n // 8),
        lambda n: '{"log": "' + "\\u0077ebhook " * n + '"}',
        lambda n: "[" * n + "]" * n + " webhook",
    ],
)
def test_the_json_path_scales_linearly(make, scales_linearly):
    from mempalace.redact import _redact_webhook_json

    scales_linearly(make, _redact_webhook_json, n=1_250)


# Flow a249396b: a bare key with no digit and no "+", "/" or "=" (the residual measured above). Keys are random,
# built at run time.
def _digitless_keys(nbytes, count, seed):
    import base64

    rnd = _random.Random(seed)
    out = []
    while len(out) < count:
        enc = base64.b64encode if rnd.random() < 0.5 else base64.urlsafe_b64encode
        body = enc(rnd.randbytes(nbytes)).decode().rstrip("=")
        if any(c.isdigit() for c in body) or _key_has_marker(body):
            continue
        if (
            not (any(c.isupper() for c in body) and any(c.islower() for c in body))
            or len(set(body)) < 8
        ):
            continue
        out.append(body)
    return out


@pytest.mark.parametrize("nbytes,max_missed", [(24, 30), (36, 12)])
def test_a_bare_key_with_no_digit_and_no_marker_is_taken(nbytes, max_missed):
    """Of 2000 random digitless keys, at most 30 of 32 characters (1.5%; measured 0.8% by
    scripts/measure_letters_kind.py) and 12 of 48 (0.6%; measured 0.2%) stay; a taken key leaves no run of 8+."""
    missed = 0
    for body in _digitless_keys(nbytes, 2000, nbytes * 7919):
        out = redact(f"key {body} end")
        if body in out:
            missed += 1
        else:
            assert _longest_surviving_run(body, out) == 0, out
    assert missed <= max_missed


_LETTER_KEY = "aBCdEFgHIjKLmNOpQRsTU"  # a fixed digitless key-shaped run the letters kind takes


@pytest.mark.parametrize(
    "wrap",
    [
        lambda k: f"/tmp/report.{k}.txt",
        lambda k: f"https://example.{k}.com/",
        lambda k: f"see {k}.",
        lambda k: f'"{k}"',
        lambda k: f"x={k}&y=1",
    ],
    ids=["dotted-path", "url-host", "sentence", "quoted", "query"],
)
def test_letters_kind_takes_a_key_where_the_token_kind_takes_one(wrap):
    """Contexts are the token kind's: a key-shaped dotted segment in a path or URL is a key either way (the token
    kind already takes "report.<key with a digit>.txt"), so the letters kind takes it too, and only the run."""
    with_digit = _LETTER_KEY[:3] + "3" + _LETTER_KEY[4:]
    for k in (_LETTER_KEY, with_digit):
        out = redact(wrap(k))
        assert k not in out and "[redacted token sha256:" in out, (k, out)
        assert out.replace(out[out.index("[redacted") : out.index("]") + 1], k) == wrap(k)


def test_letters_kind_never_starts_after_a_slash():
    """A run right after "/" is part of a longer path run: that whole run is the encoded kind's to judge."""
    out = redact(f"/tmp/{_LETTER_KEY}/x")
    assert "[redacted token" not in out


@pytest.mark.parametrize("nbytes", [18, 24, 36])
def test_redact_is_idempotent_with_the_letters_kind(nbytes):
    contexts = [
        lambda k: f"k {k} k",
        lambda k: f'"{k}"',
        lambda k: f"x={k}&y",
        lambda k: f"path/{k}/z",
        lambda k: f"\\n{k}\\n",
        lambda k: f"{k}{k}",
        lambda k: f"tok ab3dEf9hJkLmNoPq/rStUv2xYz+aB4dEfGh/jK and {k}",
    ]
    for body in _digitless_keys(nbytes, 300, nbytes * 31):
        for c in contexts:
            once = redact(c(body))
            assert redact(once) == once, once


def test_generated_placeholders_are_not_taken_again():
    for kind in ("token", "encoded", "hex", "quoted"):
        ph = f"[redacted {kind} sha256:0a1b2c3d]"
        assert redact(f"x {ph} y") == f"x {ph} y"


def test_skip_shapes_skips_the_letters_kind_and_skip_hex_does_not():
    """skip_shapes is for metadata values that must stay (the broad shapes off); the letters kind is one of them.
    skip_hex skips only the hex kind."""
    text = f"see {_LETTER_KEY} here"
    assert redact(text, skip_shapes=True) == text
    assert _LETTER_KEY not in redact(text, skip_hex=True)


@pytest.mark.parametrize("name", ["CILinearToSRGBToneCurve", "Py_BEGIN_ALLOW_THREADS"])
def test_the_accepted_price_acronym_dense_names_are_taken(name):
    """The measured cost (0.57% of 12,014 source names): acronym-dense and C API names break case like keys."""
    assert name not in redact(f"see {name} here")


@pytest.mark.parametrize(
    "name",
    [
        "getUserIdFromSessionToken",
        "XMLHttpRequestUploadEventTarget",
        "SecretPatternsUnavailableErrorHandler",
        "test_a_bare_key_with_no_digit_and_no_marker_is_taken",
        "-home-jp-Projects-palace-nemotron",
        "CONSTANT_CASE_NAME_THAT_IS_LONG",
        "palace-secrets-shard-rotation-notes",
        "HTTPServerErrorResponseHandler",
        "parseHTMLDocumentFromString",
        "TestSSHReusesAMasterOnlyFromAnAnchoredPrivateDir",
    ],
)
def test_identifiers_with_no_digit_stay(name):
    assert redact(f"see {name} here") == f"see {name} here"


def test_the_measurement_script_cuts_the_corpus_with_the_kinds_own_pattern(tmp_path):
    """scripts/measure_letters_kind.py's corpus is what the kind can see: an assignment value, a quoted run
    and an escaped one are all in it (xreview #699 r2)."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "scripts" / "measure_letters_kind.py"
    spec = importlib.util.spec_from_file_location("measure_letters_kind", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    names = ["CILinearToSRGBToneCurve", "XMLHttpRequestUploadTarget", "getUserIdFromSessionToken"]
    (tmp_path / "a.py").write_text(f"x={names[0]}\ny = '{names[1]}'\nz = \"\\n{names[2]}\"\n")
    assert mod.names([str(tmp_path)]) == set(names)


# Flow 8a2589a5: a smart-bulb library printed its devices as Python reprs, ``'aesKey': ['<16 characters>']``. A
# 16-character device key is too short for the shapes, and the assignment rule did not read a list, so a re-mine
# brought the keys back. Each key is built at run time; the file holds none.
def _aes(seed):
    return _rand_seg(_random.Random(seed), 16)


def test_a_bulb_aeskey_list_loses_its_key_and_keeps_its_neighbours():
    k = _aes(1)
    text = f"{{'name': 'Hall Bulb', 'aesKey': ['{k}'], 'mac': 'AA:BB:CC:DD:EE:FF', 'online': True}}"
    out = redact(text)
    assert k not in out
    assert out == (
        "{'name': 'Hall Bulb', 'aesKey': ['[redacted assignment]'], 'mac': 'AA:BB:CC:DD:EE:FF', 'online': True}"
    )
    assert redact(out) == out


@pytest.mark.parametrize(
    "fmt, want",
    [
        (
            '"aesKey": ["{a}", "{b}"]',
            '"aesKey": ["[redacted assignment]", "[redacted assignment]"]',
        ),
        (
            "'aes_key': [\n    '{a}',\n    '{b}',\n]",
            "'aes_key': [\n    '[redacted assignment]',\n    '[redacted assignment]',\n]",
        ),
        (
            '{{\\"aesKey\\": [\\"{a}\\", \\"{b}\\"]}}',
            '{{\\"aesKey\\": [\\"[redacted assignment]\\", \\"[redacted assignment]\\"]}}',
        ),
        (
            "aes_key = [{a}, {b}] next",
            "aes_key = [[redacted assignment], [redacted assignment]] next",
        ),
        ('"api_key": ["{a}"]', '"api_key": ["[redacted assignment]"]'),
        ("'aesKey': ['{a}', '{b}'", "'aesKey': ['[redacted assignment]', '[redacted assignment]'"),
        ("'aesKey': ['{a}', ", "'aesKey': ['[redacted assignment]', "),
        (
            "aes_key = [[redacted assignment], {a}]",
            "aes_key = [[redacted assignment], [redacted assignment]]",
        ),
    ],
)
def test_every_item_of_a_flat_list_after_a_secret_name_goes(fmt, want):
    a, b = _aes(2), _aes(3)
    out = redact(fmt.format(a=a, b=b))
    assert a not in out and b not in out
    assert out == want.format()
    assert redact(out) == out


@pytest.mark.parametrize(
    "text",
    [
        "'aesKey': [...]",
        "'aesKey': []",
        "'aesKey': [",
        "'aesKey': [  ",
        "'aesKey': ['[redacted assignment]']",
        '"aesKey": ["$AES_KEY"]',
        '"api_key": [{"id": 1}]',
        "'keys': ['alpha', 'beta']",
    ],
)
def test_a_list_with_nothing_to_take_is_left(text):
    assert redact(text) == text


def test_a_list_after_a_tight_equals_keeps_the_old_rule():
    k = _aes(4)
    assert redact(f"password=[{k}]tail done") == "password=[redacted assignment] done"
    assert redact(f"AES_KEY=[{k}] done") == "AES_KEY=[redacted assignment] done"


@pytest.mark.parametrize("n, tail", [(255, "]"), (256, "]"), (257, "]"), (300, ", "), (1000, "]")])
def test_a_long_flat_list_loses_every_item(n, tail):
    """xreview r1 of #717: a cap on the items read left a longer list whole; the scan is linear, so there is none."""
    vals = [_aes(1000 + i) for i in range(n)]
    out = redact("password: [" + ", ".join(f"'{v}'" for v in vals) + tail)
    assert not any(v in out for v in vals)
    assert out == "password: [" + ", ".join(["'[redacted assignment]'"] * n) + tail
    assert redact(out) == out


def test_a_kept_item_that_holds_an_assignment_is_still_scanned():
    """xreview r1 of #717: an item kept as a reference must not hide a secret assignment inside it once a later
    item is replaced; redact() repeats the assignment pass, which reaches it."""
    k = _aes(5)
    out = redact(f"api_key: [<password={k}>, '{_aes(6)}']")
    assert k not in out and _aes(6) not in out
    assert redact(out) == out


@pytest.mark.parametrize(
    "build",
    [
        lambda n: "password: [<" * n + "x>" + ", [redacted assignment]" * n + "]",
        lambda n: "password: [${a password: [" * n + "x}" + ", [redacted assignment]" * n + "]",
        lambda n: (
            "".join(f"k{i}_password: [<r>, " for i in range(n))
            + ", ".join(["[redacted assignment]"] * n)
            + "]" * n
        ),
        lambda n: "password: [" + ", ".join(["'password: ['"] * n) + "!",
        # xreview r4: kept openers over a long malformed suffix of failed reference attempts ("<" and 99 letters).
        lambda n: (
            "password: ["
            + ", ".join(["<password: [>"] * 20)
            + ", "
            + ", ".join(["<" + "g" * 99] * n)
            + ", ["
        ),
    ],
)
def test_adversarial_list_nesting_stays_fast_and_idempotent(build):
    """xreview r2 of #717: many secret-list openers inside kept items, sharing one long suffix. Measured linear
    (8,000 openers in about 0.3 s, as on main); the bound here is loose and only catches quadratic work."""
    import time

    redact("warm: up")
    text = build(5000)
    t0 = time.monotonic()
    out = redact(text)
    assert time.monotonic() - t0 < 10.0
    assert redact(out) == out


def test_list_scans_visit_each_turn_start_once_per_pass(monkeypatch):
    """xreview r3 and r4 of #717: kept inner openers over a long shared suffix (blanks, or failed reference
    attempts) once made every inner scan read that suffix again. Scans share a memo of turn starts now, so one
    assignment pass moves past each character of the text a bounded number of times; counted at the blank
    matcher, which moves past the most."""
    import mempalace.redact as r

    real = r._LIST_BLANK
    read = [0]

    class Counting:
        def match(self, text, pos):
            m = real.match(text, pos)
            read[0] += m.end() - pos
            return m

    monkeypatch.setattr(r, "_LIST_BLANK", Counting())
    n = 40
    for text in (
        "password: ["
        + ", ".join(["<password: [>"] * n)
        + ", "
        + " " * (100 * n * n)
        + "[redacted assignment]]",
        "password: ["
        + ", ".join(["<password: [>"] * n)
        + ", "
        + ", ".join(["<" + "g" * 99] * 1000)
        + ", [",
    ):
        read[0] = 0
        r._redact_assignments(text)
        assert read[0] <= 2 * len(text)
        out = redact(text)
        assert redact(out) == out


def test_the_shared_memo_gives_every_key_the_outcome_of_its_own_scan():
    """The memo only saves work: for every secret key in a text, the spans from a pass-wide memo equal the spans
    from a fresh one, on lists that end, fail, are cut off, and nest openers in kept items."""
    import mempalace.redact as r

    rnd = _random.Random(717)
    items = [
        "'a1B2c3D4e5F6g7H8'",
        "<password: [>",
        "[redacted assignment]",
        "x",
        "'",
        "{",
        "[",
        "...",
        "$K",
    ]
    for _ in range(300):
        body = ", ".join(rnd.choice(items) for _ in range(rnd.randint(0, 8)))
        text = "api_key: [" + body + rnd.choice(["]", "", ", [", "] tail", ","])
        memo = {}
        for k in r._KEY.finditer(text):
            if r._SECRET_NAME.search(k.group("name")):
                assert r._list_spans(text, k, memo) == r._list_spans(text, k, {}), text


def test_a_later_pass_that_shortens_the_text_keeps_redact_a_fixed_point():
    """xreview r7 of #717: with a length-scaled budget, a later pass (webhook ids) that shortened the text could let
    a second redact() read a list the first skipped. The memo does not depend on length."""
    text = (
        "password: ["
        + ", ".join(["<password: [>"] * 6)
        + ", webhook_id="
        + "1" * 10000
        + ", [\npassword: ['short']"
    )
    once = redact(text)
    assert redact(once) == once


@pytest.mark.parametrize(
    "ph", ["[REDACTED-API-KEY]", "[REDACTED-API-KEY]**", "[REDACTED]", "[redacted assignment]"]
)
def test_a_bracketed_placeholder_item_does_not_make_the_list_fall_back(ph):
    """CodeRabbit on #717: a "[REDACTED-...]" item was not a kept reference, so the list fell back to the scalar
    rules and the secret beside it stayed."""
    k = _aes(10)
    out = redact(f"api_key: [{ph}, '{k}']")
    assert k not in out
    assert out == f"api_key: [{ph}, '[redacted assignment]']"
    assert redact(out) == out


@pytest.mark.parametrize(
    "build",
    [
        # xreview r8 of #717: a reference over the 100-character limit, shortened by the hex shape to fit it
        lambda k: "password: [<your key " + "0123456789abcdef" * 8 + f">, '{k}']",
        # an encoded run that broke a list item, replaced by the encoded shape
        lambda k: "password: [abc\\/" + _rand_seg(_random.Random(11), 20) + f", '{k}']",
        lambda k: (
            f"api_key: [{_rand_seg(_random.Random(12), 10)}\\/{_rand_seg(_random.Random(13), 20)}, '{k}']"
        ),
    ],
)
def test_a_list_a_later_pass_makes_readable_is_taken_in_the_same_call(build):
    """xreview r8 of #717: the later passes (shapes, webhook ids) can turn a rejected list into a readable one; the
    assignments then run again, so the first redact() takes the list and a second changes nothing."""
    k = _aes(20)
    once = redact(build(k))
    assert k not in once
    assert redact(once) == once


# Redaction provenance (a vendor match takes its whole run). A vendor pattern anchors at its prefix, so a run
# glued before the prefix ("<head>ghp_…") was left in clear against the placeholder: the redactor took the tail
# of a run another reader may have started. It now takes the run from its start (the same left boundary the
# sk-do-/sk- kinds use: a character outside [A-Za-z0-9_-], a raw JSONL escape, a URL escape), and says so in the
# kind ("<kind>cut"), so a later sweep can tell such a whole take from an old placeholder that may have a head.
_WHOLE_RUN_FAKE = ("anthropic", "aws", "bcrypt", "github", "google", "notion", "openai", "slack")
_GLUED_HEADS = {"alnum6": "q7Zk9w", "alnum12": "q7Zk9wR2mP4x", "dash_us": "q7_Zk-9w"}
_GLUED_FRAMES = {"prose": "see {h}{v} end", "url": "https://example.test/x?k={h}{v}&y=1"}


@pytest.mark.parametrize("frame", sorted(_GLUED_FRAMES))
@pytest.mark.parametrize("head", sorted(_GLUED_HEADS))
@pytest.mark.parametrize("kind", _WHOLE_RUN_FAKE)
def test_a_vendor_value_with_a_glued_head_is_taken_whole(kind, head, frame):
    h, v = _GLUED_HEADS[head], FAKE[kind]
    text = _GLUED_FRAMES[frame].format(h=h, v=v)
    out = redact(text)
    assert v not in out
    assert h not in out
    assert _placeholder(kind + "cut", h + v) in out, out
    assert redact(out) == out


# The run's other end (xreview r1 on this change): a run glued AFTER the vendor match was left in clear.
_JWT_FAKE = "eyJ" + "hb4Gc1Oi" * 2 + ".e" + "yJzdWIi" * 3 + "." + "S1gN4tUr" * 3
_TAIL_FAKE = {**{k: FAKE[k] for k in _WHOLE_RUN_FAKE}, "jwt": _JWT_FAKE}
_GLUED_TAILS = {"dash_z": "-z", "alnum6": "Q7zK9w", "us_dash": "_x-9"}


@pytest.mark.parametrize("frame", sorted(_GLUED_FRAMES))
@pytest.mark.parametrize("tail", sorted(_GLUED_TAILS))
@pytest.mark.parametrize("kind", sorted(_TAIL_FAKE))
def test_a_vendor_value_with_a_glued_tail_is_taken_whole(kind, tail, frame):
    tl, v = _GLUED_TAILS[tail], _TAIL_FAKE[kind]
    if kind == "bcrypt" and tl[0].isalnum():
        # The bcrypt pattern (unchanged here, the same on main) refuses a hash followed by a letter or digit, so
        # there is no match to extend: a pattern boundary, not the take's end. Tracked apart from this change.
        pytest.xfail("bcrypt's own pattern refuses an alphanumeric glued tail")
    text = _GLUED_FRAMES[frame].format(h="", v=v + tl)
    out = redact(text, skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert v not in out and tl not in out, out
    # The kinds whose pattern ends in an open run class (anthropic, jwt, ...) already match the tail, so the
    # take is the match and keeps its kind; the others are widened and say so.
    assert _placeholder(kind + "cut", v + tl) in out or _placeholder(kind, v + tl) in out, out
    assert redact(out) == out


@pytest.mark.parametrize("kind", sorted(_TAIL_FAKE))
def test_a_vendor_value_with_a_glued_head_and_tail_is_one_take(kind):
    h, v, tl = "q7Zk9w", _TAIL_FAKE[kind], "-z9"  # the head moves the start, so every kind says cut
    out = redact(f"see {h}{v}{tl} end", skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"see {_placeholder(kind + 'cut', h + v + tl)} end", out
    assert redact(out) == out


def test_the_reviewers_case_leaves_no_tail():
    v = FAKE["aws"]
    out = redact(f"x {v}-z y", skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"x {_placeholder('awscut', v + '-z')} y", out
    out = redact(f"x q7Zk9w{v}-z y", skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"x {_placeholder('awscut', 'q7Zk9w' + v + '-z')} y", out


@pytest.mark.parametrize(
    "stop", ["\\n", "\\u00e9", "%2F", " ", ".", "[redacted token sha256:12345678]"]
)
def test_a_glued_tail_stops_at_an_escape_a_separator_or_a_placeholder(stop):
    v = FAKE["github"]
    out = redact(f"x {v}-z{stop}q y", skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"x {_placeholder('githubcut', v + '-z')}{stop}q y", out
    assert redact(out) == out


def test_a_joined_match_that_runs_past_the_run_is_taken_to_its_own_end():
    """A JWT has dots, which end a run: glued after an AWS key it starts inside the AWS take and ends past it.
    The take runs to the JWT's end, so none of the JWT is left in clear."""
    a = FAKE["aws"]
    out = redact(f"k {a}-{_JWT_FAKE} y", skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"k {_placeholder('awscut', a + '-' + _JWT_FAKE)} y", out
    assert redact(out) == out


def test_a_run_holding_two_vendor_values_and_glued_text_is_one_take():
    a, g = FAKE["aws"], FAKE["github"]
    text = f"k {a}-mid-{g}-end."
    out = redact(text, skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"k {_placeholder('awscut', a + '-mid-' + g + '-end')}.", out
    assert redact(out) == out


@pytest.mark.parametrize("glue", ["", "z"], ids=["back_to_back", "z_between"])
def test_a_run_of_glued_vendor_values_is_taken_in_linear_time(glue, scales_linearly):
    """Oracle H1 on #782 (comment 8119052942): every match joined into a take walked to the run's end again, so k
    glued AWS-shaped values in one run cost about k * n / 2: 8000 of them (160 KB) took 45 s, against 0.11 s before
    the whole-run take. redact() runs on every document at the write boundary."""
    unit = FAKE["aws"] + glue
    scales_linearly(lambda n: "x " + unit * n + " y", redact, n=150)


def test_a_vendor_take_never_reaches_back_past_an_earlier_match():
    """Oracle Info on #782 (mutant M5): the backward walk of a whole-run take stops at the end of the pass's last
    match. A canvas token is not a whole-run kind, so its take ends inside the run; the AWS value glued after it
    takes only the "-" between them, never the canvas text again."""
    can, a = _canvas(), FAKE["aws"]
    out = redact(f"x {can}-{a} y", skip_hex=True, skip_shapes=True, skip_bytes=True)
    assert out == f"x {_placeholder('canvas', can)}{_placeholder('awscut', '-' + a)} y", out
    assert redact(out) == out


@pytest.mark.parametrize("kind", _WHOLE_RUN_FAKE)
def test_a_vendor_value_at_a_run_start_keeps_its_kind(kind):
    v = FAKE[kind]
    for lead in ("see ", "k=", "/x/", '"', "(", "\t"):
        text = f"{lead}{v} end"
        out = redact(text)
        assert out == f"{lead}{_placeholder(kind, v)} end", (lead, out)


@pytest.mark.parametrize("lead", ["\\n", "\\r", "\\t", "%2F", "%3d"])
def test_a_glued_head_stops_at_a_jsonl_or_url_escape(lead):
    v = FAKE["github"]
    out = redact(f"x {lead}q7Zk9w{v} y")
    assert out == f"x {lead}{_placeholder('githubcut', 'q7Zk9w' + v)} y", out
    out = redact(f"x {lead}{v} y")
    assert out == f"x {lead}{_placeholder('github', v)} y", out


@pytest.mark.parametrize("lead", ["\\b", "\\f", "\\u00e9", "\\u2028", "\\uABCD"])
def test_a_glued_head_stops_at_any_json_escape(lead):
    """Every JSON escape is kept whole: a take that ate its letter (or its hex) left a lone backslash."""
    v = FAKE["github"]
    out = redact(f"x {lead}q7Zk9w{v} y")
    assert out == f"x {lead}{_placeholder('githubcut', 'q7Zk9w' + v)} y", out
    out = redact(f"x {lead}{v} y")
    assert out == f"x {lead}{_placeholder('github', v)} y", out


@pytest.mark.parametrize("esc", ["\b", "\f", "\n", "\t", "\u00e9", "\u2028"])
def test_a_json_document_with_an_escape_before_a_vendor_value_still_parses(esc):
    for head in ("", "q7Zk9w"):
        doc = json.dumps({"note": esc + head + FAKE["github"]})
        out = redact(doc)
        assert FAKE["github"] not in out
        assert json.loads(out)["note"].startswith(esc), out


def test_a_glued_head_never_reaches_into_an_earlier_placeholder():
    """A take starts no earlier than the end of the match before it, in the same pass or an earlier one."""
    v, a = FAKE["github"], FAKE["aws"]
    # two vendor matches glued into one run are one take: the run's first kind, flagged cut
    once = redact(f"a {a}{v} b")
    assert once == f"a {_placeholder('awscut', a + v)} b", once
    assert redact(once) == once
    assert (
        redact(f"a [redacted token sha256:12345678]{v} b")
        == f"a [redacted token sha256:12345678]{_placeholder('github', v)} b"
    )


@pytest.mark.parametrize("kind", ["digitalocean", "litellm"])
def test_the_kinds_that_already_refuse_a_glued_start_are_unchanged(kind):
    v = FAKE[kind]
    out = redact(f"see q7Zk9w{v} end")
    assert v not in out and "q7Zk9w" not in out
    assert f"[redacted {kind}cut " not in out


# #700's collateral shapes (paths, versions, ids next to a stored placeholder), pinned unchanged: a whole-run take
# starts only from a vendor match, never from text that is already a placeholder.
@pytest.mark.parametrize(
    "text,kept",
    [
        (
            "see https://example.org/x9Kq2mZ7[redacted token sha256:12345678] now",
            "https://example.org/x9Kq2mZ7",
        ),
        ("file report.x9Kq2mZ7[redacted token sha256:12345678].txt", "report.x9Kq2mZ7"),
        ("call foo2Bar[redacted token sha256:12345678]()", "foo2Bar"),
        ("[Docs](https://ex.org/docs/[redacted token sha256:12345678])", "https://ex.org/docs/"),
        ("path /srv/app/v2/[redacted hex sha256:0a1b2c3d]/log", "/srv/app/v2/"),
        ("# Heading[redacted token sha256:12345678]", "# Heading"),
        ("file src/v2[redacted token sha256:12345678] here", "src/v2"),
        ("see docs/x9Kq2mZ7[redacted token sha256:12345678] here", "docs/x9Kq2mZ7"),
        ("cd lib/Ab3dEf/build[redacted hex sha256:0a1b2c3d]", "lib/Ab3dEf/build"),
        ("file src/C++/v2[redacted token sha256:12345678] here", "src/C++/v2"),
        ("see a+b/c+d/Item2[redacted token sha256:12345678]", "a+b/c+d/Item2"),
    ],
)
def test_700_collateral_next_to_a_placeholder_stays(text, kept):
    out = redact(text)
    assert kept in out, out
    assert redact(out) == out


@pytest.mark.parametrize(
    "text",
    [
        "file src/C++/Build2[redacted token sha256:12345678] here",
        "see a+b/c+d/Item12[redacted token sha256:12345678]",
        "use C++17[redacted token sha256:12345678] now",
        "use C++20[redacted token sha256:12345678] now",
        "ver v1.2.3rc4[redacted token sha256:12345678]",
        "id AB12CD[redacted token sha256:12345678]",
        "README2[redacted token sha256:12345678]",
        "build x86_64-linux-gnu[redacted token sha256:12345678]",
        "k Q2w+E4r/T6[redacted token sha256:12345678] k",
    ],
)
def test_700_versions_paths_and_ids_next_to_a_placeholder_are_unchanged(text):
    assert redact(text) == text


# 2026-12-24 (row f295c831): a renewal notice read in a session printed a city account number and
# its PIN in prose; the PIN-name rule above takes only "PIN: 4821" / "pin=4821". All numbers here
# are made up.
@pytest.mark.parametrize(
    "text, expected",
    [
        ("Your PIN is 4821.", "Your PIN is [redacted code]."),
        ("your PIN number is 482193", "your PIN number is [redacted code]"),
        ("the PIN for it: 4821", "the PIN for it: [redacted code]"),
        ("PIN 4821 works", "PIN [redacted code] works"),
        ("Use passcode 90210 to sign in", "Use passcode [redacted code] to sign in"),
        ("4821 is your PIN", "[redacted code] is your PIN"),
        ("| PIN | 4821 |", "| PIN | [redacted code] |"),
        ("\\nPIN\\t4821\\n", "\\nPIN\\t[redacted code]\\n"),
    ],
)
def test_a_pin_in_prose_is_redacted(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "City account number 000-111-2223 and PIN 9876 are on the notice.",
            "City account number [redacted code] and PIN [redacted code] are on the notice.",
        ),
        (
            "Account #: 0001112223, PIN: 9876",
            "Account #: [redacted code], PIN: [redacted assignment]",
        ),
        (
            "| Account number | 000111222 |\\n| PIN | 9876 |",
            "| Account number | [redacted code] |\\n| PIN | [redacted code] |",
        ),
        (
            "Your PIN is 9876 for account no. 000 111 222.",
            "Your PIN is [redacted code] for account no. [redacted code].",
        ),
    ],
)
def test_an_account_number_beside_a_pin_is_redacted_with_it(text, expected):
    assert redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "account number 000111222 is on the invoice",  # no PIN near it: an order or bill number
        "the pin 4821 on the header",  # lower-case pin alone is a header pin
        "PIN [redacted code] stays",
        "pinned 4821 items",
        "spinning 4821 rpm",
    ],
)
def test_pin_prose_rule_leaves_what_is_not_a_pin(text):
    assert redact(text) is text


def test_an_account_number_far_from_a_pin_word_stays():
    """Only a PIN word within reach (200 characters of content either side, counted as the windows count it)
    makes an account number part of a pair."""
    text = (
        "account number 000111222 is on the invoice. "
        + "Filler words here. " * 13
        + "Your PIN is 9876."
    )
    assert redact(text) == text.replace("9876", "[redacted code]")


# xreview r1 on #809: the reviewer's own inputs (numbers made up).
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Your account number is 123456 and your Pin is 4821.",
            "Your account number is [redacted code] and your Pin is [redacted code].",
        ),
        (
            '{"text":"Your account number is 123456 and your Pin is 4821.\\n"}',
            '{"text":"Your account number is [redacted code] and your Pin is [redacted code].\\n"}',
        ),
        (
            "Your account number is\n123456 and your PIN is\n4821.",
            "Your account number is\n[redacted code] and your PIN is\n[redacted code].",
        ),
        ("| PIN |\n| --- |\n| 4821 |", "| PIN |\n| --- |\n| [redacted code] |"),
        (
            "Your PIN for the city utility account is 4821.",
            "Your PIN for the city utility account is [redacted code].",
        ),
        (
            '{"text":"Your PIN for the city utility account is \\"4821\\".\\n"}',
            '{"text":"Your PIN for the city utility account is \\"[redacted code]\\".\\n"}',
        ),
    ],
)
def test_pin_prose_r1_bypasses_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_pin_prose_reaches_through_a_placeholder_and_settles():
    """xreview r3 #3: a placeholder already written does not hide what follows it; a second pass changes nothing."""
    text = "PIN [redacted code], year 2024"
    assert redact(text) == "PIN [redacted code], year [redacted code]"
    assert redact(redact(text)) == redact(text)


@pytest.mark.parametrize(
    "text",
    [
        "PIN.\n" + ("7 " * 200_000) + "X",
        "PIN.\n" * 40_000 + "." * 201 + "account number 12345.\n" * 25_000,
        "PIN.\n" + ("7." * 200_000) + "X",
    ],
    ids=["spaced-digits", "many-cues-many-accounts", "dotted-digits"],
)
def test_pin_prose_is_linear_on_hostile_input(text):
    import time

    t = time.perf_counter()
    out = redact(text)
    assert time.perf_counter() - t < 10.0
    assert redact(out) == out


# CI on e36a517c: each account walked back to its nearest PIN cue through every free character between them, so one
# cue, a long run of spaces and many accounts cost accounts x run (4000 accounts after 100,000 spaces: 58 s)
@pytest.mark.parametrize("gap", [" ", "\n", "."])
def test_account_pairing_walks_a_free_run_once(gap):
    import time

    text = "PIN.\n" + gap * 100_000 + "account number 12345.\n" * 2000
    t = time.perf_counter()
    out = redact(text)
    assert time.perf_counter() - t < 5.0
    assert redact(out) == out


# the pairing reach is inclusive: content of exactly _PIN_PAIR_REACH between the PIN word's start and the label pairs,
# one more does not ("PIN" costs 3; the label starts at the character that would pass the reach)
@pytest.mark.parametrize("gap, paired", [(197, True), (198, False)])
def test_account_pairing_reach_is_inclusive(gap, paired):
    from mempalace import redact as r

    assert r._PIN_PAIR_REACH == 200
    out = redact("PIN " + "q" * gap + " account number 58213.")
    assert ("58213" not in out) is paired


def test_account_pairing_reach_matches_the_bounded_walk():
    """The memoized reach gives the same pairing as walking each pair (randomized texts around the cap)."""
    import bisect
    import random

    from mempalace import redact as r

    rng = random.Random(812)
    pieces = [
        "PIN ",
        "pin: ",
        "  ",
        "\n",
        ".",
        "-",
        "x",
        "word ",
        "\\\\",
        "\\n",
        "[redacted]",
        "12345 ",
        "acct ",
    ]
    for _ in range(120):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(5, 60)))
        held, _runs = r._pin_free_spans(text)
        hstarts = [x for x, _ in held]

        def held_end(x, held=held, hstarts=hstarts):
            k = bisect.bisect_right(hstarts, x) - 1
            return held[k][1] if k >= 0 and x < held[k][1] else None

        cap = rng.randint(0, 40)
        for a in range(0, len(text), 3):
            reach = r._pin_reach(text, a, cap, held_end)
            for b in range(a, len(text) + 1):
                assert (r._pin_cost(text, a, b, cap, held_end) <= cap) == (b <= reach), (
                    text,
                    a,
                    b,
                    cap,
                )


# xreview r2 on #809: the reviewer's own inputs (numbers made up).
@pytest.mark.parametrize(
    "text, expected",
    [
        ("Your PIN No. is 4821.", "Your PIN No. is [redacted code]."),
        ("Your PIN # is 4821.", "Your PIN # is [redacted code]."),
        ("4821\nis your PIN.", "[redacted code]\nis your PIN."),
        ('{"text":"4821\\nis your PIN."}', '{"text":"[redacted code]\\nis your PIN."}'),
        (
            "123456 is your account number; your PIN is 4821.",
            "[redacted code] is your account number; your PIN is [redacted code].",
        ),
        (
            '{"text":"123456\\nis your account number and 4821 is your PIN.\\n"}',
            '{"text":"[redacted code]\\nis your account number and [redacted code] is your PIN.\\n"}',
        ),
    ],
)
def test_pin_prose_r2_bypasses_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_an_account_number_before_its_label_stays_without_a_pin_word():
    text = "123456 is your account number for the order."
    assert redact(text) is text


# xreview r3 on #809: the reviewer's own inputs (numbers made up). Every 4+ digit run in the window after a
# PIN word is taken, not only the first.
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Your PIN for account 123456 is 4821.",
            "Your PIN for account [redacted code] is [redacted code].",
        ),
        (
            "| Account number | PIN |\n| --- | --- |\n| 123456 | 4821 |",
            "| Account number | PIN |\n| --- | --- |\n| [redacted code] |",
        ),
        (
            "Your PIN for account [redacted code] is 4821.",
            "Your PIN for account [redacted code] is [redacted code].",
        ),
        (
            "Your PIN for the city utility account [redacted code] is 4821.",
            "Your PIN for the city utility account [redacted code] is [redacted code].",
        ),
        (
            '{"text":"| Account number | PIN |\\n| --- | --- |\\n| 123456 | 4821 |\\n"}',
            '{"text":"| Account number | PIN |\\n| --- | --- |\\n| [redacted code] |\\n"}',
        ),
    ],
)
def test_pin_prose_r3_bypasses_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


@pytest.mark.parametrize(
    "text",
    [
        "PIN " * 50_000 + "1" * 300_000,
        "4821 is your " + "a" * 780_000 + "! PIN.",
        "PIN " + "[redacted code] " * 40_000 + "x",
    ],
    ids=["many-cues-one-long-run", "long-adjective", "many-placeholders"],
)
def test_pin_window_is_not_quadratic(text):
    import time

    t = time.perf_counter()
    redact(text)
    assert time.perf_counter() - t < 10.0


def test_dense_pin_words_do_not_stretch_the_window():
    """Each window spends its own budget from its own PIN word: a hundred PIN words in a row reach no
    further than the last one's window (a fresh budget per word let them reach 100 x 48 characters)."""
    text = "PIN " * 100 + "x" * 200 + " 12345 is the order."
    assert redact(text) is text
    near = "PIN " * 100 + "x" * 100 + " 12345 is the order."
    assert redact(near) == near.replace("12345", "[redacted code]")


# xreview r4 on #809: the window is the rest of the paragraph after a PIN word (to a blank line, at most
# _PIN_GAP characters of content); whitespace and table punctuation are free.
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Your PIN for the City of Springfield water utility account is 4821.",
            "Your PIN for the City of Springfield water utility account is [redacted code].",
        ),
        (
            "| Account number | PIN |\n| -------------------- | -------------------- |\n| 123456 | 4821 |",
            "| Account number | PIN |\n| -------------------- | -------------------- |\n"
            "| [redacted code] |",
        ),
        (
            '{"text":"| Account number | PIN |\\n| :------------------- | :------------------- |\\n| 123456 | 4821 |"}',
            '{"text":"| Account number | PIN |\\n| :------------------- | :------------------- |\\n'
            '| [redacted code] |"}',
        ),
        (
            "Your PIN for your account with the City of Springfield Department of Water and Power,"
            " which you opened in the spring, is 4821.",
            "Your PIN for your account with the City of Springfield Department of Water and Power,"
            " which you opened in the spring, is [redacted code].",
        ),
    ],
)
def test_pin_prose_r4_bypasses_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_the_pin_window_ends_at_the_second_paragraph_break():
    """The window runs through the PIN word's paragraph and the next (the bound since #809's follow-up):
    the paragraph after that keeps its numbers, real or escaped in a raw JSONL line."""
    assert (
        redact("Your PIN is 4821.\n\nRent is 1500.\n\nYear 2024.")
        == "Your PIN is [redacted code].\n\nRent is [redacted code].\n\nYear 2024."
    )
    raw = '{"text":"Your PIN is 4821.\\n\\nRent is 1500.\\n\\nYear 2024."}'
    assert (
        redact(raw)
        == '{"text":"Your PIN is [redacted code].\\n\\nRent is [redacted code].\\n\\nYear 2024."}'
    )


def test_the_pin_window_takes_other_numbers_in_its_paragraph():
    """The documented bound (xreview r4 #5): numbers after a PIN word in the same paragraph are taken."""
    text = "Your PIN was changed in 2024. Your rent is 1500 per month."
    assert (
        redact(text)
        == "Your PIN was changed in [redacted code]. Your rent is [redacted code] per month."
    )


def test_the_pin_window_does_not_spend_on_table_punctuation_or_padding():
    """A separator row of any width and a space-padded column cost the window nothing."""
    # one row's cells are one run since xreview r5 on #811 (a PIN may be one digit per cell)
    dashes = (
        "| Account number | PIN |\n| " + "-" * 100 + " | " + "-" * 100 + " |\n| 123456 | 4821 |"
    )
    assert redact(dashes).endswith("| [redacted code] |")
    padded = "Account number" + " " * 90 + "PIN\n" + "123456" + " " * 200 + "4821"
    assert redact(padded).endswith("[redacted code]" + " " * 200 + "[redacted code]")


# xreview r5 on #809: a PIN printed after a paragraph break below its notice, an account label with an
# abbreviation's period, a PIN read out digit by digit with commas.
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Your PIN for online access is shown below.\n\n**4821**",
            "Your PIN for online access is shown below.\n\n**[redacted code]**",
        ),
        (
            '{"text":"Your PIN for online access is shown below.\\n\\n**4821**"}',
            '{"text":"Your PIN for online access is shown below.\\n\\n**[redacted code]**"}',
        ),
        (
            "Your PIN is shown below.\n\n\n4821",
            "Your PIN is shown below.\n\n\n[redacted code]",
        ),
        (
            "Your old PIN 1234 is retired. Your new PIN is shown below.\n\n4821",
            "Your old PIN [redacted code] is retired. Your new PIN is shown below.\n\n[redacted code]",
        ),
        (
            "Your account number (Customer No.) is 123456; your PIN is 4821.",
            "Your account number (Customer No.) is [redacted code]; your PIN is [redacted code].",
        ),
        (
            "Acct. No. 123456, PIN 4821",
            "Acct. No. [redacted code], PIN [redacted code]",
        ),
        ("Your PIN is 4, 8, 2, 1.", "Your PIN is [redacted code]."),
        ("Your PIN is 4,8,2,1.", "Your PIN is [redacted code]."),
    ],
)
def test_pin_prose_r5_bypasses_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_the_pin_window_crosses_one_paragraph_break_not_two():
    """A notice whose PIN sits in the next paragraph is taken; the window crosses one break, not two."""
    assert (
        redact("Your PIN is shown below.\n\nSee the card.\n\nRent is 1500.")
        == "Your PIN is shown below.\n\nSee the card.\n\nRent is 1500."
    )


# The PIN word takes runs on BOTH sides (follow-up to #809, xreview r6): before it within its paragraph,
# after it through its paragraph and the next, each side within _PIN_GAP characters of content. This
# replaces the reverse-form pattern and the "cross a break only when empty" rule.
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Your PIN for account 123456 is shown below.\n\n4821",
            "Your PIN for account [redacted code] is shown below.\n\n[redacted code]",
        ),
        ("4, 8, 2, 1 is your PIN.", "[redacted code] is your PIN."),
        ("4,8,2,1 is your PIN.", "[redacted code] is your PIN."),
        ("The code 4821 — that's your new PIN.", "The code [redacted code] — that's your new PIN."),
        (
            '{"text":"Your PIN for account 123456 is shown below.\\n\\n4821"}',
            '{"text":"Your PIN for account [redacted code] is shown below.\\n\\n[redacted code]"}',
        ),
    ],
)
def test_pin_prose_r6_forms_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_the_pin_window_reaches_the_next_paragraph_and_no_further():
    """The bound after a PIN word: its paragraph and the next one. Numbers two paragraphs on, and numbers
    before it in an earlier paragraph, stay."""
    assert (
        redact("Rent is 1500.\n\nYour PIN is 4821.\n\nCall 5550123.\n\nYear 2024.")
        == "Rent is 1500.\n\nYour PIN is [redacted code].\n\nCall [redacted code].\n\nYear 2024."
    )


def test_the_backward_reach_is_bounded_by_content():
    """Before the PIN word, at most _PIN_GAP characters of content are looked at."""
    far = "Order 98765 " + "word " * 60 + "is not your PIN."
    assert redact(far).startswith("Order 98765 ")
    near = "Order 98765 is your PIN."
    assert redact(near) == "Order [redacted code] is your PIN."


@pytest.mark.parametrize(
    "text",
    [
        "1" * 300_000 + " is your PIN",
        "1111 PIN " * 40_000,
        ("x " * 100 + "PIN ") * 5_000,
        "4, " * 100_000 + "is your PIN",
    ],
)
def test_the_two_sided_pin_window_is_linear(text):
    import time

    t0 = time.monotonic()
    redact(text)
    assert time.monotonic() - t0 < 10


# xreview r1 on #811: one separator class for every run (spaces incl. no-break, narrow and thin spaces;
# hyphens and dashes; "." "/" ","), 4+ digits in all. "1,500" is a run like "1500" (in a window both go).
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Your PIN for online access is 4\u00a08\u00a02\u00a01.",
            "Your PIN for online access is [redacted code].",
        ),
        ("Your PIN is 48\u202f21.", "Your PIN is [redacted code]."),
        ("Your PIN is 48\u200921.", "Your PIN is [redacted code]."),
        ("Your PIN is 48\u201321.", "Your PIN is [redacted code]."),
        (
            "Your account number is 123/456/789; your PIN is 4821.",
            "Your account number is [redacted code]; your PIN is [redacted code].",
        ),
        (
            "Account no. 123\u00a0456\u00a0789, PIN 4821",
            "Account no. [redacted code], PIN [redacted code]",
        ),
        ("PIN 48.21", "PIN [redacted code]"),
        (
            "Account number: 123/456/789\n\nYour PIN is 4821.",
            "Account number: [redacted code]\n\nYour PIN is [redacted code].",
        ),
        (
            "Account number: 123\u00a0456\u00a0789\n\nYour PIN is 4821.",
            "Account number: [redacted code]\n\nYour PIN is [redacted code].",
        ),
    ],
)
def test_pin_prose_811_r1_separators_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_a_grouped_amount_in_a_pin_window_goes_like_a_plain_one():
    """The bound: inside a PIN word's window "1,500" is taken as "1500" is; outside one it stays."""
    assert redact("Your PIN is 4821. Rent is 1,500 or 1500.") == (
        "Your PIN is [redacted code]. Rent is [redacted code] or [redacted code]."
    )
    assert redact("Rent is 1,500 or 12/24/2026.") == "Rent is 1,500 or 12/24/2026."


@pytest.mark.parametrize(
    "text",
    [
        "PIN 1. " + "1, " * 150_000 + "x",
        "PIN 1. " + "1\u00a0" * 200_000 + "x",
        "PIN 1. " + "1/" * 200_000 + "x",
        "PIN 1. " + "1 / " * 100_000 + "x",
        "PIN 1. " + "1  " * 130_000 + "x",
    ],
    ids=["comma-space", "no-break-space", "slash", "spaced-slash", "double-space"],
)
def test_grouped_runs_are_linear(text):
    """A long grouped sequence with no account label after it: neither the window nor the account form may
    restart at every group."""
    import time

    t0 = time.monotonic()
    redact(text)
    assert time.monotonic() - t0 < 10


# xreview r2 on #811: a separator is up to three spaces, or one mark with up to two spaces each side; and
# every separator character costs nothing in either walk, so a run costs the same before and after it is
# replaced (the fixed point).
@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Account number: 123 / 456 / 789\n\nYour PIN is 4821.",
            "Account number: [redacted code]\n\nYour PIN is [redacted code].",
        ),
        ("Your PIN is 4  8  2  1.", "Your PIN is [redacted code]."),
        ("Your PIN is 48 - 21.", "Your PIN is [redacted code]."),
        ("Your PIN is 4\u00a0\u00a08\u00a0\u00a021.", "Your PIN is [redacted code]."),
    ],
)
def test_pin_prose_811_r2_spaced_separators_are_redacted(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


@pytest.mark.parametrize(
    "text",
    [
        "1234,5678,9012 " + "x" * 158 + " PIN",
        "1234.5678.9012 " + "x" * 158 + " PIN",
        "1234 / 5678 / 9012 " + "x" * 156 + " PIN",
        "1234\u00a05678\u00a09012 " + "x" * 158 + " PIN",
    ],
    ids=["comma", "dot", "spaced-slash", "no-break-space"],
)
def test_a_grouped_run_at_the_edge_of_the_backward_window_settles_in_one_pass(text):
    """The pass itself, not only redact()'s loop: a second application changes nothing."""
    from mempalace.redact import _redact_pin_prose

    once = _redact_pin_prose(text)
    assert _redact_pin_prose(once) == once


# CodeRabbit on #809, carried to #811: Unicode spaces are whitespace in both walks; a placeholder as long
# as a vault one (a 63-character label) is free and never cut into; a run followed by letters is a run.
_PIN_UNICODE_SPACES = ["\u00a0", "\u2002", "\u2007", "\u2009", "\u202f", "\u3000"]


@pytest.mark.parametrize(
    "sp", _PIN_UNICODE_SPACES, ids=["nbsp", "en", "figure", "thin", "nnbsp", "ideographic"]
)
def test_unicode_spaces_cost_nothing_after_a_pin_word(sp):
    assert redact("PIN " + sp * 170 + "4821") == "PIN " + sp * 170 + "[redacted code]"


@pytest.mark.parametrize(
    "sp", _PIN_UNICODE_SPACES, ids=["nbsp", "en", "figure", "thin", "nnbsp", "ideographic"]
)
def test_unicode_spaces_cost_nothing_before_a_pin_word(sp):
    assert redact("4821" + sp * 170 + "is the PIN") == "[redacted code]" + sp * 170 + "is the PIN"


def test_a_unicode_space_line_is_blank_between_paragraphs():
    """A line of no-break spaces is a blank line, as a line of spaces is: two such breaks end the window."""
    text = "Your PIN is below.\n\u00a0\nIt is 4821.\n\u00a0\nRent is 1500."
    assert redact(text) == text.replace("4821", "[redacted code]")


_VAULT_63 = "[redacted vault " + "a" * 63 + "]"


def test_long_vault_placeholders_cost_nothing_after_a_pin_word():
    text = "PIN " + (_VAULT_63 + " ") * 3 + "4821"
    assert redact(text) == "PIN " + (_VAULT_63 + " ") * 3 + "[redacted code]"


def test_long_vault_placeholders_cost_nothing_before_a_pin_word():
    text = "4821 " + (_VAULT_63 + " ") * 3 + "is the PIN"
    assert redact(text) == "[redacted code] " + (_VAULT_63 + " ") * 3 + "is the PIN"


@pytest.mark.parametrize("before", [True, False], ids=["after-word", "before-word"])
def test_digits_inside_a_long_vault_placeholder_are_kept(before):
    ph = "[redacted vault " + "a" * 58 + "-4821]"
    text = ("PIN " + ph) if before else (ph + " is the PIN")
    assert redact(text) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("PIN 4821abc", "PIN [redacted code]abc"),
        ("Your PIN is 4821st on the list.", "Your PIN is [redacted code]st on the list."),
        ("4821abc is the PIN", "[redacted code]abc is the PIN"),
    ],
)
def test_a_run_followed_by_letters_is_taken_in_a_pin_window(text, expected):
    assert redact(text) == expected
    assert redact(redact(text)) == redact(text)


def test_a_pin_run_wider_than_its_account_number_goes_whole():
    """The account form stops before a letter-suffixed group; the PIN run (same first digit) takes it too:
    both spans are one, so no digit of the wider stays."""
    assert redact("PIN for account 12345 678abc") == "PIN for account [redacted code]abc"


# xreview r3 on #811: every check in the pass reads the same before and after a run becomes a placeholder:
# one space class for separators and walks; distances in content (runs and placeholders cost nothing); a
# digit or a placeholder beside a PIN or account word alike; the reverse account form found at a run.
@pytest.mark.parametrize(
    "sp",
    ["\u2002", "\u2003", "\u205f", "\u3000", "\u1680"],
    ids=["en", "em", "math", "ideographic", "ogham"],
)
def test_unicode_spaces_group_digits_like_a_space(sp):
    text = f"Account number: 123{sp}456{sp}789\n\nYour PIN is 48{sp}21."
    assert redact(text) == "Account number: [redacted code]\n\nYour PIN is [redacted code]."


_C = "[redacted code]"


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Account number: 123456\n\n" + "1234567890" * 20 + " PIN",
            "Account number: " + _C + "\n\n" + _C + " PIN",
        ),
        (
            "PIN. " + ("account " + "1" * 190 + ". ") * 5,
            "PIN. " + ("account " + _C + ". ") * 5,
        ),
        (
            "PIN " + "x" * 150 + " 2222PIN " + "x" * 100 + " 5555",
            "PIN " + "x" * 150 + " " + _C + "PIN " + "x" * 100 + " " + _C,
        ),
        (
            "PIN " + "x" * 150 + " PIN2222 " + "x" * 100 + " 5555",
            "PIN " + "x" * 150 + " PIN" + _C + " " + "x" * 100 + " " + _C,
        ),
        (
            "PIN " + "x" * 155 + " 2222account 123456",
            "PIN " + "x" * 155 + " " + _C + "account " + _C,
        ),
        (
            "PIN " + "x" * 158 + " 1234 // 56789 is your account",
            "PIN " + "x" * 158 + " " + _C + " // " + _C + " is your account",
        ),
    ],
    ids=[
        "distance-contraction",
        "account-cascade",
        "run-before-pin",
        "run-after-pin",
        "run-before-account",
        "reverse-after-marks",
    ],
)
def test_the_pin_pass_is_its_own_fixed_point(text, expected):
    from mempalace.redact import _redact_pin_prose

    once = _redact_pin_prose(text)
    assert once == expected
    assert _redact_pin_prose(once) == once


def test_an_account_label_inside_a_placeholder_is_not_cut_into():
    text = "[redacted vault bank-account-12345] PIN"
    assert redact(text) == text


def test_a_pin_word_inside_a_placeholder_is_part_of_it():
    text = "[redacted vault my-passcode-12345] and 4821"
    assert redact(text) == text


def test_an_account_number_has_five_digits_or_more():
    """Beyond the PIN's own window but within pairing reach: five digits are an account number, four are not."""
    gap = " " + "x" * 170 + " PIN"
    assert redact("Account 1234" + gap) == "Account 1234" + gap
    assert redact("Account 12345" + gap) == "Account [redacted code]" + gap


# xreview r4 on #811: a tab (real, or escaped in a raw JSONL line) groups digits as a space does; and a
# placeholder's body holds no "[", so the placeholder a replacement writes never closes an earlier "[redacted".
@pytest.mark.parametrize(
    "text",
    ["Your PIN is 48\t21.", "Your PIN is 4\t8\t2\t1.", "Your PIN is 48\\t21."],
    ids=["tab", "tabs", "escaped-tab"],
)
def test_a_tab_groups_digits_like_a_space(text):
    assert redact(text) == "Your PIN is [redacted code]."


def test_a_replacement_never_completes_a_larger_placeholder():
    from mempalace.redact import _redact_pin_prose

    # 201 characters of content from the account to the first PIN word, as the windows count it (xreview r1 on #812)
    text = "Account 123456\n\n" + "x" * 192 + " [redacted PIN 4821 PIN"
    once = _redact_pin_prose(text)
    assert once == "Account 123456\n\n" + "x" * 192 + " [redacted PIN [redacted code] PIN"
    assert _redact_pin_prose(once) == once


# xreview r5 on #811: a PIN written one digit per table cell, per backticked or bold digit, or one digit per
# line or table row is one run; the pass is still its own fixed point on each.
@pytest.mark.parametrize(
    "text, want",
    [
        (
            "| Credential | Digit 1 | Digit 2 | Digit 3 | Digit 4 |\n|---|---|---|---|---|\n| PIN | 4 | 8 | 2 | 1 |",
            # the header's single digits are in the PIN word's window too (every digit group is taken)
            "| Credential | Digit [redacted code] | Digit [redacted code] | Digit [redacted code] | Digit [redacted code] |\n"
            "|---|---|---|---|---|\n| PIN | [redacted code] |",
        ),
        ("Your PIN is `4` `8` `2` `1`.", "Your PIN is `[redacted code]`."),
        ("Your PIN is **4** **8** **2** **1**.", "Your PIN is **[redacted code]**."),
        ("Your PIN is 4|8|2|1.", "Your PIN is [redacted code]."),
        ("Your PIN:\n4\n8\n2\n1\n\nThanks.", "Your PIN:\n[redacted code]\n\nThanks."),
        ("| PIN |\n|---|\n| 4 |\n| 8 |\n| 2 |\n| 1 |", "| PIN |\n|---|\n| [redacted code] |"),
        ("Your PIN:\\n4\\n8\\n2\\n1\\n\\nThanks.", "Your PIN:\\n[redacted code]\\n\\nThanks."),
    ],
    ids=[
        "digit-cells",
        "backticked-digits",
        "bold-digits",
        "bare-pipes",
        "digit-lines",
        "digit-rows",
        "escaped-lines",
    ],
)
def test_a_pin_spread_over_cells_or_lines_is_one_run(text, want):
    from mempalace.redact import _redact_pin_prose

    assert redact(text) == want
    once = _redact_pin_prose(text)
    assert _redact_pin_prose(once) == once


def test_a_blank_line_still_ends_a_run():
    # one line break may join digit groups; a paragraph break never does
    gap = "x" * 170
    text = "4\n\n8\n\n2\n\n1 " + gap + " PIN"
    assert redact(text) == text


# xreview r5 on #811: a customer or client number labels an account number as "account" does.
@pytest.mark.parametrize(
    "label",
    ["(Customer No.) ", "Customer number: ", "Cust. No. ", "Client ID ", "Customer # "],
)
def test_a_customer_number_beside_a_pin_is_taken(label):
    text = label + "123456\n\nYour PIN is 4821."
    assert redact(text) == label + "[redacted code]\n\nYour PIN is [redacted code]."


def test_a_customer_number_alone_stays():
    text = "(Customer No.) 123456\n\nThanks for your order."
    assert redact(text) == text


def test_markup_inside_a_run_costs_the_backward_window_nothing():
    # the backticks between a run's digits are part of the run: free before it is replaced, as after
    from mempalace.redact import _redact_pin_prose

    text = "Your code `4` `8` `2` `1` " + "x" * 155 + " PIN"
    assert redact(text) == "Your code `[redacted code]` " + "x" * 155 + " PIN"
    once = _redact_pin_prose(text)
    assert _redact_pin_prose(once) == once


# xreview r6 on #811 (closed for this PR): a PIN as a markdown bullet list, or in space-padded table cells, left
# every digit. The model changes instead of the separators: inside a PIN word's window EVERY digit group is
# replaced, a single digit included, whatever lies between the digits. Account numbers stay 5+ digit runs.
@pytest.mark.parametrize(
    "text, want",
    [
        (
            "Your PIN is:\n- 4\n- 8\n- 2\n- 1",
            "Your PIN is:\n- [redacted code]\n- [redacted code]\n- [redacted code]\n- [redacted code]",
        ),
        (
            "| PIN | 4        | 8        | 2        | 1 |",
            "| PIN | [redacted code]        | [redacted code]        | [redacted code]        | [redacted code] |",
        ),
        (
            "PIN: 4 then 8 then 2 then 1.",
            "PIN: [redacted code] then [redacted code] then [redacted code] then [redacted code].",
        ),
        (
            "Your PIN is:\n1. 4\n2. 8\n3. 2\n4. 1",
            "Your PIN is:\n[redacted code]",
        ),
        (
            "4 / 8 / 2 / 1 (read out) is your PIN",
            "[redacted code] (read out) is your PIN",
        ),
        (
            '{"text":"Your PIN is:\\n- 4\\n- 8\\n- 2\\n- 1"}',
            '{"text":"Your PIN is:\\n- [redacted code]\\n- [redacted code]\\n- [redacted code]\\n- [redacted code]"}',
        ),
    ],
    ids=[
        "bullet-list",
        "padded-cells",
        "spelled-apart",
        "numbered-list",
        "reverse-slashes",
        "escaped-bullets",
    ],
)
def test_every_digit_group_in_a_pin_window_is_taken(text, want):
    from mempalace.redact import _redact_pin_prose

    assert redact(text) == want
    once = _redact_pin_prose(text)
    assert _redact_pin_prose(once) == once


def test_a_single_digit_outside_every_window_stays():
    gap = " " + "x" * 170 + " "
    text = "Step 1 and step 2" + gap + "PIN"
    assert redact(text) == text


def test_a_single_digit_does_not_make_an_account_number():
    # an account number is still a 5+ digit run beside its label
    gap = " " + "x" * 170 + " PIN"
    assert redact("Account 1 2" + gap) == "Account 1 2" + gap


# CodeRabbit on #809 (5050709055, Flow 8b70019a): a JSON escape in a raw JSONL line is left whole; its hex digits
# are not a run, and it costs nothing in either walk.
@pytest.mark.parametrize(
    "text, want",
    [
        ('{"text":"PIN 4821\\u2014 done"}', '{"text":"PIN [redacted code]\\u2014 done"}'),
        ('{"text":"Your PIN is\\u00a04821."}', '{"text":"Your PIN is\\u00a0[redacted code]."}'),
        ('{"text":"4821\\u2014is your PIN"}', '{"text":"[redacted code]\\u2014is your PIN"}'),
    ],
    ids=["after", "before-run", "reverse"],
)
def test_a_json_escape_is_left_whole(text, want):
    from mempalace.redact import _redact_pin_prose

    assert redact(text) == want
    once = _redact_pin_prose(text)
    assert _redact_pin_prose(once) == once


def test_json_escapes_cost_the_window_nothing():
    # 30 escapes (180 characters) between the word and the run: free, so the run is still in reach
    text = '{"text":"PIN ' + "\\u2014" * 30 + ' 4821"}'
    assert redact(text) == '{"text":"PIN ' + "\\u2014" * 30 + ' [redacted code]"}'


def test_a_short_number_beside_a_pin_word_goes_too():
    # accepted over-redaction in the safe direction: a pin number on a board is taken like a PIN
    assert redact("solder PIN 13 to the header") == "solder PIN [redacted code] to the header"


def test_an_account_label_reaches_its_number_across_a_json_escape():
    text = '{"text":"Account number:\\u00a0123456\\n\\nYour PIN is 4821."}'
    want = '{"text":"Account number:\\u00a0[redacted code]\\n\\nYour PIN is [redacted code]."}'
    assert redact(text) == want


def test_json_escapes_cost_the_backward_window_nothing():
    text = '{"text":"4821 ' + "\\u2014" * 100 + ' is your PIN"}'
    assert redact(text) == '{"text":"[redacted code] ' + "\\u2014" * 100 + ' is your PIN"}'


def test_digits_glued_after_a_json_escape_are_taken():
    # the scan stops at the escape, so the digits after it start their own take
    assert redact('{"text":"PIN \\u20148821"}') == '{"text":"PIN \\u2014[redacted code]"}'


# CodeRabbit on #812 (5051243425): a backslash before "\u" may itself be escaped. In a raw JSONL line "\\u4821" is a
# literal backslash, then "u4821": its digits are digits, never an escape's hex. Parity decides, in both walks.
@pytest.mark.parametrize(
    "text, want",
    [
        ('{"text":"PIN \\\\u4821"}', '{"text":"PIN \\\\u[redacted code]"}'),
        ('{"text":"\\\\u4821 is your PIN"}', '{"text":"\\\\u[redacted code] is your PIN"}'),
        ('{"text":"PIN \\\\\\\\u4821"}', '{"text":"PIN \\\\\\\\u[redacted code]"}'),
        ('{"text":"PIN \\\\\\u4821"}', '{"text":"PIN \\\\\\u4821"}'),
        ('{"text":"PIN \\\\\\u2014 4821"}', '{"text":"PIN \\\\\\u2014 [redacted code]"}'),
    ],
    ids=["after", "before", "two-pairs", "pair-then-escape-held", "pair-then-escape-free"],
)
def test_an_escaped_backslash_before_u_is_not_an_escape(text, want):
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == want
    assert _redact_pin_prose(want) == want
    assert redact(text) == want


def test_an_escaped_backslash_before_u_does_not_hide_an_account_number():
    # outside the PIN word's windows (170 characters of content), inside the pair reach: only the label takes it
    tail = " " + "x" * 170 + " PIN"
    text = '{"text":"Account number:\\\\u12345678' + tail + '"}'
    want = '{"text":"Account number:\\\\u[redacted code]' + tail + '"}'
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == want
    assert _redact_pin_prose(want) == want


# CodeRabbit on #812 (5051243430): the characters a separator is made of cost nothing after a PIN word, as before one
@pytest.mark.parametrize("sep", [",", ".", "/", "*", "`", "_", "\u2013"])
def test_separator_characters_cost_the_forward_window_nothing(sep):
    from mempalace.redact import _redact_pin_prose

    fill = " " + sep * 161 + " "
    for text, want in (
        ("PIN" + fill + "4821", "PIN" + fill + "[redacted code]"),
        ("4821" + fill + "PIN", "[redacted code]" + fill + "PIN"),
    ):
        assert _redact_pin_prose(text) == want
        assert _redact_pin_prose(want) == want


# CodeRabbit on #812 (5051243435): an account label inside a placeholder ("[redacted vault client]") is part of it
def test_an_account_label_inside_a_placeholder_is_not_a_label():
    from mempalace.redact import _redact_pin_prose

    tail = "\n\n" + "x" * 170 + " PIN"
    held = "[redacted vault client] 12345" + tail
    assert _redact_pin_prose(held) == held
    # a real label outside a placeholder still pairs with the PIN word
    assert _redact_pin_prose("Client 12345" + tail) == "Client [redacted code]" + tail


# an escaped backslash then "t" ("\\\\t" in a raw JSONL line) is a backslash and a letter, three characters of content,
# never an escaped tab: the window reads as far before a PIN word as after it (CodeRabbit on #812, parity)
@pytest.mark.parametrize("k, taken", [(40, True), (60, False)], ids=["in-reach", "out-of-reach"])
def test_an_escaped_backslash_before_t_costs_content_in_both_walks(k, taken):
    from mempalace.redact import _redact_pin_prose

    fill = " " + "\\\\t" * k + " "
    for text, want in (
        ("PIN" + fill + "4821", "PIN" + fill + "[redacted code]"),
        ("4821" + fill + "is your PIN", "[redacted code]" + fill + "is your PIN"),
    ):
        assert _redact_pin_prose(text) == (want if taken else text)


# CodeRabbit on #812 (5051676344): a JSON escape ends a word, so a PIN word or an account label right after one
# ("\u201cPIN") starts a word; a literal backslash before "u" or "n" ("\\u201cPIN", "a\\nPIN") does not (parity)
@pytest.mark.parametrize(
    "text, want",
    [
        ('{"text":"\\u201cPIN: 4821\\u201d"}', '{"text":"\\u201cPIN: [redacted code]\\u201d"}'),
        ('{"text":"\\u201cpasscode 4821"}', '{"text":"\\u201cpasscode [redacted code]"}'),
        ('{"text":"\\\\u201cPIN 4821"}', '{"text":"\\\\u201cPIN 4821"}'),
        ('{"text":"a\\\\nPIN 4821"}', '{"text":"a\\\\nPIN 4821"}'),
        ('{"text":"a\\nPIN 4821"}', '{"text":"a\\nPIN [redacted code]"}'),
        ('{"text":"a\\\\\\nPIN 4821"}', '{"text":"a\\\\\\nPIN [redacted code]"}'),
    ],
    ids=[
        "escape-then-pin",
        "escape-then-passcode",
        "pair-u-is-text",
        "pair-n-is-text",
        "escaped-n",
        "pair-then-n",
    ],
)
def test_a_word_starts_after_a_json_escape_and_not_after_a_literal_backslash(text, want):
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == want
    assert _redact_pin_prose(want) == want


def test_an_account_label_after_a_json_escape_is_a_label():
    from mempalace.redact import _redact_pin_prose

    tail = " " + "x" * 170 + " PIN"
    text = '{"text":"\\u201cAccount 12345678\\u201d' + tail + '"}'
    want = '{"text":"\\u201cAccount [redacted code]\\u201d' + tail + '"}'
    assert _redact_pin_prose(text) == want
    assert _redact_pin_prose(want) == want
    # control: "u201cAccount" after a literal backslash is one word, not a label
    pair = '{"text":"\\\\u201cAccount 12345678' + tail + '"}'
    assert _redact_pin_prose(pair) == pair


# CodeRabbit on #812 (5051676347): a label match rejected because it starts inside a placeholder must not swallow the
# real label after it ("client] Account ")
def test_a_rejected_placeholder_match_does_not_consume_a_real_label():
    from mempalace.redact import _redact_pin_prose

    tail = "\n\n" + "x" * 170 + " PIN 4821"
    text = "[redacted vault client] Account 12345" + tail
    want = (
        "[redacted vault client] Account [redacted code]"
        + "\n\n"
        + "x" * 170
        + " PIN [redacted code]"
    )
    assert _redact_pin_prose(text) == want
    assert _redact_pin_prose(want) == want


# CodeRabbit on #812 (review 6503403503): the reverse form "4821 is your PIN" is taken across a blank line, as the
# merge base's explicit matcher did, independently of the backward window (which stops at a paragraph break)
@pytest.mark.parametrize(
    "text, want",
    [
        ("4821\n\nis your PIN", "[redacted code]\n\nis your PIN"),
        ("4821\n \nwas the PIN number", "[redacted code]\n \nwas the PIN number"),
        ('{"text":"4821\\n\\nis your PIN"}', '{"text":"[redacted code]\\n\\nis your PIN"}'),
        # control: a run before a blank line and a PIN word that is not the reverse form stays
        ("Order 4821\n\nPIN changed", "Order 4821\n\nPIN changed"),
    ],
)
def test_the_reverse_pin_form_is_taken_across_a_blank_line(text, want):
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == want
    assert _redact_pin_prose(want) == want


# CodeRabbit on #812 (5051996336): a word starts after "\\u" only when four hex digits follow the "u"; "\\uA\\\\n"
# is a backslash, "uA", an escaped backslash and "n", so "PIN" after it is not a word start
def test_a_word_start_after_a_json_escape_needs_four_hex_digits():
    from mempalace.redact import _redact_pin_prose

    text = "\\uA\\\\nPIN 4821"
    assert _redact_pin_prose(text) == text
    # control: a real JSON escape before the word
    assert _redact_pin_prose("\\u00e9PIN 4821") == "\\u00e9PIN [redacted code]"


# CodeRabbit on #812 (review 6502978925, AAAK pointers) and Sen 19:53: the window takes any digit group near a PIN
# word, and a digit group inside an identifier (a drawer id, a commit sha, a content hash) is one too, so an AAAK
# closet line's "→drawer_..." reference and any hash in money prose were cut into pieces at write. A digit group in
# a long token that mixes letters and several digit groups is part of that identifier and stays; a PIN glued to a
# word ("PIN 4821abc") is still taken
@pytest.mark.parametrize(
    "text",
    [
        "PIN reset call|money|→drawer_money_calls_98006c156ef81a007a0eb333",
        "PIN reset call|money|→drawer_money_calls_1234abcd5678ef901234abcd,drawer_money_calls_00112233445566778899aabb",
        "the PIN changed in commit 502e0aee5f4a5655e44c29eec95e4286daf01b76",
        '{"text":"my PIN note\\nsee hash 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"}',
        # after an escaped line break the token reads "n98006c...": not all hex, but several digit groups
        '{"text":"PIN reset\\n98006c156ef81a007a0eb333"}',
    ],
)
def test_a_digit_group_inside_an_identifier_stays(text):
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "PIN 4821abc",
        "my PIN is 4821",
        "PIN 4821thankyouverymuch",
        "PIN: 4821 and drawer_money_calls_98006c156ef81a007a0eb333",
        '{"text":"PIN\\n4821\\nthanks"}',
    ],
)
def test_a_pin_beside_an_identifier_is_still_taken(text):
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(text)
    assert "4821" not in out
    assert "98006c156ef81a007a0eb333" in out or "98006c" not in text


# a run that reaches into an identifier ("4821 9f86...": the run is "4821 9") is cut back to what lies outside it:
# the PIN is still taken and the hash stays whole
def test_a_run_reaching_into_an_identifier_still_takes_the_pin():
    from mempalace.redact import _redact_pin_prose

    text = "PIN 4821 9f86d081884c7d659a2feaa0c55ad015"
    assert _redact_pin_prose(text) == "PIN [redacted code] 9f86d081884c7d659a2feaa0c55ad015"


# CodeRabbit on #812 at 87ea9f73 (5052630609, 5052630614): an identifier is a hex token (a drawer id's hash, a sha, a
# content hash) of 12+ characters with a letter, and 2+ digit groups or 16+ characters, read with every escape as a
# boundary. An
# escape's characters never join the token after it ("\u00a048214821" is an escape, then the PIN), and a token with
# letters that are not hex is no identifier, so a PIN glued into one is taken ("PIN4821thankyou2")
@pytest.mark.parametrize(
    "text",
    [
        '{"text":"PIN \\u00a048214821"}',
        '{"text":"PIN\\t48214821x"}',
        "PIN 48214821",
        "PIN4821thankyou2",
        "PIN is 4821thankyou2",
        "my PIN: 4821thanks2you3",
        "PIN 4821abcdefab",
    ],
)
def test_a_pin_inside_a_token_that_is_no_identifier_is_taken(text):
    from mempalace.redact import _redact_pin_prose

    assert "4821" not in _redact_pin_prose(text)


@pytest.mark.parametrize(
    "text",
    [
        # a real hash after a JSON escape, a tab escape and an escaped backslash stays whole
        '{"text":"PIN reset \\u00a098006c156ef81a007a0eb333"}',
        '{"text":"PIN reset\\t98006c156ef81a007a0eb333"}',
        '{"text":"PIN reset \\\\98006c156ef81a007a0eb333"}',
    ],
)
def test_an_identifier_after_an_escape_stays(text):
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == text


# CodeRabbit on #812 at 87ea9f73 (5052630618): each take looks only at the identifiers it overlaps, so many PIN words
# among many identifiers cost near-linear time (a bisect per take)
def test_many_takes_among_many_identifiers_scale_linearly(scales_linearly):
    from mempalace.redact import _redact_pin_prose

    scales_linearly(lambda n: "PIN 4821 abc123def456 " * n, _redact_pin_prose, n=1_000)


# ── xreview r1 on #812 (3108e5bc), red first ─────────────────────────


@pytest.mark.parametrize(
    "text, gone",
    [
        # finding 1: a PIN glued into a hex token that only looks like an identifier
        ("Your PIN is shown as 4821abcdefab2.", "4821"),
        ("Your PIN is shown as 4821abcdefabcdef.", "4821"),
        ("Account 123456abcdef2; your PIN is shown below.", "123456"),
        ("Your PIN is 48214821aaaabbbb.", "48214821"),
    ],
)
def test_a_pin_glued_into_a_hex_token_that_is_no_hash_is_taken(text, gone):
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(text)
    assert gone not in out
    assert _redact_pin_prose(out) == out


@pytest.mark.parametrize(
    "text",
    [
        # a drawer reference keeps its hash whatever its digits and letters look like
        "PIN reset call|money|\u2192drawer_money_calls_00112233445566778899aabb",
        "PIN reset call|money|drawer_money_calls_aaaaaaaaaaaa48214821",
        # a hash with digits and letters mixed as a hash's are
        "the PIN changed in commit 3108e5bc13f89b82b756efbfe5f174847f204a82",
    ],
)
def test_a_drawer_reference_and_a_mixed_hash_stay(text):
    from mempalace.redact import _redact_pin_prose

    assert _redact_pin_prose(text) == text


def test_account_pairing_counts_content_as_the_windows_do():
    """Finding 2: whitespace is free in the windows, so it is free in the account pairing too."""
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose("Account 123456\n\n" + (" " * 201) + "Your PIN is shown below.")
    assert "123456" not in out
    assert _redact_pin_prose(out) == out
    # a real distance still keeps an order number apart from a PIN word
    far = "Account 123456\n\n" + ("word " * 60) + "\n\nYour PIN is shown below."
    assert "123456" in _redact_pin_prose(far)


@pytest.mark.parametrize(
    "line",
    [
        '{"text":"Your PIN is shown below.","value":4821}',
        '{"text":"Your PIN is shown below.","values":[4821, 5678]}',
        '{"text":"Your PIN is shown below.","value": -4821.5}',
        '{"text":"Your PIN is shown below.","value":4821e2,"n":7}',
    ],
)
def test_a_bare_json_number_in_a_raw_jsonl_line_keeps_the_line_valid(line):
    """Finding 3: a take outside every JSON string is replaced by a quoted placeholder, so the line still parses."""
    import json

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    assert "4821" not in out
    json.loads(out)
    assert _redact_pin_prose(out) == out


@pytest.mark.parametrize(
    "text",
    [
        # finding 4: digits written as JSON escapes are digits
        '{"text":"Your PIN is shown as \\u0034\\u0038\\u0032\\u0031."}',
        '{"text":"Your PIN is \\u0034821."}',
        '{"text":"Your PIN is \\uFF14\\uFF18\\uFF12\\uFF11."}',
        # and so are other decimal digits, written plainly
        "Your PIN is \uff14\uff18\uff12\uff11.",
        "Your PIN is \u0664\u0668\u0662\u0661.",
        # xreview r2 on #812 (finding 2): escapes of any decimal block are digits, not only 003x and FF1x
        '{"text":"Your PIN is \\u0664\\u0668\\u0662\\u0661."}',
        '{"text":"Your PIN is \\u096a\\u096e\\u0968\\u0967."}',
        # an astral decimal digit (MATHEMATICAL BOLD DIGIT) is a surrogate pair in JSON
        '{"text":"Your PIN is \\ud835\\udfd2\\ud835\\udfd6\\ud835\\udfd0\\ud835\\udfcf."}',
    ],
)
def test_a_pin_written_in_escaped_or_non_ascii_digits_is_taken(text):
    import json
    import unicodedata

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(text)
    decoded = json.loads(out)["text"] if out.startswith("{") else out
    left = "".join(str(unicodedata.decimal(c)) for c in decoded if c.isdecimal())
    assert left == "", f"digits survive: {left}"
    assert _redact_pin_prose(out) == out


# xreview r3 on #812: an escaped digit is one character to every matcher, so the reverse form crosses an escaped
# blank line after escaped digits (finding 1) and surrogate-pair digits make an account-number run (finding 2)
@pytest.mark.parametrize(
    "line",
    [
        '{"text":"\\u0034\\u0038\\u0032\\u0031\\n\\nis your PIN"}',
        '{"text":"Account number: \\ud835\\udfcf\\ud835\\udfd0\\ud835\\udfd1\\ud835\\udfd2\\ud835\\udfd3'
        "\\ud835\\udfd4 " + "x" * 170 + ' PIN"}',
    ],
    ids=["reverse-across-escaped-blank-line", "surrogate-account-run"],
)
def test_escaped_digits_are_one_character_to_every_matcher(line):
    import json
    import unicodedata

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    left = "".join(str(unicodedata.decimal(c)) for c in json.loads(out)["text"] if c.isdecimal())
    assert left == "", f"digits survive: {left}"
    assert _redact_pin_prose(out) == out


# xreview r4 on #812 (finding 1): an escaped letter, space or punctuation in a PIN word or an account label is that
# character, so the cue and the label are found
@pytest.mark.parametrize(
    "line",
    [
        '{"text":"Account number: 123456; \\u0050IN: 4821"}',
        '{"text":"\\u0041ccount number: 123456; PIN: 4821"}',
        '{"text":"Your P\\u0049N\\u003a\\u00204821"}',
        '{"text":"Your \\u0050\\u0049\\u004e is 4821"}',
    ],
    ids=["escaped-P", "escaped-account-A", "escaped-I-colon-space", "every-letter-escaped"],
)
def test_escaped_letters_of_a_cue_are_letters(line):
    import json
    import unicodedata

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    left = "".join(str(unicodedata.decimal(c)) for c in json.loads(out)["text"] if c.isdecimal())
    assert left == "", f"digits survive: {left}"
    assert _redact_pin_prose(out) == out


# xreview r5 on #812 (finding 1): what the view decodes never makes a placeholder or an identifier, whose digits the
# pass would keep: only one written as itself is held
@pytest.mark.parametrize(
    "line",
    [
        '{"text":"Your PIN is \\u005bredacted code 4821\\u005d"}',
        '{"text":"Your PIN is [\\u0072edacted code 4821]"}',
        '{"text":"Your PIN is [redacted code \\u0034821]"}',
        '{"text":"Your PIN is [redacted code 4821\\u005d"}',
        # xreview r6 on #812: neutralizing an inner forged placeholder must not expose an outer one
        '{"text":"Your PIN is \\u005bredacted x \\u005bredacted code 4821]"}',
        '{"text":"Your PIN is [redacted x [\\u0072edacted code 4821]"}',
        '{"text":"PIN 4821\\u0031a1b2c3d4e5f6"}',
        # xreview r1 on #818: a decoded escape in a drawer reference's prefix made the token after it its hash
        '{"text":"PIN drawer_a_b\\u005f4821abcdefab"}',
        '{"text":"PIN \\u0064rawer_a_b_4821abcdefab"}',
        # CodeRabbit on #818 (review 6514233593): since #812's placeholder tightening "[redacted code 4821]" is no
        # placeholder at all, so the cases above hold even without the unforge; a vault form is one the pass holds
        '{"text":"Your PIN is [\\u0072edacted vault acct-4821]"}',
        '{"text":"Your PIN is [redacted vault acct-\\u0034821]"}',
    ],
    ids=[
        "escaped-brackets",
        "escaped-letter-in-brackets",
        "escaped-digit-in-brackets",
        "escaped-closing-bracket",
        "nested-escaped-brackets",
        "nested-literal-outer",
        "escaped-digit-in-hash",
        "escaped-drawer-separator",
        "escaped-letter-in-drawer",
        "escaped-letter-in-vault-form",
        "escaped-digit-in-vault-label",
    ],
)
def test_a_decoded_escape_never_makes_a_held_span(line):
    import json
    import re

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    text = json.loads(out)["text"]
    assert not re.search(r"4821|\b48211", text), f"digits survive: {text}"
    assert _redact_pin_prose(out) == out


def test_a_placeholder_written_as_itself_stays_held():
    """The control: a placeholder in the text (one an earlier pass wrote) is held, its label digits kept."""
    from mempalace.redact import _redact_pin_prose

    line = '{"text":"Your PIN is [redacted vault acct-4821] ok"}'
    assert _redact_pin_prose(line) == line
    # and in a line whose other escapes the view decodes
    line = '{"text":"Caf\\u00e9: your PIN is [redacted vault acct-4821] ok"}'
    assert _redact_pin_prose(line) == line


def test_a_drawer_reference_written_as_itself_stays_beside_decoded_escapes():
    """The control for the drawer-prefix case: a drawer reference written as itself keeps its hash whole, also
    in a line whose other escapes the view decodes."""
    from mempalace.redact import _redact_pin_prose

    line = '{"text":"Caf\\u00e9: PIN drawer_a_b_4821abcdefab"}'
    assert "drawer_a_b_4821abcdefab" in _redact_pin_prose(line)


@pytest.mark.parametrize(
    "line",
    [
        '{"text":"Your PIN is ' + "\\u0078" * 200 + ' 4821."}',
        '{"text":"4821 ' + "\\u00e9" * 200 + ' is your PIN"}',
        '{"text":"Your PIN is ' + "\\u0078" * 10000 + '4821."}',
    ],
    ids=["after", "before", "after-10000"],
)
def test_a_decoded_escape_costs_the_window_nothing(line):
    """xreview r2 on #818: at #812's head a letter escape is held and costs nothing, so the window reaches past any
    number of them; decoding it for the cue must not make it content the window pays for."""
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    assert "4821" not in out
    assert _redact_pin_prose(out) == out


def test_an_account_pairs_across_decoded_escapes():
    """The pairing walk counts decoded escapes as the windows do: free. The account is two paragraphs past the
    PIN's window, so only the pairing reaches it; with the escapes charged it would be 250 characters of content
    away, past the pairing's 200."""
    from mempalace.redact import _redact_pin_prose

    line = (
        '{"text":"Your PIN is 4821.\\n\\nA\\n\\nB\\n\\n'
        + "\\u0078" * 250
        + ' Account number: 123456789"}'
    )
    out = _redact_pin_prose(line)
    assert "123456789" not in out
    # the control: the same line with the escapes written as letters keeps the account (it is no PIN's)
    written = line.replace("\\u0078", "x")
    assert "123456789" in _redact_pin_prose(written)


@pytest.mark.parametrize(
    "line",
    [
        '{"text":"PIN\\u0078: 4821"}',
        '{"text":"Your PIN\\u0073 4821"}',
        '{"text":"Account number\\u0078: 123456789, PIN 4821"}',
    ],
    ids=["glued-after-pin", "glued-plural", "glued-after-label"],
)
def test_a_decoded_letter_never_hides_what_the_held_escape_showed(line):
    """xreview r3 on #818: at #812's head a letter escape glued to a PIN word is held, and the word ends there; read
    as its letter ("PINx") it would hide the word. The pass reads the line both ways and takes what either takes."""
    import re

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    assert not re.search(r"4821|123456789", out), out
    assert _redact_pin_prose(out) == out


def test_decoded_account_labels_before_a_pin_scale_linearly(scales_linearly):
    """xreview r3 on #818: many account labels written in escapes before one PIN word; each label's pairing walk to
    the PIN must stay bounded."""
    from mempalace.redact import _redact_pin_prose

    label = "\\u0041\\u0063\\u0063\\u006f\\u0075\\u006e\\u0074 \\u006e\\u0075\\u006d\\u0062\\u0065\\u0072: 123456 "
    scales_linearly(lambda n: '{"text":"' + label * n + 'PIN"}', _redact_pin_prose, n=1_000)


@pytest.mark.parametrize("control", ["\\u0080", "\\u009f", "\\u0085"])
def test_an_escaped_c1_control_stays_held(control):
    """xreview r4 on #818: every control character stays a held escape in the reading that decodes escapes, C1
    (U+0080-U+009F) as well as C0, so it costs the window nothing and the PIN after an escaped PIN word goes."""
    from mempalace.redact import _redact_pin_prose

    line = '{"text":"\\u0050IN: ' + control * 1000 + ' 4821"}'
    out = _redact_pin_prose(line)
    assert "4821" not in out
    assert _redact_pin_prose(out) == out


def test_hash_like_tokens_with_decoded_escapes_scale_linearly(scales_linearly):
    """xreview r4 on #818: many hex-like tokens holding a decoded escape after a PIN word; the identifier scan walks
    the decoded positions once."""
    from mempalace.redact import _redact_pin_prose

    scales_linearly(
        lambda n: '{"text":"PIN ' + "4821\\u00611b2c3d4e5f6 " * n + '"}', _redact_pin_prose, n=2_000
    )


def test_an_escaped_line_separator_is_a_separator():
    """An escaped U+2028 spells a line separator, which costs nothing in the windows, as a raw one does."""
    from mempalace.redact import _redact_pin_prose

    line = '{"text":"Your PIN is ' + "\\u2028" * 161 + '4821."}'
    out = _redact_pin_prose(line)
    assert "4821" not in out
    assert _redact_pin_prose(out) == out


# a held escape costs nothing in the windows; read as a quote, a backslash or a control character it would cost
# content, or (an escaped backslash and "n") end a paragraph, and the PIN past it would stay
@pytest.mark.parametrize(
    "line",
    [
        '{"text":"Your PIN is ' + "\\u0022" * 161 + '4821."}',
        '{"text":"Your PIN is ' + "\\u005c" * 161 + '4821."}',
        '{"text":"Your PIN is ' + "\\u0001" * 161 + '4821."}',
        '{"text":"Your PIN is below\\u005cn\\u005cnnote\\u005cn\\u005cn4821."}',
    ],
    ids=["quotes", "backslashes", "controls", "backslash-n-paragraphs"],
)
def test_held_escapes_cost_nothing_and_end_no_paragraph(line):
    import json

    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    assert "4821" not in out
    json.loads(out)


def test_an_escaped_quote_backslash_or_control_stays_held():
    """Decoding stops at what would change how the line reads: an escaped quote, backslash or control character
    stays an escape, so the line still parses and nothing is cut into."""
    import json

    from mempalace.redact import _redact_pin_prose

    line = '{"text":"PIN\\u0022 4821 \\u005c \\u000a ok"}'
    out = _redact_pin_prose(line)
    json.loads(out)
    assert "4821" not in out and "\\u0022" in out and "\\u005c" in out and "\\u000a" in out


# xreview r3 on #812 (finding 3): each take widened to its number walked the whole numeric-looking run again, so an
# object-shaped line of many dotted ones cost n x run
def test_number_widening_walks_a_numeric_run_once():
    import time

    from mempalace.redact import _redact_pin_prose

    line = '{"PIN":' + "1.." * 20_000 + "1}"
    t = time.perf_counter()
    out = _redact_pin_prose(line)
    assert time.perf_counter() - t < 5.0
    assert "1..1" not in out


# xreview r2 on #812 (finding 3): a Unicode line or paragraph separator is a line break, not content, so a run of
# them never pushes a PIN out of its window
@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"])
def test_unicode_line_separators_cost_nothing(sep):
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose("Your PIN is " + sep * 161 + "4821.")
    assert "4821" not in out
    assert _redact_pin_prose(out) == out


def test_paragraph_separators_never_end_a_window():
    """Two U+2029 are not a blank line: the PIN's window runs on, so a number two "paragraphs" later is still taken (the
    safe direction; with real blank lines that paragraph stays)."""
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose("Your PIN is below.\u2029\u2029Note.\u2029\u2029Code 4821.")
    assert "4821" not in out
    assert "4821" in _redact_pin_prose("Your PIN is below.\n\nNote.\n\nCode 4821.")


def test_a_raw_line_separator_inside_a_json_string_keeps_the_line_jsonl():
    """A literal U+2028 inside a JSON string is valid JSON: the view reads it as a space, not a line break, so the line
    is still one JSONL line and a bare number beside a PIN word is replaced by a quoted placeholder."""
    import json

    from mempalace.redact import _redact_pin_prose

    line = '{"text":"your PIN\u2028below","code":4821}'
    out = _redact_pin_prose(line)
    assert "4821" not in out
    json.loads(out)


def test_a_lone_surrogate_escape_is_held():
    """A lone high or low surrogate spells no character: it stays an escape (xreview r5 on #812, finding 5)."""
    import json

    from mempalace.redact import _pin_view, _redact_pin_prose

    line = '{"text":"note \\ud835 and \\udfd2 stay"}'
    assert _pin_view(line)[0] == line
    assert _redact_pin_prose(line) == line
    json.loads(line)


def test_an_escaped_backslash_before_a_digit_escape_is_text():
    """A literal backslash, then "u0034": its digits are ASCII digits and are taken; nothing is cut into."""
    import json

    from mempalace.redact import _redact_pin_prose

    line = '{"text":"Your PIN is \\\\u0034821 \\u00a0ok"}'
    out = _redact_pin_prose(line)
    json.loads(out)
    assert "4821" not in out and "34821" not in out and "\\u00a0" in out


def test_a_json_number_cut_by_a_window_edge_is_still_replaced_whole():
    """A window may end inside a number ("4821e2": the budget runs out at the "e"). The replacement takes the whole
    number either way, so the line parses at every padding."""
    import json

    from mempalace.redact import _redact_pin_prose

    for pad in range(120, 200):
        line = '{"text":"Your PIN","pad":"' + "x" * pad + '","v":4821e2,"w":-1234.5e3}'
        out = _redact_pin_prose(line)
        json.loads(out)
        assert _redact_pin_prose(out) == out


# CodeRabbit on #812 at bc13e22d (review 6507376537): two regressions against main
def test_a_placeholder_too_long_in_the_text_is_no_placeholder_however_short_its_view():
    """The 80-character label bound is the text's: a label of 20 escaped digits is 146 characters written and 46 in
    the view, and main holds no such placeholder, so the PIN word inside it is a PIN word and 4821 goes."""
    from mempalace.redact import _redact_pin_prose

    line = '{"text":"[redacted ' + "\\u0031" * 20 + ' PIN] 4821"}'
    out = _redact_pin_prose(line)
    assert "4821" not in out
    assert _redact_pin_prose(out) == out
    # the control: a placeholder short enough written, with an escaped digit in its label, is held, as on main
    held = '{"text":"[redacted vault acct-\\u0034821] ok"}'
    assert _redact_pin_prose(held) == held


# Oracle round 1 on #812 (morpheus-raven, comment 8084216771): nothing pinned _pin_unforge
def test_a_vault_form_too_long_as_written_holds_no_pin_beside_it():
    """A vault label of 12 escaped digits is 72 characters as written and 12 in the view. _pin_unforge reads its "["
    as a plain character because the written form is longer than a placeholder can be (_PIN_PLACEHOLDER_LEN), so it is
    no placeholder and the PINs beside it go: 4821 and the escaped 7777. Without _pin_unforge, or with the bound raised
    to 140, both stay."""
    from mempalace.redact import _redact_pin_prose

    line = (
        '{"text":"[redacted vault passcode-'
        + "\\u0031" * 12
        + '] 4821 \\u0037\\u0037\\u0037\\u0037"}'
    )
    out = _redact_pin_prose(line)
    assert "4821" not in out, out
    assert "\\u0037\\u0037\\u0037\\u0037" not in out, out
    assert _redact_pin_prose(out) == out


@pytest.mark.parametrize(
    "line",
    [
        '{"text":"PIN \\u005bredacted x \\u005bredacted code 4821] 7777"}',
        '{"text":"Your PIN is \\u005bredacted code 4821\\u005d and 7777"}',
        '{"text":"PIN \\u005bredacted vault acct-4821\\u005d 7777"}',
        '{"text":"PIN \\u005bredacted x \\u005bredacted vault acct-4821] 7777"}',
    ],
    ids=[
        "nested-escaped-bracket",
        "escaped-brackets",
        "escaped-vault-form",
        "nested-escaped-vault-form",
    ],
)
def test_an_escaped_bracket_writes_no_placeholder(line):
    """xreview r5/r6 on #812: an escaped "[" (\\u005b) is writer text, never a placeholder the redactor wrote, so a
    PIN inside or after it goes, nested or not, even when the text inside is in the exact vault form (the known hold
    is the literal form only; Oracle round 1 on #812)."""
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(line)
    assert "4821" not in out, out
    assert "7777" not in out, out
    assert _redact_pin_prose(out) == out


@pytest.mark.parametrize(
    "text, gone",
    [
        ("PIN reset|money|\u2192drawer_diary_v2_98006c156ef81a007a0eb333", None),
        ("PIN 4821 \u2192drawer_diary_v2_98006c156ef81a007a0eb333", "4821"),
        ("Your PIN is 4821, see drawer_jp_v2_room3_98006c156ef81a007a0eb333", "4821"),
    ],
    ids=["diary-v2-ref", "pin-beside-diary-ref", "digits-in-wing-and-room"],
)
def test_a_drawer_reference_stays_whole_with_digits_in_its_prefix(text, gone):
    """A drawer reference's prefix is part of it: "drawer_diary_v2_<hash>" (diary_ingest's ids) keeps its "2", and a
    PIN beside it is still taken."""
    from mempalace.redact import _redact_pin_prose

    out = _redact_pin_prose(text)
    ref = text[text.index("drawer_") :]
    assert ref in out, out
    if gone:
        assert gone not in out
    assert _redact_pin_prose(out) == out


@pytest.mark.parametrize("pad", [0, 30, 55], ids=["body37", "body67", "body92"])
def test_writer_text_that_starts_like_a_placeholder_is_no_placeholder(pad):
    """CodeRabbit on #812 (review 6507376537, architecture finding 2): the PIN pass held any "[redacted…]" up to 80
    characters, so a writer's own bracketed prose that starts "[redacted" kept a PIN (main takes it at every length).
    Only the forms the redactor itself writes are held."""
    body = "redacted note from the bank " + "x" * pad + " PIN 4821"
    out = redact(f"Card notes [{body}] end.")
    assert "4821" not in out, out
    assert redact(out) == out


@pytest.mark.parametrize(
    "held",
    [
        "[redacted code]",
        "[redacted custom]",
        "[redacted assignment]",
        "[redacted vault listed]",
        "[redacted github sha256:0a1b2c3d]",
        "[redacted vault " + "a" * 58 + "-4821]",  # a 63-character label
    ],
    ids=["code", "custom", "assignment", "vault-listed", "hashed-kind", "vault-63-char-label"],
)
def test_the_forms_the_redactor_writes_stay_whole_beside_a_pin(held):
    """Every form the redactor writes stays whole beside a PIN word (a vault label is up to 63 characters and may
    hold digits); the PIN itself is still taken."""
    out = redact(f"PIN 4821 then {held} done")
    assert held in out and "4821" not in out.replace(held, ""), out
    assert redact(out) == out


def test_known_hold_writer_text_in_the_exact_vault_form():
    """Known hold, named on #812 (Sen 18:3x): writer text written exactly in the vault form is a placeholder to the
    PIN pass, digits and all: "[redacted vault acct-4821]" cannot be told from a vault label the redactor wrote, so its
    digits stay. A PIN word outside it is still taken."""
    out = redact("PIN 1357 [redacted vault acct-4821] done")
    assert "[redacted vault acct-4821]" in out and "1357" not in out, out


def test_a_deeply_nested_webhook_json_value_raises_nothing():
    """`_WEBHOOK_JSON_DEPTH` keeps a RecursionError out of redact(): 500 nested lists under a webhook key
    must come back as a string, not raise."""
    text = '{"webhook_ids": ' + "[" * 500 + '"abc123def456"' + "]" * 500 + "}"
    out = redact(text)
    assert isinstance(out, str)
