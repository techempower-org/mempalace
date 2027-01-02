"""Secrets never reach a drawer: every write replaces them with a placeholder first.

A session transcript can print a credential: a shell expansion, an ``env``
dump, a config file read for debugging. Mined as is, the value lands in a
drawer that any agent can search, and in the private collection it would
still be a stored copy (#596). So every backend collection's ``add``,
``upsert`` and ``update`` pass their documents and the string values of their
metadata through :func:`redact` before the backend sees them; see
``BaseCollection.__init_subclass__``. A secret becomes
``[redacted <kind> sha256:<first 8 hex>]``. The short hash lets someone who
already holds a candidate check it against the drawer (a vault item, a leak
report); for a provider token, a long random string, it recovers nothing. A
match of a configured pattern, which may be a guessable value, is
``[redacted custom]`` with no hash, and so is a one-time code
(``[redacted code]``), six digits being easy to guess. Existing placeholders are
never matched again, so a write is redacted the same way however many layers
pass it through.

Patterns are regular expressions: :data:`DEFAULT_PATTERNS`, keyed by kind,
plus any listed under ``secret_patterns`` in the palace config (kind
``custom``). They match a credential's shape, never a value, so the config
never holds one. Every write checks the patterns, even one with nothing to
scan: a config that cannot be read, or a pattern that does not compile,
raises :class:`SecretPatternsUnavailable` and the write fails rather than
store text unscanned.

Prefix-free shapes (#619, 2026-11-15, after a judge's free-text output quoted a bare 32-character
key): ``token`` (20+ of [A-Za-z0-9_-] with upper, lower and digit), ``hex`` (32+ hex digits EXCEPT
exactly 40, which is a git sha: a 40-hex secret passes, and sha256 digests are redacted), and
``quoted`` (a quoted 17+ run from the secret alphabet [A-Za-z0-9+/=_-] with three classes, or two
plus "+" or "="; not starting "/"; quoted paths, URLs, dotted names and timestamps are left, so a
quoted secret holding "." or ":" passes this rule). A bare lower-case password matches no shape:
for that, ``secret_vault_items`` in the config lists vault item ids and labels (never values);
each value is fetched in process at pattern load (``bw --nointeraction``), or handed over by the
writer that spawned this process (:func:`needle_seed_fd`), and replaced on word boundaries with
``[redacted vault <label>]``. An item that cannot be fetched (a locked vault)
fails every write closed, as an unreadable config does: a stale palace is visible and
recoverable, a re-mined password is not. Any other vault secret printed as a whole token is caught by
keyed hash when ``secret_vault_hashes`` is on: each token of a write is checked against a list built from
the vault (``mempalace.vault_hashes``) and a listed one becomes ``[redacted vault listed]``; what counts as a
token, and what is not matched, is the comment above ``VAULT_HASHES_FILE``.

Known limits. Vendor shapes catch tokens with a recognisable prefix. A bare
password or a provider token without one is caught only beside a secret-ish
name (``NEXTAUTH_SECRET=…``, ``"password": "…"``) or as a URL's password
(``postgres://user:…@``), by :func:`_redact_assignments`, which keeps the
name and writes ``[redacted assignment]``; one printed alone passes through.
A quoted value, or one after a tight ``=``, is replaced whatever it looks
like; a bare value after ``: `` or `` = `` (YAML, prose, code) only when it is
8+ characters of two or more kinds, so ``password: hunter2`` stays readable.
A PIN name takes only a run of 4+ digits (grouped or spelled out). A PIN in
prose ("Your PIN is 4821") is caught after "PIN", "PIN number" or "passcode",
and an account number only beside such a word; a lower-case "pin" alone is left. A Bitwarden
custom field is redacted by a secret-ish sibling ``name`` or a hidden
``"type": 1`` in its own object, in any key order, and an item's ``notes``
only near ``"object": "item"`` (proximity: an adjacent ``notes`` may be
over-redacted). A one-time code is caught only beside the words that say what
it is ("is your Google verification code", "sign-in code is"), and only its
digits are replaced. A JWT is caught only with a compact ``eyJ`` header. A short ``sk-`` key (LiteLLM's) is
caught only when it holds two of upper case, lower case and digits, so a mixed-case name after
``sk-`` (``sk-ManagementDashboardOverview``) is over-redacted and a key of letters in one case passes.
A quote that never closes leaves only its first word redacted. A flat list after a secret name and ":" or a
spaced "=" (``'aesKey': ['…']``) loses each item's value; a nested one, or one holding an unclosed quote, is
left to the shapes. Embeddings passed in by
the caller were computed from the text before redaction. Configured patterns
are trusted like the rest of the config: one with nested quantifiers can
backtrack badly on long text, so keep them to a prefix and a character class.
A second ``redact()`` changes nothing under the built-in rules; a configured
pattern that matches a placeholder breaks that, as it would on any rule's output.
Metadata keys are not scanned, only values. A configured pattern is scanned
inside a named group, so it must not use numbered group references, must scope
any inline flag (``(?i:…)``, not ``(?i)``), and must not name a group
starting ``_mpr``; one that breaks these fails closed.

A webhook id beside its label is replaced (#692). Its limits:

- JSON (a line, or the whole text, that parses as a JSON object or array): every key, string and number at
  any depth under a webhook key (a key that ends in a label, as the text rules read one, in any case, also
  when spelled with ``\\u`` escapes) is replaced, keys too (a key may be an id; duplicate placeholder keys are kept, since the output is
  redacted text, not data read back); ``true``, ``false``, ``null`` and ``""`` there are kept. A string that is
  itself a JSON document is parsed the same way, up to 4 levels of JSON in a string; any other string goes
  through the text rules below, decoded. Only the characters of an id are replaced; the rest of the unit stays
  as written, escapes and whitespace too. A unit past 4,194,304 characters, nested past 64 levels, or that is
  not valid JSON goes through the text rules.
- An assignment (the label, then ``:`` or ``=``): a quoted value is replaced up to its closing quote, an
  unquoted one up to the next blank, comma, quote, bracket or brace, together with further comma-separated
  values that hold a digit. Outside a JSON unit, a value that opens a list or an object (``[`` or ``{``), or
  starts on the next line, is not read by this rule; the long-id shapes above may still catch the ids in it.
- Inside a JSON string (the quote written ``\\"``), a quoted value ends at its first escaped quote.
- In prose (the label, then blanks): the next token, and any comma-separated tokens after it, that hold a
  digit. ``webhook id(s) are not registered`` passes.
- A YAML ``!secret <name>`` value is left; it names a vault entry.
"""

from __future__ import annotations

import bisect
import hashlib
import itertools
import json
import logging
import os
import re
import string
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Kind -> pattern. Each matches a credential's shape only.
# A PEM private key, taken line by line (2026-11-17: four OpenSSH private keys sat in drawers and no
# rule took them): OpenSSH, RSA, EC, DSA, PKCS#8 (encrypted or not) and a PGP private key block. Line
# breaks may be raw, CRLF, or JSON-escaped once or twice, with blanks around lines; each line may carry a
# line-number prefix ("  12\t" or "12→", as a numbered file view prints it). Header lines after
# BEGIN ("Name: value", e.g. Proc-Type, DEK-Info, Version, Comment) and blank lines go with the key.
# The body is lines of base64 ending at a line break, a quote, an ellipsis, the END line or the end
# of the text, at any width (64, 76, 128 columns, or not wrapped). The first holds 16+ characters and
# may follow the header on its line (so a header alone, as prose, stays). Each later line holds 16+,
# or is the short last line right before END
# (or before a PGP checksum line and END): a key cut off before its END line is taken without short
# prose lines after it.
# Every blank has one owner, so no input can make the matcher try the ways of splitting a run of
# blanks between neighbours (2026-11-17 review: an ambiguous split was exponential on blank lines):
# a separator is a line break only, a line's lead owns the blanks (and line number) before its
# content, and a body line owns the blanks after it.
# A line break is LF, CRLF or a lone CR; raw, JSON-escaped (once or twice) or URL-escaped (%0A, %0D%0A,
# %0D). A CR is a separator of its own only when no LF follows, so "\r\n" has exactly one reading.
_PEM_SEP = (
    r"(?:\r\n|\r(?!\n)|\n|\\{1,3}r\\{1,3}n|\\{1,3}r(?!\\{1,3}n)|\\{1,3}n"
    r"|%0[Dd]%0[Aa]|%0[Dd](?!%0[Aa])|%0[Aa])"
)
# A blank is a space or a tab, raw or URL-escaped (%20, %09): one token each, so blanks split one way.
_PEM_BL = r"(?:[ \t]|%20|%09)"
# A line number (from a numbered listing) belongs to the lead, never to a short body line.
_PEM_LINE_NO = r"\d{1,6}(?:\t|→|\\{1,3}t)"
_PEM_LEAD = rf"{_PEM_BL}*(?:>{_PEM_BL}*){{0,4}}(?:{_PEM_LINE_NO}{_PEM_BL}*)?"
# The armour may be URL-escaped too: a dash as %2D, a space as %20 or "+".
_PEM_DASH5 = r"(?:-|%2[Dd]){5}"
_PEM_SP = r"(?: |%20|\+)"
_PEM_EOL = rf"(?=[\r\n]|\\{{1,3}}[rn]|%0[AaDd]|{_PEM_DASH5}END|$|[\"'`&]|\.\.\.|…)"
# One base64 character, or a URL-escaped "+", "/" or "=".
_PEM_B64 = r"(?:[A-Za-z0-9+/=]|%2[BbFf]|%3[Dd])"
# A run that reads as base64 with no line end after it: 40+ holding a "+" or "/" (prose words hold neither).
_PEM_STRONG = rf"(?={_PEM_B64}{{0,200}}(?:[+/]|%2[BbFf])){_PEM_B64}{{40,}}"
# A body line: 16+ ending at a line end (its trailing blanks with it), or a strong run (prose after it stays).
_PEM_LINE = rf"(?:{_PEM_B64}{{16,}}{_PEM_BL}*{_PEM_EOL}|{_PEM_STRONG})"
_PEM_LABEL = rf"(?:[A-Z]|{_PEM_SP}){{0,40}}PRIVATE{_PEM_SP}KEY(?:{_PEM_SP}BLOCK)?{_PEM_DASH5}"
_PEM_BEGIN = rf"{_PEM_DASH5}BEGIN{_PEM_SP}{_PEM_LABEL}"
_PEM_END = rf"{_PEM_DASH5}END{_PEM_SP}{_PEM_LABEL}"
_PEM_GAP = rf"(?:{_PEM_SEP}{_PEM_LEAD})"
# A short line counts as key only as the last data line: right before END, or before a PGP checksum
# line ("=" and 4 characters) and END.
_PEM_LAST = rf"(?={_PEM_GAP}*(?:=[A-Za-z0-9+/]{{4}}{_PEM_BL}*{_PEM_GAP}*)?{_PEM_END})"
_PEM = (
    # The BEGIN line owns its trailing blanks. A header line's value is taken whole and never given
    # back (a lookahead captures it, a backreference consumes it: an atomic group that works on Python
    # 3.10), so a run of long header lines cannot be retried at every shorter length.
    # The body starts on the BEGIN line (glued or after blanks): runs of 16+ separated by blanks and
    # ending at a line end or END (a key flattened onto one line), or one strong run. Or it starts after
    # header lines and line breaks with a body line. A body wrapped at a short width (lines under 16)
    # is a key only when its END line closes it. A flattened body's last run may be short when END
    # closes it, on the same line or a later one: a short word there cannot be told from a key's
    # tail, so it goes with the key (without END it stays).
    rf"{_PEM_BEGIN}{_PEM_BL}*"
    rf"(?:{_PEM_B64}{{16,}}(?:{_PEM_BL}+{_PEM_B64}{{16,}})*"
    rf"(?:{_PEM_BL}+{_PEM_B64}{{1,15}}(?={_PEM_BL}*{_PEM_LAST}))?{_PEM_BL}*{_PEM_EOL}"
    rf"|{_PEM_STRONG}"
    rf"|(?:{_PEM_GAP}+(?!{_PEM_LINE_NO}){_PEM_B64}{{1,76}}{_PEM_BL}*){{2,}}(?={_PEM_GAP}*{_PEM_END})"
    rf"|(?:{_PEM_GAP}[A-Za-z][A-Za-z0-9-]{{0,40}}:(?=(?P<pemhv>(?:(?!{_PEM_SEP})[^\r\n])*))(?P=pemhv))*"
    rf"{_PEM_GAP}+{_PEM_LINE})"
    rf"(?:{_PEM_GAP}+(?:{_PEM_B64}{{16,}}{_PEM_BL}*{_PEM_EOL}|(?!{_PEM_LINE_NO}){_PEM_B64}{{1,15}}{_PEM_BL}*{_PEM_LAST}))*"
    rf"(?:{_PEM_GAP}*{_PEM_END})?"
)
# A PuTTY private key file's private lines: the count line and the base64 lines after it, each of
# 16+ characters or the short last one right before Private-MAC (prose after it stays). The first
# line may sit on the count line, and is a body line as in the PEM body.
_PPK_SHORT = rf"(?!{_PEM_LINE_NO}){_PEM_B64}{{1,15}}{_PEM_BL}*(?={_PEM_GAP}Private-MAC:)"
# On the count line the body may be flattened: runs of 16+ separated by blanks, ending at a line end
# or right before Private-MAC (which closes a PuTTY key as END closes a PEM); before Private-MAC, on
# the same line or the next, the last run may be short, as in the PEM flattened body before END.
_PPK_FLAT = (
    rf"{_PEM_B64}{{16,}}(?:{_PEM_BL}+{_PEM_B64}{{16,}})*"
    rf"(?:{_PEM_BL}+{_PEM_B64}{{1,15}}{_PEM_BL}*(?={_PEM_GAP}Private-MAC:)"
    rf"|{_PEM_BL}*{_PEM_EOL}|(?:{_PEM_BL}+{_PEM_B64}{{1,15}})?(?={_PEM_BL}+Private-MAC:))"
)
_PPK = (
    rf"Private-Lines:{_PEM_BL}*\d{{1,3}}{_PEM_BL}*"
    rf"(?:{_PEM_GAP}(?:{_PEM_LINE}|{_PPK_SHORT})|{_PPK_FLAT}|{_PEM_STRONG})"
    rf"(?:{_PEM_GAP}(?:{_PEM_B64}{{16,}}{_PEM_BL}*{_PEM_EOL}|{_PPK_SHORT}))*"
)

DEFAULT_PATTERNS: Dict[str, str] = {
    "anthropic": r"sk-ant-[A-Za-z0-9_-]{30,}",
    # A bare legacy key: 40+ letters and digits, then the rest of its token whatever follows, so a
    # key holding "_" or "-" past that point is never redacted only up to it.
    "openai": r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{40,}[A-Za-z0-9_-]*",
    # A LiteLLM key (2026-11-14: a virtual key was printed into a transcript): "sk-" and
    # token_urlsafe(16), 22 characters, too short for the openai shape; a master key is any
    # "sk-" string, caught here only in this shape: an "sk-" run of 20-1000 that starts a token
    # (or follows a raw JSONL escape), ends one, and holds two of upper case, lower case and
    # digits, so a lower-case kebab name ("sk-learn-…") and a word holding "sk-" ("task-…") are
    # left, and so is a key of letters in one case. The two OpenSSH security-key types
    # ("sk-ecdsa-sha2-nistp256@openssh.com", "sk-ssh-ed25519@openssh.com") are names, not
    # keys. Kinds above win at a tie.
    # Each kind is looked for with its complement class, so each scan has one way to match.
    # A literal "%" is a boundary for the sk- and e[wy] heads here: "%s", "%ew" and "%ey" are never a
    # "%XX" escape, so no key starts inside one. Kinds whose head can be a hex digit (canvas, token, hex)
    # keep "%" in their left exclusion class, so an escape's digits are never taken as a key's first character.
    # A DigitalOcean GenAI / model-access key: "sk-do-" and a token. Its own kind, ahead of litellm, so
    # it is named for what it is and a body of letters in one case (which litellm leaves) is caught too.
    "digitalocean": r"(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))sk-do-[A-Za-z0-9_-]{20,1000}(?![A-Za-z0-9_-])",
    # A Canvas LMS access token: a numeric id (shard or global id: 1 to 20 decimal digits, enough for a
    # 64-bit id; the range itself is not checked), "~", exactly 64 alphanumerics, in any mix of letters
    # and digits (2026-12-11: one was pasted into a session). It also starts after a JSON escape (\n,
    # \r, \t) or any URL escape (%0A, %20, %3D, %22, and also an encoded letter such as %41: taken as a
    # boundary on purpose, over-redaction is the safe side), never inside one, so an encoded query or
    # quoted value is taken. Accepted false positive: an id-~-64-hex shape in a path (a checksum) looks
    # the same and is taken. The same text is the claude-config guard's VENDOR["canvas"] (a drift test).
    "canvas": r"(?:(?<![A-Za-z0-9~%])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))[0-9]{1,20}~[A-Za-z0-9]{64}(?![A-Za-z0-9])",
    "litellm": r"(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))sk-"
    r"(?!(?:ecdsa-sha2-nistp256|ssh-ed25519)(?:-cert-v01)?@openssh\.com(?![A-Za-z0-9_.-]))"
    r"(?:(?=[a-z0-9_-]{0,1000}[A-Z])(?=[A-Z0-9_-]{0,1000}[a-z])"
    r"|(?=[a-z0-9_-]{0,1000}[A-Z])(?=[A-Za-z_-]{0,1000}[0-9])"
    r"|(?=[A-Z0-9_-]{0,1000}[a-z])(?=[A-Za-z_-]{0,1000}[0-9]))"
    r"[A-Za-z0-9_-]{20,1000}(?![A-Za-z0-9_-])",
    "github": r"(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}",
    # A "pat_" personal access token with a base64 or base64url body (2026-12-12: one, about 90
    # characters, was pasted into plan-chat and printed into a lead's transcript). The body may hold
    # "+", "/" and "=", which end every other run here, so it is its own kind. It starts a token, or
    # follows a raw JSONL escape or a URL escape, as the sk- kinds do.
    # The body is unbounded: it is taken whole however long it is. An upper and a lower case letter
    # must appear in its first 200 units, so a snake_case name ("pat_token_validation_check") is
    # left. That window is bounded on purpose: unbounded, the two lookaheads rescanned the rest of
    # the run from every "pat_" start, quadratic on "pat_/pat_/…" (xreview r2 of #690).
    # The body's units are the encoded kind's (_ENC_UNIT), so a JSON "\/" or a URL "%2F" does not end it.
    "pat": r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))pat_"
    r"(?=(?:[A-Za-z0-9+/=_-]|\\/|%2[BbFf]|%3[Dd]){0,200}?[A-Z])"
    r"(?=(?:[A-Za-z0-9+/=_-]|\\/|%2[BbFf]|%3[Dd]){0,200}?[a-z])"
    r"(?:[A-Za-z0-9+/=_-]|\\/|%2[BbFf]|%3[Dd]){20,}",
    # Bot, user, app-level, refresh and rotated tokens: xoxb-, xoxp-, xapp-, xoxe-, xoxe.xoxp-.
    "slack": r"(?:xox[abposre](?:\.xox[abposre])?|xapp)-[0-9]+-[A-Za-z0-9-]{20,}",
    "aws": r"(?:AKIA|ASIA)[0-9A-Z]{16}",
    # An API key, and an OAuth client secret (2026-11-07: one read off the GCP console was mined).
    # The secret's tail is 28 characters today; a 29-character one was leaked too, so any 24+.
    "google": r"AIza[0-9A-Za-z_-]{35}|GOCSPX-[0-9A-Za-z_-]{24,}",
    # No word boundary: a raw JSONL line holds a literal "\n" escape right before the token.
    "notion": r"ntn_[A-Za-z0-9]{40,}|secret_[A-Za-z0-9]{43}(?![A-Za-z0-9])",
    # A signed JWT (2026-11-09: Home Assistant long-lived tokens, printed bare, were mined). The
    # header is compact JSON from a library, so it starts "eyJ"; the payload is any base64url JSON
    # object, so it starts "e" ("eyJ", "e30" for {}, "ewo" for pretty JSON). Each part is bounded,
    # so a long run of "eyJ-eyJ-…" with no dot is scanned in linear time.
    "jwt": r"eyJ[A-Za-z0-9_-]{8,400}\.e[A-Za-z0-9_-]{2,16000}\.[A-Za-z0-9_-]{16,1000}",
    # A long base64 JSON object: ``bw encode`` output passed to ``bw edit`` carries the whole vault
    # item, password and all (2026-11-07). Compact JSON encodes to "eyJ", pretty JSON to "ewo",
    # "ew0" or "eyA". It must start a run (or follow a raw JSONL escape), so a long path holding
    # "…news/…" is not taken from its middle. A short one ("eyJ" + a cursor) is left alone.
    "blob": r"(?:(?<![A-Za-z0-9+])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))e[wy][A-Za-z0-9+/]{98,}={0,2}",
    # A TOTP or HOTP provisioning URI: its secret= is the second factor's seed.
    "otpauth": r"otpauth://[A-Za-z]{4}/[^\s\"'\\<>]+",
    # A bcrypt password hash. 2026-11-24: Caddy basic_auth lines and an app's admin user row reached 14
    # drawers; a hash of a person's password can be attacked offline, and no other rule took it. Every
    # variant ($2$, $2a$, $2b$, $2x$, $2y$), an ASCII cost of 04-31, then 53 characters of salt and digest.
    # A separator may be spelled "$", "%24" (URL) or "$" (JSON), and a "/" in the body "\/" (JSON) or
    # "%2F" (URL). The
    # end only refuses a following letter or digit, so a hash closing a sentence ("…W.") is still taken;
    # over-redacting a bcrypt-shaped non-hash is the accepted error.
    "bcrypt": r"(?:\$|%24|\\u0024)2[abxy]?(?:\$|%24|\\u0024)(?:0[4-9]|[12][0-9]|3[01])(?:\$|%24|\\u0024)"
    r"(?:[./A-Za-z0-9]|\\/|%2[Ff]){53}(?![A-Za-z0-9])",
    # A PEM private key (OpenSSH, RSA, EC, DSA, PKCS#8, encrypted or not): see _PEM.
    "pem": _PEM,
    # A PuTTY (.ppk) key's private lines: see _PPK.
    "ppk": _PPK,
}

# #619 prefix-free shapes. They run as their OWN pass after the assignment rule, so a value beside a
# secret-ish name keeps "[redacted assignment]" and only a bare one reaches these kinds; and a value
# with fewer than 8 distinct characters that reads as a mask or filler ("Ab1Ab1Ab1...", a repeated
# filler; see _shape_kept_for_few_distinct) is left, since a random 20+ token or a 32-hex key has far more.
SHAPE_PATTERNS: Dict[str, str] = {
    # #619 (2026-11-15: a judge's free-text "why" quoted a bare 32-character key; no vendor prefix).
    # A token of 20+ from [A-Za-z0-9_-] holding upper case AND lower case AND a digit. It must be a
    # whole run: not started right after a backslash (so in raw JSONL "\n<token>" the "n" of the
    # escape is never taken; the second branch starts the match after the escape instead).
    "token": r"(?:(?<![A-Za-z0-9_\\%-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
    r"(?![0-9a-fA-F]{40}(?![A-Za-z0-9_-]))"  # a git sha in any case is never a token
    r"(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[0-9])"
    r"[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])",
    # A hex run of 32+ (64-hex master keys, 32-hex API keys), EXCEPT exactly 40: a git commit sha,
    # one of the palace's most-searched strings. Cost, accepted by the lead 2026-11-15: a 40-hex
    # secret (a legacy GitHub OAuth token) passes, and sha256 digests in logs are redacted.
    "hex": r"(?:(?<![A-Za-z0-9_\\%-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))(?![0-9a-fA-F]{40}(?![A-Za-z0-9_-]))"
    r"(?=[0-9]*[a-fA-F])"  # at least one letter: an all-digit run is a number, not hex (32 random hex
    # digits hold no letter about 3 times in ten million)
    r"[0-9a-fA-F]{32,}(?![A-Za-z0-9_-])",
    # A quoted string of 17+ with no spaces, ONLY from the secret alphabet [A-Za-z0-9+/=_-], holding
    # upper+lower+digit, or two of them plus "+" or "=" (base64), and not starting "/". So quoted
    # paths, URLs, dotted names, timestamps ("2026-11-15T13:21:02Z") and snake_case names stay:
    # they hold a character outside the alphabet or a single class. Cost: a quoted secret that
    # holds "." or ":" passes here (the assignment rule may still take it).
    "quoted": r"(?<=[\"'`])(?!/)(?![0-9a-fA-F]{40}[\"'`])"
    r"(?:(?=[A-Za-z0-9+/=_-]*[A-Z])(?=[A-Za-z0-9+/=_-]*[a-z])(?=[A-Za-z0-9+/=_-]*[0-9])"
    r"|(?=[A-Za-z0-9+/=_-]*[+=])"
    r"(?:(?=[A-Za-z0-9+/=_-]*[A-Z])(?=[A-Za-z0-9+/=_-]*[a-z])"
    r"|(?=[A-Za-z0-9+/=_-]*[A-Z])(?=[A-Za-z0-9+/=_-]*[0-9])"
    r"|(?=[A-Za-z0-9+/=_-]*[a-z])(?=[A-Za-z0-9+/=_-]*[0-9])))"
    r"[A-Za-z0-9+/=_-]{17,}(?=[\"'`])",
}
_SHAPE_MIN_DISTINCT = 8
# Under _SHAPE_MIN_DISTINCT, a shape run is still taken when it holds _SHAPE_LOW_DISTINCT or more distinct
# characters and no one character makes half of it ("AAAAQAAAB..." base64 of zero bytes). That takes #619's own
# sample, a key a person typed as a head and a repeated unit (Flow 5d700cc1). A repeated unit alone is not read
# as a mask: a WPA/WPA2 raw PSK is any 64 hex characters, and one unit repeated ("dead" "beef" x 8) is a key a
# person may choose (review round 1); a unit of 4 or fewer characters has 4 or fewer distinct ones, which the
# floor below keeps, except at exactly 64 hex characters (_HEX64, next).
# Measured 2026-12-23 over five repos' source (2287 distinct token-shape runs, 1728 quoted): 10 have fewer than 8
# distinct characters; 9 stay kept (base64 font data dominated by one letter, and one run of 3 distinct) and 1, a
# mask repeated from its start, is now taken: the cost of taking a repeated key.
_SHAPE_LOW_DISTINCT = 5
# 64 hex characters are a WPA/WPA2 raw PSK's exact form, so neither the floor nor the half rule keeps one: only a
# run of 1 or 2 distinct characters is a fill there ("f" x 64, "ab" x 32). Cost: a zero-heavy 64-hex value (a
# padded address, a hash with a long run of zeros) is redacted (Oracle r2 on #784).
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")


def _reads_as_filler(s: str) -> bool:
    if _HEX64.fullmatch(s):
        return len(set(s)) <= 2
    if len(set(s)) < _SHAPE_LOW_DISTINCT:
        return True
    # one character makes half the run: a filler or zero-heavy base64
    return max(s.count(c) for c in set(s)) * 2 >= len(s)


# A short vendor-style prefix ("sk-", "ghp_"): the body after it is judged alone, so "sk-" + a mask stays, and a
# prefix of the body's commonest letter cannot make a key-shaped body read as filler (review on #784).
_SHAPE_PREFIXED_BODY = re.compile(r"[A-Za-z]{1,8}[-_]+")


def _shape_kept_for_few_distinct(s: str) -> bool:
    """True when a shape run is left for having too few distinct characters to be a key."""
    if len(set(s)) >= _SHAPE_MIN_DISTINCT:
        return False
    m = _SHAPE_PREFIXED_BODY.match(s)
    if m is not None and m.end() < len(s):
        return _reads_as_filler(s[m.end() :])
    return _reads_as_filler(s)


# Kinds whose value may be short or guessable: an unkeyed hash of one would let any reader test
# guesses, so the placeholder carries none.
_UNHASHED = {"custom": "[redacted custom]", "code": "[redacted code]"}


class SecretPatternsUnavailable(RuntimeError):
    """The configured secret patterns could not be read or compiled. Writing without them could
    store a credential they would have caught, so the write stops instead."""


# A placeholder this module wrote. Every pass matches it first and keeps it as it is, so a later
# pass never rewrites an earlier one's work, and redaction is idempotent even when a configured
# pattern would match its hex.
_PLACEHOLDER = r"\[redacted (?:[a-z]+ sha256:[0-9a-f]{8}|custom|code|assignment|vault [a-z0-9-]+)\]"

Pass = Tuple[re.Pattern, List[str]]

# "\1".."\99" not itself escaped, or a numbered conditional "(?(1)…)" in any spelling an older
# Python accepts ("(?(+1)", "(?( 1)", a non-ASCII digit; ``\d`` is Unicode here).
# "(?i)", "(?ms)" and the like: a flag group closed with ")" rather than scoped with ":".
_GLOBAL_INLINE_FLAG = re.compile(r"(?<!\\)(?:\\\\)*\(\?[aiLmsux]+\)")

_NUMBERED_GROUP_REF = re.compile(r"(?<!\\)(?:\\\\)*\\[1-9]|\(\?\(\s*[+-]?\d")


def _pass(pairs: List[Tuple[str, str]]) -> Pass:
    body = "|".join(f"(?P<_mpr{i}>{pattern})" for i, (_kind, pattern) in enumerate(pairs))
    try:
        return re.compile(f"(?P<_mprkeep>{_PLACEHOLDER})|{body}"), [k for k, _p in pairs]
    except re.error as exc:
        # A pattern with a global inline flag ("(?i)…") compiles alone but not inside a group;
        # scope it instead ("(?i:…)"). Group names starting "_mpr" are reserved.
        raise SecretPatternsUnavailable(f"secret pattern does not combine: {exc}") from exc


def _compile(extra: Tuple[str, ...]) -> List[Pass]:
    """The passes, in order: every built-in shape in one, then one per configured pattern.
    Built-ins go first so a configured pattern that overlaps a provider token cannot take only
    part of it; one pass per configured pattern keeps their group names apart."""
    for pattern in list(DEFAULT_PATTERNS.values()) + list(extra):
        try:
            re.compile(pattern)
        except re.error as exc:
            raise SecretPatternsUnavailable(f"invalid secret pattern {pattern!r}: {exc}") from exc
        if _GLOBAL_INLINE_FLAG.search(pattern):
            # Python 3.10 only warns about one inside a group; 3.11+ refuses it. Refuse it on all.
            raise SecretPatternsUnavailable(
                f"secret pattern {pattern!r} uses a global inline flag; scope it as (?i:...)"
            )
        if _NUMBERED_GROUP_REF.search(pattern):
            # Wrapped in a group, "\2" would point at another group and quietly stop matching.
            raise SecretPatternsUnavailable(
                f"secret pattern {pattern!r} uses a numbered group reference; name the group"
            )
    return [_pass(list(DEFAULT_PATTERNS.items()))] + [_pass([("custom", p)]) for p in extra]


_SHAPE_PASS: Optional[Pass] = None


def _shape_pass() -> Pass:
    global _SHAPE_PASS
    if _SHAPE_PASS is None:
        _SHAPE_PASS = _pass(list(SHAPE_PATTERNS.items()))
    return _SHAPE_PASS


# Every #619 shape needs a run of 17+ characters of the secret alphabet (quoted 17+, token 20+, hex 32+):
# one single-class scan decides whether the combined pass can match at all. Text with no such run (most
# prose, and adversarial runs of short keys) skips it (test_adversarial_runs_of_keys_scan_in_linear_time).
# A JSON "\/" or URL "%2F"/"%2B"/"%3D" counts as one character of the run, so an escaped key is not
# skipped here because its escapes break the run into pieces shorter than 17.
_SHAPE_HINT = re.compile(r"(?:[A-Za-z0-9_+/=-]|\\/|%2[BbFf]|%3[Dd]){17}")


# A base64 secret with no vendor prefix (2026-12-12). The token kind's alphabet stops at "+" and "/",
# so a bare base64 key was cut into pieces there and every piece under 20 characters was stored as it
# was: 637 of 1600 probes leaked a run of 8+, the longest 72. This kind takes the WHOLE run of the
# base64 alphabet (both variants: "+/" and "-_", "=" padding), 20 characters or more, holding at least
# one "+", "/" or "=". A run without any of them is the token kind's, which already takes it whole.
# A "/" may be spelled "\/" (JSON) and "+", "/", "=" as "%2B", "%2F", "%3D" (URL): they are part of
# the run, so an escaped key is not cut into pieces either. It starts a run (or follows a raw JSONL or
# URL escape), so it is never taken from the middle of one. Unbounded, and still linear: a run can
# start only where the previous character is outside the alphabet, and no unit is ambiguous.
_ENC_UNIT = r"(?:[A-Za-z0-9_+/=-]|\\/|%2[BbFf]|%3[Dd])"
_ENCODED = re.compile(
    r"(?:(?<![A-Za-z0-9_+/=\\%-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
    r"(?=[A-Za-z0-9_-]*(?:[+/=]|\\/|%2[BbFf]|%3[Dd]))"
    rf"{_ENC_UNIT}{{20,}}(?!{_ENC_UNIT})"
)
_ENC_ESCAPES = (
    ("\\/", "/"),
    ("%2B", "+"),
    ("%2b", "+"),
    ("%2F", "/"),
    ("%2f", "/"),
    ("%3D", "="),
    ("%3d", "="),
)


def _looks_encoded(s: str) -> bool:
    """Whether a proposed run is a key rather than a path, a URL or a date.

    A run holding "+", or ending in "=" padding, and both cases is taken: paths, URLs and dates do not
    hold them in a 20+ run of this alphabet with mixed case. An "=" inside the run is an assignment
    ("SECRET_FILE=/run/…", "key=REDACTED-…", "line%3D<token>"), not padding, so it is no marker: such a
    run is judged by its "/" alone, or left to the other kinds. A run whose only marker is "/" has the
    shape of a path, so it
    must also be at least 15% upper case and 15% lower case, and the class (upper, lower, digit) must
    change between adjacent characters at least once per 4 characters. Random base64 averages 41% /
    41% upper / lower and about two class changes per 3 characters; a path ("-home-jp-Projects-x/
    2ca17ab7-9efe-…", "src/main/java/…/PlayerScreen2") has almost no upper case, and slash-joined words
    ("Claude/OpenAI/Gemini") change class at word starts only. The price is measured in the tests.
    """
    for esc, ch in _ENC_ESCAPES:
        s = s.replace(esc, ch)
    n = len(s)
    upper = sum(1 for c in s if "A" <= c <= "Z")
    lower = sum(1 for c in s if "a" <= c <= "z")
    if not upper or not lower:
        return False
    if "+" in s or s.endswith("="):
        return True
    if "/" not in s:
        return False
    if _is_slash_names(s):
        return False
    if upper * 100 < 15 * n or lower * 100 < 15 * n:
        return False
    return _class_changes(s) * 4 >= n


def _char_class(c: str) -> int:
    if "A" <= c <= "Z":
        return 1
    if "a" <= c <= "z":
        return 2
    if "0" <= c <= "9":
        return 3
    return 0


def _class_changes(s: str) -> int:
    """Adjacent pairs of letters or digits whose class differs (a separator pair counts as neither)."""
    return sum(1 for a, b in zip(s, s[1:]) if 0 != _char_class(a) != _char_class(b) != 0)


_ENC_EQ = re.compile(r"=|%3[Dd]")


def _assignment_end(s: str) -> int:
    """End of the first "=" (or "%3D") before any trailing padding, or -1: the end of a name.

    The padding is stripped once, then one forward search: a lookahead per "=" rescanned the padding
    from every one of them, quadratic on a long run of "=" (xreview r2 of #690)."""
    end = len(s)
    while end:
        if s[end - 1] == "=":
            end -= 1
        elif end >= 3 and s[end - 3 : end] in ("%3D", "%3d"):
            end -= 3
        else:
            break
    m = _ENC_EQ.search(s, 0, end)
    return m.end() if m else -1


def _is_slash_names(s: str) -> bool:
    """Slash-joined names ("CronCreate/CronDelete/CronList", row d703f066): every piece a word or camelCase
    name. Not encoded, unless a credential word comes right before it (see :func:`_redact_encoded`)."""
    pieces = s.split("/")
    return len(pieces) >= 2 and all(len(p) >= 3 and _NAME_PART.fullmatch(p) for p in pieces)


def _is_encoded(s: str) -> bool:
    return len(s) >= 20 and len(set(s)) >= _SHAPE_MIN_DISTINCT and _looks_encoded(s)


def _shape_spans(
    s: str,
    skip_hex: bool,
    text: Optional[str] = None,
    at: int = 0,
    keep_files: bool = True,
    names: "Optional[_FileNames]" = None,
) -> List[Tuple[int, int]]:
    """The spans of ``s`` the combined shape pass (token, hex, quoted) replaces when run on ``s`` alone.

    An approximation of what that pass does in the surrounding text, not a simulation of it: without its
    context a quoted run loses the quotes the quoted kind needs. It decides only whether a run is cut,
    so a run it calls cut is taken as "encoded" even where in context the quoted kind would have taken
    it whole: the label can differ, the bytes taken never fall short.

    Whether a run is a file name depends on what stands around it, so that question is asked of ``text``,
    which holds ``s`` at ``at`` (``s`` alone when it is not given): an extension after ``s`` counts, and
    so does a credential word in the clause. Without ``keep_files`` no run is one."""
    if text is None:
        text, at = s, 0
    if names is None:
        names = _FileNames(text)
    combined, kinds = _shape_pass()
    spans = []
    for m in combined.finditer(s):
        # the same few-distinct rule as the shape pass, so a run that pass takes is seen here too (#784)
        if m.group("_mprkeep") is not None or _shape_kept_for_few_distinct(m.group(0)):
            continue
        kind = next(k for i, k in enumerate(kinds) if m.group(f"_mpr{i}") is not None)
        if (
            kind == "token"
            and keep_files
            and _kept_as_file_name(text, at + m.start(), at + m.end(), names)
        ):
            continue
        if not (skip_hex and kind == "hex"):
            spans.append(m.span())
    return spans


# One part of an identifier between "_", "." or "-": a word ("token", "sha256"), UPPER ("SESSION",
# "ID2") or camelCase whose every capital starts a hump of 2+ lower case ("s3Bucket", "oauth2Token");
# digits only at the end of a word. Each piece starts on a class the one before cannot take, so a
# failing match cannot backtrack. Measured on random alphanumerics, with _is_name's mix test: 1.5% of
# 8-character heads pass as a name, 0.06% of 12, 0.015% of 17.
_NAME_PART = re.compile(r"[A-Za-z][a-z]*[0-9]*(?:[A-Z][a-z]{2,}[0-9]*)*|[A-Z]+[0-9]*")
_NAME_SEP = re.compile(r"[_.-]")


def _is_name(s: str) -> bool:
    """An assignment's left side ("token", "SECRET_FILE", "apiKey", "x-goog-auth"), as opposed to
    random text that merely precedes an "=" ("88osxydhKY", "CAHk2abc"): an identifier starts with a
    letter and has no "+" or "/", and it is not mixed at the rate random base64 is (both cases 15%+,
    a class change per 4 characters). When in doubt the whole run is taken: a name lost to a
    placeholder costs readability, a value byte kept in clear is a leak."""
    if not s[:1].isalpha():
        return False
    if not all(not p or _NAME_PART.fullmatch(p) for p in _NAME_SEP.split(s)):
        return False
    n = len(s)
    upper = sum(1 for c in s if "A" <= c <= "Z")
    lower = sum(1 for c in s if "a" <= c <= "z")
    return not (upper * 100 >= 15 * n and lower * 100 >= 15 * n and _class_changes(s) * 4 >= n)


def _name_of(s: str, eq: int) -> str:
    """The left side of an assignment that ends at ``eq`` (just past its "=" or "%3D")."""
    return s[: eq - (3 if s[eq - 3 : eq] in ("%3D", "%3d") else 1)]


def _keeps_name(s: str, eq: int) -> bool:
    """Whether the left side ``s[:eq]`` of an assignment may stay in clear when its value is taken.

    Only a name's shape stays, and only when what stays ("name=", "name%3D"), met alone on the next
    redact(), is not itself taken as padded base64: a name like "abcdefghijklmnopqRst" goes with its
    value, so redaction is idempotent (xreview r1 of #691). Judged from the text alone, never from
    what follows it: a literal "[redacted " typed after a run must not keep it (xreview r2)."""
    return _is_name(_name_of(s, eq)) and not _is_encoded(s[:eq])


def _redact_encoded(text: str, skip_hex: bool = False, names: "Optional[_FileNames]" = None) -> str:
    if names is None:
        names = _FileNames(text)

    def replace(m: re.Match) -> str:
        s = m.group(0)
        cued = _credential_cue_before(text, m.start())
        # a slash-joined value right after a credential word is a value, names or not
        if cued and _is_slash_names(s):
            return _placeholder("encoded", s)
        # "name=value" ("code=<key>" in a URL query, "token=<key>"): a lower-case name dilutes the
        # run's mix, so the value is judged alone first, and only it is replaced; the name stays when
        # it has a name's shape, else it is value bytes too and the whole run goes (xreview r1 of #691).
        eq = _assignment_end(s)
        if eq > 0 and _is_encoded(s[eq:]):
            if _keeps_name(s, eq):
                return s[:eq] + _placeholder("encoded", s[eq:])
            return _placeholder("encoded", s)
        if _is_encoded(s):
            return _placeholder("encoded", s)
        # A run with an inner "=" that the later pass would cut a piece from (2026-12-13): it took
        # only the tail after the last "=", so "<17 random>=<5>=<27 random>" kept 24 characters of
        # the value in clear, and that kept head, ending in "=", read as padded base64 on the next
        # redact() (not idempotent; CHECK palace-secret-drawers failed on it). Take the whole value
        # span: after the name when the left side is a name, else the whole run. A value the later
        # pass takes whole ("line%3D<hex>") is left to it, so its kind stays.
        if eq > 0:
            # A file name is kept only as the one value of a name or an option. After anything else, or with a second
            # "=", it goes with the rest of the run: what stands before it is no name, so it may be a value.
            named = _is_name(_name_of(s, eq).lstrip("-")) and _ENC_EQ.search(s, eq) is None
            spans = _shape_spans(
                s, skip_hex, text, m.start(), keep_files=named and not cued, names=names
            )
            if spans:
                start = eq if _keeps_name(s, eq) else 0
                if spans != [(start, len(s))]:
                    return s[:start] + _placeholder("encoded", s[start:])
        return s

    return _ENCODED.sub(replace, text)


# A bare key with no digit and no "+", "/" or "=" (follow-up to #690): the token kind
# needs a digit and the encoded kind a marker, so such a key stayed in clear: (54/64)^n of random
# base64 keys, 3.4% at 20 characters, 0.4% at 32. This kind takes a whole run of 20+ letters, "_"
# and "-" (no digit, no marker; ended like the encoded kind's run, and started like it or right
# after "="), holding both cases, 8+ distinct characters, and "breaks" of identifier case at least 3
# times and at least once per 12 characters: an upper-case run of 2+ letters ("HTTPRequest" has
# one), or one lower-case letter between two capitals ("IdFrom" has one). Random letters break that
# way about once per 4 characters; a long PascalCase name with a few acronyms or one-letter words
# ("TestSSHReusesAMasterOnlyFromAnAnchoredPrivateDir": 3 in 47) does not. Measured (2026-12-13, the
# a249396b harness, scripts/measure_letters_kind.py: 3000 random digitless keys per length against
# 12,014 distinct such runs from five repos' source): it misses 14% of 20-character keys, 6% of 24,
# 0.8% of 32, 0.4% of 43 and 0.2% of 48, and takes 0.57% of the source runs (69: most base64 data
# such as font and protobuf blobs, the rest acronym-dense names such as "CILinearToSRGBToneCurve"
# and C API names such as "Py_BEGIN_ALLOW_THREADS").
_LETTERS = re.compile(
    # it may start after "=" (a value: "key=<run>", "?code=<run>&"), as the token kind's run may
    r"(?:(?<![A-Za-z0-9_+/\\%-])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
    r"(?=[A-Za-z_-]*[A-Z])(?=[A-Za-z_-]*[a-z])"
    r"[A-Za-z_-]{20,}(?![A-Za-z0-9_+/=\\%-])"
)
_LETTERS_MIN_BREAKS = 3
_LETTERS_PER_BREAK = 12


def _case_breaks(s: str) -> int:
    """Upper-case runs of 2+ letters, plus single lower-case letters between two capitals."""
    runs = [(c, len(list(g))) for c, g in itertools.groupby(s, key=_char_class)]
    n = 0
    for i, (c, k) in enumerate(runs):
        if c == 1 and k >= 2:
            n += 1
        elif (
            c == 2
            and k == 1
            and 0 < i < len(runs) - 1
            and runs[i - 1][0] == 1
            and runs[i + 1][0] == 1
        ):
            n += 1
    return n


def _redact_letters(text: str) -> str:
    def replace(m: re.Match) -> str:
        s = m.group(0)
        b = _case_breaks(s)
        if (
            len(set(s)) < _SHAPE_MIN_DISTINCT
            or b < _LETTERS_MIN_BREAKS
            or b * _LETTERS_PER_BREAK < len(s)
        ):
            return s
        return _placeholder("token", s)

    return _LETTERS.sub(replace, text)


# A hex run under a key that declares a digest ("scripts_sha256": "<64 hex>", sha256=<hex>, "md5": ...) is that digest,
# no key (row d703f066, 2026-12-30: a refile sample took a voice pipeline's scripts_sha256). A key that also names a
# secret ("password_sha256", "api_key_digest") does not keep it. A JSON quote may be escaped in a raw JSONL line.
_DIGEST_KEY_BEFORE = re.compile(
    r"(?<![A-Za-z0-9])(?P<key>(?:[A-Za-z0-9]+(?:[_.-]+|[ \t]+))*"
    r"(?i:sha(?:1|224|256|384|512)?|md5|digest|checksum))"
    r"(?:\\?[\"'])?[ \t]*[:=][ \t]*(?:\\?[\"'])?\Z"
)
# a key part naming a secret: a password, token or key word anywhere in the part, or a guessable value whose digest
# is brute-forced in seconds (a PIN, an account, card or routing number, an SSN, a one-time code) as a whole part
# or a whole camelCase piece of one, or a part that is a PIN name (_PIN_NAME: "pincode", "PINcode"), so
# "spinner_sha256", "spinnerPinned_md5" and "pinball_sha256" keep their hex and "vm_pin_md5", "voicemailPin_md5" and
# "pincode_md5" do not
_DIGEST_KEY_SECRET = re.compile(r"(?i:pass|pwd|secret|token|key|cred|auth)")
# the pieces of a key part split at camelCase: "voicemailPin" -> "voicemail", "Pin"; "CVVCode" -> "CVV", "Code"
# the words of a digest key: any run of "_", ".", "-" or blanks between them ("pin__sha256", "password sha256")
_KEY_WORD_SEP = re.compile(r"[_.\- \t]+")
_CAMEL_PIECE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_DIGEST_KEY_GUESSABLE = frozenset(
    ("pin", "acct", "account", "ssn", "card", "cvv", "cvc", "routing", "otp", "totp")
)


def _digest_key_before(text: str, start: int) -> bool:
    m = _DIGEST_KEY_BEFORE.search(text, max(0, start - 80), start)
    if m is None or _DIGEST_KEY_SECRET.search(m.group("key")):
        return False
    parts = _KEY_WORD_SEP.split(m.group("key"))
    if any(_PIN_NAME.search(part) for part in parts):
        return False
    return not any(
        piece.lower() in _DIGEST_KEY_GUESSABLE
        for part in parts
        for piece in _CAMEL_PIECE.findall(part)
    )


_CAMEL_PART = re.compile(r"[a-z][A-Z]")
# a credential word before a run: "password Crane-...", "login saved: ...", "password is now ...", "api key ...",
# 'secret "...'; up to two words between, then at most one ":" or "=" and an opening quote
_CREDENTIAL_CUE_BEFORE = re.compile(
    r"(?<![A-Za-z])(?i:password|passwd|passphrase|passcode|pass|pwd|pw|login|secret|token|api[ \t_-]?key|key"
    r"|credentials?|auth)(?:[ \t]+[A-Za-z]+){0,2}[ \t]*[:=]?[ \t]*[\"']?\Z"
)


def _is_file_name(s: str) -> bool:
    """A token-kind run that is a name joined by "_" or "-" ("LeaseRenewal2026_SignedCopy-v3", the stem of
    "LeaseRenewal2026_SignedCopy-v3.pdf"): two or more parts, each a word, UPPER or camelCase with digits only at a
    word's end, at least one of them camelCase, and not mixed at the rate random text is (row d703f066, 2026-12-30). A
    random token's parts break the word shape ("Ab3x"), so it is still taken, and so is a generated passphrase:
    plain words joined by "-" or "_" ("Crane-Sudden-Velvet7-Orbit") have no camelCase part. Such a name is kept only
    in a file or path context (:func:`_file_context`) with no credential word in its clause: on its own in prose
    ("CompanionApp2026_Release is out") it is taken, the cost of not keeping a credential written the same way."""
    parts = _NAME_SEP.split(s)
    return (
        len(parts) >= 2
        and all(len(p) >= 2 for p in parts)
        and any(_CAMEL_PART.search(p) for p in parts)
        and _is_name(s)
    )


# An extension after the run: dotted pieces ending in a letter-led one (".pdf", ".1.16_V20_zipaligned.apk"). A counter
# (".02") or a version (".v2", ".v1.2") glued to a value is not one; before an extension (".v2.pdf") it may stand.
_FILE_EXT = r"\.(?![vV][0-9]+(?![A-Za-z0-9_-]))[A-Za-z][A-Za-z0-9]{0,7}"
_FILE_EXT_AFTER = re.compile(rf"(?:\.[A-Za-z0-9_-]{{1,64}}){{0,8}}?{_FILE_EXT}(?![A-Za-z0-9_-])")
_FILE_EXT_END = re.compile(rf"{_FILE_EXT}\Z")
# A key whose value names a file, a path or a line ("line=...", "out=...", "path=..."). Any other key ("code=...") says
# nothing: its value needs an extension or a slash of its own.
_FILE_KEY_BEFORE = re.compile(
    r"(?<![A-Za-z0-9_])(?i:path|file|filename|fname|name|doc|document|line|out|output|in|input|src|dst|dest|dir|log)=\Z"
)
# A credential word in the same clause as a run (up to 120 characters before or 60 after it, with no newline, ";"
# or "|" between): such a run is never kept as a file name, wherever the word stands. The cue words, plus the wifi
# ones. A file name in such a clause is taken: over-redaction, the safer failure.
_CLAUSE_CREDENTIAL_WORD = (
    r"(?<![A-Za-z])(?i:password|passwd|passphrase|passcode|pass|pwd|pw|login|secret|token|api[ \t_-]?key|key"
    r"|credentials?|auth|wi-?fi|psk|ssid)s?(?![A-Za-z])"
)
_CLAUSE_CREDENTIAL_BEFORE = re.compile(_CLAUSE_CREDENTIAL_WORD + r"[^\n;|]*\Z")
_CLAUSE_CREDENTIAL_AFTER = re.compile(r"[^\n;|]*?" + _CLAUSE_CREDENTIAL_WORD)


def _file_context(text: str, start: int, end: int) -> bool:
    """A run is part of a file name or a path: it ends in an extension ("...-v3.pdf"), an extension follows it, a
    "/" or "\\" stands right before or right after it, or it is the value of a key that names a file or a line
    ("line=..."). Outside such a context a joined run goes through the shape rules like any other token
    ("SunsetBeach2024_Guest" in prose is taken)."""
    if _FILE_EXT_END.search(text, start, end) or _FILE_EXT_AFTER.match(text, end):
        return True
    if _FILE_KEY_BEFORE.search(text, max(0, start - 12), start):
        return True
    return (start > 0 and text[start - 1] in "/\\") or (end < len(text) and text[end] in "/\\")


def _credential_in_clause(text: str, start: int, end: int) -> bool:
    return (
        _CLAUSE_CREDENTIAL_BEFORE.search(text, max(0, start - 120), start) is not None
        or _CLAUSE_CREDENTIAL_AFTER.match(text, end, min(len(text), end + 60)) is not None
    )


# A key and its "=". Either may be percent-encoded, more than once, and the key may hold a JSON escape; it is judged
# decoded. The words that make a key a secret's count anywhere in it ("PGPASSWORD", "clientsecret"); the short ones only
# where no letter follows ("dbpw", "x_sig", not "design" or "hotpath"). An unlucky key ("keyboard=") costs a file name,
# the safer failure.
_KEY_AND_EQ = re.compile(
    r"(?P<key>(?:(?!%(?:25)*3[Dd])[A-Za-z0-9_.%-]|(?<!\\)\\+(?:u00|x)[0-9A-Fa-f]{2})+)"
    r"(?P<eq>=|%(?:25)*3[Dd])?"
)
_KEY_ESCAPE = re.compile(r"%(?:25)*([0-9A-Fa-f]{2})|(?<!\\)\\+(?:u00|x)([0-9A-Fa-f]{2})")
_KEY_LAYERS = 8
_BLANK = re.compile(r"\s|\Z")
_BLANKS = re.compile(r"[ \t]*")
# an opening quote, as it is, escaped in JSON, or with a prefix (b"...", $'...')
_QUOTE_OPEN = re.compile(r"""(?:\$|[bBfFrRuU]{1,2})?(?P<esc>\\*)(?P<quote>\"{3}|'{3}|["'`])""")
_VALUE_KEY_SECRET = re.compile(
    r"(?i:pass|pwd|secret|token|key|cred|auth|login|psk|ssid|cookie|session|bearer|jwt|access|unlock|signature"
    r"|(?:pw|otp|sid|sig|code|(?<![a-z])pins?)(?![a-z]))"
)
# What may stand between a key or word and its value when that is not a bare "=": the key's closing quote or bold mark, a remark
# in brackets, up to two
# words ("is", "is now", "set to"), then a sign or a blank. The value may be on the next line after a ":" ("key:\n  v",
# "key: |\n  v", "key:\n  - v"), not after a "=": "KEY=" at the end of a line is empty.
_LEAD_IN = re.compile(
    r"(?:\\*[\"'`]\]?|\*\*|__)?(?:[ \t]*\([^()\n]{1,40}\)(?=[ \t]*[:=]))?(?P<words>(?:[ \t]+[A-Za-z]+(?![^\s:=])){0,2})"
    r"(?:[ \t]*(?P<sign>(?:\|\||[+?])?[:=]{1,3}>?|->)(?:\*\*|__)?(?:(?<=:)\s*(?:[|>][+-]?[ \t]*\n\s*)?(?:-[ \t]+)?|[ \t]*)|[ \t]+)"
)
# The end of a sentence whose next blank is written as an escape ("is set.\nSee ...", "is set.%20See ...")
_SENTENCE_END = re.compile(r"[.!?](?=\\+[nrt]|%(?:25)*(?:20|0[9AaDd]))")
# The words that count in a sentence, where "code", "session" or "author" say nothing about what follows them.
_SPOKEN_KEY_SECRET = re.compile(
    r"(?i:(?:password|passwd|passphrase|passcode|pwd|secret|token|credential|api[_-]?key|(?<![a-z])pin)s?(?![a-z]))"
    r"|PASS(?![A-Za-z])"
)


def _is_secret_key(key: str, words: "re.Pattern[str]" = _VALUE_KEY_SECRET) -> bool:
    """Whether a key names a secret once it is decoded, layer by layer ("%2570ass", "%25%37%30ass"). One that is still
    encoded after ``_KEY_LAYERS`` cannot be read, and counts as a secret's."""
    for _ in range(_KEY_LAYERS + 1):  # the last round only sees whether any encoding is left
        plain = _KEY_ESCAPE.sub(lambda e: chr(int(e.group(1) or e.group(2), 16)), key)
        if plain == key:
            return words.search(key) is not None
        key = plain
    return True


def _quoted_end(text: str, at: int) -> int:
    """Where the quote that opens at ``at`` ends, or -1 when none opens there. A quote with more backslashes before it
    than the opening one has is part of the value. Only a triple quote goes on past the line."""
    m = _QUOTE_OPEN.match(text, at)
    if m is None:
        return -1
    quote = m.group("quote")
    line_end = "" if len(quote) == 3 else r"|\n"
    closing = re.compile(rf"(?<!\\)(\\*){quote}{line_end}")
    for e in closing.finditer(text, m.end()):
        if len(e.group(1) or "") <= len(m.group("esc")):
            return e.start()
    return len(text)


def _value_start(text: str, key: "re.Match[str]") -> Tuple[int, bool]:
    """Where the value of a secret's key starts, or -1 when nothing leads in to one; and whether a sentence does."""
    if key.group("eq") is not None:
        blanks = _BLANKS.match(text, key.end())
        return (blanks.end() if key.group("eq") == "=" else key.end()), False
    lead = _LEAD_IN.match(text, key.end())
    if lead is None:
        return -1, False
    spoken = lead.group("sign") is None or bool(lead.group("words"))
    if spoken:
        # the key must be one of the plain words, and not the end of the sentence before
        name = key.group("key")
        if name.endswith(".") or not _is_secret_key(name, _SPOKEN_KEY_SECRET):
            return -1, False
    return lead.end(), spoken


class _SecretValues:
    """Where a text speaks of a secret. ``named`` tells whether it holds a secret's key or word at all, with a value or
    without one. :meth:`holds` is narrower: how far the value of each "key=" reaches, to the next blank
    ("PGPASSWORD=src/<run>", "...=x&b=<run>"), or, when it opens with a quote, to that quote's end if that is further.
    A value that another sign, a word or a blank leads in to counts the same (``_LEAD_IN``: "PGPASSWORD: <run>").

    A placeholder that an earlier call wrote names no secret ("[redacted token ...]"): it is read as blanks, or a second
    call would take a file name that the first one kept.

    One pass over the whole text. A look back from each run would need a limit, and a longer key or value would then
    pass as an ordinary one."""

    def __init__(self, text: str) -> None:
        self.named = False
        self._starts: List[int] = []
        # for each start, the furthest end of any value that starts there or earlier
        self._reach: List[int] = []
        blank = furthest = -1
        written = text  # a placeholder is a value, not a blank that leads in to the next word
        text = _PLACEHOLDER_RX.sub(lambda m: " " * len(m.group(0)), text)
        for m in _KEY_AND_EQ.finditer(text):
            key = m.group("key")
            if not _is_secret_key(key):
                continue
            self.named = True
            at, spoken = _value_start(written, m)
            if at >= 0:
                if blank < at:
                    blank = _BLANK.search(text, at).start()
                over = _SENTENCE_END.search(text, at, blank) if spoken else None
                end = blank if over is None else over.start()
                furthest = max(furthest, end, _quoted_end(text, at))
                self._starts.append(m.end())
                self._reach.append(furthest)

    def holds(self, start: int) -> bool:
        i = bisect.bisect_right(self._starts, start)
        return i > 0 and start <= self._reach[i - 1]


_TOKEN = re.compile(SHAPE_PATTERNS["token"])


def _marked_as_file(text: str, start: int, end: int) -> bool:
    """:func:`_file_context`, but a slash does not count right after the "=" of a key that names no file."""
    if not _file_context(text, start, end):
        return False
    return (
        text[start - 1 : start] != "="
        or _FILE_KEY_BEFORE.search(text, max(0, start - 12), start) is not None
        or _FILE_EXT_END.search(text, start, end) is not None
        or _FILE_EXT_AFTER.match(text, end) is not None
    )


class _FileNames:
    """Which runs of a text may be kept as file names, as far as the secrets in it go. It is asked about a run by its
    text, and judges it where it stood in the text as :func:`redact` was given it: an earlier rule may have replaced a
    secret's key or the start of its value, and the rest of the value then looks as if it stood alone.

    Where the text names a secret anywhere, before or after a run, the run is kept only as it was before names after
    an option or an unknown key were: by a mark in its encoded run alone ("--out=<run>", "--config=src/<run>", not
    "--config=<run>.pdf"), or as the whole value of a plain name ("config=<run>.pdf"), and never by a slash after an
    unknown "key=". Whether the run is that secret cannot be told for certain (where a value ends, what a sentence
    refers to), so it is not guessed. Inside a secret's value (:meth:`_SecretValues.holds`) no run is kept. A run refused in one place is refused in every place, and so is one that the text did not hold."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._verdicts: Optional[Dict[str, bool]] = None

    def _judge(self) -> Dict[str, bool]:
        text, verdicts = self._text, {}
        secrets = _SecretValues(text)
        runs = _ENCODED.finditer(text)
        # the encoded run around the token: where it stands, its text, and its value's span when it is an assignment
        lo = hi = -1
        alone, value = "", None
        for m in _TOKEN.finditer(text):
            start, run = m.start(), m.group(0)
            while hi <= start:
                around = next(runs, None)
                if around is None:
                    lo = hi = len(text) + 1
                    break
                lo, hi, alone = around.start(), around.end(), around.group(0)
                eq = _assignment_end(alone)
                value = (eq if _keeps_name(alone, eq) else 0, len(alone)) if eq > 0 else None
            refused = secrets.holds(start)
            if secrets.named and not refused:
                refused = not _marked_as_file(text, start, m.end())
                span = (start - lo, m.end() - lo)
                # a value that is one run is left to the shape pass, which sees what follows it
                if lo <= start and value is not None and span != value:
                    refused = refused or not _marked_as_file(alone, *span)
            verdicts[run] = verdicts.get(run, True) and not refused
        return verdicts

    def allow(self, run: str) -> bool:
        if self._verdicts is None:
            self._verdicts = self._judge()
        return self._verdicts.get(run, False)


def _credential_cue_before(text: str, start: int) -> bool:
    return _CREDENTIAL_CUE_BEFORE.search(text, max(0, start - 40), start) is not None


def _kept_as_file_name(text: str, start: int, end: int, names: _FileNames) -> bool:
    """The whole rule for leaving a token-kind run in clear as a file name. The encoded pass and the shape pass
    both ask it: if the first kept a run that the second then took, text glued before the run would stay."""
    return (
        _is_file_name(text[start:end])
        and _file_context(text, start, end)
        and not _credential_cue_before(text, start)
        and not _credential_in_clause(text, start, end)
        and names.allow(text[start:end])
    )


def _redact_shapes(text: str, skip_hex: bool = False, names: "Optional[_FileNames]" = None) -> str:
    if not _SHAPE_HINT.search(text):
        return text
    if names is None:
        names = _FileNames(text)
    text = _redact_encoded(text, skip_hex, names)
    combined, kinds = _shape_pass()

    def replace(m: re.Match) -> str:
        if m.group("_mprkeep") is not None:
            return m.group(0)
        if _shape_kept_for_few_distinct(m.group(0)):
            return m.group(0)
        kind = next(k for i, k in enumerate(kinds) if m.group(f"_mpr{i}") is not None)
        if skip_hex and kind == "hex":
            return m.group(0)
        if kind == "hex" and _digest_key_before(text, m.start()):
            return m.group(0)
        if kind == "token" and _kept_as_file_name(text, m.start(), m.end(), names):
            return m.group(0)
        return _placeholder(kind, m.group(0))

    return _redact_letters(combined.sub(replace, text))


_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "patterns": None}


def _stat_sig(path: str) -> Optional[Tuple[int, ...]]:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return (-1,)
    # ctime moves on a chmod or a rename over the file, which mtime and size do not.
    return (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def _config_signature() -> Tuple[str, Optional[Tuple[int, ...]], Tuple[Any, ...]]:
    from .config import _default_config_dir

    path = os.path.join(str(_default_config_dir()), "config.json")
    # The vault hash list and its key sit beside the config (VAULT_HASHES_FILE): a rebuild or a chmod of
    # either, or a chmod/chown of their directory, reloads the patterns like a config change does. The
    # directory's mode and owner only: its ctime moves on every entry added or removed there.
    try:
        dst = os.lstat(os.path.dirname(path))
        dir_sig: Tuple[int, ...] = (dst.st_mode, dst.st_uid)
    except OSError:
        dir_sig = (-1,)
    return (
        path,
        _stat_sig(path),
        tuple(_stat_sig(p) for p in _hash_files()) + (_stat_sig(_prefix_file()), dir_sig),
    )


def _pattern_passes() -> Tuple[Any, List[Pass]]:
    """(the config, its built-in and configured pattern passes): everything ``_load`` compiles without the vault."""
    from .config import MempalaceConfig

    config = MempalaceConfig()
    if getattr(config, "_file_config_state", "read") in ("unread", "unparsed"):
        raise SecretPatternsUnavailable("palace config unreadable; secret_patterns unknown")
    raw = config._file_config.get("secret_patterns", [])
    if not isinstance(raw, list) or not all(isinstance(p, str) and p for p in raw):
        raise SecretPatternsUnavailable("secret_patterns must be a list of non-empty strings")
    return config, _compile(tuple(raw))


def _load(refetch: bool = False) -> List[Tuple[str, re.Pattern]]:
    config, passes = _pattern_passes()
    return (
        passes
        + _vault_passes(config._file_config.get("secret_vault_items", []), refetch=refetch)
        + _hash_passes(config._file_config.get("secret_vault_hashes", False))
    )


# --- Every vault secret, by keyed hash (2026-12-10) ---------------------------------------
# The shapes miss a short or plain password printed alone, and ``secret_vault_items`` holds at most five values
# in memory. With ``"secret_vault_hashes": true`` in the config, every write is also checked against a list of
# every vault secret, held as keyed hashes: HMAC-SHA256(key, value), first 16 bytes. At 1e9 token checks against
# 2e3 entries a chance match is ~6e-27 likely (it would over-redact, never miss); a 32-bit slice gave 20 chance hits
# in 67 over the transcripts on 2026-12-10. Keyed, because an unkeyed hash of a short password can be guessed
# offline by anyone who reads the list; the key is a random 32 bytes the list builder made, never a vault value.
# The key only protects the list from a reader who cannot also read the key: both files sit beside config.json,
# mode 0600 in a directory only this user can write, never in a synced or mined tree. Written by
# ``python -m mempalace.vault_hashes build`` (one vault CLI ``list items`` call, values in memory only).
# What is matched (the contract, no wider): each write is cut into tokens four ways: three as the 2026-12-10
# transcript matcher did (whitespace/quote/bracket runs; those cut again at = : @ /; pure [A-Za-z0-9_-] runs),
# and runs of letters, digits and "_" (_HASH_ALNUM: a short value glued to a word by "-", "license-<v>"),
# once with JSON escapes (\n, \", \b, \f, \uXXXX, ...) blanked in place and once without; a token of 6..512
# characters, or the same token less up to three trailing . ! ? : characters, is hashed and looked up. A hit
# becomes ``[redacted vault listed]`` (no hash: the value may be guessable). Not matched: a value holding
# whitespace, a quote, a comma, a backslash or a bracket (never one token, so this pass never matches it, and no
# other rule here covers such values in general: one is matched only if it is also one of the at most five
# ``secret_vault_items`` needles, by that needle); a value glued to other text or punctuation the cuts above do not separate (unless the prefix
# file below is present and the value is 10+ characters, then in a token of any length); a value inside an
# existing placeholder; a value spelled another way (URL-encoded, base64); a rotated value until the list is rebuilt;
# a context-only entry ("c <hex>": a dictionary-word login password or hidden field, see ``mempalace.vault_hashes``)
# anywhere but right after a credential cue (_HASH_CRED_CUE),
# because an ordinary word listed as a secret would be redacted in every drawer and every write.
VAULT_HASHES_FILE = "vault-hashes"
VAULT_HASH_KEY_FILE = "vault-hash.key"
VAULT_HASHES_HEADER = "mempalace-vault-hashes v2 hmac-sha256-128"
# A strong value glued inside a longer token (2026-12-18: a 10-character WiFi password glued after 9 letters, in a
# 19-character token) is found through a second file beside the list, written by the same build. Each line is
# "p <hex> <n>[,<n>...]": a keyed hash of a strong value's first _PREFIX_LEN characters and the lengths of the
# strong values that start that way. Values shorter than _PREFIX_LEN, and values holding a character that ends the
# widest token (whitespace, a quote, a comma, a backslash, a bracket ...: they are never inside one token), are left
# out, and no other rule is promised to match them. The pass slides one _PREFIX_LEN window per offset over every token of the widest cut (the other cuts are
# pieces of it) of _PROBE_MIN characters or more, with no upper bound, and on a prefix hit confirms the full value
# against the list at that prefix's lengths only. Work per write, in each of the two views: at most one prefix
# hash per character of text, plus, per prefix hit, at most as many list hashes as that prefix has lengths (the
# build prints the most). That bound holds with every cache empty. Memoization is per call and bounded: tokens of
# at most _PROBE_CACHE_TOKEN_MAX characters, windows and candidates are each kept in a cache of at most
# _PROBE_CACHE_MAX entries, emptied when full. A repeated short token is probed once while its entry lasts; a
# longer token is probed again at every occurrence (only its window and candidate hashes may come from the caches).
# The prefix hash is keyed BLAKE2b-128 under a key derived from the list key (_prefix_key: HMAC of a fixed label),
# so a prefix entry has no systematic relation to the list entry for the same text (they meet only by a chance
# 128-bit collision). What the file adds to what the list leaks: to a reader without the key, how strong values
# group by prefix and the set of their lengths in each group (values with one prefix and one length are one
# entry, so it is not an exact count of values); to a reader WITH the key, a way to test guesses at a value's first
# 10 characters alone, so a long value whose first 10 characters are guessable keeps only the strength of the rest.
# The file is 0600 beside the list and read like it; that does not reduce what someone holding both files and the
# key learns.
# Generations: the build writes the prefix file first, then the list with two extra entries (_prefix_marks): one
# saying the list has a prefix file, one naming that file's SHA-256. A reader older than this sees two more 32-hex
# entries (it refuses any other line), and both hash a string with spaces, which no token holds. This reader
# refuses a list that names a prefix file when the file is missing, and a prefix file the list does not name
# (another build's, or a build killed between the two writes): both are SecretPatternsUnavailable until rebuilt.
# A list with no mark (an older build) and no prefix file means no probe, as before.
VAULT_PREFIX_FILE = "vault-hash-prefixes"
VAULT_PREFIX_HEADER = "mempalace-vault-hash-prefixes v2 blake2b-128 first-10"
_PREFIX_LEN = 10
_PROBE_MIN = _PREFIX_LEN + 1
_PREFIX_MARK = "mempalace vault-hash-prefixes: this list has a prefix file"
_PREFIX_GEN = "mempalace vault-hash-prefixes: the prefix file with sha256 "
# The per-call caches of the probe (tokens probed, windows hashed, candidates confirmed): at most this many
# entries each, emptied when full; tokens are cached only up to this length.
_PROBE_CACHE_MAX, _PROBE_CACHE_TOKEN_MAX = 1 << 14, 64
HASH_KIND = "vault listed"
_HASH_MIN, _HASH_MAX = 6, 512
_HASH_HEX = 32  # 16 bytes
# The per-instance miss cache of _HashPass: at most this many tokens of at most this many characters. Full, it
# measured about 17 MB of ASCII tokens and 44 MB of 4-byte characters on CPython 3.12 (approximate, interpreter-
# specific; the per-call scan buffers are separate).
_HASH_MISS_MAX, _HASH_MISS_TOKEN_MAX = 1 << 17, 64
# The suffix is optional, so a run of backslashes is consumed once whatever follows it (linear: a required suffix
# made the search retry at every backslash of a long run, xreview r1). A lone run blanked is harmless: a backslash
# already ends a token in every cut.
_HASH_ESCAPE = re.compile(r"\\+(?:[bfnrt\"/]|u[0-9a-fA-F]{4})?")
# Each is a maximal run of one character class, matched only when at least _HASH_MIN long: the same tokens a
# "+" run gives, less the short ones no list entry can be (most words; the per-token loop, not
# the HMAC, was most of the full-palace scan's time).
_HASH_TOKENS = tuple(
    re.compile(cls + "{%d,}" % _HASH_MIN)
    for cls in (
        r"[^\s\"'`,;()\[\]{}<>|\\]",
        r"[^\s\"'`,;()\[\]{}<>|\\=:@/]",
        r"[A-Za-z0-9_-]",
    )
)
# The redactor's fourth cut (not the list builder's: _note_secrets lists what the three cuts above produce):
# runs of letters, digits and "_", so a listed value of _HASH_MIN+ characters glued to a word by "-"
# ("license-<value>") is looked up on its own. "_" still joins (an identifier holding a value, "<value>_suffix",
# is left, as before). Flow da26f153 (c), row 04f8aa07, 2026-12-26: a
# city account number (8 digits, too short for the prefix probe) sat in 135 runs as "license-<value>".
_HASH_ALNUM = re.compile(r"[A-Za-z0-9_]{%d,}" % _HASH_MIN)
_HASH_TRAIL = ".!?:"
# A context-only entry ("c <hex>", see vault_hashes.context_only)
# is redacted only right after a credential cue, so "password=sunshine" goes and "sunshine" in prose stays:
# a key-ish name then = or :, a password word then a space (and "is"/"was"), or URL userinfo ("scheme://user:").
# A cue word is a whole segment of a name (segments split by _ . -), so "db_pass=" and "api-token:" cue but
# "monkey:", "keyboard =" and "compass:" do not.
_CUE_ASSIGN = (
    r"pass(?:words?|wd|phrase|code)?|pwd|pw|psk|secret|token|api[_-]?key|apikey|private[_-]?key|key|pin|t?otp|creds?"
    r"|credentials?|auth|ssid|wifi|wlan|network"
)
_CUE_SPACE = (
    r"pass(?:word|wd|phrase|code)?|pwd|pw|psk|pin|t?otp|secret|token|api[_-]?key|apikey|ssid"
)
# camelCase names (dbPassword, apiKey, clientSecret, accessTokenValue): case-sensitive, the cue word starts at a
# capital after a lower-case head, so "monkeyBusiness" and "isPinned" do not cue (commit security review 2026-12-10)
_CUE_CAMEL = (
    r"Pass(?:words?|wd|phrase|code)?|Pwd|Pw|Psk|Secret|Token|Api[_-]?Key|ApiKey|PrivateKey|Key|Pin|Totp|Otp|Creds?"
    r"|Credentials?|Auth|Ssid|Wifi|Wlan|Network"
)
_HASH_CRED_CUE = re.compile(
    r"(?i)(?:"
    # name = value / name: value / "name": "value" / export NAME=value
    r"(?:^|[^A-Za-z0-9])(?:[A-Za-z0-9]+[_.-])*(?:" + _CUE_ASSIGN + r")(?:[_.-][A-Za-z0-9]+)*"
    r"[\"'`]?\s*[=:]\s*[\"'`]?"
    r"|(?:^|[^A-Za-z0-9])(?-i:[a-z0-9]+(?:[A-Z][a-z0-9]*)*?(?:"
    + _CUE_CAMEL
    + r")(?:[A-Z][a-z0-9]*)*)"
    r"[\"'`]?\s*[=:]\s*[\"'`]?"
    # password value / the password is value / --token value / --api-key value
    r"|(?:^|[^A-Za-z0-9-])-{0,2}(?:"
    + _CUE_SPACE
    + r")(?:[_.-][A-Za-z0-9]+)*\s+(?:(?:is|was)\s*:?\s+)?[\"'`]?"
    # "the password for the router is value" / "the pin for my home wifi was value": up to six words between
    r"|(?:^|[^A-Za-z0-9-])(?:"
    + _CUE_SPACE
    + r")\s+for\s+(?:[A-Za-z0-9'._-]+\s+){1,6}?(?:is|was)\s*:?\s+[\"'`]?"
    # a separator after the cue word: "password -> value", "password - value", "| password | value |", "password(value)"
    r"|(?:^|[^A-Za-z0-9-])(?:"
    + _CUE_SPACE
    + r")(?:[_.-][A-Za-z0-9]+)*(?:\s*(?:->|=>|[-\u2013\u2014|])\s*|\()[\"'`]?"
    # command forms: sshpass -p value / curl -u user:value / curl --user user:value / login user / value
    r"|(?:^|[^A-Za-z0-9])sshpass\s+-p\s*[\"'`]?"
    r"|(?:^|[^A-Za-z0-9])-(?:u|-user)[\s=]+[^\s:\"'`]+:[\"'`]?"
    r"|(?:^|[^A-Za-z0-9])login\s+[^\s/]+\s*/\s*[\"'`]?"
    # a spoken code: "unlock code value", "the door code is value"
    r"|(?:^|[^A-Za-z0-9])(?:unlock|door|gate|entry|access|security|verification)\s+code\s+(?:(?:is|was)\s*:?\s+)?[\"'`]?"
    # URL userinfo: scheme://user:value@
    r"|://[^/\s@:]+:"
    r")$"
)
_HASH_CUE_WINDOW = 48
# A cue that comes AFTER the value: "echo value | sudo -S ..." feeds the value to sudo as its password.
# The options before -S may take an argument ("sudo -u root -S", "sudo -p 'a prompt' -S"); a word that is neither an
# option nor an argument is the command, and a -S after it is the command's own. An argument is quoted (in a raw JSONL
# line the quote is escaped) or a bare word that starts with no quote, so each is read one way only: linear.
_SUDO_ARG = r"(?:\\?\"[^\"\n]*\"|\\?'[^'\n]*'|[^\s|;&\"'\\-][^\s|;&]*)"
_SUDO_TAKES_ARG = (
    r"-(?:[A-Za-z]*[CDghpRrTtUu]|-(?:user|group|prompt|host|chdir|chroot|close-from|role|type|other-user"
    r"|command-timeout))"
)
_HASH_CRED_AFTER = re.compile(
    r"[\"'`]?\s*\|\s*sudo(?:\s+" + _SUDO_TAKES_ARG + r"\s+" + _SUDO_ARG + r"|\s+-[^\s|;&]+)*?"
    r"\s+(?:-[A-Za-z]*S[A-Za-z]*|--stdin)\b"
)
_PLACEHOLDER_RX = re.compile(_PLACEHOLDER)


def _hash_files() -> Tuple[str, str]:
    from .config import _default_config_dir

    d = str(_default_config_dir())
    return os.path.join(d, VAULT_HASHES_FILE), os.path.join(d, VAULT_HASH_KEY_FILE)


def _prefix_file() -> str:
    return os.path.join(os.path.dirname(_hash_files()[0]), VAULT_PREFIX_FILE)


def vault_hash(key: bytes, value: str) -> str:
    """The list's entry for ``value``: HMAC-SHA256 under ``key``, first 16 bytes as 32 hex."""
    import hmac

    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:_HASH_HEX]


def _prefix_key(key: bytes) -> bytes:
    """The prefix file's key: derived from the list key under a fixed label (domain separation)."""
    import hmac

    return hmac.new(key, b"mempalace vault-hash-prefixes v2", hashlib.sha256).digest()


def prefix_hash(prefix_key: bytes, window: str) -> str:
    """The prefix file's entry for ``window`` under ``_prefix_key(key)``: keyed BLAKE2b, 16 bytes as 32 hex."""
    return hashlib.blake2b(window.encode("utf-8"), key=prefix_key, digest_size=16).hexdigest()


def _prefix_marks(key: bytes, prefix_text: Optional[str]) -> Tuple[str, Optional[str]]:
    """The list entries that tie a list to its prefix file: the mark, and the generation of ``prefix_text``."""
    gen = None
    if prefix_text is not None:
        # A file the build wrote is ASCII; anything else is not its generation.
        if not prefix_text.isascii():
            raise SecretPatternsUnavailable(
                "the vault hash prefix file is not ASCII (rebuild the list)"
            )
        gen = vault_hash(key, _PREFIX_GEN + hashlib.sha256(prefix_text.encode("ascii")).hexdigest())
    return vault_hash(key, _PREFIX_MARK), gen


def posix_private_files() -> bool:
    """Whether this platform has what the private-file checks need (no-follow open, a uid). Without it the
    hash list is refused, never read with a weaker check."""
    return hasattr(os, "O_NOFOLLOW") and hasattr(os, "getuid")


def private_dir_problem(path: str) -> Optional[str]:
    """Why ``path`` is not a directory only this user can change (None when it is): a real directory, owned by
    this uid, no group or other write bit. Otherwise another user could swap the files in it."""
    import stat

    if not posix_private_files():
        return "cannot be checked on this platform (no O_NOFOLLOW or uid)"
    try:
        st = os.lstat(path)
    except OSError as exc:
        return f"unreadable ({type(exc).__name__})"
    if (
        not stat.S_ISDIR(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        return "must be a directory owned by this user with no group or other write"
    return None


def read_private(path: str) -> str:
    """The text of a file only this user can read, checked on the open descriptor (no-follow open, then fstat,
    so the file checked is the file read): a regular file, owned by this uid, no group or other bits, ASCII.
    Raises OSError or ValueError otherwise."""
    import stat

    if not posix_private_files():
        raise OSError("no O_NOFOLLOW or uid on this platform")
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            raise ValueError("not a regular 0600 file owned by this user")
        chunks = []
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    return b"".join(chunks).decode("ascii")


def _read_private(path: str, what: str) -> str:
    try:
        return read_private(path)
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        raise SecretPatternsUnavailable(
            f"{what} must be a readable regular 0600 file owned by this user ({type(exc).__name__})"
        ) from None


def _load_hashes() -> Tuple[bytes, frozenset, frozenset]:
    list_path, key_path = _hash_files()
    problem = private_dir_problem(os.path.dirname(list_path))
    if problem:
        raise SecretPatternsUnavailable(f"vault hash directory {problem}")
    key_text = _read_private(key_path, "vault hash key").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", key_text):
        raise SecretPatternsUnavailable("vault hash key must be 64 lower-case hex")
    lines = _read_private(list_path, "vault hash list").splitlines()
    if not lines or lines[0].strip() != VAULT_HASHES_HEADER:
        raise SecretPatternsUnavailable(
            "vault hash list has no v2 header (rebuild it: python -m mempalace.vault_hashes build)"
        )
    entries = [ln.strip() for ln in lines[1:] if ln.strip()]
    if not entries or not all(re.fullmatch(r"(?:c )?[0-9a-f]{%d}" % _HASH_HEX, e) for e in entries):
        # an empty list is a failed build, not a vault with no secrets
        raise SecretPatternsUnavailable("vault hash list is empty or malformed")
    strong = frozenset(e for e in entries if not e.startswith("c "))
    contextual = frozenset(e[2:] for e in entries if e.startswith("c ")) - strong
    return bytes.fromhex(key_text), strong, contextual


def _load_prefixes(key: bytes, strong: frozenset) -> Dict[str, Tuple[int, ...]]:
    """The prefix file's entries (prefix hash -> lengths); {} when the list has no mark and there is no file."""
    path = _prefix_file()
    mark, _ = _prefix_marks(key, None)
    if not os.path.lexists(path):
        if mark in strong:
            raise SecretPatternsUnavailable(
                "the vault hash list names a prefix file that is missing (rebuild the list)"
            )
        return {}
    text = _read_private(path, "vault hash prefix file")
    if _prefix_marks(key, text)[1] not in strong:
        raise SecretPatternsUnavailable(
            "the vault hash prefix file is not the one the list was built with (rebuild the list)"
        )
    lines = text.splitlines()
    if not lines or lines[0].strip() != VAULT_PREFIX_HEADER:
        raise SecretPatternsUnavailable(
            "vault hash prefix file has no v2 header (rebuild the list)"
        )
    prefixes: Dict[str, Tuple[int, ...]] = {}
    for ln in (s.strip() for s in lines[1:]):
        if not ln:
            continue
        m = re.fullmatch(r"p ([0-9a-f]{%d}) ([1-9][0-9]{0,2}(?:,[1-9][0-9]{0,2})*)" % _HASH_HEX, ln)
        lengths = tuple(sorted({int(n) for n in m.group(2).split(",")})) if m else ()
        if (
            not m
            or m.group(1) in prefixes
            or not all(_PREFIX_LEN <= n <= _HASH_MAX for n in lengths)
        ):
            raise SecretPatternsUnavailable("vault hash prefix file is malformed")
        prefixes[m.group(1)] = lengths
    if not prefixes:
        raise SecretPatternsUnavailable("vault hash prefix file is empty")
    return prefixes


class _HashMatch:
    """What the pass loops (redact() and palace-secrets' strong_redact) read from a match: group 0, the keep
    group (never set here) and the one kind group."""

    __slots__ = ("_text",)

    def __init__(self, text: str):
        self._text = text

    def group(self, name: Any = 0) -> Optional[str]:
        if name == 0 or name == "_mpr0":
            return self._text
        return None


class _HashPass:
    """Quacks like a compiled pass: ``sub(repl, text)`` replaces every token whose keyed hash is listed."""

    def __init__(
        self,
        key: bytes,
        hashes: frozenset,
        contextual: frozenset = frozenset(),
        prefixes: Optional[Dict[str, Tuple[int, ...]]] = None,
    ):
        self._key, self._hashes, self._contextual = key, hashes, contextual
        self._prefixes = prefixes or {}
        self._prefix_key = _prefix_key(key) if self._prefixes else b""
        # Tokens already hashed and found in neither list (two thirds of a palace scan's HMAC calls
        # repeat a token). Only misses are kept, so the set never holds a listed value; one instance serves one key
        # and list (a rebuild of either loads a new instance), so a miss stays a miss. Bounded in count and token
        # length, emptied when full; the pass is shared across threads, so the check, clear and add hold a lock.
        self._misses: set = set()
        self._misses_lock = threading.Lock()

    def _tier(self, value: str) -> Optional[str]:
        if value in self._misses:
            return None
        h = vault_hash(self._key, value)
        if h in self._hashes:
            return "always"
        if h in self._contextual:
            return "cue"
        if len(value) <= _HASH_MISS_TOKEN_MAX:
            with self._misses_lock:
                if len(self._misses) >= _HASH_MISS_MAX:
                    self._misses.clear()
                self._misses.add(value)
        return None

    def _probe(
        self, tok: str, windows: Dict[str, Tuple[int, ...]], confirmed: Dict[str, bool]
    ) -> List[Tuple[int, int]]:
        """(offset, length) of each strong value inside ``tok`` (see VAULT_PREFIX_FILE). ``windows`` and
        ``confirmed`` are the call's caches."""
        found = []
        for i in range(len(tok) - _PREFIX_LEN + 1):
            w = tok[i : i + _PREFIX_LEN]
            lengths = windows.get(w)
            if lengths is None:
                lengths = self._prefixes.get(prefix_hash(self._prefix_key, w), ())
                _bounded_put(windows, w, lengths)
            for n in lengths:
                if i + n > len(tok):
                    break  # lengths are sorted
                cand = tok[i : i + n]
                hit = confirmed.get(cand)
                if hit is None:
                    hit = vault_hash(self._key, cand) in self._hashes
                    _bounded_put(confirmed, cand, hit)
                if hit:
                    found.append((i, n))
        return found

    @staticmethod
    def _cued(raw: str, start: int, cache: Dict[int, bool]) -> bool:
        if start not in cache:
            cache[start] = (
                _HASH_CRED_CUE.search(raw, max(0, start - _HASH_CUE_WINDOW), start) is not None
            )
        return cache[start]

    def spans(self, text: str, all_cued: bool = False) -> List[Tuple[int, int]]:
        # all_cued: the whole text is credential context (a value under a credential-named metadata key), so a
        # context-only value is taken anywhere in it, with no cue to look back for.
        # Two views of the text, each the same length as it, so every span maps straight back; existing
        # placeholders are blanked in both and never looked into. The first also blanks JSON escapes, so a
        # "\n" never glues an "n" onto the next token. The second keeps them (a backslash is a delimiter of
        # every tokeniser): blanking cannot tell an escape from an escaped backslash before a letter, so in
        # "\\\\n<value>" it would eat the value's first "n" (commit security review, 2026-12-10). A hit in
        # either view is redacted.
        raw = _PLACEHOLDER_RX.sub(lambda m: " " * len(m.group(0)), text)
        blank = _HASH_ESCAPE.sub(lambda m: " " * len(m.group(0)), raw)
        seen: Dict[str, Optional[str]] = {}
        cued: Dict[
            int, bool
        ] = {}  # a cue depends only on where the token starts: one search per start, not per view
        hits = []
        probed: Dict[str, List[Tuple[int, int]]] = {}
        windows: Dict[str, Tuple[int, ...]] = {}
        confirmed: Dict[str, bool] = {}
        for view, rx in [(v, r) for v in (blank, raw) for r in (*_HASH_TOKENS, _HASH_ALNUM)]:
            for m in rx.finditer(view):
                tok, end = m.group(0), m.end()
                # The widest cut only: every other cut's tokens are pieces of its tokens, in the same view.
                if self._prefixes and rx is _HASH_TOKENS[0] and len(tok) >= _PROBE_MIN:
                    found = probed.get(tok)
                    if found is None:
                        found = self._probe(tok, windows, confirmed)
                        if len(tok) <= _PROBE_CACHE_TOKEN_MAX:
                            _bounded_put(probed, tok, found)
                    hits.extend((m.start() + i, m.start() + i + n) for i, n in found)
                # the token, then the token less up to three trailing . ! ? : ("…was maple.harbor!." ends a sentence)
                for k in range(4):
                    if k and (len(tok) <= k or tok[-k] not in _HASH_TRAIL):
                        break
                    cand = tok[: len(tok) - k]
                    if not _HASH_MIN <= len(cand) <= _HASH_MAX:
                        continue
                    if cand not in seen:
                        seen[cand] = self._tier(cand)
                    tier = seen[cand]
                    hit = tier == "always" or (
                        tier == "cue"
                        and (
                            all_cued
                            or self._cued(raw, m.start(), cued)
                            or _HASH_CRED_AFTER.match(raw, end) is not None
                        )
                    )
                    if hit:
                        hits.append((m.start(), end - k))
                        break
        merged: List[Tuple[int, int]] = []
        for s, e in sorted(hits):
            if merged and s <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        return merged

    def sub(self, repl: Any, text: str, all_cued: bool = False) -> str:
        spans = self.spans(text, all_cued)
        if not spans:
            return text
        out, pos = [], 0
        for s, e in spans:
            out.append(text[pos:s])
            out.append(repl(_HashMatch(text[s:e])))
            pos = e
        out.append(text[pos:])
        return "".join(out)


def _bounded_put(cache: Dict[str, Any], k: str, v: Any) -> None:
    if len(cache) >= _PROBE_CACHE_MAX:
        cache.clear()
    cache[k] = v


def _hash_passes(enabled: Any) -> List[Pass]:
    if enabled is False:
        return []
    if enabled is not True:
        raise SecretPatternsUnavailable("secret_vault_hashes must be true or false")
    key, hashes, contextual = _load_hashes()
    prefixes = _load_prefixes(key, hashes)
    return [(_HashPass(key, hashes, contextual, prefixes), [HASH_KIND])]  # type: ignore[list-item]


_VAULT_LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_VAULT_MAX_ITEMS = 5
_VAULT_TTL = 600.0  # a rotated vault value is picked up within 10 minutes
# A value kept after failed fetches is trusted this long after its last good fetch, then the item fails
# closed again: a vault that cannot answer for a day is an outage, not a transient timeout, and a value
# rotated meanwhile would otherwise never be matched.
_VAULT_MAX_KEEP = 86400.0


def _vault_fetch(item_id: str) -> str:
    """One vault item's password, fetched in this process (``bw --nointeraction``): never written to
    disk, never on a command line (only the item id is). Raises when the vault cannot answer."""
    import shutil
    import subprocess

    bw = shutil.which("bw") or os.path.expanduser("~/.local/bin/bw")
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    # Each failure is raised OUTSIDE its except block, so the exception carries no __cause__ or
    # __context__: a TimeoutExpired holds the CLI's partial output, and a UnicodeDecodeError's .object
    # IS the answer, the secret's bytes. Chained, a traceback or a logger could print them.
    failed = None
    try:
        r = subprocess.run(
            [bw, "--nointeraction", "get", "password", item_id],
            capture_output=True,
            timeout=30,
            env=env,  # bytes: text mode would turn "\r" into "\n"
        )
    except (OSError, subprocess.SubprocessError) as exc:
        failed = type(exc).__name__
    if failed is not None:
        raise SecretPatternsUnavailable(f"vault unreachable ({failed})")
    try:
        value = (r.stdout or b"").decode("utf-8")
    except UnicodeDecodeError:
        value = None
    if value is None:
        raise SecretPatternsUnavailable("vault answered undecodable bytes")
    if value.endswith("\n"):  # the CLI's line terminator, if any; the value itself is kept as is
        value = value[:-1]
    if r.returncode != 0 or not value.strip():
        # rc 0 with empty stdout is a failure too (a locked vault can answer that way)
        raise SecretPatternsUnavailable(
            f"vault answered rc {r.returncode}, {'empty' if not value else 'value'}"
        )
    return value


def _spellings(value: str) -> set:
    """The spellings of ``value`` a drawer commonly holds: as is, its whitespace-trimmed core, and
    the JSON-escaped forms (once, as in a JSON string; twice, as in a raw JSONL line holding JSON),
    each with ASCII escapes and with UTF-8 kept. Other equivalent JSON escapes (a letter written as
    ``\\u0061``) are not generated; no JSON writer in the mining path emits them."""
    import json as _json

    spellings = {value, value.strip()}
    for v in list(spellings):
        for ascii_once in (True, False):
            once = _json.dumps(v, ensure_ascii=ascii_once)[1:-1]
            spellings.add(once)
            for ascii_twice in (True, False):
                spellings.add(_json.dumps(once, ensure_ascii=ascii_twice)[1:-1])
    return spellings


def _needle_pattern(value: str) -> str:
    """A pattern for the ``_spellings`` of ``value``. Word boundaries apply only at an alphanumeric edge, and a raw
    JSONL escape (``\\n`` etc.) right before the value counts as a boundary, as in the shape rules."""
    alts = []
    for v in sorted((v for v in _spellings(value) if len(v.strip()) >= 6), key=len, reverse=True):
        head = r"(?:(?<![A-Za-z0-9%])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))" if v[0].isalnum() else ""
        tail = r"(?![A-Za-z0-9])" if v[-1].isalnum() else ""
        alts.append(f"{head}{re.escape(v)}{tail}")
    if not alts:
        # an empty alternation would match empty positions and redact nothing: fail closed
        raise SecretPatternsUnavailable("vault value has no spelling long enough to match safely")
    return "(?:" + "|".join(alts) + ")"


def _vault_items(items: Any) -> List[Tuple[str, str]]:
    """The configured vault items as (id, label), checked; a malformed list fails closed."""
    if not isinstance(items, list):
        raise SecretPatternsUnavailable("secret_vault_items must be a list")
    if len(items) > _VAULT_MAX_ITEMS:  # each fetch may take its 30 s timeout; keep a load bounded
        raise SecretPatternsUnavailable(
            f"secret_vault_items lists more than {_VAULT_MAX_ITEMS} items"
        )
    out = []
    for it in items:
        if not (
            isinstance(it, dict)
            and isinstance(it.get("id"), str)
            and it["id"]
            and isinstance(it.get("label"), str)
            and _VAULT_LABEL.fullmatch(it["label"])
        ):
            raise SecretPatternsUnavailable(
                "secret_vault_items entries need an id and a label [a-z0-9-]"
            )
        out.append((it["id"], it["label"]))
    return out


# The last good value of each vault item: {item id: (value, time.monotonic() when its fetch returned)}.
# Held in memory only, under _lock, and only ever replaced by a newer fetch (_publish). A fetch that fails
# keeps it: one slow or locked vault answer must not refuse every palace write while a good value is known.
# It counts for _VAULT_MAX_KEEP after that fetch; an item with no good value, or an older one, fails closed.
_vault_values: Dict[str, Tuple[str, float]] = {}
# Item ids whose kept value came from the spawning writer's seed (needle_seed_fd) and was not replaced by
# a fetch here since: that writer's refresher vouches for it, so it counts like a value this process's
# own refresher keeps (used without fetching until _VAULT_MAX_KEEP after the writer's fetch). Under _lock.
_seeded: set = set()
# Each item's revisionDate in the vault CLI's local copy as of its last good fetch: {item id: revision}.
# Under _lock.
_rev_seen: Dict[str, str] = {}
# The refresher thread and its stop event; changed only under _refresher_lock. A thread that has not
# exited stays tracked (so no second one starts beside it) and, once stopped, never publishes.
_refresher: Dict[str, Any] = {"thread": None, "stop": None}
_refresher_lock = threading.Lock()
_refresh_lock = (
    threading.Lock()
)  # one refresh_vault_needles() at a time: fetch order = publish order


def _refresher_alive() -> bool:
    """A refresher is running and has not been told to stop: only then may a write trust any cached
    value younger than _VAULT_MAX_KEEP without fetching."""
    t, stop = _refresher["thread"], _refresher["stop"]
    return t is not None and t.is_alive() and stop is not None and not stop.is_set()


def _fetch_checked(item_id: str, label: str) -> str:
    why = None
    try:
        value = _vault_fetch(item_id)
    except SecretPatternsUnavailable as exc:
        why = str(exc)  # this module's own wording, raised with no chained exception
    if why is not None:
        raise SecretPatternsUnavailable(f"vault item {label}: {why}")
    if len(value.strip()) < 6:
        raise SecretPatternsUnavailable(f"vault item {label}: value too short to match safely")
    return value


def _publish(item_id: str, value: str, fetched_at: float) -> bool:
    """Keep ``value`` unless a newer fetch is already kept (call under _lock)."""
    cached = _vault_values.get(item_id)
    if cached is not None and cached[1] >= fetched_at:
        return False
    _vault_values[item_id] = (value, fetched_at)
    _seeded.discard(item_id)
    return True


def _vault_value(item_id: str, label: str, refetch: bool = False) -> str:
    """The value to match for one item (call under _lock). While the refresher runs, a cached value is
    used (it fetches off the write path, every half TTL). Without it, a cached value younger than the TTL
    is used unless ``refetch`` (the config changed). Otherwise fetch; if that fails, keep the last good
    value (logged by label and age, never the value). Fail closed when there is none, or when it is older
    than ``_VAULT_MAX_KEEP`` (measured after the failed fetch), refresher or not."""
    cached = _vault_values.get(item_id)
    if cached is not None:
        age = time.monotonic() - cached[1]
        vouched = _refresher_alive() or item_id in _seeded
        if age <= _VAULT_MAX_KEEP and (vouched or (not refetch and age <= _VAULT_TTL)):
            return cached[0]
    try:
        value = _fetch_checked(item_id, label)
    except SecretPatternsUnavailable as exc:
        if cached is None:
            raise
        age = time.monotonic() - cached[1]  # after the fetch: a 30 s timeout can cross the limit
        if age > _VAULT_MAX_KEEP:
            raise SecretPatternsUnavailable(
                f"{exc}; its last good value is {age:.0f} s old, past the {_VAULT_MAX_KEEP:.0f} s limit"
            ) from None
        logger.warning("redact: %s; keeping the last good value (fetched %.0f s ago)", exc, age)
        return cached[0]
    _publish(item_id, value, time.monotonic())
    return _vault_values[item_id][0]


def _vault_passes(items: Any, refetch: bool = False) -> List[Pass]:
    """One pass per configured vault item: its value, on alphanumeric word boundaries, becomes
    ``[redacted vault <label>]`` (no hash: the value may be guessable). The config holds item ids and
    labels only. An item with no good value (never fetched, fetched too short, or kept past
    ``_VAULT_MAX_KEEP``) fails closed, like an unreadable config; an item no longer configured leaves
    the cache."""
    pairs = _vault_items(items)
    for gone in set(_vault_values) - {i for i, _l in pairs}:
        del _vault_values[gone]
        _seeded.discard(gone)
    return [
        _pass([(f"vault {label}", _needle_pattern(_vault_value(item_id, label, refetch)))])
        for item_id, label in pairs
    ]


# A value is fetched again this long after its last good fetch even when its revision has not moved:
# defence in depth against a change the CLI's local copy does not show, and well under _VAULT_MAX_KEEP,
# so a vault that answers keeps every value far from expiry.
_VAULT_BACKSTOP = 6 * 3600.0

# The last projection of the CLI's local copy: the file's (inode, mtime ns, size) when it was read, the
# ids asked for, and {id: revisionDate}. Nothing else from the file is ever kept. "parses" counts reads.
_revisions: Dict[str, Any] = {"sig": None, "ids": None, "revs": None, "parses": 0}
_CIPHERS_KEY = re.compile(r"user_[0-9A-Za-z-]+_ciphers_ciphers")


def _cli_data_path() -> str:
    """The vault CLI's local copy (``data.json``): BITWARDENCLI_APPDATA_DIR if set, else
    ``$XDG_CONFIG_HOME`` (or ``~/.config``) + ``Bitwarden CLI``, as the CLI itself resolves it."""
    base = os.environ.get("BITWARDENCLI_APPDATA_DIR")
    if not base:
        cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        base = os.path.join(cfg, "Bitwarden CLI")
    return os.path.join(base, "data.json")


def _keep_revision_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """json object hook: an object with a string ``id`` and ``revisionDate`` (a vault item) becomes just
    those two; any other object keeps only its object-valued members (the maps that lead to items).
    Every other value (each encrypted field, every list, every scalar) is dropped as it is parsed, so
    no dict built here ever holds one."""
    d = dict(pairs)
    if isinstance(d.get("id"), str) and isinstance(d.get("revisionDate"), str):
        return {"id": d["id"], "revisionDate": d["revisionDate"]}
    return {k: v for k, v in d.items() if isinstance(v, dict)}


def _vault_revisions(ids: Tuple[str, ...]) -> Optional[Dict[str, str]]:
    """{item id: revisionDate} for exactly ``ids``, read from the vault CLI's local copy, opened
    read-only and parsed only when its (inode, mtime, size) changed since the last read or other ids are
    asked for. No CLI call, no decryption: revisionDate is stored in the clear, each item's fields
    encrypted, and the projection keeps nothing else. The local copy changes on an unlock, a ``bw sync``
    (never run here) or a ``bw edit`` on this host, and each moves the edited item's revisionDate. None
    (the caller fetches every item, as before) when the file is unreadable, its shape unknown, or an id
    is missing."""
    import json as _json

    path = _cli_data_path()
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = (st.st_ino, st.st_mtime_ns, st.st_size)
    if _revisions["sig"] == sig and _revisions["ids"] == ids:
        return dict(_revisions["revs"]) if _revisions["revs"] is not None else None
    revs: Optional[Dict[str, str]] = None
    try:
        with open(path, "rb") as f:  # read-only
            doc = _json.load(f, object_pairs_hook=_keep_revision_keys)
        maps = (
            [v for k, v in doc.items() if _CIPHERS_KEY.fullmatch(k)]
            if isinstance(doc, dict)
            else []
        )
        if len(maps) == 1:
            found = {}
            for item_id in ids:
                entry = maps[0].get(item_id)
                if not (
                    isinstance(entry, dict)
                    and entry.get("id") == item_id
                    and entry.get("revisionDate")
                ):
                    break
                found[item_id] = entry["revisionDate"]
            else:
                revs = found
    except (OSError, ValueError, RecursionError):
        revs = None
    _revisions.update(sig=sig, ids=ids, revs=revs, parses=_revisions["parses"] + 1)
    if revs is None:
        logger.warning(
            "redact: vault item revisions unreadable from the CLI's local copy; fetching all"
        )
    return dict(revs) if revs is not None else None


def refresh_vault_needles(stop: Optional[threading.Event] = None) -> Dict[str, str]:
    """Refresh the configured vault items off the write path, fetching only the items that need it: no
    good value kept, the item's revisionDate in the vault CLI's local copy moved since its last good
    fetch (:func:`_vault_revisions`; no CLI call), or that fetch older than ``_VAULT_BACKSTOP``. When the
    revisions cannot be read, every item is fetched, as before. Never syncs.
    One refresh runs at a time, and a fetch is kept only if it is newer than the kept one. With ``stop``
    set by the time the fetches return, nothing is kept. Returns {label: "ok" | "unchanged (<age> s)" |
    "kept (<age> s)" | "expired (<age> s)" | "none"}, each failure followed by this module's own reason
    (no CLI output); expired: kept past ``_VAULT_MAX_KEEP``, so writes fail closed. The next patterns()
    call recompiles from the new values."""
    from .config import MempalaceConfig

    with _refresh_lock:
        config = MempalaceConfig()
        if getattr(config, "_file_config_state", "read") in ("unread", "unparsed"):
            raise SecretPatternsUnavailable("palace config unreadable; secret_vault_items unknown")
        pairs = _vault_items(config._file_config.get("secret_vault_items", []))
        revs = _vault_revisions(tuple(i for i, _l in pairs))
        # Copied without _lock (a dict copy is one step under the GIL): this only decides what to fetch,
        # and a refresh must never wait on a write before it fetches. Publishing below is under _lock and
        # keeps the newer value either way.
        values, seen_revs = dict(_vault_values), dict(_rev_seen)
        now = time.monotonic()
        fetched: Dict[str, Tuple[str, float]] = {}
        report: Dict[str, str] = {}
        for item_id, label in pairs:
            cached = values.get(item_id)
            if (
                cached is not None
                and now - cached[1] <= _VAULT_BACKSTOP
                and revs is not None
                and seen_revs.get(item_id) == revs[item_id]
            ):
                report[label] = f"unchanged ({now - cached[1]:.0f} s)"
                continue
            try:
                value = _fetch_checked(item_id, label)
                fetched[item_id] = (value, time.monotonic())
                report[label] = "ok"
            except SecretPatternsUnavailable as exc:
                report[label] = str(exc)
        with _lock:
            # Decided under _lock, where stop_vault_refresher() sets ``stop``: a refresh stopped while it
            # waited for the lock keeps nothing (xreview r2 #2).
            if stop is not None and stop.is_set():
                return {label: "not kept: the refresher was stopped" for _i, label in pairs}
            published = [_publish(i, v, t) for i, (v, t) in fetched.items()]
            if revs is not None:
                # read before these fetches: an edit landing between them only makes the next refresh
                # fetch once more
                for item_id in fetched:
                    _rev_seen[item_id] = revs[item_id]
            now = time.monotonic()
            for item_id, label in pairs:
                if report[label] == "ok" or report[label].startswith("unchanged"):
                    continue
                cached = _vault_values.get(item_id)
                why = report[label]
                if cached is None:
                    report[label] = f"none: {why}"
                elif now - cached[1] > _VAULT_MAX_KEEP:
                    report[label] = f"expired ({now - cached[1]:.0f} s): {why}"
                else:
                    report[label] = f"kept ({now - cached[1]:.0f} s): {why}"
                logger.warning("redact: needle refresh: %s %s", label, report[label])
            if any(published):
                # recompile from the new values on the next call, fetching nothing
                _cache["dirty"] = True
        return report


def start_vault_refresher(interval: float = _VAULT_TTL / 2) -> bool:
    """Start (once per process) a daemon thread that runs refresh_vault_needles() now and every
    ``interval`` seconds, so a long-lived writer (palace-daemon) never fetches on the write path. False
    when one is already tracked (running, or told to stop and not yet exited)."""
    with _refresher_lock:
        t = _refresher["thread"]
        if t is not None and t.is_alive():
            return False
        stop = threading.Event()

        def run() -> None:
            while not stop.is_set():
                try:
                    refresh_vault_needles(stop)
                except SecretPatternsUnavailable as exc:
                    logger.warning("redact: needle refresh failed: %s", exc)
                except Exception as exc:  # noqa: BLE001 -- the timer must outlive one bad refresh
                    logger.warning("redact: needle refresh failed (%s)", type(exc).__name__)
                stop.wait(interval)

        t = threading.Thread(target=run, name="mempalace-vault-refresh", daemon=True)
        _refresher.update(thread=t, stop=stop)
        t.start()
        return True


def stop_vault_refresher(timeout: float = 5.0) -> bool:
    """Tell the refresher to stop and wait up to ``timeout``. True when no refresher thread is left;
    False when it is still inside a fetch: it stays tracked, and it keeps nothing it fetches."""
    with _refresher_lock:
        stop, t = _refresher["stop"], _refresher["thread"]
        if stop is not None:
            with (
                _lock
            ):  # see refresh_vault_needles: publication and stop are decided under one lock
                stop.set()
        if t is not None:
            t.join(timeout)
            if t.is_alive():
                return False
        _refresher.update(thread=None, stop=None)
        return True


def vault_status() -> List[Tuple[str, Optional[float]]]:
    """(label, seconds since its last good fetch, or None if it has none) per configured item."""
    from .config import MempalaceConfig

    pairs = _vault_items(MempalaceConfig()._file_config.get("secret_vault_items", []))
    with _lock:
        now = time.monotonic()
        return [
            (label, now - _vault_values[i][1] if i in _vault_values else None) for i, label in pairs
        ]


# --- The writer hands its needles to the mine children it spawns ------------------------
# Each ``mempalace mine`` child used to fetch every item itself, serially, 30 s limit each; under a re-mine
# burst one fetch took ~8 s and some passed 30 s, so a child with no last good value failed closed. The
# writer (palace-daemon, whose refresher holds good values) instead creates a pipe, writes its values with
# their fetch times, closes the write end, and passes the read end to the child (``pass_fds``) with the fd
# number in NEEDLE_SEED_ENV. The child reads it once at import, closes it, and drops the variable. No value
# is ever in an argv, an environment, a file or a log; only the fd number is in the environment.
NEEDLE_SEED_ENV = "MEMPALACE_NEEDLE_FD"
NEEDLE_SEED_VERSION = 1
# The seed is written in ONE non-blocking write of at most PIPE_BUF (4096 bytes on Linux), before the child
# starts. POSIX makes such a write atomic: all of it or EAGAIN, never a partial one, and the writer never
# blocks, whatever the pipe's capacity (a pipe holds at least one page). A larger seed, or a refused write,
# is no seed: the child fetches. Five real needles measured 1,093 bytes (2026-11-27).
_NEEDLE_SEED_MAX = 4096


def _seed_payload() -> Optional[bytes]:
    """This process's kept values, each with its fetch time (``time.monotonic()``, Linux's system-wide
    CLOCK_MONOTONIC, so the child measures the same age), as the seed's bytes; None when there is none.
    A value already past ``_VAULT_MAX_KEEP`` is left out."""
    import json as _json

    with _lock:
        now = time.monotonic()
        items = {i: [v, t] for i, (v, t) in _vault_values.items() if now - t <= _VAULT_MAX_KEEP}
    if not items:
        return None
    return _json.dumps({"v": NEEDLE_SEED_VERSION, "items": items}).encode("utf-8")


def needle_seed_fd() -> Optional[int]:
    """The read end of a pipe that already holds this process's needles, for one child: pass it with
    ``pass_fds=(fd,)`` and ``{NEEDLE_SEED_ENV: str(fd)}`` in the child's env, then close it here right
    after the spawn. The write end is closed before this returns. None (spawn as before, the child
    fetches) when there is nothing to hand over, off Linux, or the pipe cannot be made."""
    import sys

    if not sys.platform.startswith("linux"):
        return None
    payload = _seed_payload()
    if payload is None:
        return None
    if len(payload) > _NEEDLE_SEED_MAX:
        logger.warning("redact: needle seed too large (%d bytes); the child fetches", len(payload))
        return None
    try:
        r, w = os.pipe()  # both non-inheritable: only pass_fds hands r to the one child
    except OSError as exc:
        logger.warning("redact: no needle seed pipe (%s); the child fetches", type(exc).__name__)
        return None
    failed = None
    try:
        os.set_blocking(w, False)
        if os.write(w, payload) != len(payload):  # atomic at <= PIPE_BUF: never expected
            failed = "short write"
    except OSError as exc:  # EAGAIN when the pipe cannot take it whole: fail closed, never wait
        failed = type(exc).__name__
    finally:
        os.close(w)
    if failed is not None:
        os.close(r)
        logger.warning("redact: needle seed not written (%s); the child fetches", failed)
        return None
    return r


def _apply_seed(payload: bytes) -> int:
    """Keep the seed's values as fetched by the writer at their given time, marked as vouched for; the
    number kept. The whole seed is dropped (0) if any part is malformed: an unknown version, a value too
    short to match safely, a time that is not a number or lies in the future. Never logs its content."""
    import json as _json
    import math

    why = None
    items: Dict[str, Tuple[str, float]] = {}
    try:
        doc = _json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        doc, why = None, "unparsable"
    if why is None:
        if not isinstance(doc, dict) or doc.get("v") != NEEDLE_SEED_VERSION:
            why = "unknown version"
        elif not isinstance(doc.get("items"), dict):
            why = "no item map"
    if why is None:
        now = time.monotonic()
        for item_id, pair in doc["items"].items():
            ok = (
                isinstance(pair, list)
                and len(pair) == 2
                and isinstance(pair[0], str)
                and len(pair[0].strip()) >= 6
                and isinstance(pair[1], (int, float))
                and not isinstance(pair[1], bool)
                and math.isfinite(pair[1])
                and pair[1] <= now
            )
            if not ok:
                why = "malformed item"
                break
            items[item_id] = (pair[0], float(pair[1]))
    if why is not None:
        logger.warning("redact: needle seed dropped (%s); this process fetches", why)
        return 0
    with _lock:
        for item_id, (value, fetched_at) in items.items():
            if _publish(item_id, value, fetched_at):
                _seeded.add(item_id)
        _cache["dirty"] = True
    return len(items)


def _seed_from_env() -> int:
    """At import: read the seed from the fd NEEDLE_SEED_ENV names, if it is a pipe, then close it; the
    variable is removed either way, so no child of this process inherits a stale fd number. The number
    of values kept (0: none, and this process fetches as before)."""
    import stat

    raw = os.environ.pop(NEEDLE_SEED_ENV, None)
    if raw is None:
        return 0
    try:
        fd = int(raw)
        if fd < 3 or not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise ValueError
    except (ValueError, OSError):
        # Not a pipe we were handed: not ours to read or close.
        logger.warning(
            "redact: %s does not name a seed pipe; this process fetches", NEEDLE_SEED_ENV
        )
        return 0
    chunks = []
    try:
        os.set_blocking(fd, False)  # written in full before the spawn: never wait on a writer
        size = 0
        while size <= _NEEDLE_SEED_MAX:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                chunks = []  # a writer still holds the pipe open: not a seed made by needle_seed_fd
                break
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        else:
            chunks = []
    except OSError:
        chunks = []
    finally:
        os.close(fd)
    if not chunks:
        logger.warning("redact: needle seed unreadable; this process fetches")
        return 0
    return _apply_seed(b"".join(chunks))


def patterns() -> List[Pass]:
    """The compiled patterns, re-read when the config file changes (every vault value fetched again),
    every ``_VAULT_TTL`` seconds while vault needles are configured (a value older than that fetched
    again, unless the refresher keeps them), after the refresher brings new values, and when the oldest
    kept value reaches ``_VAULT_MAX_KEEP``. A vault fetch that fails keeps that item's last good value
    until then; an item with none fails closed, and so does an unreadable or invalid config."""
    key = _config_signature()
    with _lock:
        now = time.monotonic()
        stale = _cache.get("vault") and now - _cache.get("loaded_at", 0.0) > _VAULT_TTL
        expires_at = _cache.get("expires_at")
        expired = expires_at is not None and now >= expires_at
        changed = _cache["key"] != key
        if changed or stale or expired or _cache.get("dirty"):
            _cache["key"] = None  # a failed reload leaves no compiled patterns
            _cache["dirty"] = False
            loaded = _load(refetch=changed)
            _cache["patterns"] = loaded
            _cache["vault"] = any(k.startswith("vault ") for _rx, kinds in loaded for k in kinds)
            _cache["loaded_at"] = now
            # every configured item is in _vault_values now (_vault_passes pruned the rest)
            _cache["expires_at"] = (
                min(t for _v, t in _vault_values.values()) + _VAULT_MAX_KEEP
                if _vault_values
                else None
            )
            _cache["key"] = key
        # xreview r2 #1: one item's slow fetch inside the reload can carry another, already accepted, past
        # the cap. Checked on the finished set, at return: this write fails closed, and the next call
        # fetches the over-age item again.
        expires_at = _cache.get("expires_at")
        if expires_at is not None and time.monotonic() >= expires_at:
            _cache["key"] = None
            raise SecretPatternsUnavailable(
                f"a vault needle passed the {_VAULT_MAX_KEEP:.0f} s limit while the needles reloaded"
            )
        return _cache["patterns"]


def _placeholder(kind: str, value: str) -> str:
    if kind.startswith("vault "):
        return f"[redacted {kind}]"
    if kind in _UNHASHED:
        # A configured pattern may catch a guessable value (a password), and a one-time code is
        # six digits; an unkeyed hash of either would let any reader test guesses.
        return _UNHASHED[kind]
    return f"[redacted {kind} sha256:{hashlib.sha256(value.encode()).hexdigest()[:8]}]"


# Redaction provenance: the vendor kinds whose pattern anchors at its prefix with no left boundary. A run glued
# before the prefix ("<head>ghp_…") is part of the same token as far as the text shows, and leaving it put a piece
# of a longer secret in clear against the placeholder. Such a match is taken from the start of its run instead,
# by the left boundary the sk-do-/sk- kinds already use (a character outside [A-Za-z0-9_-], a JSON escape
# "\b" "\f" "\n" "\r" "\t" "\uXXXX", a URL escape "%XX"), and to the end of its run (a run character glued after
# the match; an escape on that side starts with "\" or "%", which already end a run). A later match that starts
# inside the take joins it, so one run is one placeholder. When the take is wider than the match its kind says
# so: "<kind>cut", a lower-case word the placeholder grammar and its readers already accept. The guarded kinds (digitalocean, canvas, litellm, pat, blob) never
# start mid-run, and the structured ones (otpauth, pem, ppk) do not end a run at their start.
_WHOLE_RUN_KINDS = frozenset(
    ("anthropic", "openai", "github", "slack", "aws", "google", "notion", "jwt", "bcrypt")
)
_RUN_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
_HEX_CHARS = frozenset(string.hexdigits)


def _run_start(text: str, pos: int, floor: int) -> int:
    """Where the run that ``text[pos]`` continues starts: walk left over run characters, never below ``floor``
    (the end of the last match in this pass) and never into a JSON or URL escape: a take that ate an escape's
    letter or hex left a lone backslash, and the JSON around it no longer parsed."""
    p = pos
    while p > floor and text[p - 1] in _RUN_CHARS:
        if p - 2 >= floor and text[p - 2] == "\\" and text[p - 1] in "bfnrt":
            break
        if (
            p - 6 >= floor
            and text[p - 6] == "\\"
            and text[p - 5] == "u"
            and all(c in _HEX_CHARS for c in text[p - 4 : p])
        ):
            break
        if (
            p - 3 >= floor
            and text[p - 3] == "%"
            and text[p - 2] in _HEX_CHARS
            and text[p - 1] in _HEX_CHARS
        ):
            break
        p -= 1
    return p


def _run_end(text: str, pos: int) -> int:
    """Where the run that ``text[pos - 1]`` belongs to ends: walk right over run characters. A JSON or URL
    escape starts with "\\" or "%", neither a run character, so the walk never enters one."""
    p = pos
    while p < len(text) and text[p] in _RUN_CHARS:
        p += 1
    return p


def _sub_pass(
    combined: Any, kinds: List[str], text: str, cued: bool = False, seen: Optional[set] = None
) -> str:
    """One pattern pass: each match becomes its placeholder; a kept placeholder stays; a whole-run kind takes the
    run it starts inside (see ``_WHOLE_RUN_KINDS``). A pass that is not a compiled pattern (``_HashPass``) only
    quacks ``sub``: it keeps that call, unchanged. ``cued`` (see ``redact``) reaches the vault-hash pass only. With
    ``seen``, the kind of every match this pass REPLACES (never a placeholder it keeps; a whole-run take by its kind
    before the "cut" mark) is added to it."""
    if not isinstance(combined, re.Pattern):

        def replace(m: Any) -> str:
            if m.group("_mprkeep") is not None:
                return m.group(0)
            kind = next(k for i, k in enumerate(kinds) if m.group(f"_mpr{i}") is not None)
            if seen is not None:
                seen.add(kind)
            return _placeholder(kind, m.group(0))

        if cued and isinstance(combined, _HashPass):
            return combined.sub(replace, text, all_cued=True)
        return combined.sub(replace, text)
    out = []
    last = 0
    matches = list(combined.finditer(text))
    i = 0
    while i < len(matches):
        m = matches[i]
        i += 1
        if m.group("_mprkeep") is not None:
            # Copied with the text around it. A placeholder starts with "[" and ends with "]", neither a run
            # character, so no take walks into it from either side.
            continue
        kind = next(k for j, k in enumerate(kinds) if m.group(f"_mpr{j}") is not None)
        if seen is not None:
            seen.add(kind)
        start, end = m.start(), m.end()
        if kind in _WHOLE_RUN_KINDS:
            start = _run_start(text, start, last)
            end = _run_end(text, end)
            # A later match starting inside this take joins it (two vendor values glued into one run are one
            # take); the take then runs to the end of that match's run too, so no part of it is left out. The walk
            # runs only for a match that ends past the take (a JSON-dotted JWT can): one that ends inside it is in a
            # run already walked, and re-walking it for every glued match was quadratic (Oracle H1 on #782).
            while i < len(matches) and matches[i].start() < end:
                end = max(end, _run_end(text, matches[i].end()) if matches[i].end() > end else end)
                if seen is not None and matches[i].group("_mprkeep") is None:
                    # replaced as part of the take, so recorded (Oracle N2 on #817)
                    seen.add(
                        next(
                            k
                            for j, k in enumerate(kinds)
                            if matches[i].group(f"_mpr{j}") is not None
                        )
                    )
                i += 1
            if (start, end) != (m.start(), m.end()):
                kind += "cut"
        out.append(text[last:start])
        out.append(_placeholder(kind, text[start:end]))
        last = end
    out.append(text[last:])
    return "".join(out)


def redact(
    text: str,
    skip_hex: bool = False,
    skip_shapes: bool = False,
    skip_bytes: bool = False,
    skip_vault_hash: bool = False,
    cued: bool = False,
) -> str:
    """``text`` with every secret-shaped run replaced by its placeholder. ``skip_hex=True`` skips
    only the #619 ``hex`` shape, and is used only for a whole-hex value under a metadata key that
    names a digest or an id (a content hash for dedup); every other rule still applies.
    ``skip_shapes=True`` skips the broad #619 shapes (token, hex, quoted) and nothing else, and
    ``skip_bytes=True`` skips the byte-array rule (#746) and nothing else; both are used only for
    one identifier in an identity metadata field (``_redact_metadata``).
    ``skip_vault_hash=True`` skips only the vault-hash pass; it is used only for a typed metadata
    value (``_typed_value``: a timestamp, a content hash). ``cued=True`` makes the whole text credential context for
    the vault-hash pass (a context-only value is taken anywhere in it); it is used only for a value under a
    credential-named metadata key (``_credential_key``)."""
    return _redact_with(patterns(), text, skip_hex, skip_shapes, skip_bytes, skip_vault_hash, cued)


def _redact_with(
    passes: List[Pass],
    text: str,
    skip_hex: bool = False,
    skip_shapes: bool = False,
    skip_bytes: bool = False,
    skip_vault_hash: bool = False,
    cued: bool = False,
    seen: Optional[set] = None,
) -> str:
    """:func:`redact` with the given pattern passes, for a caller that must not cause ``patterns()``'s vault
    fetches; every other rule runs the same. With ``seen``, the kind of every match a pass replaces is added to it
    (see ``_sub_pass``): the run's own record, which ``vault_hits`` reads."""
    if not text:
        return text
    names = _FileNames(text)  # of the text before any rule changes it
    # Before anything else: a placeholder can break the JSON (one for a byte array or a bare number has no quotes), and
    # then the walk no longer reads the unit. Only what is under a webhook key: a text rule can stop inside a longer
    # secret (at a comma), and the passes below would not know what is left of it.
    clean = _redact_webhook_json(text, text_rules=False)
    hashed = clean  # the text as the hash pass last read it
    for combined, kinds in passes:
        if isinstance(combined, _HashPass):
            if skip_vault_hash:
                continue
            hashed = clean
        clean = _sub_pass(combined, kinds, clean, cued, seen)
    # The vault-hash pass looks up whole tokens, and the rules after it can cut one: the code and PIN rules take a
    # digit run with letters glued after it ("code 482113<value>" is one token to the hash pass, then
    # "[redacted code]<value>"), which leaves a listed value standing alone, raw, for a second redact() to take.
    # Its own hits count too: it blanks placeholders before it reads a cue, so once a strong listed value is a
    # placeholder, a cue before it reaches a context-only value after it ("password <strong> <context-only>").
    # So whenever the text changed since the hash pass last read it (by a later rule or by its own hits), it runs
    # again, in the rounds below, until it finds nothing new; text with no hit and no later change (most writes)
    # costs nothing more.
    hash_passes = [
        (combined, kinds)
        for combined, kinds in passes
        if isinstance(combined, _HashPass) and not skip_vault_hash
    ]
    clean = _redact_codes(clean)
    if not skip_bytes:
        clean = _redact_byte_arrays(clean)
    # Named values are judged partly by distance (a field's braces, a vault item's marker), and
    # replacing one value moves its neighbours closer. Each pass only adds placeholders (one is
    # never replaced), so passes repeat until nothing changes. A cascade that has not settled by
    # the cap fails closed: one wide pass judges by presence anywhere in the text, not distance,
    # which redacts a superset and is itself a fixed point. Either way a second redact() changes
    # nothing.
    # The passes after the assignments (bare key values, webhook ids, shapes) can make a list the assignments
    # rejected readable: a long reference shortened to a placeholder fits the reference form, an encoded run that
    # broke a list item becomes a placeholder item (xreview r8 of #717). A shortened run can also bring a byte
    # array's name within its look back, so the byte arrays run again after the shapes; their placeholders hold no
    # byte value, so a later round finds nothing new for them either. So when one of them changes the text, the
    # assignments run again on the result, until a round in which the later passes change nothing: then the
    # assignments are settled and so are they. Their placeholders hold no long run, no digit after a webhook label
    # and no 28-character id, so a later round finds nothing new for them; two rounds settle it, and the cap is a
    # backstop: were it reached, every rule has still run on the text, but a second redact() could take more.
    # The fixed point is for the built-in rules. A configured pattern is matched first, once, and one written to
    # match a placeholder (``password=\[redacted assignment\]``) takes it on a second call; that holds on the scalar
    # rule as much as on lists (xreview r9 of #717), and is why configured patterns are kept to a credential's shape.
    for _ in range(_LATE_ROUNDS):
        for _ in range(_ASSIGNMENT_PASSES):
            again = _redact_assignments(clean)
            if again == clean:
                break
            clean = again
        else:
            clean = _redact_assignments(clean, wide=True)
        settled = clean
        clean = _redact_bare_key_values(clean)
        clean = _redact_webhook_json(clean)
        clean = _redact_pin_prose(clean)
        if not skip_shapes:
            clean = _redact_shapes(clean, skip_hex, names)
        if not skip_bytes:
            clean = _redact_byte_arrays(clean)
        if hash_passes and clean != hashed:
            hashed = clean
            for combined, kinds in hash_passes:
                clean = _sub_pass(combined, kinds, clean, cued, seen)
        if clean == settled:
            break
    return text if clean == text else clean


_ASSIGNMENT_PASSES = 8
_LATE_ROUNDS = 4


def vault_hits(text: str) -> List[str]:
    """The labels of the vault kinds (``vault <label>``) that ``redact(text)`` replaces, sorted and unique: the
    answer to "does this text hold a vault value", from the same passes in the same order as ``redact()``, and
    never a value. A caller used to count ``[redacted vault …]`` markers before and after ``redact()``; that held
    only while no pass matched inside or across an existing placeholder, and "the text changed" cannot tell a vault
    value from a credential shape (claude-config#160). Raises as ``redact()`` does when the vault cannot be read.
    Only these passes can produce a vault label: the later rules (codes, assignments, shapes, byte arrays) write
    placeholders of their own kinds. A vault value an earlier pass already took (a vendor-shaped token, a webhook
    id) is no hit, because ``redact()`` files it under that pass's kind, not the vault's."""
    passes = patterns()
    if not text:
        return []
    seen: set = set()
    _redact_with(passes, text, seen=seen)
    return sorted({k[len("vault ") :] for k in seen if k.startswith("vault ")})


# A bare ``key`` or ``access`` name is too common to be a secret name (``sort(key=…)``, ``key: value``
# in prose), so _SECRET_NAME leaves it; but a long random-looking value right after one is a
# credential: ``spire key=<word-slug-and-digits>``, a share link's ``?access=<uuid>`` (W9, 2026-12-03:
# three such values in a live transcript were redacted by PATCH and re-filed by the next mine). Only
# a whole run of 28-40 from [A-Za-z0-9-] holding a letter AND a digit, with 8+ distinct characters,
# and not a 40-hex git sha, is taken; the name must stand alone (not "monkey", "api.key", "my-key").
_BARE_KEY_VALUE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?i:key|access)(?:\\?[\"'])?[ \t]*[=:][ \t]*(?:\\?[\"'])?"
    r"(?P<v>(?![0-9a-fA-F]{40}(?![A-Za-z0-9_-]))"
    r"(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*[0-9])[A-Za-z0-9-]{28,40})(?![A-Za-z0-9_\-])"
)


def _redact_bare_key_values(text: str) -> str:
    if "=" not in text and ":" not in text:
        return text

    def replace(m: re.Match) -> str:
        v = m.group("v")
        if len(set(v)) < _SHAPE_MIN_DISTINCT:
            return m.group(0)
        return m.group(0)[: m.start("v") - m.start()] + ASSIGNMENT_PLACEHOLDER

    return _BARE_KEY_VALUE.sub(replace, text)


# A webhook id beside the words that name it (2026-12-13: Home Assistant's "Device(s) with webhook id(s) <id>"
# error reached a transcript cut to a 22-hex fragment by a probe's `cut -c`; the whole 64-hex id is caught by the
# hex shape, the fragment was not, and a webhook id is a bearer credential: whoever holds it can call the hook).
# Two text rules (#692, narrowed by the lead after nine review rounds); JSON is parsed first (_redact_webhook_json,
# below), and these rules run on what is not JSON and on the decoded strings inside JSON:
# (A) An assignment: the label (quoted or not), then ":" or "=". A quoted value goes up to its closing quote; a
#     backslash-escaped quote inside it does not close it, a newline does (not one escaped in JSON).
#     An unquoted scalar goes up to the next blank, comma, semicolon, quote, backslash, bracket or brace, and so does
#     each further scalar after ", " that holds a digit. A quoted key with an unquoted value gets the placeholder in
#     its own quotes, so JSON stays valid.
#     A value that opens "[" or "{" is not read here; a YAML "!secret <name>" reference is left.
# (B) Prose: the label, then blanks only. The next blank-delimited token goes if it holds a digit, and so does each
#     further token after one that ends in "," (HA lists several ids that way); "webhook id(s) are not registered"
#     passes through.
_WEBHOOK_LABEL = re.compile(
    # the left boundary also refuses "-" and ".", so "not-webhook_id" and "x.webhook_id" are not labels (r10)
    r"(?<![A-Za-z0-9_.-])(?i:webhook[ _-]?ids?(?:\(s\))?|local[ \t]+webhook)(?![A-Za-z0-9_])"
    # one separator that cannot split a run of blanks two ways (xreview r1 on #692: "[ \t]*[=:]?[ \t]*" backtracked
    # quadratically, 6 s on "webhook id" + 10,000 spaces + "!")
    r"(?P<q1>\\?[\"'])?(?:(?P<asg>[ \t]*[=:][ \t]*)|[ \t]+)(?P<q2>\\?[\"'])?"
)
# A quoted value's body: no alternative can match the same text two ways, so the scan is linear. Inside a JSON string
# (the quote written \"), the body ends at the next \" or at a bare " (the outer string's end).
_WEBHOOK_QUOTED_BODY = {
    '"': re.compile(r'(?:[^"\\\n]|\\[^\n])*'),
    "'": re.compile(r"(?:[^'\\\n]|\\[^\n])*"),
    '\\"': re.compile(r'(?:[^"\\\n]|\\[^"\n])*'),
    "\\'": re.compile(r"(?:[^'\\\n]|\\[^'\n])*"),
}
_WEBHOOK_SCALAR = re.compile(r"[^\s,;\"'\\\[\]{}]+")
_WEBHOOK_LIST_SEP = re.compile(r",[ \t]*")
# A prose id token: id and base64 characters only, so it stops at a quote, backslash, bracket, brace, comma, semicolon
# or paren and leaves the structure around it (xreview r10 on #692: {"message":"webhook id 4217"} lost its quote).
_WEBHOOK_TOKEN = re.compile(r"[A-Za-z0-9_+/=.-]+")


# (start, end, new): put new in place of text[start:end]; a list of edits is in text order
_Edit = Tuple[int, int, str]


def _webhook_scalar_end(text: str, i: int) -> int:
    """End of an unquoted assigned value at i (rule A); == i when there is none to redact."""
    if text.startswith("!secret", i):
        return i
    m = _WEBHOOK_SCALAR.match(text, i)
    if m is None:
        return i
    end = m.end()
    while (sep := _WEBHOOK_LIST_SEP.match(text, end)) is not None:
        nxt = _WEBHOOK_SCALAR.match(text, sep.end())
        if nxt is None or not any(c.isdigit() for c in nxt.group(0)):
            break
        end = nxt.end()
    return end


def _webhook_prose_end(text: str, i: int) -> int:
    """End of the id token(s) starting at i (rule B); == i when the next token holds no digit."""
    end, j = i, i
    while (tok := _WEBHOOK_TOKEN.match(text, j)) is not None and any(
        c.isdigit() for c in tok.group(0)
    ):
        end = tok.end()
        sep = _WEBHOOK_LIST_SEP.match(text, end)
        if sep is None:
            break
        j = sep.end()
    while end > i and text[end - 1] == ".":
        end -= 1  # a full stop after the last id stays; , ; ! ? ) never enter a token
    return end


def _webhook_text_edits(text: str) -> List[_Edit]:
    """The two text rules on ``text`` (no JSON parse); see above."""
    edits: List[_Edit] = []
    if "webhook" not in text.lower():
        return edits
    pos = 0
    while (m := _WEBHOOK_LABEL.search(text, pos)) is not None:
        q1, q2, pos = m.group("q1"), m.group("q2"), m.end()
        if q2:
            end = _WEBHOOK_QUOTED_BODY[q2].match(text, pos).end()
            if m.group("asg") is None and not any(c.isdigit() for c in text[pos:end]):
                continue  # prose quotes a word: the digit rule holds there too ('webhook id "disabled"', r10)
        elif m.group("asg") is not None:
            end = _webhook_scalar_end(text, pos)
        else:
            end = _webhook_prose_end(text, pos)
        if end <= pos:
            continue
        value = q1 + ASSIGNMENT_PLACEHOLDER + q1 if (q1 and not q2) else ASSIGNMENT_PLACEHOLDER
        if text[pos:end] != value:
            edits.append((pos, end, value))
        pos = end
    return edits


def _apply_edits(text: str, edits: List[_Edit]) -> str:
    out, pos = [], 0
    for start, end, new in edits:
        out += (text[pos:start], new)
        pos = end
    return "".join(out) + text[pos:]


def _scan_webhook_ids(text: str) -> str:
    return _apply_edits(text, _webhook_text_edits(text))


# JSON first. The text rules above read a JSON value only as far as its first bracket, quote or escape, and
# every edge of that (nested lists, \" inside strings, JSON stored in a string) took a round of patches on the parked
# branch feat/redact-webhook-json-scan. A real parse has none of those edges: a line (or the whole text) that parses
# as a JSON object or array is walked, and every key, string and number under a webhook key is replaced. Only the
# characters of the id itself change: writing the whole unit back would spell its other strings out ("\\u0031" as "1"),
# and a secret or a PIN can then read as an exempt identifier (CodeRabbit on #730). Whatever does not parse, or passes
# a cap, goes to the text rules, which read a decoded string as they read a plain line, except that an escaped newline
# does not end a quoted value. A value main took only through how the line was escaped can stay where labels follow one
# another ("webhook id: webhook_id = X", which main leaves in a plain log as well) or a quote is left open. (What counts
# as a label is better: raw, "\\nwebhook_id" reads "nwebhook_id".)
# a key that ends in a webhook label ("Device with webhook id"), with the text rules' left boundary, so the JSON path
# takes every value the text rules took after such a key, and "not-webhook_id" or "webhook_id_suffix" stay out
_WEBHOOK_KEY = re.compile(
    r"(?<![A-Za-z0-9_.-])(?i:webhook[ _-]?ids?(?:\(s\))?|local[ \t]+webhook)\Z"
)
_WEBHOOK_JSON_MAX = 4 * 1024 * 1024  # characters in one parsed unit
_WEBHOOK_JSON_DEPTH = 64  # containers, counted through JSON stored in strings
_WEBHOOK_JSON_LEVELS = 4  # JSON in a string in a string ...
# any run of backslashes before "u": inside JSON in a string the escape is escaped again ("\\\\u0077"); it starts only at
# the first backslash of a run, so a long run without a "u" is scanned once, not once per backslash
_JSON_U_ESCAPE = re.compile(r"(?<!\\)\\+u([0-9a-fA-F]{4})")
# a string (its body has one way to match, so the scan is linear), a bracket or a comma, or a number or a literal
_JSON_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{},]|[^\s\[\]{},:"]+')
# an escape in a JSON string: each is one character of the value, a surrogate pair too
_JSON_ESCAPE = re.compile(
    r"\\(?:u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|[^u])"
)


class _TooDeep(Exception):
    pass


def _refuse_json_constant(name: str) -> Any:
    raise ValueError(name)  # NaN and Infinity are not JSON: such a unit goes to the text rules


def _is_json_document(text: str) -> bool:
    """Whether ``text`` is a JSON object or array (False also when it is too big, or nested past the parser)."""
    if len(text) > _WEBHOOK_JSON_MAX or text.strip()[:1] not in ("{", "["):
        return False
    try:
        json.loads(text, parse_int=str, parse_float=str, parse_constant=_refuse_json_constant)
    except (ValueError, RecursionError):
        return False
    return True


def _mentions_webhook(text: str) -> bool:
    """Whether ``text`` says webhook, in any case, also when spelled with JSON \\u escapes ("\\u0077ebhook_id"), whose
    own backslash can be an escape in JSON inside a string ("\\u005cu0077"): one more decode per level the walk reads."""
    for _ in range(_WEBHOOK_JSON_LEVELS + 1):
        if "webhook" in text.lower():
            return True
        if "\\u" not in text:
            return False
        text = _JSON_U_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
    return "webhook" in text.lower()


def _in_json_string(raw: str, edits: List[_Edit]) -> List[_Edit]:
    """``edits`` on the value of a JSON string, as edits on ``raw``, the string's body as written."""
    at, ends = [], []  # for each escape: its index in the value, and where it ends in raw
    for n, m in enumerate(_JSON_ESCAPE.finditer(raw)):
        at.append(m.start() if n == 0 else at[-1] + 1 + m.start() - ends[-1])
        ends.append(m.end())

    def source(i: int) -> int:
        k = bisect.bisect_left(at, i) - 1  # the last escape before i
        return i if k < 0 else ends[k] + i - at[k] - 1

    return [
        (source(start), source(end), json.dumps(new, ensure_ascii=False)[1:-1])
        for start, end, new in edits
    ]


def _webhook_string_edits(
    raw: str, value: str, text_rules: bool, depth: int, level: int
) -> List[_Edit]:
    """A string outside any webhook key: JSON in it is walked, anything else goes through the text rules."""
    if not _mentions_webhook(value):
        return []
    edits = None
    if level < _WEBHOOK_JSON_LEVELS:
        edits = _webhook_json_edits(value, text_rules, depth + 1, level + 1)
    if edits is None:
        # A newline here was an escape in the line as written, which does not end a quoted value there. A vertical tab in
        # its place keeps every index and still ends an unquoted one, so the next line of a log stays.
        edits = _webhook_text_edits(value.replace("\n", "\v")) if text_rules else []
    return _in_json_string(raw, edits) if edits else []


def _webhook_json_edits(
    text: str, text_rules: bool, depth: int = 0, level: int = 0
) -> Optional[List[_Edit]]:
    """The edits that replace every key, string and number under a webhook key of the JSON document ``text``, and with
    ``text_rules`` what the text rules find in its other strings. None when ``text`` is not one, or is too big. true,
    false, null and "" are not ids and are kept."""
    if not _is_json_document(text):
        return None
    edits: List[_Edit] = []
    stack: List[Tuple[bool, bool]] = []  # the open containers: (an object, under a webhook key)
    under = is_key = False  # of the next value: under a webhook key; an object key
    for m in _JSON_TOKEN.finditer(text):
        token, start, end = m.group(0), m.start(), m.end()
        if token in ("]", "}"):
            stack.pop()
            continue
        if token == ",":
            is_key, under = stack[-1]
            continue
        if depth + len(stack) > _WEBHOOK_JSON_DEPTH:
            raise _TooDeep
        if token in ("[", "{"):
            is_key = token == "{"
            stack.append((is_key, under))
        elif token[0] == '"':
            raw = token[1:-1]
            value = json.loads(token) if "\\" in raw else raw
            if under:
                if value:  # "" is not an id
                    edits.append((start + 1, end - 1, ASSIGNMENT_PLACEHOLDER))
            else:  # JSON in a key is not walked, only read by the text rules
                at_level = _WEBHOOK_JSON_LEVELS if is_key else level
                for a, b, new in _webhook_string_edits(
                    raw, value, text_rules, depth + len(stack), at_level
                ):
                    edits.append((start + 1 + a, start + 1 + b, new))
            if is_key:
                under, is_key = under or _WEBHOOK_KEY.search(value) is not None, False
        elif under and token not in ("true", "false", "null"):
            edits.append((start, end, '"' + ASSIGNMENT_PLACEHOLDER + '"'))
    return edits


def _redact_webhook_json(text: str, text_rules: bool = True) -> str:
    """``text`` with its webhook ids replaced, and every other character as it was. ``text_rules=False`` takes only what
    is under a webhook key in a JSON unit."""
    if not _mentions_webhook(text):
        return text

    def unit(part: str) -> Optional[str]:
        """None when the text rules must take ``part`` (not JSON, or past a cap)."""
        try:
            edits = _webhook_json_edits(part, text_rules)
        except _TooDeep:
            return None
        return None if edits is None else _apply_edits(part, edits)

    if "\n" in text.strip():
        whole = unit(text)  # one document over several lines (pretty-printed)
        if whole is not None:
            return whole
    out = []
    for line in text.split("\n"):
        if _mentions_webhook(line):
            done = unit(line)
            line = done if done is not None else _scan_webhook_ids(line) if text_rules else line
        out.append(line)
    return "\n".join(out)


# A one-time code beside the words that say what it is, either way round: "G-482913 is your Google
# verification code", "Your sign-in code is 482913", "Security code: 4829" (2026-11-08: a Google
# sign-in code was mined). Only the digits are replaced, with no hash: six digits are easy to
# guess. A code in other prose passes through.
_CODE_WORD = r"(?:verification|sign-?in|log-?in|security|confirmation|one-time|access|auth|2fa|otp)"
_CODE = re.compile(
    r"(?i:(?:(?<=G-)|(?<![0-9\-]))(?P<a>[0-9]{4,8})[ \t]+is[ \t]+your[ \t]+(?:[a-z0-9]+[ \t]+){0,3}"
    + _CODE_WORD
    + r"[ \t]+code"
    + r"|"
    + _CODE_WORD
    + r"[ \t]+code(?:[ \t]+is)?[ \t]*(?:[:=][ \t]*)?(?:G-)?(?P<b>[0-9]{4,8})(?![0-9]))"
)
CODE_PLACEHOLDER = "[redacted code]"


def holds_redaction(value: str) -> bool:
    """True when ``value`` holds the text every redaction placeholder starts with ("[redacted", any case): a stored
    path that may be another path's rewritten form (#815). A superset of what the boundary writes, so a path that
    could be one is never read as plainly its own."""
    return "[redacted" in value.lower()


# A key written as a byte-array literal (2026-12-18: a firmware mesh key as a Rust ``[u8; 32]`` sat raw in three
# drawers): no shape sees it, each element being one to four characters. An array of _BYTES_MIN or more byte values,
# _BYTES_MIN_DISTINCT or more of them distinct, in [] or {}, with whitespace and comments (# ..., // ..., /* ... */ up
# to 256 characters) allowed around each comma, is redacted when the NAME of the array is a key name
# (_bytes_named_key). A byte value is 0-255 in decimal (leading zeros allowed), 0x hex, C octal (0377), Rust 0o or 0b
# (with _ separators), with an optional sign (Java bytes, i8), an optional u8, i8 or U suffix and an optional cast
# ((byte), (uint8_t) ...); distinct is counted by spelling, so a mix of spellings only counts more.
# Where text can be read two ways, every reading is tried and the one that redacts more wins.
# The name is found in the statement before the array: bracket, generic and paren groups and comments dropped (a #
# comment with or without a space after the #, but not a C preprocessor line such as #define; a Rust attribute,
# #[...] or #![...], is dropped as a group), cut at the last ; { or }, up to _BYTES_LOOKBACK characters back. A line
# break does not cut it, so "GROUP_KEY =" or "apiKey": names the array with a comment line between them, a ":" or "="
# inside that comment not taken for the operator. The operator is the last = := => or label colon in it; a path
# separator (alloc::vec::Vec) is never one:
# - a declaration (= := =>): the left side is read whole and, when it holds a single colon, cut at its last one (a
#   "name: type" annotation, its type on that line or the next; or the colon of a statement above, x: int = 1 then
#   GROUP_KEY =). In each reading the last word and the last word that is no declaration word (const, static,
#   PROGMEM, __attribute__, private ...) are candidates, and any key name among them names the array: so
#   "let secret: std::vec::Vec<u8> =", "private = [" and "uint8_t key[16] PROGMEM = {" are named. Whatever is right
#   of the operator (vec!, bytes(, new byte[], a + ...) does not matter;
# - a label (: or no operator, as in JSON, YAML or prose): either of the last two words or quoted keys on the
#   label's own line, after its last comma, less trailing connectors (is, was ...). So "GROUP_KEY prefix: [" and
#   "GROUP_KEY was [" are named, and in {"secret": 0, "pixels": [ the array's name is "pixels", not "secret".
# A name is a key name when one of its segments (split at _ - . spaces and camelCase) is a key word (key, secret,
# psk, seed, salt, token, password, cred, priv ..., _BYTES_KEY_WORDS) or ends in key, secret or token (groupkey). So
# "apiKey": [ and signingKey = [ are named, and keyboard_image = [ or a CRC_TABLE = [ after prose that says "key"
# are not. Without a key name an array stays: lookup tables, pixels and glyphs are byte arrays too.
# Bounds in the safe direction (pinned by tests): a statement that ended at a line break still names the array on
# the next line (key = "public" then [0, 1, ...] is two statements in Python, but the same text indexes the string
# in JavaScript, and a C++ brace initialiser often opens on the next line); a type holding a key word names the
# array (let table: KeyTable = [); a name ending in "key" (monkey_patch_count) is a key name.
# The span: the values through the closing bracket. An array cut short by text that is not a byte value (16 as u8, a
# name) runs on to its own closing bracket, nesting counted and brackets inside comments and quoted literals of up
# to 256 characters not counted, within _BYTES_TAIL_MAX characters, else to the end of that line. A quote is read
# both as a literal and, when it starts a word and does not close at its end, as a Rust lifetime ('a, 'static); the
# later end wins. So when the closing bracket is within _BYTES_TAIL_MAX characters, a valid prefix is never
# redacted with the rest of the secret left after it. An ellipsis (... or the one-character form) elides values: an
# array that closes after it is redacted through the closer, and only when no closer follows within the bound is
# the quote taken as cut short, the prefix redacted and the ellipsis kept. A quote that stops at the end of the text
# keeps that ending. Not matched (the bound): an array of fewer than _BYTES_MIN values (up to 7 bytes stay
# visible), a key name further back than the statement (one brought nearer by a shortened run is found in the same
# call: redact() runs this rule again after the shapes), an array spelled as a string ("\x01\x02"), base64 or a hex
# string (the shapes see some of those), and a comment longer than 256 characters inside the array (each comment is
# bounded at 256 characters so that a failed match does not rescan an unbounded comment per opener; the whitespace
# gaps are not bounded, and a long one after many openers, like a long line comment after "key = [# " repeated, is
# measured by the scaling tests, family by family).
_BYTES_CAST = r"(?:\(\s*(?:unsigned\s+char|signed\s+char|u?int8_t|byte|char|u8|i8)\s*\)\s*)?"
_BYTE_VALUE = (
    _BYTES_CAST + r"-?(?:0[xX][0-9A-Fa-f]{1,2}|0[oO][0-7]{1,3}|0[bB][01_]{1,9}|0[0-7]{1,3}"
    r"|0*(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9]))(?:_?[ui]8|[uU])?(?![0-9A-Za-z])"
)
_BYTES_NUMBER = re.compile(
    r"(?<![A-Za-z0-9_])-?(?:0[xX][0-9A-Fa-f]+|0[oO][0-7]+|0[bB][01_]+|[0-9]+)"
)
_BYTES_MIN = 8
_BYTES_MIN_DISTINCT = 5
_BYTES_LOOKBACK = 256
_BYTES_TAIL_MAX = 4096
_BYTES_COMMENT = r"(?:#[^\n]{0,256}(?![^\n])|//[^\n]{0,256}(?![^\n])|/\*(?:[^*]|\*(?!/)){0,256}\*/)"
_BYTES_GAP = r"(?:\s|" + _BYTES_COMMENT + r")*"
_BYTE_ARRAY = re.compile(
    r"[\[{]"
    + _BYTES_GAP
    + _BYTE_VALUE
    + r"(?:"
    + _BYTES_GAP
    + ","
    + _BYTES_GAP
    + _BYTE_VALUE
    + r"){%d,}" % (_BYTES_MIN - 1)
    + r"(?:"
    + _BYTES_GAP
    + r",)?(?:"
    + _BYTES_GAP
    + r"[\]}])?"
)
_BYTES_GAP_RX = re.compile(_BYTES_GAP)
_BYTES_COMMENT_RX = re.compile(_BYTES_COMMENT)
_BYTES_KEY_WORDS = frozenset(
    "key keys secret secrets psk seed seeds salt token tokens password passwords passwd pwd pass passphrase cred "
    "creds credential credentials priv private privkey nonce hmac".split()
)
_BYTES_DECL_WORDS = frozenset(
    "const static volatile final readonly mut pub let var auto constexpr inline extern unsigned signed private "
    "public protected progmem attribute __attribute__ aligned packed section used alignas".split()
)
_BYTES_CONNECTORS = frozenset("is was are were reads equals of as now then".split())
_BYTES_OP = re.compile(r"=>|:=|(?<![=!<>:])=(?!=)|(?<!:):(?![:=])")
_BYTES_TAIL_COMMENT = r"//[^\n]{0,256}|#[^\n]{0,256}|/\*(?:[^*]|\*(?!/)){0,256}\*/"
_BYTES_TAIL_LITERAL = r"\"(?:\\.|[^\"\\\n]){0,256}\"|'(?:\\.|[^'\\\n]){0,256}'"
_BYTES_TAIL_TOKEN = re.compile(_BYTES_TAIL_COMMENT + "|" + _BYTES_TAIL_LITERAL + r"|[\[\]{}]")
# the second reading of a quote: one that starts a word and does not close at its end is a Rust lifetime ('a, 'static)
_BYTES_TAIL_LIFETIME = r"'[A-Za-z_]\w*(?![\w'])"
_BYTES_TAIL_TOKEN_LT = re.compile(
    _BYTES_TAIL_COMMENT + "|" + _BYTES_TAIL_LIFETIME + "|" + _BYTES_TAIL_LITERAL + r"|[\[\]{}]"
)
_BYTES_GROUP = re.compile(
    r"#!?\[[^\[\]]*\]|\[[^\[\]]*\]|<[^<>]*>|\([^()]*\)|/\*.*?\*/|//[^\n]*"
    r"|(?<!\S)#(?!!?\[|(?:define|undef|include|if|ifdef|ifndef|elif|else|endif|pragma|error|warning|line)\b)[^\n]*",
    re.S,
)
_BYTES_ANNOTATION = re.compile(r"(?<!:):(?!:)")  # a single colon: never one of a :: path
_BYTES_WORD = re.compile(r"\"[^\"\n]{1,128}\"|'[^'\n]{1,128}'|[A-Za-z_][A-Za-z0-9_]*")
_BYTES_SEGMENT = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")


def _bytes_key_name(name: str) -> bool:
    for seg in _BYTES_SEGMENT.findall(name):
        s = seg.lower()
        if s in _BYTES_KEY_WORDS or (len(s) > 3 and s.endswith(("key", "keys", "secret", "token"))):
            return True
    return False


def _bytes_named_key(text: str, start: int) -> bool:
    """Whether the array at ``start`` is named by a key name (see _BYTE_ARRAY)."""
    stmt = text[max(0, start - _BYTES_LOOKBACK) : start]
    for _ in range(8):  # innermost groups first; each round removes one level
        reduced = _BYTES_GROUP.sub(" ", stmt)
        if reduced == stmt:
            break
        stmt = reduced
    stmt = stmt.rstrip()
    stmt = stmt[max(stmt.rfind(c) for c in ";{}") + 1 :]
    ops = list(_BYTES_OP.finditer(stmt))
    if ops and ops[-1].group(0) != ":":
        # Each reading is tried, and a key name in any of them names the array (the safe direction): the whole
        # left side, and the part before its last single colon (a "name: type" annotation, its type on the same line
        # or the next; or a statement above, x: int = 1); in each, the last word and the last that is no
        # declaration word (private = [ is named by private, uint8_t key[16] PROGMEM = { by key).
        left = stmt[: ops[-1].start()]
        parts = [left]
        cuts = list(_BYTES_ANNOTATION.finditer(left))
        if cuts:
            parts.append(left[: cuts[-1].start()])
        for part in parts:
            words = _BYTES_WORD.findall(part)
            plain = [w for w in reversed(words) if w.lower() not in _BYTES_DECL_WORDS][:1]
            if any(_bytes_key_name(w) for w in words[-1:] + plain):
                return True
        return False
    left = (stmt[: ops[-1].start()] if ops else stmt).rstrip()
    left = left[left.rfind("\n") + 1 :]  # the label's own line
    left = left[left.rfind(",") + 1 :]  # the array's own field, not the one before it
    words = _BYTES_WORD.findall(left)
    while words and words[-1].lower() in _BYTES_CONNECTORS:
        words.pop()
    return any(_bytes_key_name(w) for w in words[-2:])


def _bytes_tail(text: str, m: re.Match) -> int:
    """Where the redacted span of the array matched by ``m`` ends (see _BYTE_ARRAY)."""
    end = m.end()
    if text[end - 1] in "]}":
        return end
    rest = _BYTES_GAP_RX.match(text, end).end()
    if rest >= len(text):
        return end  # a quote cut short at the end of the text
    opener = text[m.start()]
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    # an ellipsis: a quote cut short on purpose, when no closer follows it
    cut_short = text.startswith(("...", "\u2026"), rest)
    readings = [_BYTES_TAIL_TOKEN]
    # a quote in the tail is a literal or a Rust lifetime: both readings are made
    if text.find("'", end, end + _BYTES_TAIL_MAX) >= 0:
        readings.append(_BYTES_TAIL_TOKEN_LT)
    ends = []
    for token in readings:
        close = _bytes_close(text, end, opener, token)
        ends.append(close if close > 0 else end if cut_short else line_end)
    return max(ends)  # the later end: the one that leaves fewer values in clear


def _bytes_close(text: str, end: int, opener: str, token: re.Pattern) -> int:
    """Where the array's own closer ends, read with ``token``, or -1 when none is within _BYTES_TAIL_MAX."""
    closer = "]" if opener == "[" else "}"
    depth = 1
    for b in token.finditer(text, end, min(len(text), end + _BYTES_TAIL_MAX)):
        c = b.group(0)
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if not depth:
                return b.end()
    return -1


def _bytes_candidate(text: str, i: int) -> "re.Match | None":
    """The byte array opening at ``i`` when the byte pass would redact it on its own, else None."""
    n = _BYTE_ARRAY.match(text, i)
    if not n:
        return None
    found = _BYTES_NUMBER.findall(_BYTES_COMMENT_RX.sub(" ", n.group(0)))
    if len({v.lower().replace("_", "") for v in found}) < _BYTES_MIN_DISTINCT:
        return None
    return n if _bytes_named_key(text, i) else None


_BYTES_OPENER = re.compile(r"[\[{]")


def _bytes_extend(text: str, lo: int, end: int) -> int:
    """``end``, moved past every named array whose opener the span ``[lo, end)`` takes in.

    A tail read that found no closer runs to the end of its line (``_bytes_tail``), and that can take in the
    opener of the next named array while its values stay on the following lines; the scan then resumes after
    the opener and never finds that array (post-merge review of #746: ``'b [ c'`` in a conflicting tail).
    The span grows to that array's own end instead, so it only ever covers more. Every opener inside the
    span is tried once, in one forward pass with no budget: openers in a comment or a string cannot use up
    a count and hide the array after them (review of the follow-up, round 1). An unnamed array does not
    grow the span. This is not a nested-array parser: the original array's own raw tail (#767) is unchanged."""
    i = lo
    while True:
        o = _BYTES_OPENER.search(text, i, end)
        if o is None:
            return end
        n = _bytes_candidate(text, o.start())
        if n is not None:
            end = max(end, _bytes_tail(text, n))
        i = o.start() + 1


def _redact_byte_arrays(text: str) -> str:
    if "[" not in text and "{" not in text:
        return text
    out, pos, scan = [], 0, 0
    while True:
        m = _BYTE_ARRAY.search(text, scan)
        if not m:
            break
        scan = m.end()
        found = _BYTES_NUMBER.findall(_BYTES_COMMENT_RX.sub(" ", m.group(0)))
        # distinct by spelling: a mix of spellings only counts more
        values = {v.lower().replace("_", "") for v in found}
        if len(values) < _BYTES_MIN_DISTINCT or not _bytes_named_key(text, m.start()):
            continue
        end = _bytes_extend(text, m.end(), _bytes_tail(text, m))
        out.append(text[pos : m.start()])
        out.append(_placeholder("bytes", text[m.start() : end]))
        pos = scan = end
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


def _redact_codes(text: str) -> str:
    if "code" not in text.lower():
        return text
    out, pos = [], 0
    for m in _CODE.finditer(text):
        start, end = m.span("a") if m.group("a") is not None else m.span("b")
        out.append(text[pos:start])
        out.append(CODE_PLACEHOLDER)
        pos = end
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


# A PIN in prose (2026-12-24, row f295c831: a renewal notice read in a session printed a city account
# number and its PIN as sentences, which the PIN-name rule, "PIN: 4821" / "pin=4821", does not take).
# The word is "PIN" or "Pin" (also "PIN No."/"PIN #"), "PIN number"/"PIN code" or "passcode" in any case; a
# lower-case "pin" alone is left (a header pin). The word takes EVERY run on both sides of it (#809's
# xreview r1-r6 found the same secret on either side, in tables, after a notice line, after an account
# number): before it, back to the start of its paragraph; after it, through its paragraph and the next
# one ("Your PIN is shown below.", a blank line, "**4821**"). Each side reads at most _PIN_GAP characters
# of content; whitespace (real or escaped in a raw JSONL line), table punctuation, the characters a separator is
# made of, digits and placeholders already written ("[redacted code]") cost nothing, the same on both sides
# (CodeRabbit on #812), so a second pass sees the same windows.
# Inside a window every digit group is taken; outside them, a run is 4+ digits in all, one separator between groups
# (see _PIN_SEP). An account number, after its
# label or before "is your account number", is taken only beside a PIN word (within _PIN_PAIR_REACH
# characters of content either side): alone it is an order or bill number and stays. Only the digits are
# replaced, with no hash, as for a one-time code: a PIN is guessable. Bound in the safe direction: any run
# in those windows is replaced, years and amounts included ("In 2024 I changed my PIN", "Your PIN is
# 4821.", a blank line, "Rent is 1500.", "Connect PIN 1000 to ground"). The pass is its own fixed point
# (xreview r3 on #811): every check reads the same before and after a run becomes a placeholder, so runs
# and placeholders cost nothing in every distance, and a digit or a placeholder beside a word count alike.
# Cost: the forward windows are one left-to-right walk; each backward window stops at the previous PIN
# word, so no character is walked back twice; runs and placeholders are found in one scan each; the pair
# check is a bisect over the sorted words (O(n log n) at worst).
_PIN_GAP = 160
# table punctuation, free in a PIN word's window (a markdown separator row of any width)
_PIN_FREE = frozenset("|-:+=")
_ACCOUNT_GAP = 24
_PIN_PAIR_REACH = 200
# a word start, also right after an escaped line break or tab inside a raw JSONL line ("\\nPIN\\t4821") or
# after a JSON escape ("\\u201cPIN", CodeRabbit on #812); a digit may touch the word, as a placeholder may
# ("4821PIN"), so replacing a run never makes a new word. A lookbehind cannot count backslashes, so a match
# is kept only where _pin_word_start agrees: "\\\\u201cPIN" and "a\\\\nPIN" are a literal backslash and a word
_PIN_LEFT = r"(?:(?<![A-Za-z_])|(?<=\\[nrt])|(?<=\\u[0-9A-Fa-f]{4}))"
_PIN_END = r"(?![A-Za-z_])"
# "Pin" before an article or an object pronoun is the verb ("Pin the fix to release 4.21.3", "Pin it", row d703f066):
# no cue, unless a run of 4-8 digits follows within _PIN_PAIR_REACH characters on its line ("Enter the Pin the bank
# sent: 4821"). Possessives, "to" and "that" are left out: a notice writes "Enter your Pin to access voicemail" and
# "Use the Pin that we sent you". "PIN" in capitals is always one
_PIN_SUFFIX = r"[ \t]*#|[ \t]+(?i:number|code|no\.?)"
_PIN_VERB_NEXT = (
    r"[ \t]+(?:the|a|an|it|these|those|them|down|each|every|all|both)(?![A-Za-z_])"
    r"(?![^\n]{0,200}?(?<![0-9.])[0-9](?:[ \t,-]{0,2}[0-9]){3,7}(?![0-9]))"
)
_PIN_WORD = (
    r"(?:PIN(?:" + _PIN_SUFFIX + r")?|Pin(?:" + _PIN_SUFFIX + r"|(?!" + _PIN_VERB_NEXT + r"))"
    r"|(?i:pin[ \t]+(?:number|code)|passcode))"
)
# between the words of the account reverse form: spaces, real line breaks, or escaped ones
_PIN_WS = r"(?:[ \t\r\n]|\\[nrt]){1,8}"
# horizontal spaces: ASCII, no-break, ogham, en to hair, narrow no-break, math, ideographic (CodeRabbit on
# #809, xreview r3 on #811), and a tab, real or escaped in a raw JSONL line (xreview r4). One class
# everywhere: between digit groups, and free in both walks
_PIN_SPACE_CHARS = " \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
_PIN_MARK_CHARS = ",./-\u2010\u2011\u2012\u2013"
_PIN_SPACE = "(?:[" + _PIN_SPACE_CHARS + "\t]|\\\\t)"
_PIN_MARK = "[,./\\-\u2010\u2011\u2012\u2013]"
# markup around one digit: a table cell's pipe, a backtick, bold or italic marks ("| 4 | 8 |", "`4` `8`",
# "**4** **8**", xreview r5 on #811)
_PIN_WRAP_CHARS = "|`*_"
_PIN_GLUE = "(?:[" + _PIN_SPACE_CHARS + "\t|`*_]|\\\\t)"
# one line break, real or escaped in a raw JSONL line: a digit per line or per table row (xreview r5)
_PIN_LB = "(?:\r?\n|(?:\\\\r)?\\\\n)"
# between the digit groups of a run (xreview r1-r3, r5 on #811): up to eight spaces or markup characters;
# or one hyphen, dash, dot, slash or comma, or one line break, with up to four of them each side. Never two
# line breaks: a blank line ends a run
_PIN_SEP = (
    "(?:"
    + _PIN_GLUE
    + "{1,8}|"
    + _PIN_GLUE
    + "{0,4}(?:"
    + _PIN_MARK
    + "|"
    + _PIN_LB
    + ")"
    + _PIN_GLUE
    + "{0,4})"
)
# the characters a separator is made of: free in both walks, so a run costs the same before and after it is
# replaced (xreview r2 on #811; its line breaks are free there already), and a window reads as far after a PIN
# word as before it (CodeRabbit on #812)
_PIN_SEP_CHARS = frozenset(_PIN_SPACE_CHARS + _PIN_MARK_CHARS + _PIN_WRAP_CHARS)
# whitespace in both walks; a line of only these is blank
_PIN_HSPACE = frozenset(_PIN_SPACE_CHARS + "\t\r")
# a run: 4+ digits in all, one separator between groups ("4821", "48 21", "4, 8, 2, 1", "123 / 456 / 789",
# "4 | 8 | 2 | 1", "4\n8\n2\n1";
# "1,500" is a run as "1500" is); letters after it do not matter, as letters before it do not
# ("PIN 4821abc", CodeRabbit on #809)
_PIN_RUN = re.compile("[0-9](?:" + _PIN_SEP + "?[0-9]){3,}(?![0-9])")
# what a PIN word's window takes (xreview r6 on #811: a bullet list, padded cells): a run, or else ANY digit group,
# a single digit included, so no layout between the digits matters. It starts at a group's first digit, also right
# after a JSON escape ("\u00a04821"). Account numbers are still runs of 5+ digits.
_PIN_TAKE_AT = re.compile(
    r"(?:(?<![0-9])|(?<=\\u[0-9A-Fa-f]{4}))(?:" + _PIN_RUN.pattern + "|[0-9]+)"
)
# a placeholder an earlier pass wrote, and only in a form the redactor writes (_PLACEHOLDER: "[redacted code]",
# "[redacted assignment]", "[redacted <kind> sha256:<8 hex>]", "[redacted vault <label>]" with a label of up to 63
# characters, CodeRabbit on #809): free everywhere, never cut into. Writer text that only starts "[redacted" is no
# placeholder, so a PIN in it is taken (CodeRabbit on #812, review 6507376537). Known hold: writer text in the exact
# vault form ("[redacted vault acct-4821]") cannot be told from one the redactor wrote, and keeps its digits. Its
# body holds no "[", so the placeholder a replacement writes never closes an earlier "[redacted" (xreview r4)
_PIN_PLACEHOLDER = re.compile(
    r"\[redacted (?:[a-z]+ sha256:[0-9a-f]{8}|custom|code|assignment|vault "
    + _VAULT_LABEL.pattern
    + r")\]"
)
# held: a placeholder, or a JSON escape in a raw JSONL line ("\u2014", CodeRabbit on #809, Flow 8b70019a): free
# everywhere, never cut into, and never a run (its hex digits stay). A backslash before "u" may itself be escaped:
# "\\u4821" is a literal backslash, then "u4821", whose digits are digits (CodeRabbit on #812). _PIN_HELD is matched
# only where a token starts (the forward walk reads escaped backslashes in pairs); _PIN_HELD_SCAN finds the held
# spans from the start of the text, taking escaped backslashes in pairs so parity decides
_PIN_ESCAPE = r"\\u[0-9A-Fa-f]{4}"
_PIN_HELD = re.compile(_PIN_PLACEHOLDER.pattern + "|" + _PIN_ESCAPE)
_PIN_HELD_SCAN = re.compile(r"(?P<pairs>(?:\\\\)+)|" + _PIN_PLACEHOLDER.pattern + "|" + _PIN_ESCAPE)
_PIN_CUE = re.compile(_PIN_LEFT + _PIN_WORD + _PIN_END)
# a PIN word and what may stand between it and its value: "PIN 4821", "PIN: 4821", "PIN is 4821", "PIN # 4821"
_PIN_VALUE_PREFIX = (
    _PIN_LEFT
    + _PIN_WORD
    + _PIN_END
    + r"(?:[ \t\u00a0]+(?i:is|was|now|to|changed|set|reset)){0,3}(?:[ \t\u00a0]*(?:[:#=,;(]|->|-))?[ \t\u00a0]*[\"']?"
)
_PIN_VALUE_BEFORE = re.compile(_PIN_VALUE_PREFIX + r"\Z")
# a later digit group of the same value ("PIN 48 21 seconds", "PIN 48:21 s")
_PIN_VALUE_CONTINUES = re.compile(_PIN_VALUE_PREFIX + r"(?:[0-9]{1,8}[ \t\u00a0:.,-]{1,2}){1,3}\Z")
# an account label up to its number's first digit: "Account number: ", "Acct. No. ", "(Customer No.) ",
# "Client ID " (a customer or client number is the account number on a notice, xreview r5 on #811)
_ACCOUNT_LABEL = re.compile(
    _PIN_LEFT
    + r"(?i:account|acct|customer|cust|client)"
    + _PIN_END
    + r"(?:[ \t]*(?i:number|num|no\.?|#|id)"
    + _PIN_END
    + ")?"
    # a period only after an abbreviation ("(Customer No.)", "Acct. No.", xreview r5): a sentence end stays; a JSON
    # escape in a raw JSONL line is one step ("Account number:\u00a0123456"), and an escaped backslash is a pair, so
    # "\\u12345678" is a backslash, then "u", then the number (CodeRabbit on #812)
    + r"(?:\\\\|\\u[0-9A-Fa-f]{4}|\\(?!\\|u[0-9A-Fa-f]{4})|[^0-9.\[\\]|"
    + r"(?:(?<=[Nn][Oo])|(?<=[Nn][Rr])|(?<=[Nn][Uu][Mm])|(?<=[Aa][Cc][Cc][Tt])|(?<=[Cc][Uu][Ss][Tt]))\.){0,%d}?(?=[0-9])"
    % _ACCOUNT_GAP
)
# the reverse form, read at a run's end: "123456 is your account number"
_ACCOUNT_AFTER = re.compile(
    _PIN_WS
    + r"(?i:is|was)"
    + _PIN_WS
    + r"(?i:your|the|my)"
    + _PIN_WS
    + r"(?:[A-Za-z]+"
    + _PIN_WS
    + r"){0,2}(?i:account|acct)"
    + _PIN_END
)
# the PIN reverse form, read at a run's end: "4821 is your PIN", also across a blank line ("4821\n\nis your PIN"),
# as the merge base's explicit matcher took it; the backward window stops at a paragraph break (CodeRabbit on #812)
_PIN_AFTER = re.compile(
    _PIN_WS
    + r"(?i:is|was)"
    + _PIN_WS
    + r"(?i:your|the|my)"
    + _PIN_WS
    + r"(?:[A-Za-z]+"
    + _PIN_WS
    + r"){0,2}"
    + _PIN_WORD
    + _PIN_END
)
# an account number has 5+ digits
_ACCOUNT_DIGITS = 5


def _pin_after_runs(text: str, cue_ends: List[int]) -> List[Tuple[int, int]]:
    """The runs after each PIN word: through its paragraph and the next (a paragraph break is two or
    more line breaks, real or escaped, with only whitespace between), at most _PIN_GAP characters of
    content. One left-to-right walk: the content positions spent and the breaks passed are kept in queues
    and a later word drops those before it, so each window ends where its own budget and breaks do and
    no character is walked twice; a later word inside the walk looks again at the break it stopped on."""
    from collections import deque

    spans: List[Tuple[int, int]] = []
    n, i = len(text), 0
    spent: deque = deque()
    breaks: deque = deque()
    blank = in_break = (
        False  # only whitespace since the last line break; inside a break's line breaks
    )
    for end in cue_ends:
        if i < end:
            i, blank, in_break = end, False, False
            spent.clear()
            breaks.clear()
        else:
            while spent and spent[0] < end:
                spent.popleft()
            while breaks and breaks[0] < end:
                breaks.popleft()
        while i < n and len(spent) < _PIN_GAP:
            c = text[i]
            esc = text[i + 1] if c == "\\" and i + 1 < n else ""
            if c == "\n" or esc == "n":
                if blank and not in_break:
                    if breaks:  # a second break after the word: the next paragraph has ended
                        break
                    breaks.append(i)
                    in_break = True
                else:
                    blank = True
                i += 1 if c == "\n" else 2
                continue
            if c in _PIN_HSPACE or esc in ("t", "r"):
                i += 1 if not esc else 2
                continue
            blank = in_break = False
            if esc == "\\":
                # an escaped backslash: two characters of content, and the next one starts a token
                spent.append(i)
                spent.append(i + 1)
                i += 2
                continue
            if c in _PIN_FREE or c in _PIN_SEP_CHARS:
                i += 1
                continue
            if "0" <= c <= "9":
                m = _PIN_TAKE_AT.match(text, i)
                if m:
                    spans.append(m.span())
                    i = m.end()
                    continue
                i += 1
                continue
            if c == "[" or esc == "u":
                m = _PIN_HELD.match(text, i)
                if m:
                    i = m.end()
                    continue
            spent.append(i)
            i += 1
    return spans


def _pin_escaped(text: str, k: int) -> bool:
    """Whether text[k] follows an odd run of backslashes: an escape's letter, not a literal backslash's neighbour."""
    b = k
    while b > 0 and text[b - 1] == "\\":
        b -= 1
    return (k - b) % 2 == 1


def _pin_before_runs(
    text: str, cue_starts: List[int], held: List[Tuple[int, int]]
) -> List[Tuple[int, int]]:
    """The runs before each PIN word, back to the start of its paragraph, at most _PIN_GAP characters of
    content, and never past the previous PIN word (whose own windows cover what lies after it): each
    character is walked back at most once. held is _pin_free_spans' list, found from the start of the text, so
    an escape's parity never depends on where a window starts."""
    spans: List[Tuple[int, int]] = []
    hstarts = [a for a, _ in held]
    escape_at = {b: a for a, b in held if text[a] == "\\"}
    lo = 0
    for s in cue_starts:
        j, spent, nl = s, 0, False
        while j > lo and spent < _PIN_GAP:
            c = text[j - 1]
            esc = c in "nrt" and j - 2 >= lo and text[j - 2] == "\\" and _pin_escaped(text, j - 1)
            if c == "\n" or (esc and c == "n"):
                if nl:  # a paragraph break
                    break
                nl = True
                j -= 2 if esc else 1
                continue
            if c in _PIN_HSPACE or esc:
                j -= 2 if esc else 1
                continue
            nl = False
            k = escape_at.get(j)
            if k is not None and k >= lo:
                j = k
                continue
            if c in _PIN_FREE or c in _PIN_SEP_CHARS or "0" <= c <= "9":
                j -= 1
                continue
            if c == "]":
                k = text.rfind("[", max(lo, j - 100), j)
                if k >= 0 and _PIN_PLACEHOLDER.fullmatch(text, k, j):
                    j = k
                    continue
            spent += 1
            j -= 1
        # digit groups in the window, none inside a placeholder ("[redacted vault acct-4821]") or an escape; a held
        # span that starts before the window and ends inside it is still held
        i0 = bisect.bisect_right(hstarts, j) - 1
        if i0 < 0 or held[i0][1] <= j:
            i0 += 1
        spans += _pin_takes(text, j, s, held[i0 : bisect.bisect_left(hstarts, s)])
        lo = s
    return spans


def _pin_takes(text: str, lo: int, hi: int, held: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """The takes in text[lo:hi], scanned only in the gaps between the held spans (sorted, inside [lo, hi)), so a
    take never starts inside one nor runs into one ("\u20148821": 8821 is a take, 2014 is not)."""
    out: List[Tuple[int, int]] = []
    pos = lo
    for a, b in held + [(hi, hi)]:
        out.extend(m.span() for m in _PIN_TAKE_AT.finditer(text, pos, a))
        pos = b
    return out


def _pin_word_start(text: str, x: int) -> bool:
    """Whether a word may start at text[x]: after no letter, or after an escape whose backslash is not
    itself escaped (an escaped line break or tab, or a JSON escape)."""
    if x == 0 or not (text[x - 1].isascii() and (text[x - 1].isalpha() or text[x - 1] == "_")):
        return True
    if x >= 2 and text[x - 1] in "nrt" and text[x - 2] == "\\" and _pin_escaped(text, x - 1):
        return True
    # a JSON escape is "\\u" and four hex digits ("\\uA\\\\n" is not one, CodeRabbit on #812)
    return (
        x >= 6
        and text[x - 6] == "\\"
        and text[x - 5] == "u"
        and all(c in "0123456789abcdefABCDEF" for c in text[x - 4 : x])
        and _pin_escaped(text, x - 5)
    )


def _pin_matches(pattern: "re.Pattern[str]", text: str, held_end) -> List["re.Match[str]"]:
    """pattern's matches at word starts and outside held spans, left to right without overlap. A match
    rejected for starting inside a held span resumes at that span's end, and any other rejected match one
    character on, so it never swallows a real match after it ("[redacted vault client] Account 12345",
    CodeRabbit on #812)."""
    out: List["re.Match[str]"] = []
    pos, n = 0, len(text)
    while pos <= n:
        m = pattern.search(text, pos)
        if m is None:
            break
        end = held_end(m.start())
        if end is not None:
            pos = max(end, m.start() + 1)
        elif not _pin_word_start(text, m.start()):
            pos = m.start() + 1
        else:
            out.append(m)
            pos = max(m.end(), m.start() + 1)
    return out


def _pin_free_spans(text: str) -> Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]:
    """The held spans (placeholders, JSON escapes), and the takes outside them, each in one left-to-right scan:
    what costs nothing anywhere in the pass."""
    held = [m.span() for m in _PIN_HELD_SCAN.finditer(text) if m.group("pairs") is None]
    return held, _pin_takes(text, 0, len(text), held)


# an identifier: a hex token with a letter that is either the hash of a drawer reference ("drawer_<wing>_<room>_<hex>",
# 12+ characters, any mix) or looks like a hash: 16+ characters whose digits and letters alternate, 3+ digit groups
# and 3+ letter groups (a commit sha, a content hash). Its digits are part of it, never a PIN: a take is cut back to
# what lies outside one, so an AAAK closet line's "→drawer_..." reference and a hash in prose near a PIN word stay
# whole (CodeRabbit on #812, review 6502978925; Sen 19:53). A PIN glued into hex text that is neither
# ("4821abcdefab2", "4821abcdefabcdef", "123456abcdef2", xreview r1 on #812) is taken. Bound: a PIN glued into a
# 16+ character hex token that alternates as a hash does ("4821a1b2c3d4e5f6") is kept as an identifier. Tokens are
# read on the view, with every escape it keeps blanked ("\n", "\t", "\\"), so those never join the token after them:
# "\n98006c..." is a line break and a hash; an escape the view decodes is its character ("\u00a0" a space, so
# "\u00a048214821" is a space and a PIN), and a token holding one is no identifier (xreview r5). A PIN glued to a word ("PIN
# 4821abc", "PIN4821thankyou2") has letters that are not hex and is taken (CodeRabbit on #812 at 87ea9f73)
_PIN_ID_TOKEN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{12,}(?![A-Za-z0-9])")
_PIN_ID_ESCAPE = re.compile(r"\\(?:u[0-9A-Fa-f]{4}|.)", re.S)
_PIN_HEX = frozenset("0123456789abcdefABCDEF")
_DIGIT_GROUP = re.compile(r"[0-9]+")
_HEX_LETTER_GROUP = re.compile(r"[A-Fa-f]+")
# where a drawer reference's hash starts: right after "drawer_", its wing and room, and "_"
_PIN_DRAWER_TAIL = re.compile(
    r"(?<![A-Za-z0-9_])drawer_[A-Za-z0-9_]{0,80}?_(?=[0-9A-Fa-f]{12,}(?![A-Za-z0-9]))"
)


def _pin_identifiers(text: str, at: "List[int] | None" = None) -> List[Tuple[int, int]]:
    """The identifiers' spans, sorted and disjoint. A drawer reference is one from "drawer_" through its hash, so
    a digit in its wing or room ("drawer_diary_v2_<hash>", diary_ingest's ids) is part of it (CodeRabbit on #812,
    review 6507376537). A token holding a character the view decoded from an escape (``at`` as :func:`_pin_view`
    gives it) is none, and neither is a drawer prefix holding one: only an identifier written as itself keeps its
    digits (xreview r5 on #812: "PIN 4821\\u0031a1b2c3d4e5f6" decoded to a hash that held the PIN; xreview r1 on
    #818: "PIN drawer_a_b\\u005f4821abcdefab" decoded to a drawer reference)."""
    plain = _PIN_ID_ESCAPE.sub(lambda m: " " * len(m.group()), text)
    # the drawer prefixes and the tokens are each found in order, so each walks the decoded positions once (xreview
    # r4 on #818)
    tail_decoded = _pin_decoded_in_order(at) if at else None
    tails = {
        m.end(): m.start()
        for m in _PIN_DRAWER_TAIL.finditer(plain)
        if not (tail_decoded and tail_decoded(*m.span()))
    }
    token_decoded = _pin_decoded_in_order(at) if at else None
    out: List[Tuple[int, int]] = []
    for m in _PIN_ID_TOKEN.finditer(plain):
        token = m.group()
        if not (all(c in _PIN_HEX for c in token) and any(c.isalpha() for c in token)):
            continue
        if token_decoded and token_decoded(*m.span()):
            continue
        start = tails.get(m.start())
        if start is None and (
            len(token) >= 16
            and len(_DIGIT_GROUP.findall(token)) >= 3
            and len(_HEX_LETTER_GROUP.findall(token)) >= 3
        ):
            start = m.start()
        if start is None:
            continue
        # a prefix may hold an identifier found before it: one span to the furthest end
        while out and out[-1][1] > start:
            start = min(start, out.pop()[0])
        out.append((start, m.end()))
    extra: List[Tuple[int, int]] = []
    for pattern, keep in _PIN_ID_SHAPES:
        decoded = _pin_decoded_in_order(at) if at else None
        for m in pattern.finditer(plain):
            if keep(plain, m) and not (decoded and decoded(*m.span())):
                extra.append(m.span())
    if not extra:
        return out
    merged: List[Tuple[int, int]] = []
    for start, end in sorted(out + extra):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


# More identifiers and measures whose digits are never a PIN (row d703f066, 2026-12-30: a refile sample of drawers
# the PIN pass had changed was mostly ids beside a PIN word: "PIN check done ... ask 76ab5f073bb2", "flow d703f066",
# "claude-mythos-5-20261101", "voicemail at 41.37 s", "dev-a 0:12"). Each is a whole token, read on the same view as
# the hashes above, and one holding a decoded escape is none:
# - a hex id of 8+ in one case whose digits and letters alternate (2+ digit groups and 2+ letter groups: a flow,
#   ask or row id, a short sha). A PIN glued into hex text as one block ("4821abcdefab2", "123456abcdef2") has one
#   letter group or one digit group and is still taken. One holding a run of 4+ digits may hold a PIN glued into it
#   ("9a4821bc") and is taken too (a kept PIN is the worse failure; an over-matched id is reobtainable from
#   its transcript), unless an id label stands right before it ("ask 7f3a90214bc2", "commit: 1a2b3c4d5678", "%"
#   then the id). Bound: a PIN of 3 or fewer digits between hex letters ("4a8b2c1d") stays.
# - a dashed lower-case name with 2+ parts holding a letter ("claude-mythos-5-20261101", "gpt-6.1-sol"); a date
#   ("2026-12-30") starts with a digit and is still taken.
# - a measure: a number with a unit of time ("41.37 s", "250ms", "3 days"; a one-letter unit only after a space).
# - a clock time or a duration, H:MM or H:MM:SS ("0:12", "14:05:33"); a PIN is never written with a colon inside.
# - a tmux pane id, "%" and 1-3 digits ("%35"); a URL escape before digits ("%204821") is longer and is no pane id.
# an id label right before a hex token: the word, then spaces and at most one ":", "#" or "=" between; or "%"
_PIN_ID_LABEL = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?i:card|row|ask|flow|id|sha|commit|comment|pid|pane)[ \t]*[:#=]?[ \t]*|%)\Z"
)


def _pin_hex_id(text: str, m: "re.Match[str]") -> bool:
    # one case: the pattern below takes only all-lower or all-upper hex
    token = m.group()
    digit_groups = _DIGIT_GROUP.findall(token)
    return (
        len(digit_groups) >= 2
        and len(_HEX_LETTER_GROUP.findall(token)) >= 2
        and (
            max(len(g) for g in digit_groups) < 4
            or _PIN_ID_LABEL.search(text, max(0, m.start() - 16), m.start()) is not None
        )
    )


def _pin_date8(part: str) -> bool:
    return (
        len(part) == 8
        and part[:2] in ("19", "20")
        and "01" <= part[4:6] <= "12"
        and "01" <= part[6:] <= "31"
    )


def _pin_dashed_id(text: str, m: "re.Match[str]") -> bool:
    parts = m.group().split("-")
    if sum(1 for part in parts if any(c.isalpha() for c in part)) < 2:
        return False
    # a run of 4+ digits in a part may be a PIN or an account number ("gv-vm-4821-box", "gv-vm-4821a-box",
    # "acme-east-482148214-box"): kept only as a YYYYMMDD date or after an id label
    if any(len(r) >= 4 and not _pin_date8(r) for p in parts for r in _DIGIT_GROUP.findall(p)):
        return _PIN_ID_LABEL.search(text, max(0, m.start() - 16), m.start()) is not None
    # right after a PIN word, any digit group of 2+ may be the PIN written as a version ("PIN for acme-box-48.21")
    if _pin_near_before(text, m.start()) and any(
        len(r) >= 2 and not _pin_date8(r) for p in parts for r in _DIGIT_GROUP.findall(p)
    ):
        return _PIN_ID_LABEL.search(text, max(0, m.start() - 16), m.start()) is not None
    return True


# a PIN word up to 40 characters before, in the same clause ("Your PIN has been changed to 4821 s", "Your PIN, which
# is 48:21", "PIN for acme-box-48.21"): what follows reads as the PIN's value, so a measure, clock or version shape
# there is taken (a kept PIN is the worse failure; an over-matched value is reobtainable from its transcript). A ";",
# a "|" or a line break ends the clause ("PIN never asked: no person; voicemail at 41.37 s" keeps its measure).
_PIN_NEAR_BEFORE = re.compile(_PIN_LEFT + _PIN_WORD + _PIN_END + r"[^\n;|]{0,40}\Z")


def _pin_near_before(text: str, start: int) -> bool:
    return _PIN_NEAR_BEFORE.search(text, max(0, start - 64), start) is not None


def _pin_any(text: str, m: "re.Match[str]") -> bool:
    return True


def _pin_not_value(text: str, m: "re.Match[str]") -> bool:
    """A measure or a clock time, but not the value right after a PIN word ("PIN 4821 s", "PIN: 48:21", "PIN; 4821 s",
    "PIN -> 4821 min", any padding between), nor a later digit group of that value ("PIN 48 21 seconds")."""
    j = m.start()
    while j > 0 and text[j - 1] in " \t\u00a0":
        j -= 1
    lo = max(0, j - 60)
    return (
        _PIN_VALUE_BEFORE.search(text, lo, m.start()) is None
        and _PIN_VALUE_CONTINUES.search(text, lo, m.start()) is None
        and not _pin_near_before(text, m.start())
    )


_PIN_ID_SHAPES = (
    (re.compile(r"(?<![A-Za-z0-9])(?:[0-9a-f]{8,}|[0-9A-F]{8,})(?![A-Za-z0-9])"), _pin_hex_id),
    (
        re.compile(
            r"(?<![A-Za-z0-9_.%-])[a-z][a-z0-9]*(?:-[a-z0-9]+(?:\.[0-9]+)*)+(?![A-Za-z0-9_-])"
        ),
        _pin_dashed_id,
    ),
    (
        re.compile(
            r"(?<![A-Za-z0-9.])[0-9]+(?:\.[0-9]+)?"
            r"(?:[ \t\u00a0]?(?:ms|secs?|seconds?|mins?|minutes?|hrs?|hours?|days?)|[ \t\u00a0][sh])"
            r"(?![A-Za-z0-9_])"
        ),
        _pin_not_value,
    ),
    (re.compile(r"(?<![0-9:.])[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?![0-9:])"), _pin_not_value),
    (re.compile(r"(?<![A-Za-z0-9%])%[0-9]{1,3}(?![0-9A-Za-z])"), _pin_any),
)


def _pin_outside(
    text: str, a: int, e: int, ids: List[Tuple[int, int]], ends: List[int]
) -> List[Tuple[int, int]]:
    """The parts of the take text[a:e] outside every identifier, each cut to its first and last digit. ids are
    sorted and disjoint and ends their ends, so the walk starts at the first identifier ending after a and stops
    at the first starting at or after e: only the ones the take overlaps are looked at (CodeRabbit on #812)."""
    pieces, pos = [], a
    for k in range(bisect.bisect_right(ends, a), len(ids)):
        lo, hi = ids[k]
        if lo >= e:
            break
        pieces.append((pos, max(pos, lo)))
        pos = max(pos, hi)
    pieces.append((pos, e))
    out = []
    for x, y in pieces:
        while x < y and not "0" <= text[x] <= "9":
            x += 1
        while y > x and not "0" <= text[y - 1] <= "9":
            y -= 1
        if x < y:
            out.append((x, y))
    return out


# a JSON escape in a raw JSONL line spells its character: a digit "\u0034" or "\uFF14" (xreview r1 on #812), a letter
# of a PIN word (xreview r4). An escaped backslash before it makes it a backslash and text (pairs are read first, so
# parity decides)
# a JSON escape, and a low surrogate after a high one: the pair is one character (an astral decimal digit such as
# MATHEMATICAL BOLD DIGIT is written as two escapes in JSON)
_PIN_DIGIT_ESCAPE_SCAN = re.compile(
    r"(?P<pairs>(?:\\\\)+)|\\u(?P<hex>[0-9A-Fa-f]{4})"
    r"(?:(?<=\\u[dD][89abAB][0-9A-Fa-f]{2})\\u(?P<lo>[dD][c-fC-F][0-9A-Fa-f]{2}))?"
)
# line and paragraph separators other than "\n" (Unicode's, and the ASCII control ones str.isspace counts): read as a
# space, so they cost nothing and a run of them never pushes a PIN out of its window (xreview r2 on #812). Not as a
# line break, so two of them never end a paragraph: a window runs on past them, which takes more, never less
_PIN_OTHER_BREAKS = "\u2028\u2029\x85\v\f\x1c\x1d\x1e"
_PIN_ASCII_BREAK = re.compile("[\v\f\x1c-\x1e]")


def _pin_view(text: str, letters: bool = True) -> Tuple[str, List[int], List[int]]:
    """The text the PIN pass reads: every decimal digit as its ASCII digit, at the same position (a fullwidth or
    Arabic-Indic digit is one character either way), every line or paragraph separator but "\\n" as a space, and
    every eligible Unicode escape (a "\\uXXXX" escape or a surrogate pair of them) as the one character it spells
    (an astral one as its surrogate pair; a decimal digit as its ASCII digit), so every matcher reads what an
    escape spells as it reads plain text (xreview r3 on #812: a digit and glue was a gap to the account run and the
    reverse form; r4: an escaped "P" hid "PIN"). An escaped quote,
    backslash or control character and a lone surrogate stay escapes, and a placeholder a decoded escape helped make
    is no placeholder (:func:`_pin_unforge`). Returns the view and where it shifts: view index
    ``i`` is text index ``i + shift[k]`` for the last ``k`` with ``at[k] <= i`` (none: ``i``), so a span found in
    the view is cut from the text, and one ending on an escaped digit takes the whole escape (xreview r1 on #812:
    "\u0034\u0038\u0032\u0031" and "４８２１" are a PIN). With ``letters`` false only an escape of a decimal digit is
    decoded and only #812's length rule unforges (a bracket span too long as written): #812's view, every other
    escape held whole (:func:`_redact_pin_prose` reads both)."""
    if text.isascii() and "\\u" not in text and not _PIN_ASCII_BREAK.search(text):
        return text, [], []
    table = {ord(c): " " for c in _PIN_OTHER_BREAKS if c in text}
    if not text.isascii():
        table.update(
            {
                ord(c): str(unicodedata.decimal(c))
                for c in set(text)
                if not c.isascii() and c.isdecimal()
            }
        )
    if table:
        text = text.translate(table)
    at: List[int] = []
    shift: List[int] = []
    if "\\u" in text:
        parts, pos = [], 0
        for m in _PIN_DIGIT_ESCAPE_SCAN.finditer(text):
            if m.group("hex") is None:
                continue
            cp = int(m.group("hex"), 16)
            if m.group("lo") is not None:
                cp = 0x10000 + ((cp - 0xD800) << 10) + (int(m.group("lo"), 16) - 0xDC00)
            # an escape is the character it spells (xreview r4 on #812: an escaped "P" makes "PIN"), but not one
            # that would change how the line reads: a lone surrogate, a quote, a backslash or a control character
            # stays an escape, held whole as before
            if (
                0xD800 <= cp <= 0xDFFF
                or cp in (0x22, 0x5C)
                or unicodedata.category(chr(cp)) == "Cc"
            ):
                continue  # a lone surrogate, a quote, a backslash or any control character (C0, DEL, C1)
            ch = chr(cp)
            if not letters and not ch.isdecimal():
                continue  # #812's view: an escape of anything but a decimal digit is held whole
            if ch.isdecimal():
                ch = str(unicodedata.decimal(ch))
            elif ch in _PIN_OTHER_BREAKS:
                ch = " "
            a, b = m.span()
            parts.append(text[pos:a])
            parts.append(ch)
            gone = (shift[-1] if shift else 0) + b - a - 1
            at.append(a - (shift[-1] if shift else 0) + 1)
            shift.append(gone)
            pos = b
        if at:
            parts.append(text[pos:])
            text = "".join(parts)
            text = _pin_unforge(text, at, shift, letters)
    return text, at, shift


# what stands in the view for the "[" of a placeholder it must not hold: a character every walk charges as content, as
# it does "["; and the longest placeholder written ("[redacted" and an 80-character label and "]")
_PIN_UNFORGED = "\ufffd"
_PIN_PLACEHOLDER_LEN = 90


def _pin_decoded_in_order(at: List[int]):
    """Whether view span [a, b) holds a character the view decoded from an escape (one sits at ``at[k] - 1``), for
    spans asked in order of their starts: one cursor walks the decoded positions once, however many spans."""
    d = 0

    def decoded(a: int, b: int) -> bool:
        nonlocal d
        while d < len(at) and at[d] - 1 < a:
            d += 1
        return d < len(at) and at[d] - 1 < b

    return decoded


_PIN_OPEN = re.compile(r"\[")
_PIN_CLOSE = re.compile(r"\]")


def _pin_unforge(text: str, at: List[int], shift: List[int], letters: bool = True) -> str:
    """The view with no placeholder it must not hold. A "[" is read as a plain character, at the same position, when the
    span from it through the first "]" after it holds a decoded escape and either the view decodes letters or the
    span is longer than _PIN_PLACEHOLDER_LEN as written. In #812's reading (digits only) a placeholder too long as
    written is none however short its view (CodeRabbit on #812, review 6507376537: a label of 20 escaped digits is
    146 characters written and 46 in the view, so the view held it and the PIN word in it was none; main holds
    none). In the reading that decodes every eligible Unicode escape no placeholder a decoded escape helped make is
    held, only one written as itself (xreview r5 on #812: "\\u005bredacted code 4821\\u005d" and "[\\u0072edacted
    code 4821]" held the PIN). A placeholder match is such a span (its body holds no bracket), and an outer "["
    reaching the same "]" holds the same decoded escape and is longer still, so it changes too (xreview r6 on #812:
    with only the matches changed, "\\u005bredacted x \\u005bredacted code 4821]" lost its inner match and its outer
    one then held the PIN). The cursors are linear: the brackets and the decoded positions are walked once each, in
    order (xreview r2 on #818); in the digits-only reading each qualifying "[" also costs two binary searches of
    ``at``, so that reading's bracket scan is O(n log n) at worst (xreview r6 on #818)."""
    closes = [m.start() for m in _PIN_CLOSE.finditer(text)]
    if not closes:
        return text

    def to_text(i: int) -> int:
        k = bisect.bisect_right(at, i) - 1
        return i if k < 0 else i + shift[k]

    starts = []
    k = d = 0
    for m in _PIN_OPEN.finditer(text):
        o = m.start()
        while k < len(closes) and closes[k] <= o:
            k += 1
        if k == len(closes):
            break
        # the first decoded character at or after this "[" (one sits at at[d] - 1)
        while d < len(at) and at[d] - 1 < o:
            d += 1
        if (
            d < len(at)
            and at[d] - 1 <= closes[k]
            and (letters or to_text(closes[k] + 1) - to_text(o) > _PIN_PLACEHOLDER_LEN)
        ):
            starts.append(o)
    if not starts:
        return text
    chars = list(text)
    for i in starts:
        chars[i] = _PIN_UNFORGED
    return "".join(chars)


def _pin_walk(text: str, a: int, b: int, cap: int, held_end) -> Tuple[int, "int | None"]:
    """Walk the content from a toward b as the windows count it (whitespace, line breaks, separators, digits,
    the escapes the view holds and held spans cost nothing; an escaped backslash costs two). Returns the cost and, once it passes cap,
    the index of the character that passed it (None if it never did before b)."""
    cost, i, n = 0, a, len(text)
    while i < b:
        c = text[i]
        if c == "\\" and i + 1 < n:
            e = text[i + 1]
            if e in "nrt":
                i += 2
                continue
            if e == "\\":
                cost += 2
                if cost > cap:
                    return cost, i
                i += 2
                continue
        if c in "\\[":
            end = held_end(i)
            if end is not None:
                i = end
                continue
        if (
            c == "\n"
            or c in _PIN_HSPACE
            or c in _PIN_FREE
            or c in _PIN_SEP_CHARS
            or "0" <= c <= "9"
        ):
            i += 1
            continue
        cost += 1
        if cost > cap:
            return cost, i
        i += 1
    return cost, None


def _pin_cost(text: str, a: int, b: int, cap: int, held_end) -> int:
    """The content between a and b as the windows count it, stopping once it passes cap (xreview r1 on #812: the
    account pairing counts as the windows do)."""
    return _pin_walk(text, a, b, cap, held_end)[0]


def _pin_reach(text: str, a: int, cap: int, held_end) -> int:
    """How far the content from a stays within cap: ``_pin_cost(text, a, b, cap, held_end) <= cap`` exactly when
    ``b <= _pin_reach(text, a, cap, held_end)``. The walk from a is the same for every b (b only ends it), so one
    walk answers every b; the account pairing keeps one per cue instead of walking each account back through the
    same free run (CI on e36a517c: 4000 accounts after 100,000 spaces took 58 s)."""
    over = _pin_walk(text, a, len(text), cap, held_end)[1]
    return len(text) if over is None else over


# a JSONL line: one that starts with an object and ends with its close (prose that starts with "[" is prose)
_PIN_JSONL_LINE = re.compile(r"[ \t]*\{")
# what flips a JSON string's state: a quote; an escape is two characters and flips nothing
_PIN_JSON_QUOTE = re.compile(r'\\.|"', re.S)
_PIN_JSON_NUMBER_CHARS = frozenset("0123456789.+-eE")


def _pin_replacements(text: str, merged: List[List[int]]) -> List[Tuple[int, int, str]]:
    """Each span with what replaces it. In a JSONL line, a span outside every JSON string is a number (or several,
    in an array): it is widened to the whole number and replaced by a quoted placeholder, so the line still parses
    (xreview r1 on #812). One left-to-right scan of the quotes."""
    out: List[Tuple[int, int, str]] = []
    line_end, jsonl, pos, in_string = -1, False, 0, False
    for start, end in merged:
        if start > line_end:
            line_start = text.rfind("\n", 0, start) + 1
            nl = text.find("\n", start)
            line_end = len(text) if nl < 0 else nl
            jsonl = _PIN_JSONL_LINE.match(text, line_start) is not None and text[
                line_start:line_end
            ].rstrip(" \t\r").endswith("}")
            pos, in_string = line_start, False
        if jsonl:
            for m in _PIN_JSON_QUOTE.finditer(text, pos, start):
                if m.group() == '"':
                    in_string = not in_string
            pos = end
            if not in_string:
                # a span inside the last replacement joins it without walking the number again: each character
                # is walked once, however many takes a number-looking run holds (xreview r3 on #812)
                if out and start < out[-1][1]:
                    start = out[-1][0]
                    end = max(end, out[-1][1])
                    out.pop()
                else:
                    # the last replacement ends at a character that is not part of a number (its own number's end,
                    # or its string's closing quote), so this walk never enters it
                    while start > 0 and text[start - 1] in _PIN_JSON_NUMBER_CHARS:
                        start -= 1
                while end < line_end and text[end] in _PIN_JSON_NUMBER_CHARS:
                    end += 1
                pos = end
                out.append((start, end, '"' + CODE_PLACEHOLDER + '"'))
                continue
        out.append((start, end, CODE_PLACEHOLDER))
    return out


def _pin_text_spans(original: str, letters: bool) -> List[List[int]]:
    """The spans one reading of the line takes, merged and in the text's positions (see :func:`_redact_pin_prose`)."""
    text, at, shift = _pin_view(original, letters)
    held, runs = _pin_free_spans(text)
    # a PIN word inside a placeholder ("[redacted vault my-passcode]") is part of it
    hstarts = [a for a, _ in held]

    def held_end(x: int) -> "int | None":
        k = bisect.bisect_right(hstarts, x) - 1
        return held[k][1] if k >= 0 and x < held[k][1] else None

    cue_matches = _pin_matches(_PIN_CUE, text, held_end)
    if not cue_matches:
        return []
    cues = [m.start() for m in cue_matches]
    spans = _pin_after_runs(text, [m.end() for m in cue_matches])
    spans += _pin_before_runs(text, cues, held)
    spans += [(a, e) for a, e in runs if _PIN_AFTER.match(text, e)]

    def digits(a: int, b: int) -> int:
        return sum(1 for c in text[a:b] if "0" <= c <= "9")

    run_end = dict(runs)
    accounts: List[Tuple[int, int, int, int]] = []  # (match start, run start, run end, match end)
    # a label inside a placeholder ("[redacted vault client]") is part of it (CodeRabbit on #812)
    for m in _pin_matches(_ACCOUNT_LABEL, text, held_end):
        e = run_end.get(m.end())
        if e is not None and digits(m.end(), e) >= _ACCOUNT_DIGITS:
            accounts.append((m.start(), m.end(), e, e))
    for a, e in runs:
        if digits(a, e) >= _ACCOUNT_DIGITS:
            m = _ACCOUNT_AFTER.match(text, e)
            if m:
                accounts.append((a, a, e, m.end()))
    # an account pairs with the nearest PIN word on either side within _PIN_PAIR_REACH of content, counted as the
    # windows count it (xreview r1 on #812: whitespace between them is free)
    reach: Dict[int, int] = {}

    def reach_from(cue: int) -> int:
        if cue not in reach:
            reach[cue] = _pin_reach(text, cue, _PIN_PAIR_REACH, held_end)
        return reach[cue]

    for ms, a, e, me in accounts:
        k = bisect.bisect_left(cues, ms)
        if (
            (k < len(cues) and cues[k] < me)
            or (k > 0 and ms <= reach_from(cues[k - 1]))
            or (
                k < len(cues)
                and _pin_cost(text, me, cues[k], _PIN_PAIR_REACH, held_end) <= _PIN_PAIR_REACH
            )
        ):
            spans.append((a, e))
    ids = _pin_identifiers(text, at if letters else None)
    if ids:
        ends = [hi for _, hi in ids]
        spans = [piece for a, e in spans for piece in _pin_outside(text, a, e, ids, ends)]
    if not spans:
        return []
    # overlapping spans are one, to the furthest end (CodeRabbit on #809); then back to the text's positions, where
    # a span ending on an escaped digit ends after the whole escape
    merged: List[List[int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if at:

        def to_text(i: int) -> int:
            k = bisect.bisect_right(at, i) - 1
            return i if k < 0 else i + shift[k]

        merged = [[to_text(a), to_text(e)] for a, e in merged]
    return merged


def _redact_pin_prose(original: str) -> str:
    """Two readings of the line, and every span either takes. The first is #812's: an escape of a decimal digit is
    its digit, every other escape is held whole and costs the windows nothing. The second, only for a line holding
    a "\\u" escape, reads every eligible Unicode escape ("\\uXXXX" or a surrogate pair) as the character it spells
    (a quote, backslash, control character or lone surrogate stays held; "\\/" and the other JSON escapes are not
    decoded), so a PIN word or an account label written with an escaped letter is found (Flow 2b8610af); it
    reads the line as the plain text it spells, a decoded letter costing what a letter does, and decoding makes no
    held span (:func:`_pin_unforge`, :func:`_pin_identifiers`). So the pass takes everything #812's took (xreview
    r1-r3 on #818: a decoded escape that hid a PIN word, used up a window or made an identifier is read the first
    way too)."""
    spans = _pin_text_spans(original, letters=False)
    if "\\u" in original:
        spans += _pin_text_spans(original, letters=True)
    if not spans:
        return original
    merged: List[List[int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    out, pos = [], 0
    for start, end, placeholder in _pin_replacements(original, merged):
        out.append(original[pos:start])
        out.append(placeholder)
        pos = end
    out.append(original[pos:])
    return "".join(out)


# --- Values named as secrets -------------------------------------------------------------------
# A bare password or a random key has no shape to match, but it is usually printed beside its
# name: an ``env`` dump, a ``.env`` file, a JS or JSON config, a connection URL (2026-11-07: a
# session printed an attacker's dump of a calcom env, a database URL password and NEXTAUTH_SECRET,
# and no shape above matched either). This pass keeps the name and replaces only the value with
# ``[redacted assignment]``, with no hash because a password may be guessable.

# The key's last word names a secret: PASSWORD, NEXTAUTH_SECRET, apiKey, client_secret, DB_PASS,
# GOOGLE_API_CREDENTIALS, CALENDSO_ENCRYPTION_KEY. The word starts the key, follows "_", "." or
# "-", or starts a camelCase hump (case-sensitive), and ends it; so "bypass", "max_tokens" and
# "SECRET_FILE" are not secret names. An ``aesKey`` (2026-12-14: a smart-bulb library printed its
# devices with ``'aesKey': ['<16 characters>']``, a local device key too short for the shapes; Flow
# 8a2589a5) is one too.
_SECRET_NAME = re.compile(
    r"(?:^|(?<=[_.\-])|(?<=[a-z0-9])(?=[A-Z]))"
    r"(?i:pass(?:word|wd|phrase)?|pwd|secret|token|credentials?|t?otp|"
    r"(?:api|access|private|secret|encryption|signing|auth|master|client|aes)[_\-]?key)$"
)

# A key and its "=" or ":": KEY=, KEY: , "key": , key=', a JSON-escaped \"key\": in a raw JSONL
# line, --password=. Only the key is matched here, never its value, so a key that names no secret
# cannot swallow one that follows it ("user: password=...").
_KEY = re.compile(
    r"(?<![A-Za-z0-9_.])(?P<name>[A-Za-z_][A-Za-z0-9_.\-]{0,80})(?:\\?[\"'])?(?P<sep>[ \t]*[=:][ \t]*)"
)
# Bare after a tight "=" (KEY=value: env files, CLI flags, kwargs): everything to whitespace.
# A quote mid-value is part of it ("ab''cd", "ab'\\xcd"); one followed by whitespace, , ; ) } ],
# the end or a raw JSONL escape closes an enclosing string. A backslash is part of it too, except
# one starting a raw JSONL escape (\n, \r, \t, \"), which ends the line or the string; \\ is a
# literal backslash.
_BARE_TIGHT = re.compile(r"(?:[^\s\"'\\]|\\\\|\\(?![nrt\"\\])|[\"'](?![\s,;)}\]]|$|\\[nrt\"]))+")
# Bare after ": " or " = " (YAML, prose, code): stops at punctuation that ends an expression.
_BARE_LOOSE = re.compile(r"(?P<v>[^\s\"'\\,;)}\]\[<>(]+)(?P<after>[(\[]?)")
# YAML block scalar: "password: |" then lines indented deeper than the key.
_BLOCK = re.compile(r"[|>][-+]?[ \t]*(?=\n|$)")

# The start of scheme://user: , where the password follows. The scheme is bounded and may not start
# mid-word; the user may hold "@" and "'" (smtp://jp@example.org:…). The password itself runs to the
# LAST "@" in its whitespace-delimited run, so one holding "@" or "/" is replaced whole. A path or
# query holding "@" is replaced with it: over-redaction, never a leak (see _redact_url_passwords).
# A backslash is part of the user and the run, as in _BARE_TIGHT ("pa\ss", "DOMAIN\user", "\\" in a
# raw JSONL line), unless it starts a raw JSONL escape. The two backslash forms are disjoint, so a
# long run of them cannot backtrack exponentially.
_URL_BACKSLASH = r"\\\\|\\(?![nrt\"\\])"
_URL_HEAD = re.compile(
    r"(?<![a-z0-9+.\-])[a-z][a-z0-9+.\-]{0,30}://(?:[^\s:/\"\\]|" + _URL_BACKSLASH + r")+:", re.I
)
_URL_RUN = re.compile(r"(?:[^\s\"\\]|" + _URL_BACKSLASH + r")*")
# A URL password kept as written: a reference or a placeholder, never a word.
_URL_REFERENCE = re.compile(
    r"\$\{[^{}\n]{1,200}\}|\$[A-Z_][A-Z0-9_]{0,80}|\{\{[^{}\n]{1,200}\}\}|"
    + _PLACEHOLDER
    + r"|\[(?:REDACTED|redacted)\]"
)

# A whole value that is a reference or a mask, not a secret: $VAR (upper case: "$ecr3t" is a
# value), ${VAR}, $(cmd), %(name)s, {{ x }}, <your key>, a placeholder this module wrote or a bare
# [REDACTED], ***, xxxx, ..., and a few words. Every part is bounded, so checking stays linear.
_NOT_A_VALUE = re.compile(
    r"(?:\$[A-Z_][A-Z0-9_]{0,80}|\$\{[^{}\n]{1,200}\}|\$\([^()\n]{1,200}\)"
    r"|%\([A-Za-z_][A-Za-z0-9_]{0,80}\)s|\{\{[^{}\n]{1,200}\}\}|<[^<>\n]{1,100}>"
    r"|" + _PLACEHOLDER + r"|\[(?:REDACTED|redacted)\]|\[REDACTED-[A-Z0-9\-]{1,40}\]\**"
    r"|\*{1,64}|[xX]{3,64}|\.{3,8}|\u2026"
    r"|(?i:changeme|example|redacted|none|null|nil|true|false|undefined|placeholder|dummy"
    r"|your[_\-](?:api[_\-]?key|key|token|secret|password)))"
)
# The same, at the start of a tight bare value, for a reference that holds spaces
# ("$(bw get password db)", "<your key>", "{{ vault_db }}", "[redacted github sha256:…]"). It is
# kept only when the value ends right after it; "${VAR}secret" is redacted, reference and all.
_LEADING_REFERENCE = re.compile(
    r"\$\{[^{}\n]{1,200}\}|\$\([^()\n]{1,200}\)|\{\{[^{}\n]{1,200}\}\}|<[^<>\n]{1,100}>"
    r"|" + _PLACEHOLDER + r"|\[(?:REDACTED|redacted)\]"
)
_DOTTED_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")

ASSIGNMENT_PLACEHOLDER = "[redacted assignment]"


def _placeholder_value(value: str) -> bool:
    return _NOT_A_VALUE.fullmatch(value) is not None


def _mixed(value: str) -> bool:
    """For a bare value after ": " or " = ", where prose and code live: at least 8 characters of
    at least two kinds (lower, upper, digit, symbol), so "rotated", "compromised",
    "authenticationrequired" and "default_credentials_provider" stay readable."""
    kinds = (
        any(c.islower() for c in value),
        any(c.isupper() for c in value),
        any(c.isdigit() for c in value),
        any(not c.isalnum() and c not in "_.-" for c in value),
    )
    return len(value) >= 8 and sum(kinds) >= 2


def _plain_quote_end(text: str, i: int, quote: str):
    """Index of the quote closing a value that starts at ``i``, honouring backslash escapes and
    spanning lines; None when the text ends first."""
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
        elif c == quote:
            return i
        else:
            i += 1
    return None


def _escaped_quote_end(text: str, i: int):
    """For a value inside a JSON string that is itself inside a JSON string (a raw JSONL line:
    {\"password\":\"…\"}), the index of the \" closing it. Each raw escape is decoded first, then
    the inner string's own escapes are honoured, so \\\" inside the value does not close it."""
    n, inner_escaped = len(text), False
    while i < n:
        c = text[i]
        if c == '"':
            return None  # the outer string ended: not the shape we thought
        if c != "\\":
            inner_escaped, i = False, i + 1
            continue
        if i + 1 >= n:
            return None
        u = text[i + 1]
        if inner_escaped:
            inner_escaped = False
        elif u == "\\":
            inner_escaped = True
        elif u == '"':
            return i
        i += 2
    return None


def _block_span(text: str, key_start: int, at: int):
    """The lines of a YAML block scalar after "key: |": those indented deeper than the key."""
    line_start = text.rfind("\n", 0, key_start) + 1
    indent = len(text[line_start:key_start]) - len(text[line_start:key_start].lstrip(" "))
    end = text.find("\n", at)
    if end == -1:
        return None
    first = pos = end + 1
    last = None
    while pos < len(text):
        nl = text.find("\n", pos)
        line = text[pos : nl if nl != -1 else len(text)]
        if line.strip() and len(line) - len(line.lstrip(" ")) <= indent:
            break
        if line.strip():
            last = pos + len(line)
        if nl == -1:
            break
        pos = nl + 1
    return (first, last) if last else None


def _quoted(text: str, at: int):
    """(start, end) of a quoted value at ``at``; None when no quote opens there; False when one
    opens and never closes. A failed search is not repeated for a later key: that key's own
    opening quote would have closed it, so at most one search per quote kind runs to the end."""
    if text.startswith('\\"', at):
        start = at + 2
        end = _escaped_quote_end(text, start)
    elif at < len(text) and text[at] in "\"'":
        start = at + 1
        end = _plain_quote_end(text, start, text[at])
    else:
        return None
    if end is None:
        return False
    return (start, end) if end > start else None


def _value_span(text: str, key: re.Match):
    """Where the secret value after a secret-named key sits, or None to leave it."""
    at = key.end()
    q = _quoted(text, at)
    if q:
        return None if _placeholder_value(text[q[0] : q[1]]) else q
    if q is False:
        at += 2 if text.startswith('\\"', at) else 1  # an unclosed quote: the rest is bare
    if key.group("sep") == "=" or q is False:
        lead = _LEADING_REFERENCE.match(text, at)
        if lead:
            if not _BARE_TIGHT.match(text, lead.end()):
                return None  # the value ends with the reference: same terminators as below
            rest = _BARE_TIGHT.match(text, lead.end())
            return (at, rest.end() if rest else lead.end())
        v = _BARE_TIGHT.match(text, at)
        if v is None or _placeholder_value(v.group(0)):
            return None
        return v.span()
    if ":" in key.group("sep") and _BLOCK.match(text, at):
        return _block_span(text, key.start(), at)
    v = _BARE_LOOSE.match(text, at)
    if v is None:
        return None
    value = v.group("v")
    # "password = getpass()", "token = os.environ[...]", "secret = self.secret": code, not a value.
    if v.group("after") or _DOTTED_IDENTIFIER.match(value) or _placeholder_value(value):
        return None
    return v.span("v") if _mixed(value) else None


# A flat list after a secret-named key and ":" or a spaced "=": ``'aesKey': ['…', '…']``,
# ``"api_key": ["…"]``, ``aes_key = [a, b]``. Each item is a quoted string (plain or
# JSON-escaped once) or a bare scalar, separated by commas and blanks (line breaks included). Each item's value
# goes, a quoted one inside its own quotes; a placeholder, a reference or an ellipsis stays. The list is read
# only when it is flat and well formed: an item that opens a list or an object, a quote that never closes, or
# anything else where a comma or the closing bracket belongs, leaves the value to the scalar rules (which leave
# a list after ":"; the long-id shapes may still catch its items). A list cut off by the end of the text is
# taken as far as it goes. After a tight "=" (``KEY=[…]``) the old rule stands: everything to the next blank.
# One scan moves forward every turn, so it is linear in its list. Scans of different keys can overlap where a key
# sits inside a kept item of an earlier list (xreview r2-r4 of #717): they then meet the same turn starts (a turn
# starts after a comma and its blanks, wherever the scan began). What a scan does from a turn start depends only on
# the text, so every scan in one assignment pass shares a memo of each turn start's outcome (its spans to the end
# of the list, or None), and a scan that reaches a known start stops there. Every turn start is then scanned once
# per pass, and each turn reads its own stretch plus a bounded look-ahead (a failed reference attempt, about 200
# characters), so all the list scans of a pass are linear in the text. The outcome is the one an unshared scan
# gets: unlike a budget (rounds 2-6), it does not depend on the text's length, so a later pass that shortens the
# text cannot change a list's outcome on a second redact() (xreview r7).
_LIST_BLANK = re.compile(r"(?:[ \t\r\n]|\\[nrt])*")
_LIST_SCALAR = re.compile(r"[^\s,\"'\\\[\]{}]+")
# A bare item kept as is: a reference or placeholder, including the bracketed forms _NOT_A_VALUE knows that
# _LEADING_REFERENCE does not ("[REDACTED-API-KEY]", with optional stars), so such an item does not make the list
# fall back and leave its neighbours (CodeRabbit on #717).
_LIST_REFERENCE = re.compile(_LEADING_REFERENCE.pattern + r"|\[REDACTED-[A-Z0-9\-]{1,40}\]\**")


def _list_spans(
    text: str, key: re.Match, memo: Dict[int, Tuple[Optional[List[Tuple[int, int]]], int]]
):
    """Spans of the items of a flat list right after ``key``; None when no flat list starts there. ``memo`` is
    shared by every key of one assignment pass over ``text``: turn start -> (the outcome of the scan that passed
    it, how many of its spans came before that start)."""
    at = key.end()
    if key.group("sep") == "=" or not text.startswith("[", at):
        return None
    i = _LIST_BLANK.match(text, at + 1).end()
    if text.startswith("]", i):
        return []
    spans: List[Tuple[int, int]] = []
    path: List[Tuple[int, int]] = []
    while True:  # each turn moves i forward, so one scan is linear in its list
        known = memo.get(i)
        if known is not None:
            tail, before = known
            result = None if tail is None else spans + tail[before:]
            break
        path.append((i, len(spans)))
        if i >= len(text):
            result = spans  # cut off by the end of the text
            break
        q = _quoted(text, i)
        if q is False:
            result = None
            break
        if q is not None:
            s, e = q
            close = e + (2 if text.startswith('\\"', e) else 1)
        elif text[i] in "\"'" or text.startswith('\\"', i):
            s = e = close = i + (2 if text[i] == "\\" else 1)  # an empty string: nothing to take
            close += 2 if text[i] == "\\" else 1
        else:
            # A bare placeholder or reference ("[redacted …]") is an item, kept.
            ref = _LIST_REFERENCE.match(text, i)
            v = ref or _LIST_SCALAR.match(text, i)
            if v is None:
                result = None
                break
            s, e = v.span()
            close = e
        if e > s and not _placeholder_value(text[s:e]):
            spans.append((s, e))
        i = _LIST_BLANK.match(text, close).end()
        comma = text.startswith(",", i)
        if comma:
            i = _LIST_BLANK.match(text, i + 1).end()
        if i >= len(text):
            result = spans
            break
        if comma and text[i] != "]":
            continue  # a trailing comma closes the list like the last item
        result = spans if text[i] == "]" else None
        break
    for pos, before in path:
        memo[pos] = (result, before)
    return result


def _redact_url_passwords(text: str) -> str:
    """Every scheme://user:password@ password, read to the last "@" of its run. A run is scanned for
    its last "@" once, however many URLs it holds, so a long run of heads stays linear."""
    out, pos, run_end, last_at = [], 0, -1, -1
    for h in _URL_HEAD.finditer(text):
        start = h.end()
        if h.start() < pos:
            continue
        if start > run_end:
            run_end = _URL_RUN.match(text, start).end()
            last_at = text.rfind("@", start, run_end)
        if last_at <= start:
            continue
        pw = text[start:last_at]
        if _URL_REFERENCE.fullmatch(pw):
            continue
        out.append(text[pos:start])
        out.append(ASSIGNMENT_PLACEHOLDER)
        pos = last_at
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


# A PIN is short and all digits, which the prose rule above would leave ("PIN: 4821", 2026-11-08: a
# registrar's support PIN was mined). So a PIN name takes a value of 4-12 digits, in any form, and
# nothing else: "pin: true" and "pin=numpy" are left.
_PIN_NAME = re.compile(
    r"(?:^|(?<=[_.\-])|(?<=[a-z0-9])(?=[A-Z]))(?i:pin(?:[_\-]?(?:code|number))?|passcode)$"
)
# 4 or more digits, each optionally after one space or "-" ("4821", "1234 5678", "4 8 2 1"),
# taken whole: a longer run after a PIN name (a card number?) is replaced too, never cut short.
_PIN_DIGITS = re.compile(r"[0-9](?:[ \-]?[0-9]){3,}(?![0-9A-Za-z])")

# A Bitwarden custom field, {"name": "…", "value": "…", "type": N}: the value's own key says
# nothing, its sibling "name" does ("API Key", "Recovery PIN"), and type 1 is a hidden field, a
# secret by the vault's own account. The siblings are looked for in the object around each "value",
# in any order, compact or pretty-printed (`bw get item --pretty`, jq), and inside a raw JSONL line,
# where every quote is \". Whitespace runs are two disjoint forms, so they cannot backtrack.
_WS = r"(?:[ \t\r\n]|\\[nrt])*"
_VALUE_KEY = re.compile(r'(?P<q>\\?)"value(?P=q)"' + _WS + ":" + _WS)
_FIELD_NAME = re.compile(
    r'(?P<q>\\?)"name(?P=q)"'
    + _WS
    + ":"
    + _WS
    + r'(?P=q)"(?P<fname>(?:[^"\\\n]|\\[^\n]){1,200}?)(?P=q)"'
)
_FIELD_HIDDEN = re.compile(r'\\?"type\\?"' + _WS + ":" + _WS + r"1(?![0-9])")
# How far from a "value" its object's braces are looked for: a field object is small.
_FIELD_REACH = 1000
_FIELD_FALLBACK = 300
_FIELD_NAME_SEP = re.compile(r"[^A-Za-z0-9]+")
# A vault item's free-text notes often hold what its other fields do not (recovery codes, a PIN,
# a second password). "notes" is redacted only near "object": "item", before it as `bw get item`
# prints it or after it as `jq -S` sorts it. Proximity, not containment: a "notes" just after a
# closed item is redacted too, which over-redacts and never leaks.
_BW_ITEM = re.compile(r'\\?"object\\?"' + _WS + ":" + _WS + r'\\?"item\\?"')
_BW_ITEM_WINDOW = 4000


def _pin_span(text: str, key: re.Match):
    at = key.end()
    q = _quoted(text, at)
    if q:
        return q if _PIN_DIGITS.fullmatch(text, q[0], q[1]) else None
    v = _PIN_DIGITS.match(text, at)
    return v.span() if v else None


def _secret_field(name: str) -> bool:
    words = _FIELD_NAME_SEP.sub("_", name).strip("_")
    return bool(_SECRET_NAME.search(words) or _PIN_NAME.search(words))


def _structural_quote(text: str, i: int, escaped: bool) -> bool:
    """Whether the quote at ``i`` opens or closes a string. In JSON a quote after an even run of
    backslashes does. In a raw JSONL line the object is itself inside a string, so its quotes are
    written \" and its escaped backslashes \\\\: one there sits after a run of 1, 5, 9 … backslashes
    (an escaped quote inside it after 3, 7 …, the outer string's own quotes after none)."""
    j = i
    while j > 0 and text[j - 1] == "\\":
        j -= 1
    run = i - j
    return run % 4 == 1 if escaped else run % 2 == 0


_STRUCTURE = re.compile(r'["{}]')


def _plain_quotes(text: str, lo: int, hi: int, escaped: bool):
    """The structural quotes in text[lo:hi] counted in C, or None when a backslash run there could
    hide one. Without a doubled backslash every run is 0 or 1 long, so in plain JSON a structural
    quote is one with no backslash before it, and in a raw JSONL line one with exactly one."""
    if escaped:
        if "\\\\" in text[lo:hi]:
            return None
        return text.count('\\"', lo, hi)
    if "\\" in text[lo:hi]:
        return None
    return text.count('"', lo, hi)


def _brace_left(text: str, at: int, floor: int, escaped: bool) -> int:
    """The nearest "{" before ``at`` that is outside every string; -1 if none within ``floor``.
    The usual window is counted in C between brace candidates; one with long backslash runs is
    walked quote by quote, each run read once. Either way linear in the reach."""
    # A quote or backslash at the very edge may belong to a run that starts outside the window; it
    # lies before every brace candidate, so it never counts, and stepping past it keeps C counting
    # exact.
    while floor < at and text[floor] in '"\\':
        floor += 1
    if _plain_quotes(text, floor, at, escaped) is not None:
        quotes, end = 0, at
        lo = text.rfind("{", floor, end)
        while lo != -1:
            quotes += _plain_quotes(text, lo, end, escaped)
            if quotes % 2 == 0:
                return lo
            end, lo = lo, text.rfind("{", floor, lo)
        return -1
    quotes = 0
    for i in reversed([m.start() for m in _STRUCTURE.finditer(text, floor, at)]):
        c = text[i]
        if c == '"':
            quotes += _structural_quote(text, i, escaped)
        elif c == "{" and quotes % 2 == 0:
            return i
    return -1


def _brace_right(text: str, at: int, ceiling: int, escaped: bool) -> int:
    if _plain_quotes(text, at, ceiling, escaped) is not None:
        quotes, start = 0, at
        hi = text.find("}", start, ceiling)
        while hi != -1:
            quotes += _plain_quotes(text, start, hi, escaped)
            if quotes % 2 == 0:
                return hi
            start, hi = hi, text.find("}", hi + 1, ceiling)
        return -1
    quotes = 0
    for m in _STRUCTURE.finditer(text, at, ceiling):
        i, c = m.start(), m.group()
        if c == '"':
            quotes += _structural_quote(text, i, escaped)
        elif c == "}" and quotes % 2 == 0:
            return i
    return -1


def _field_siblings(text: str, key_start: int, value_end: int, escaped: bool):
    """The text of the object around a "value", less the value itself. A brace inside a string is
    skipped. When no brace closes it within reach, the text within reach on each side stands in:
    a neighbour's name may then count, which over-redacts and never leaks."""
    lo = _brace_left(text, key_start, max(0, key_start - _FIELD_REACH), escaped)
    hi = _brace_right(text, value_end, value_end + _FIELD_REACH, escaped)
    if lo == -1:
        lo = max(0, key_start - _FIELD_FALLBACK)
    if hi == -1:
        hi = value_end + _FIELD_FALLBACK
    return text[lo:key_start] + text[value_end:hi]


def _secret_names(siblings: str):
    """None when no "name" sits among the siblings (not a field), else whether any is secret-ish."""
    names = [m.group("fname") for m in _FIELD_NAME.finditer(siblings)]
    if not names:
        return None
    return any(_secret_field(n) for n in names)


def _redact_fields(text: str, wide: bool = False) -> str:
    if '"value' not in text and 'value\\"' not in text:
        return text
    if wide:
        # Distance aside: any secret-ish name or hidden field anywhere makes every field secret.
        anywhere = _secret_names(text) or bool(_FIELD_HIDDEN.search(text))
        if not anywhere:
            return text
    # Where a secret-ish name or a hidden type sits, found once: a value with neither within reach
    # is skipped before any brace walk, so text full of ordinary {"value": …} stays cheap.
    marks = sorted(
        [m.start() for m in _FIELD_NAME.finditer(text) if _secret_field(m.group("fname"))]
        + [m.start() for m in _FIELD_HIDDEN.finditer(text)]
    )
    if not marks:
        return text
    out, pos = [], 0
    for m in _VALUE_KEY.finditer(text):
        if m.start() < pos:
            continue
        span = _quoted(text, m.end())
        if not span:
            continue  # null, a number, or an unclosed string
        if not wide:
            near = bisect.bisect_left(marks, m.start() - _FIELD_REACH)
            if near == len(marks) or marks[near] > span[1] + _FIELD_REACH:
                continue
            close = span[1] + (2 if m.group("q") else 1)
            siblings = _field_siblings(text, m.start(), close, bool(m.group("q")))
            secret = _secret_names(siblings)
            if secret is None:
                continue  # not a field: {"value": …} alone says nothing
            if not (secret or _FIELD_HIDDEN.search(siblings)):
                continue
        if _placeholder_value(text[span[0] : span[1]]):
            continue
        out.append(text[pos : span[0]])
        out.append(ASSIGNMENT_PLACEHOLDER)
        pos = span[1]
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


def _bw_notes(text: str, key: re.Match, items: List[int], wide: bool) -> bool:
    """Whether a quoted "notes" key sits in a vault item: an "object": "item" marker (``items``,
    their offsets, found once per pass) near it, or, in the wide pass, anywhere."""
    after = key.end("name")
    quoted = text.startswith('"', after) or text.startswith('\\"', after)
    if key.group("name") != "notes" or not quoted or not items:
        return False
    if wide:
        return True
    near = bisect.bisect_left(items, key.start() - _BW_ITEM_WINDOW)
    return near < len(items) and items[near] <= key.end() + _BW_ITEM_WINDOW


def _redact_assignments(text: str, wide: bool = False) -> str:
    if "=" not in text and ":" not in text:
        return text
    text = _redact_url_passwords(text)
    text = _redact_fields(text, wide)
    items = (
        [m.start() for m in _BW_ITEM.finditer(text)]
        if '"notes' in text or 'notes\\"' in text
        else []
    )
    out, pos = [], 0
    memo: Dict[int, Tuple[Optional[List[Tuple[int, int]]], int]] = {}
    for k in _KEY.finditer(text):
        if k.start() < pos:
            continue
        name = k.group("name")
        secret = _SECRET_NAME.search(name) is not None
        if secret or _bw_notes(text, k, items, wide):
            spans = _list_spans(text, k, memo) if secret else None
            if spans is None:
                span = _value_span(text, k)
                spans = [span] if span else []
        elif _PIN_NAME.search(name):
            span = _pin_span(text, k)
            spans = [span] if span else []
        else:
            continue
        for start, end in spans:
            out.append(text[pos:start])
            out.append(ASSIGNMENT_PLACEHOLDER)
            pos = end
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


def redact_documents(documents):
    """Documents as a write passes them (a list, a single string, or None), redacted."""
    patterns()  # a write with nothing to scan still fails on a broken config
    if documents is None:
        return None
    if isinstance(documents, str):
        return redact(documents)
    return [redact(d) if isinstance(d, str) else d for d in documents]


# A metadata field named for a digest or an id holds one by design (a content hash for dedup): the
# #619 hex shape would replace it and break lookups (test_convo_miner dedup). Only that: a direct value
# that is ENTIRELY hex, under a key whose whole "_"-suffix names a digest or an id, skips the hex shape.
# A token-shaped value there (mixed case: no digest is) is still redacted, and so is anything nested.
_WHOLE_HEX = re.compile(
    r"[0-9a-fA-F]+(?:[,;][0-9a-fA-F]+)*"
)  # one digest, or a "," / ";" list of them
# (a bundle's content_hash joins its conversations' digests with ",": convo_miner)
_ID_FIELD = re.compile(
    r"(?i)(?:^|_)(?:hash|sha\d*|digest|ids?|ino|checksum|etag|fingerprint|recipe)\Z"
)  # \Z, not $: "$" also matches before a final newline ("content_hash\n" is not this key)
# Not when the key names a credential (Flow 5a8f7157): "webhook_id" ends like an id, but a webhook id is a bearer
# credential (#692), and an unkeyed hash of a short secret ("password_hash") can be guessed offline. Author, authority,
# tokenizer, tokenization and secretary only start like one, in any case ("AUTHOr", "TOKENIzer"), unless a capital after
# a lower-case letter starts a new word there ("secretArn", "tokenIssued", "authOrigin"). Each is told by the letters
# after it ("ary", "ize", "or" but not "orize" or "origin"), so "SECRETARN" and "TOKENISSUED" are not taken for them.
# "Or" is one capital in odd casing, not the end of a lower-case "author", so "AUTHOrIZATION" is no author's either.
# No new word may start anywhere inside such a word: "TOKENIsActive" and "SECRETAriaLabel" are "is active" and "aria
# label", and "AUTHoR" is no author.
# palace-daemon's CHECK secret-drawers reads this name: keep it one compiled pattern.
_S = r"(?-i:(?<![a-z])|(?![A-Z]))"  # the same word goes on: no capital after a lower-case letter
_ONLY_STARTS_LIKE_ONE = (
    rf"(?i:{_S.join('author')}(?-i:(?!(?:(?<![a-z]{{2}})|(?![A-Z]))(?i:i[gsz])))"
    rf"|{_S.join('tokeni')}{_S}[sz]{_S}[aei]"
    rf"|{_S.join('secretar')}{_S}(?:y|i{_S}e|i{_S}a{_S}[lt]))"
)
_CREDENTIAL_KEY = re.compile(
    r"(?i:webhook|passw|passphrase|credential|bearer|(?:api|private|access)[-_]?key)"
    rf"|(?!{_ONLY_STARTS_LIKE_ONE})(?i:secret|token|auth)"
)
_ID_KEY = re.compile(r"(?i)(?:^|_)ids?\Z")  # the ids of _ID_FIELD, without its digests


# A metadata key that names a credential (password, pin, secret, token, dbPassword, ...: the cue set of _HASH_CRED_CUE)
# makes its whole value credential context, at any depth: every string under it, through dicts, lists and tuples. A
# context-only vault value (a short all-digit password, a dictionary word) is then taken anywhere in that value, with
# no window and no prefix; without it, such a value was kept under "password", because a value is redacted without
# its key. Over-redaction there is the safe direction. Document text keeps the cue rule (only right after a cue).
# Names a key may carry beyond the document cue set (Oracle round 1 on #728): passcode, pinCode, otp, cvv, pins, passwords,
# mypin. A word of the key is a credential name only whole ("code", "login", "pinned", "compass" are not). The words are
# read in three ways, each one pass over the key: a whole run of letters and digits ("wiFi", "PASSWORD"), the run split
# where a capital follows a lower-case letter or a digit ("userPASSCODE"), and every camelCase hump ("myURLToken").
# The cue pattern itself looks only at the key's last _HASH_CUE_WINDOW characters, for a phrase no single word says
# ("the door code is"): over a whole key it was quadratic, and cubic in a key of cue words (CodeRabbit on #728). Every
# key it named is still named, at any length; a cue word that does not end the key ("key points") now names one too.
_CRED_KEY_SEGMENT = re.compile(
    r"(?:my)?(?:pass(?:codes?|words?|wds?|phrases?)?|pwd|pw|psk|pins?|pincodes?|t?otp|cvv2?|cvc2?|secrets?|tokens?"
    r"|(?:api|private)?key|creds?|credentials?|auth|authorization|bearer|ssid|wifi|wlan|network)\Z"
)
_CRED_KEY_WORDS = (
    re.compile(r"[A-Za-z0-9]+"),
    re.compile(r"(?:[A-Z]+[a-z0-9]*|[a-z0-9]+)"),
    re.compile(r"[A-Z]?[a-z0-9]+"),
)


def _credential_key(key) -> bool:
    if not isinstance(key, str):
        return False
    text = key + ": "
    if _HASH_CRED_CUE.search(text, max(0, len(text) - _HASH_CUE_WINDOW)) is not None:
        return True
    return any(
        _CRED_KEY_SEGMENT.match(word.group(0).lower())
        for words in _CRED_KEY_WORDS
        for word in words.finditer(key)
    )


def _redact_value(
    value,
    skip_hex: bool = False,
    credential: bool = False,
    inside: bool = False,
    cued: bool = False,
):
    """``value`` with its strings redacted, at any depth; the same object when nothing changed. ``credential``: the key
    that holds this dict or list names one, so ``{"webhook": {"id": ...}}`` is judged as ``webhook_id`` is. ``inside``:
    some key above does, so an id is one of its (``{"webhooks": {"door": {"id": ...}}}``); a digest there is not.
    ``cued``: a key above it cues its whole value for the vault-hash pass (see ``_credential_key``)."""
    if isinstance(value, str):
        clean = redact(value, skip_hex=skip_hex, cued=cued)
        return value if clean == value else clean
    if isinstance(value, dict):
        out = {
            k: _redact_value(
                v,
                isinstance(k, str)
                and not credential
                and bool(_ID_FIELD.search(k))
                and not _CREDENTIAL_KEY.search(k)
                and not (inside and _ID_KEY.search(k))
                and isinstance(v, str)
                and bool(_WHOLE_HEX.fullmatch(v)),
                named := isinstance(k, str) and bool(_CREDENTIAL_KEY.search(k)),
                inside or named,
                cued or _credential_key(k),
            )
            for k, v in value.items()
        }
        return value if all(out[k] is value[k] for k in value) else out
    if isinstance(value, (list, tuple)):
        out = [_redact_value(v, credential=credential, inside=inside, cued=cued) for v in value]
        if all(a is b for a, b in zip(out, value)):
            return value
        # A changed tuple comes back as a plain one: a subclass (a namedtuple) may not rebuild
        # from a single iterable.
        return tuple(out) if isinstance(value, tuple) else out
    return value


# Identity fields (2026-11-17): a drawer is found again by its source file and its ids. The broad
# token shape rewrote a project directory segment ("-home-<user>-Projects-<name>") inside source_file,
# so a re-mine looked for the real path, saw none of the file's stored drawers, and its failed write
# deleted them. A top-level identity field holding one identifier (no whitespace) skips only the
# broad shapes: provider keys, configured patterns, vault values, codes and named assignments are
# still replaced (a real secret there is a leak, and identity loses to it). It skips the byte-array
# rule too (#746): a path whose name holds a key-named byte array ("key=[1,2,...]") is an identity,
# and rewriting it stored a source that differed from the one the drawer id derives from, so re-mine,
# purge and the collision guard missed those rows and sync could take them for missing. A path field
# (source_file, source_path) with a space in it is still a path: every rule but the byte-array one
# applies to it. drawer_id and ids are generated without a space, so a spaced one is free text. Free text
# under an id-named key is redacted in full, and so is any other key (an explicit list, never a
# suffix rule, so no key that names a credential is on it).
# CHECK palace-secrets scans every value.
_IDENTITY_FIELD = re.compile(r"source_file|source_path|drawer_id|ids?")
_ONE_IDENTIFIER = re.compile(r"\S+")
_PATH_FIELD = re.compile(r"source_file|source_path")
# a drawer's source_key (mempalace.ids.source_key): kept verbatim, and only in that exact form (row c06dd30a)
_SOURCE_KEY_VALUE = re.compile(r"[0-9a-f]{64}")
# The byte-array exemption goes by value, not by key alone (post-merge review of #746): only a value that
# reads as one path (absolute, home-relative or a drive letter, one line) keeps it. Any other value under
# an identity key, a key literal written straight into source_file for one, goes through the byte pass.
# Bound: a path whose own name spells a key-named byte array keeps it, since that path is the identity.
# One line, and a path separator (/ or \\) before the first opener: absolute, relative, UNC and URI paths
# all qualify; a key statement ("GROUP_KEY=[...]", "notes:KEY = [...]") has no separator before its
# array and goes through the byte pass. Writers store an absolute path here (the miners resolve it), so
# the wider shape only keeps other writers' paths from being rewritten (review round 1 of the follow-up).
_PATH_VALUE = re.compile(r"[^\n\r\[{]*[/\\][^\n\r]*")


# Typed values (row fe1e83a8, 2026-12-17): the vault-hash pass took a 6-digit vault value out of the microseconds of
# system timestamps (filed_at, last_modified), which then were no timestamps at all. Two shapes are typed, and a
# top-level metadata value that IS one, whole, never goes through the vault-hash pass (every other pass still runs):
# - an ISO 8601 date-time under any key but one that names a credential (_credential_key: what stands there is judged
#   as a credential first, whatever its shape), as datetime.isoformat() writes it: YYYY-MM-DD, "T" or a space, HH:MM, then
#   optional :SS, optional .fraction (1-9 digits), optional Z or +HH:MM / -HH:MM, each field in range. Every
#   character is fixed by the format except digits, so the only vault value it could hold is a digit run, and its
#   digits are the clock's (filed_at and last_modified are written by the system, never typed by a person);
# - content_hash holding sha256 digests: 64 lower-case hex each, joined by "," or ";" (convo_miner's bundles). A
#   digest is computed from the drawer's content; it is not a value anyone chose, and the content itself is redacted.
# A value with anything more (a word, a space, a second field) is not typed and is redacted in full, so a key cannot
# carry a secret past the pass by its name: the shape decides, and only these two shapes.
# re.ASCII: without it \d takes any Unicode digit (fullwidth, Arabic-Indic, ...), and int() reads those too, so a
# value someone wrote in another digit set would pass as a system timestamp and skip the vault-hash pass.
_TIMESTAMP = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d{1,9})?)?(?:Z|[+-](\d{2}):?(\d{2}))?",
    re.ASCII,
)
_CONTENT_HASHES = re.compile(r"[0-9a-f]{64}(?:[,;][0-9a-f]{64})*")


def _is_timestamp(value: str) -> bool:
    m = _TIMESTAMP.fullmatch(value)
    if not m:
        return False
    y, mo, d, hh, mm, ss, oh, om = m.groups()
    import datetime as _dt

    try:
        _dt.datetime(int(y), int(mo), int(d), int(hh), int(mm), int(ss or 0))
    except ValueError:
        return False
    return oh is None or (int(oh) <= 23 and int(om) <= 59)


def _typed_value(key, value) -> bool:
    """A top-level metadata value of a typed shape (see above): kept out of the vault-hash pass only."""
    if not isinstance(key, str) or not isinstance(value, str):
        return False
    if key == "content_hash" and _CONTENT_HASHES.fullmatch(value):
        return True
    return _is_timestamp(value) and not _credential_key(key)


def _redact_metadata(meta):
    if not isinstance(meta, dict):
        return meta
    out = {}
    for k, v in meta.items():
        if k == "source_key" and isinstance(v, str) and _SOURCE_KEY_VALUE.fullmatch(v):
            out[k] = (
                v  # a sha256 of the path, set by the write boundary: no secret, and selects need it as is
            )
        # The typed check comes next: a timestamp under an identity key ("id") is typed like under any other key.
        elif _typed_value(k, v):
            clean = redact(v, skip_hex=k == "content_hash", skip_vault_hash=True)
            out[k] = v if clean == v else clean
        elif (
            isinstance(k, str)
            and _IDENTITY_FIELD.fullmatch(k)
            and isinstance(v, str)
            and _ONE_IDENTIFIER.fullmatch(v)
        ):
            out[k] = redact(v, skip_shapes=True, skip_bytes=bool(_PATH_VALUE.fullmatch(v)))
        elif isinstance(k, str) and _PATH_FIELD.fullmatch(k) and isinstance(v, str):
            # a path with a space is still the drawer's identity: every rule but the byte-array one applies
            out[k] = redact(v, skip_bytes=bool(_PATH_VALUE.fullmatch(v)))
        else:
            out[k] = _redact_value({k: v})[k]
    return meta if all(out[k] is meta[k] for k in meta) else out


def stored_identity(key: str, value: str) -> str:
    """The value a write stores for metadata ``key`` (row c06dd30a): a path the boundary rewrites (a PIN cue in a
    file name) is stored in this form. The collision guard compares stored forms with it, and the legacy count
    reads keyless rows under it; a source's rows are found by their ``source_key``, never by this form (#815)."""
    patterns()
    return _redact_metadata({key: value})[key]


def fits_stored_form(value: str, stored: str) -> bool:
    """True when ``stored`` holds redaction placeholders and is ``value`` with some text in the place of each: what an
    earlier write, under another vault list, may have stored for ``value``. Not proof on its own: two paths can fit
    one stored form."""
    segments = _PLACEHOLDER_RX.split(stored)
    first, last = segments[0], segments[-1]
    if len(segments) < 2 or not value.startswith(first):
        return False
    at = len(first)
    for segment in segments[1:-1]:
        at = value.find(segment, at + 1)  # a placeholder stands for one character or more
        if at < 0:
            return False
        at += len(segment)
    return value.endswith(last) and at < len(value) - len(last)


def redact_metadatas(metadatas):
    """Metadata as a write passes it (a list of dicts, one dict, or None), its string values
    redacted. The caller's dicts are never changed in place."""
    patterns()
    if metadatas is None:
        return None
    if isinstance(metadatas, dict):
        return _redact_metadata(metadatas)
    return [_redact_metadata(m) for m in metadatas]


# A mine child spawned by a writer that seeds it (needle_seed_fd): take the needles before any write.
_seed_from_env()
