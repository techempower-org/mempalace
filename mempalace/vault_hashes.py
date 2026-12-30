"""Build the vault hash list that ``mempalace.redact`` checks every write against.

    python -m mempalace.vault_hashes build     # a vault CLI ``sync``, then one ``list items``; prints counts only
    python -m mempalace.vault_hashes refresh   # a ``sync``, then a build only if a vault item is newer than the list
    python -m mempalace.vault_hashes diff      # report-only: the same fetch, counts of what a build would change
    python -m mempalace.vault_hashes status [--max-age HOURS]   # the list's age and size; exit 1 past HOURS
    python -m mempalace.vault_hashes attribute ROWS.jsonl   # name the vault items whose values occur in the rows

``attribute`` reads a file of drawer rows, one ``{"id", "document", "metadata", ...}`` JSON object per line, and prints
one line per vault item with a value in them: item id, TAB, item name, TAB, number of rows. It makes the same fetch as
``build``, takes the same fields of each item and matches with the redactor's own hash pass under the list's key; it
writes nothing. No value, hash, field name or row text is printed; counts go to stderr. A name is printed as
``<name withheld>`` when ``redact()`` would change it, or when it holds any vault secret of any length: as it is,
percent-, HTML- or backslash-encoded (more than once too), in other letter case, or split by spaces or invisible
characters. "Percent-encoded" is UTF-8, with no "+" for a space; "backslash-encoded" is ``\\uXXXX``, ``\\u{X}``,
``\\UXXXXXXXX``, ``\\xXX``, octal, or a backslash before a character. A listed value the vault no longer has
(replaced, deleted, retired since the build) is known by its hash alone: where the hash pass finds it (6+ characters, no space or quote in it), it withholds a name in
all those ways but other letter case. Not recognised in a name: base64,
and what ``build`` leaves out (a declared-public value, a RETIRED- or REVOKED- item, an SSH key item's key, a note's
unlabelled value that is not token-shaped), unless the list still has it. Every row is judged before the first item
line is printed, so a failure prints none, unless it is the writing of the output that fails (exit 5): part of it may
be out by then. Exit codes:

    0   done: the matching items, or none
    2   the vault did not answer: no session, a failed sync or listing, or an answer with no secret field
    3   the rows file is unreadable or malformed
    4   the list, its key or its prefix file is missing or unusable, or they are not of one build; or no vault value is
        on a list that has no prefix file, so the key cannot be told from a wrong one (a list that has only fallen
        behind is no error: the vault's own values are matched, and stderr counts those the list lacks)
    5   anything else (an unusable palace config, output nobody reads, an unforeseen error, named by its type)
    22  a wrong command line

The list goes stale as the vault changes; ``deploy/systemd/mempalace-vault-hashes.{service,timer}`` run ``diff``
(report-only) or ``build`` every 3 h, or ``refresh`` every 10 min with their ``zz-refresh.conf`` drop-ins. The
daemon needs no reload: ``redact.patterns()`` re-reads the list whenever its inode, mtime, ctime or size changes.
The list's mtime is when the build that wrote it began to fetch, so an item revised during a build is newer than it.

Every secret field of every vault item (a login's password, its earlier passwords in ``passwordHistory`` and its TOTP
seed, every hidden custom field (less one the item declares "palace-public"; the same for a login item's UUID password) and every text field under a secret label, a card's number and code, an identity's
SSN, passport and licence numbers, and in an item's notes each "label: value" line under a secret label and each
token-shaped string; less a hidden field, a labelled note value or a note token that the vault also holds as an
identifier: a login's username or URI, an identity's username, e-mail, phone or company, a text field labelled as
an id) of 6+ characters, trimmed and as is, is written
as ``vault_hash(key, value)`` (HMAC-SHA256, 16 bytes) to ``<config dir>/vault-hashes`` (0600) under a v2 header; a
login password or hidden field that is an ordinary word, or all digits and shorter than 9 (``context_only``), is
written ``c <hex>``, matched only after a credential cue. The same build first writes ``<config dir>/vault-hash-prefixes`` (0600): a keyed hash of each
strong value's first 10 characters with the lengths of the values that start that way, never a value, so a strong
value glued inside a longer token is found too; the list then names that file (``mempalace.redact``,
``VAULT_PREFIX_FILE``: its leakage and the generation marks).
The config dir must be a directory only this user can write. The key, 32 random bytes, is made once in
``<config dir>/vault-hash.key`` (0600) and kept across rebuilds: it is written whole to a private temp file and
published with ``link()``, which never replaces an existing key, so a concurrent builder sees no key or a whole
one; an existing key is reused only if it is a regular 0600 file of this user holding exactly 32 bytes as hex.
A key is made only after the vault has answered, and never beside a list whose key is gone (that list is
refused: remove it to start over), so no list is ever paired with a key it was not hashed under. No value, no item name (but by ``attribute``) and no hash is printed or logged; the CLI's stdout is parsed in memory and dropped. The
list is replaced atomically (a 0600 temp file in the same directory, then a rename), so a reader sees the old list
or the new one. A build killed between those steps (SIGKILL, power loss) can leave ``vault-hashes.tmp.<pid>``
(0600, hashes only) beside the list; the next build removes such leftovers. A failed build (the vault, the disk,
permissions, a malformed answer) prints one line to stderr naming at most the error's type, leaves the old list
in place and exits 4. It needs a POSIX system (no-follow open, a uid); elsewhere it refuses.
"""

from __future__ import annotations

import glob
import html
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from .redact import (
    HASH_KIND,
    _CIPHERS_KEY,
    _PREFIX_LEN,
    _SOURCE_KEY_VALUE,
    VAULT_HASHES_HEADER,
    VAULT_PREFIX_HEADER,
    _HASH_MAX,
    _HASH_MIN,
    _HASH_TOKENS,
    _HASH_TRAIL,
    SecretPatternsUnavailable,
    _HashPass,
    _cli_data_path,
    _credential_key,
    _hash_files,
    _keep_revision_keys,
    _load_hashes,
    _load_prefixes,
    _pattern_passes,
    _prefix_file,
    _prefix_key,
    _prefix_marks,
    _redact_with,
    _secret_field,
    _spellings,
    _typed_value,
    private_dir_problem,
    prefix_hash,
    read_private,
    vault_hash,
)

_SECRET_FIELD_TYPES = {1}  # Bitwarden custom field type 1 = hidden
_TEXT_FIELD_TYPE = 0  # a plain text custom field: listed only under a secret label (secret_label)

# Labels a vault gives a code shown once, beyond the redactor's key names (realmwatch's confirmed
# leaks held values under text fields named "api_key" and "security_code" that the list did not cover). A label can
# PROMOTE a text field; it never demotes a value (secret_fields' docstring). The code word must END the label, as the
# redactor's own key-name rule requires: "Recovery codes" names the secret, "Recovery codes help URL" only mentions
# one (xreview #680 r1).
_VAULT_LABEL = re.compile(
    r"(?i)(?:^|[^a-z0-9])(?:"
    r"(?:security|recovery|backup|verification|activation|licen[cs]e)[^a-z0-9]?(?:codes?|keys?|phrases?)"
    r"|seed[^a-z0-9]?(?:phrase|words?)|mnemonic|cvv2?|cvc2?"
    r")[^a-z0-9]*$"
)
_LABEL_MAX = 80


def secret_label(name: Any) -> bool:
    """A custom field's or a note line's label that names a secret, ending with it: the redactor's own rule for a
    key name (password, token, api key, client secret, pin, ...) or a vault label for a one-time code (security
    code, recovery codes, seed phrase, CVV)."""
    return (
        isinstance(name, str)
        and 0 < len(name) <= _LABEL_MAX
        and (_secret_field(name) or bool(_VAULT_LABEL.search(name)))
    )


# A note's "label: value" line (one per line; the label holds no ":" or "=", so the first separator ends it).
_NOTE_LINE = re.compile(r"^(?P<name>[^\n:=]{1,%d})[:=](?P<value>[^\n]*)$" % _LABEL_MAX, re.M)
_NOTE_LABEL_LEAD = " \t>*#-"
_NOTE_VALUE_QUOTES = "\"'`"
_TOKEN_MIN = 20
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9_\-+/=.~]+")
_TOKEN_ENTROPY = 3.0  # bits per character
_TOKEN_SEP = re.compile(r"[-_.~+=/]+")
_DOTTED_PART_MIN = 10  # a JWT's parts are long; a version's, a hostname's or a file name's are not
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_SLUG_WORD_MIN = 4
# Public values a note carries next to its secrets (2026-12-13): listed, they matched in every drawer that printed
# them, though nothing secret was printed (an HP switch backup's port names, a signer's fingerprint, nkey public keys,
# age recipients). The words around a token never decide (xreview r1 of #693: "fingerprint: <secret>" is a secret),
# and neither does a syntax a person could choose as a password (r2: a port name). A note token is left out only:
# - when it is a public key encoding that checks: a NATS nkey public key (56 base32 characters: a public role prefix
#   N C O A U X, 32 key bytes, a CRC16 that checks; a seed or private key is longer and starts "S" or "P") or an age
#   recipient ("age1", bech32 data that decodes to exactly 32 bytes, zero padding, a checksum that checks; a secret
#   key is "AGE-SECRET-KEY-1..."). This proves the string's encoded role, not that nobody uses it as a password: an
#   accepted limit, since such a string is published by design;
# - or when the item's owner declares it public: a plain text custom field named "palace-public" listing values
#   (whitespace or comma separated) leaves exactly those out of that item's note tokens and its hidden custom fields
#   (one whose value, trimmed, equals a declared value: an SSID kept next to its PSK, 2026-12-18), a login item's
#   (type 1) password that, trimmed, is a whole 8-4-4-4-12 hex UUID equal to a declared value (an id stored as a
#   password, Sen 2026-12-26, Flow e22be5bf), and nothing else (any other login password, a password's history, a
#   TOTP seed, a card, an identity number or a secret-labelled text field equal to one is still listed; a
#   declaration in a hidden field declares nothing). For port names, fingerprints, network names and any public
#   value with no checkable encoding.
# A whole item is left out when its name starts with "RETIRED-" or "REVOKED-" (case-insensitive, after leading
# whitespace; Sen 2026-12-26 17:3x): its values are dead, not leaks, and listing them only redacts history that
# mentions them. The prefix must start the name: "Retiredness notes" or "api RETIRED-x" lists as usual.
_NKEY = re.compile(r"[NCOAUX][A-Z2-7]{55}")
_NKEY_PUBLIC_PREFIX = {13 << 3, 2 << 3, 14 << 3, 0, 20 << 3, 23 << 3}  # N C O A U X
_AGE_RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}")
_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_DECLARED_FIELD = "palace-public"


def _crc16_xmodem(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def _nkey_public(s: str) -> bool:
    if not _NKEY.fullmatch(s):
        return False
    import base64

    try:
        raw = base64.b32decode(s + "=" * (-len(s) % 8))
    except ValueError:
        return False
    if len(raw) != 35 or raw[0] not in _NKEY_PUBLIC_PREFIX:
        return False
    return _crc16_xmodem(raw[:-2]) == int.from_bytes(raw[-2:], "little")


def _bech32_polymod(values: List[int]) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def _age_recipient(s: str) -> bool:
    """A canonical age recipient: bech32 (checksum 1), payload of exactly 32 bytes, padding bits zero."""
    if not _AGE_RECIPIENT.fullmatch(s):
        return False
    hrp, data = "age", [_BECH32.index(c) for c in s[4:]]
    if _bech32_polymod([ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + data) != 1:
        return False
    acc = bits = 0
    out = 0
    for v in data[:-6]:  # strict 5-to-8-bit conversion, padding disabled
        acc = (acc << 5) | v
        bits += 5
        while bits >= 8:
            bits -= 8
            out += 1
            acc &= (1 << bits) - 1 if bits else 0
    return out == 32 and bits < 5 and acc == 0


def _public_value(s: str) -> bool:
    """Whether a note token is a public key encoding that checks (see the block above)."""
    return _nkey_public(s) or _age_recipient(s)


_DEAD_PREFIXES = ("retired-", "revoked-")


def _dead_item(name: Any) -> bool:
    """An item whose name starts with RETIRED- or REVOKED- (see the block above): it contributes no values."""
    return isinstance(name, str) and name.lstrip().lower().startswith(_DEAD_PREFIXES)


_LOGIN_ITEM_TYPE = 1  # Bitwarden item type 1 = login


# Values the vault holds as identifiers (Sen 2026-12-30, Flow 09f9f934): a trace of the list's transcript matches
# found no password or token shape. Beyond fixture echoes, it found an app's client id that one item stores as its
# login username, and the organisation's employer identification number, a public identifier. Each was listed because
# the same string also sat in a hidden field or a note. The list holds secret fields only, so a hidden custom field, a
# note's labelled value or a note token equal (trimmed) to a value any item, retired ones included, holds in an
# identifier place is left out. The identifier places are a login's username and URIs; an identity's username,
# e-mail, phone and company; and a plain text custom field whose label ends naming an identifier. A login password,
# its history, a TOTP seed, a card or identity number and a secret-labelled text field are listed whatever they equal.
# Nothing is promoted: a context-only value stays context-only.
_IDENTIFIER_LABEL = re.compile(
    r"(?i)(?:^|[^a-z0-9])(?:"
    r"user[^a-z0-9]?(?:name|id)?|login|e[^a-z0-9]?mail|identifier|f?ein|employer[^a-z0-9]?id(?:entification)?(?:[^a-z0-9]?(?:number|no))?"
    r"|(?:client|app|application|tenant|org|organi[sz]ation|project|customer|merchant|team|workspace|account)?[^a-z0-9]?id"
    r")[^a-z0-9]*$"
)
_IDENTITY_PUBLIC = ("username", "email", "phone", "company")


def identifier_label(name: Any) -> bool:
    """A plain text custom field's label that ends naming an identifier (a username, an e-mail, a client or app id,
    an EIN), and that names no secret: a secret label always wins."""
    return (
        isinstance(name, str)
        and 0 < len(name) <= _LABEL_MAX
        and not secret_label(name)
        and bool(_IDENTIFIER_LABEL.search(name))
    )


def vault_identifiers(items: Iterable[Any]) -> frozenset:
    """Every value, trimmed, that an item holds in an identifier place (see the block above)."""
    out = set()

    def take(v: Any) -> None:
        if isinstance(v, str) and v.strip():
            out.add(v.strip())

    for it in items:
        if not isinstance(it, dict):
            continue
        login = it.get("login")
        if isinstance(login, dict):
            take(login.get("username"))
            uris = login.get("uris")
            for u in uris if isinstance(uris, list) else []:
                if isinstance(u, dict):
                    take(u.get("uri"))
        ident = it.get("identity")
        if isinstance(ident, dict):
            for k in _IDENTITY_PUBLIC:
                take(ident.get(k))
        fields = it.get("fields")
        for f in fields if isinstance(fields, list) else []:
            if isinstance(f, dict) and f.get("type") == _TEXT_FIELD_TYPE and identifier_label(f.get("name")):
                take(f.get("value"))
    return frozenset(out)


def _declared_uuid_password(item: dict, password: Any, declared: frozenset) -> bool:
    """A login item's password that is, trimmed, a whole UUID listed in the item's palace-public field."""
    if type(item.get("type")) is not int or item["type"] != _LOGIN_ITEM_TYPE:
        return False
    if not isinstance(password, str):
        return False
    p = password.strip()
    return bool(_UUID.fullmatch(p)) and p in declared


def _declared_public(fields: Any) -> frozenset:
    """Values the item's owner lists as public in a plain text field named "palace-public"."""
    out = set()
    for f in fields if isinstance(fields, list) else []:
        if (
            isinstance(f, dict)
            and type(f.get("type")) is int
            and f["type"] == _TEXT_FIELD_TYPE
            and isinstance(f.get("name"), str)
            and f["name"].strip().lower() == _DECLARED_FIELD
            and isinstance(f.get("value"), str)
        ):
            out.update(v for v in re.split(r"[\s,]+", f["value"]) if v)
    return frozenset(out)


def _unwrap(value: str) -> List[str]:
    """A note value as written (trimmed), and less any quote at its edges. The redactor's cuts stop at every quote,
    so a quote-bearing value is never one of its candidates: for a quoted value ("...") and for a secret that itself
    ends in a quote alike, the quote-less body is what it meets in a transcript. The value as written is kept too,
    never replaced (xreview #680 r1)."""
    v = value.strip()
    return [v, v.strip(_NOTE_VALUE_QUOTES)]


def _class_switches(s: str) -> int:
    """How often the character class (lower, upper, digit) changes along s, punctuation skipped."""
    n, last = 0, None
    for ch in s:
        c = "d" if ch.isdigit() else "l" if ch.islower() else "u" if ch.isupper() else None
        if c is None:
            continue
        if last is not None and c != last:
            n += 1
        last = c
    return n


def token_shaped(s: str, words: frozenset = frozenset()) -> bool:
    """A note token worth listing: 20+ characters of key-ish alphabet, letters and digits mixed (4+ class changes),
    3+ bits of entropy per character. Out: URLs and e-mails (":" and "@" are outside the alphabet), absolute paths,
    UUIDs, dotted names with a short part (versions, hostnames, file names), and slugs or relative paths, i.e. any
    token one of whose separated parts is a dictionary word of 4+ letters. Over-listing one would redact it in
    every drawer, so this is a deliberately partial heuristic: a random token of one class only (all letters, all
    digits), or with letters and digits in a few long runs, is left to a labelled note line. With no dictionary
    (``words`` empty: no system word list on the host) nothing is token-shaped, since the slug rule cannot run;
    labelled note lines are still listed (xreview #680 r2)."""
    if not words:
        return False
    if not _TOKEN_MIN <= len(s) <= _HASH_MAX or not _TOKEN_CHARS.fullmatch(s):
        return False
    if s[0] in "/~." or not any(c.isdigit() for c in s) or not any(c.isalpha() for c in s):
        return False
    if _UUID.fullmatch(s) or _class_switches(s) < 4:
        return False
    if "." in s and min(len(p) for p in s.split(".")) < _DOTTED_PART_MIN:
        return False
    parts = _TOKEN_SEP.split(s)
    if len(parts) > 1 and any(
        len(p) >= _SLUG_WORD_MIN and p.isalpha() and p.lower() in words for p in parts
    ):
        return False
    counts = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    entropy = -sum(k / len(s) * math.log2(k / len(s)) for k in counts.values())
    return entropy >= _TOKEN_ENTROPY


def _note_secrets(notes: str, words: frozenset = frozenset()) -> Tuple[List[str], List[str]]:
    """(labelled values, tokens) in an item's notes: the value of each "label: value" line whose label names a
    secret (as written, and unwrapped from a matched pair of quotes), and every token-shaped piece of the text, cut
    the way the redactor cuts text (_HASH_TOKENS, then less trailing . ! ? :), so each listed token is a candidate
    the redactor itself produces. A labelled value holding whitespace is listed but never matched: the redactor
    never takes one as a single token (redact's VAULT_HASHES notes)."""
    labelled = []
    for m in _NOTE_LINE.finditer(notes):
        if secret_label(m.group("name").strip(_NOTE_LABEL_LEAD)):
            labelled.extend(_unwrap(m.group("value")))
    tokens = []
    for rx in _HASH_TOKENS:
        for m in rx.finditer(notes):
            cand = m.group(0)
            for s in {cand, cand.rstrip(_HASH_TRAIL)}:
                if token_shaped(s, words) and not _public_value(s):
                    tokens.append(s)
    return labelled, tokens


EXIT_FAILED = 4


class BuildFailed(Exception):
    """A build that cannot finish; its message is a fixed line holding no value, name or hash."""


def secret_values(items: Iterable[Any]) -> List[str]:
    """Every secret string in a ``bw list items`` answer (parsed JSON), as is and trimmed, 6..512 characters."""
    return [v for v, _kind in secret_fields(items)]


FREE, FIXED = "free", "fixed"


def secret_fields(
    items: Iterable[Any], words: Optional[frozenset] = None, any_length: bool = False
) -> List[Tuple[str, str]]:
    """(value, kind) for every secret string. FREE: a login password, current or in its history, a hidden field, a
    text field under a secret label or a note's labelled value (a person chose it, so it can be an ordinary word);
    FIXED: a TOTP seed, a card or an identity number, a token-shaped string in a note (never demoted to context-only). A
    field's label never demotes its value: a label cannot show that a value is public (xreview 2026-12-10).
    ``words``: ``dictionary_words()``, for a caller that has read them (the slug rule of token_shaped); by default they
    are read once, at the first note. ``any_length``: every value that is not blank, also one too short or too long for
    the list."""
    out: List[Tuple[str, str]] = []
    items = list(items)
    identifiers = vault_identifiers(items)

    def add(v: Any, kind: str = FREE) -> None:
        if isinstance(v, str):
            for s in {v, v.strip()}:
                if s.strip() if any_length else _HASH_MIN <= len(s) <= _HASH_MAX:
                    out.append((s, kind))

    def add_free_form(v: Any, kind: str = FREE) -> None:
        """A hidden field's or a note's value: left out when the vault holds it as an identifier."""
        if not (isinstance(v, str) and v.strip() in identifiers):
            add(v, kind)

    for it in items:
        if not isinstance(it, dict) or _dead_item(it.get("name")):
            continue
        fields = it.get("fields")
        declared = _declared_public(fields)
        login = it.get("login") or {}
        if isinstance(login, dict):
            password = login.get("password")
            # A login item's UUID password the owner declares public is left out (block above); its history and
            # TOTP are not.
            if not _declared_uuid_password(it, password, declared):
                add(password)
            add(login.get("totp"), FIXED)
        # A rotated password is still a secret: it sits in old transcripts and mail, and may be reused elsewhere.
        history = it.get("passwordHistory")
        for h in history if isinstance(history, list) else []:
            if isinstance(h, dict):
                add(h.get("password"))
        for f in fields if isinstance(fields, list) else []:
            if not isinstance(f, dict) or type(f.get("type")) is not int:
                continue
            if f["type"] in _SECRET_FIELD_TYPES:
                v = f.get("value")
                # A hidden field the owner declares public (an SSID kept next to its PSK) is left out, in both
                # forms add() would list; nothing else is demoted by a declaration.
                if not (isinstance(v, str) and v.strip() in declared):
                    add_free_form(v)
            elif f["type"] == _TEXT_FIELD_TYPE and secret_label(f.get("name")):
                add(f.get("value"))
        notes = it.get("notes")
        if isinstance(notes, str) and notes:
            if words is None:
                words = dictionary_words()
            labelled, tokens = _note_secrets(notes, words)
            for v in labelled:
                add_free_form(v)
            for v in tokens:
                if v not in declared:
                    add_free_form(v, FIXED)
        card = it.get("card") or {}
        if isinstance(card, dict):
            add(card.get("number"), FIXED)
            add(card.get("code"), FIXED)
        ident = it.get("identity") or {}
        if isinstance(ident, dict):
            for k in ("ssn", "passportNumber", "licenseNumber"):
                add(ident.get(k), FIXED)
    return out


# Context-only entries (2026-12-10 palace measurement on a 2% drawer sample, before the flag went on): every heavy
# hitter but one was a login password that is a dictionary word (up to 1.5% of all drawers, 50 wings, mostly
# prose); random-looking values hit 1-5 drawers each, in password context. So a login password or hidden field that
# is a word of the system English dictionaries is written "c <hex>": redact matches it only right after a
# credential cue ("password=", "--token ", "ssid: ", "://user:"). Everything else stays strong whatever its label or
# shape (the other heavy hitter, a hidden field under a bare network label, included: over-redaction is the safe
# direction). TOTP seeds, card and identity numbers are never demoted. A dictionary-word password is a weak
# credential; the remedy is rotating it, and build() reports how many there are.
_DICTIONARIES = (
    "/usr/share/dict/american-english",
    "/usr/share/dict/british-english",
)


def dictionary_words(paths: Iterable[str] = _DICTIONARIES) -> frozenset:
    """Lower-cased words of every dictionary file present (none present: an empty set)."""
    words = set()
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                words.update(w.strip().lower() for w in f if w.strip())
        except OSError:
            continue
    return frozenset(words)


def ordinary_word(value: str, words: frozenset) -> bool:
    """A word of the system English dictionaries (case-insensitive). No shape rule: a random one-case string is a
    real secret (a random 12-letter one holds ~56 bits) and stays matched everywhere."""
    return value.lower() in words


# A short all-digit value (row fe1e83a8, 2026-12-17): a PIN or a numeric password of fewer than 9 digits is one of
# at most 10^8 strings, and digit runs of that length fill every write: the microseconds of every ISO timestamp (6
# digits, uniform), dates (8), counts, ports, pids and ids. Listed strong, a 6-digit value takes the fraction of about
# one timestamp in a million: it did, in 11 metadata leaves of 6 drawers ("...T08:15:06.[redacted vault listed]"). The
# floor is where an exact collision becomes negligible over a whole palace: at 9 digits one random 9-digit run in
# 10^9 matches, and a palace of about 2M drawers holds well under 10^8 runs of exactly 9 digits (one per drawer would
# be 2*10^6, an expected 0.002 false hits); at 8 digits the same count gives 0.02, and 8-digit runs (YYYYMMDD dates)
# are common. So below 9 a FREE digit value is context-only: taken right after a credential cue ("pin 123456",
# "password: 123456"), never in prose, a timestamp or a count. FIXED values keep their kind at every length (a card,
# an identity number, a TOTP seed or a note's token is never demoted): an all-digit FIXED value of 6-8 digits, such as
# a short licence number, stays strong and can still take an equal digit run anywhere in a document, the safe
# direction; in metadata the typed values below are out of the hash pass's reach (redact._typed_value).
_DIGITS_FLOOR = 9


def short_digits(value: str) -> bool:
    """All ASCII digits, fewer than _DIGITS_FLOOR of them (a value of 6+ characters: shorter ones are never listed)."""
    return value.isascii() and value.isdigit() and len(value) < _DIGITS_FLOOR


def context_only(value: str, kind: str, words: frozenset) -> bool:
    """Listed "c <hex>": a login password or hidden field (FREE) that is an ordinary word or a short digit run."""
    return kind == FREE and (ordinary_word(value, words) or short_digits(value))


def _key(path: str) -> bytes:
    """The HMAC key: reuse a private one, or make it once and publish it whole without replacing any key."""
    tmp = f"{path}.tmp.{os.getpid()}"
    key = secrets.token_bytes(32)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(key.hex() + "\n")
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)  # atomic and never overwrites: a key already there wins
            return key
        except FileExistsError:
            pass
    finally:
        _unlink_quiet(tmp)
    try:
        text = read_private(path).strip()
    except (OSError, ValueError):
        raise BuildFailed(
            "the key file is not a regular 0600 file of this user; not touched"
        ) from None
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise BuildFailed("the key file is not 32 bytes as lower-case hex; not touched")
    return bytes.fromhex(text)


# A host may wrap the CLI with a host-wide lock that waits up to VAULT_CLI_LOCK_WAIT seconds before the call
# runs (vault-gate's cli-lock). The wait is set here, and each call's timeout covers it plus the call itself, so a
# legitimate wait for another CLI process never uses up the whole budget (xreview r1 on #676).
_CLI_LOCK_WAIT = 120
_CLI_RUN = 180
CLI_TIMEOUT = _CLI_LOCK_WAIT + _CLI_RUN


def _cli(args: List[str], what: str) -> bytes:
    """One vault CLI call, ``--nointeraction``; its stdout is returned in memory and never printed. A failure is a
    fixed line naming the step and the error's type or the exit code, never the CLI's output."""
    bw = shutil.which("bw") or os.path.expanduser("~/.local/bin/bw")
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env["VAULT_CLI_LOCK_WAIT"] = str(_CLI_LOCK_WAIT)
    failed = None
    try:
        r = subprocess.run(
            [bw, "--nointeraction", *args], capture_output=True, timeout=CLI_TIMEOUT, env=env
        )
    except (OSError, subprocess.SubprocessError) as exc:
        failed = type(exc).__name__
    if failed is not None:  # raised outside the except: no chained exception holding CLI output
        raise BuildFailed(f"vault unreachable ({failed}); old list kept")
    if r.returncode != 0:
        raise BuildFailed(f"vault {what}answered rc {r.returncode}; old list kept")
    return r.stdout


def _vault_items() -> List[Any]:
    # The CLI lists its LOCAL copy, which changes only on an unlock or a sync: without this sync, an item added
    # in the vault after that copy was taken is never hashed, however often the list is rebuilt.
    _cli(["sync"], "sync ")
    out = _cli(["list", "items"], "")
    try:
        items = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):  # the last: nested too deep
        items = None
    if not isinstance(items, list) or not items:
        raise BuildFailed("vault answered no item list; old list kept")
    return items


def _unlink_quiet(p: str) -> None:
    """Remove ``p``; already gone (another sweeper, a finished builder) is the same outcome."""
    try:
        os.unlink(p)
    except FileNotFoundError:
        pass


def _remove_leftovers(list_path: str, key_path: str) -> None:
    """Temp files a killed build left (``<file>.tmp.<pid>``) whose pid no longer runs."""
    for p in (
        glob.glob(glob.escape(list_path) + ".tmp.*")
        + glob.glob(glob.escape(key_path) + ".tmp.*")
        + glob.glob(glob.escape(_prefix_file()) + ".tmp.*")
    ):
        pid = p.rsplit(".", 1)[-1]
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            os.kill(int(pid), 0)
            continue  # a live builder's file
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        # A reused pid keeps a stale file (removed by a later build); a file named for a dead pid is no live
        # builder's, since each builder names its files after its own pid.
        _unlink_quiet(p)


def _entries(items: List[Any], key: bytes) -> Tuple[List[str], List[str]]:
    """The list's strong entries and its context-only entries for ``items`` under ``key``, sorted."""
    words = dictionary_words()
    fields = secret_fields(items)
    always = {v for v, kind in fields if not context_only(v, kind, words)}
    cue = {v for v, kind in fields if context_only(v, kind, words)} - always
    hashes = sorted({vault_hash(key, v) for v in always})
    return hashes, sorted({vault_hash(key, v) for v in cue} - set(hashes))


def _prefix_lengths(values: Iterable[str], key: bytes) -> Dict[str, Set[int]]:
    """Prefix hash -> the lengths of the strong ``values`` that start that way (``_prefix_text`` says which)."""
    pk = _prefix_key(key)
    by_prefix: Dict[str, Set[int]] = {}
    for v in values:
        if len(v) >= _PREFIX_LEN and _HASH_TOKENS[0].fullmatch(v):
            by_prefix.setdefault(prefix_hash(pk, v[:_PREFIX_LEN]), set()).add(len(v))
    return by_prefix


def _prefix_text(items: List[Any], key: bytes) -> Tuple[str, int]:
    """The prefix file for ``items`` (``mempalace.redact``, VAULT_PREFIX_FILE) and the most lengths under one
    prefix (the probe's confirmation work per prefix hit). Values shorter than _PREFIX_LEN, or holding a character
    that ends the widest token, are left out: the first are matched only as whole tokens, the second never inside
    one token."""
    words = dictionary_words()
    always = {v for v, kind in secret_fields(items) if not context_only(v, kind, words)}
    by_prefix = _prefix_lengths(always, key)
    body = "".join(
        f"p {h} {','.join(str(n) for n in sorted(ns))}\n" for h, ns in sorted(by_prefix.items())
    )
    return VAULT_PREFIX_HEADER + "\n" + body, max((len(ns) for ns in by_prefix.values()), default=0)


def _write_private(path: str, text: str) -> None:
    """``text`` to ``path`` (0600) through a temp file named for this pid, replaced in one step."""
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        _unlink_quiet(tmp)


def build() -> int:
    list_path, key_path = _hash_files()
    d = os.path.dirname(list_path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    problem = private_dir_problem(d)
    if problem:
        raise BuildFailed(f"the config dir {problem}; nothing written")
    if os.path.lexists(list_path) and not os.path.lexists(key_path):
        # A new key would sit beside a list hashed under the lost one: it would load, and match nothing.
        raise BuildFailed(
            "a list exists without its key; remove the list to start over; nothing written"
        )
    _remove_leftovers(list_path, key_path)
    started = time.time()
    items = (
        _vault_items()
    )  # before any key is made: a failed fetch makes no key and keeps the old list
    key = _key(key_path)
    hashes, cue_hashes = _entries(items, key)
    if not hashes and not cue_hashes:
        raise BuildFailed("no secret field found; old list kept")
    # The prefix file first, then the list that names it: a build killed between the two leaves a list naming
    # another file, which readers refuse until a rebuild (never a list whose probe silently misses).
    prefix_text, most = _prefix_text(items, key)
    marks: List[str] = []
    if prefix_text.count("\n") > 1:
        _write_private(_prefix_file(), prefix_text)
        marks = list(_prefix_marks(key, prefix_text))
    else:
        _unlink_quiet(_prefix_file())  # no value to probe for: no file, and a list with no mark
    hashes = sorted(set(hashes) | set(marks))
    tmp = f"{list_path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(VAULT_HASHES_HEADER + "\n" + "".join(h + "\n" for h in hashes))
            f.write("".join("c " + h + "\n" for h in cue_hashes))
            f.flush()
            os.fsync(f.fileno())
        # refresh() compares revisions with this: an edit made since the fetch began may not be in the list.
        os.utime(tmp, (started, started))
        os.replace(tmp, list_path)
    finally:
        _unlink_quiet(tmp)
    print(
        f"vault_hashes: {len(hashes) - len(marks) + len(cue_hashes)} hashes from {len(items)} items written (0600); "
        f"{len(cue_hashes)} context-only (ordinary words or short digit runs: rotate those passwords); prefix file: "
        f"{'none' if not marks else f'{prefix_text.count(chr(10)) - 1} prefixes, at most {most} lengths under one'}"
    )
    return 0


# refresh() also rebuilds a list this old with no newer item: an item can appear with an old revision (shared into
# the account), and the vault's clock can be further off than the slack.
_REFRESH_BACKSTOP = 3 * 3600.0
# revisionDate is the vault server's clock, the list's mtime this host's. An item this much older than the list still
# counts as newer; at worst that is one build too many.
_CLOCK_SLACK = 120.0


def _newest_revision() -> Optional[float]:
    """The latest revisionDate (POSIX time) in the vault CLI's local copy, or None on any doubt: an unreadable file,
    an unknown shape, more than one account, no item, or an item whose date is missing, malformed or has no zone.
    No CLI call and no decryption: the date is stored in the clear, and every other field is dropped as it is parsed
    (``redact._keep_revision_keys``)."""
    try:
        with open(_cli_data_path(), "rb") as f:
            doc = json.load(f, object_pairs_hook=_keep_revision_keys)
        (items,) = (v for k, v in doc.items() if _CIPHERS_KEY.fullmatch(k))
        dates = [
            datetime.fromisoformat(it["revisionDate"].replace("Z", "+00:00"))
            for it in items.values()
        ]
        if not all(d.tzinfo for d in dates):
            return None
        return max(d.timestamp() for d in dates)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return None  # the caller rebuilds, and says why


def refresh() -> int:
    """Build when the list may lack a vault item: an item revised since the list's fetch began, revisions that cannot
    be read, no list, or a list older than ``_REFRESH_BACKSTOP``. Otherwise only the CLI's ``sync`` runs, and nothing
    is decrypted or written."""
    list_path, _key_path = _hash_files()
    try:
        built = os.stat(list_path).st_mtime
    except FileNotFoundError:
        built = None
    if built is None:
        why = "no list"
    elif time.time() - built > _REFRESH_BACKSTOP:
        why = f"the list is over {_REFRESH_BACKSTOP / 3600:g} h old"
    else:
        # The local copy changes only on an unlock, a sync or an edit made here.
        _cli(["sync"], "sync ")
        newest = _newest_revision()
        if newest is None:
            why = "vault item revisions unreadable"
        elif newest > built - _CLOCK_SLACK:
            why = "a vault item is newer than the list"
        else:
            print("vault_hashes refresh: current: no vault item is newer than the list")
            return 0
    print(f"vault_hashes refresh: {why}; building", flush=True)
    return build()


EXIT_STALE = 1


# attribute()'s exit codes; the module docstring lists them.
EXIT_VAULT, EXIT_ROWS, EXIT_KEY, EXIT_OTHER = 2, 3, 4, 5
_NAME_WITHHELD = "<name withheld>"
_ITEM_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class AttributeFailed(Exception):
    """An ``attribute`` run that cannot finish: an exit code and a fixed line holding no value, name or path."""

    def __init__(self, code: int, line: str):
        super().__init__(line)
        self.code = code


def _strings(value: Any, cued: bool = False) -> Iterator[Tuple[str, bool]]:
    """(string, whether a key above it names a credential) for every string in a JSON value at any depth, dict keys
    included: each is judged on its own, as a write's are."""
    if isinstance(value, str):
        yield value, cued
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k, cued
            yield from _strings(v, cued or _credential_key(k))
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v, cued)


def _unique_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """A JSON object whose keys are all different: json would keep the last of two and drop the other unread."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key occurs twice")
    return out


def _kept_source_key(key: str, value: Any) -> bool:
    """A top-level ``source_key`` in the form the redactor keeps as it is (``redact._redact_metadata``)."""
    return (
        key == "source_key" and isinstance(value, str) and bool(_SOURCE_KEY_VALUE.fullmatch(value))
    )


def _rows(path: str) -> Tuple[List[List[Tuple[str, bool]]], bool]:
    """(the ``_strings`` of each row's document and metadata (an object, or its JSON text), whether other users can
    open the file). A top-level metadata value the redactor keeps from its hash pass (a timestamp, a content hash, a
    source key) is left out; any doubt refuses the whole file, since a row or a value left out would read as no match."""
    rows = []
    is_open = False
    n = 0
    why = None
    try:
        with open(path, encoding="utf-8") as f:
            is_open = bool(os.fstat(f.fileno()).st_mode & 0o077)
            for n, text in enumerate(f, 1):
                if not text.strip():
                    continue
                row = json.loads(text, object_pairs_hook=_unique_keys)
                doc, meta = row["document"], row["metadata"]
                if isinstance(meta, str):
                    meta = json.loads(meta, object_pairs_hook=_unique_keys)
                if not (
                    isinstance(row["id"], str)
                    and isinstance(doc, (str, type(None)))
                    and isinstance(meta, (dict, type(None)))
                ):
                    raise TypeError
                judged = {
                    k: None if _typed_value(k, v) or _kept_source_key(k, v) else v
                    for k, v in (meta or {}).items()
                }
                strings = [(s, cued) for s, cued in (*_strings(doc), *_strings(judged)) if s]
                for s, _cued in strings:
                    s.encode("utf-8")  # a lone surrogate cannot be hashed
                rows.append(strings)
    except OSError as exc:
        why = f"the rows file is unreadable ({type(exc).__name__})"
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        why = f"the rows file is malformed near line {max(n, 1)} ({type(exc).__name__})"
    if why is None and not rows:
        why = "the rows file holds no row"
    if why is not None:  # raised outside the except: no chained exception holding row text
        raise AttributeFailed(EXIT_ROWS, why)
    return rows, is_open


class _RecordingPass(_HashPass):
    """The redactor's hash pass, noting the hash of each listed value it meets."""

    met: Set[str]

    def _tier(self, value: str) -> Optional[str]:
        tier = super()._tier(value)
        if tier is not None:
            self.met.add(vault_hash(self._key, value))
        return tier

    def _probe(self, tok: str, windows: Any, confirmed: Any) -> List[Tuple[int, int]]:
        found = super()._probe(tok, windows, confirmed)
        self.met.update(vault_hash(self._key, tok[i : i + n]) for i, n in found)
        return found


def _hashes_met(first: _RecordingPass, texts: List[Tuple[str, bool]]) -> Set[str]:
    """Every listed hash whose value the pass meets in ``texts``. The pass stops at the first listed form of a token
    ("v." before "v"), so it runs again without what it met until it meets nothing."""
    met: Set[str] = set()
    p = first
    while True:
        p.met = set()
        for t, _cued in texts:  # a value is met with its cue or without
            p.spans(t)
        if not p.met:
            return met
        met |= p.met
        p = _RecordingPass(p._key, p._hashes - met, p._contextual - met, p._prefixes)


_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.S)
_NUMBERED = re.compile(r"\\(?:U([0-9a-fA-F]{8})|u\{([0-9a-fA-F]{1,6})\}|([0-3]?[0-7]{1,2}))")
_ESCAPED_CONTROL = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
_NAME_FORMS_MAX = 100


def _unescaped(text: str) -> str:
    """``text`` less one level of backslash escapes, of any character: ``\\u0041``, ``\\x41``, ``\\n``, ``\\@``."""

    def char(m: re.Match) -> str:
        e = m.group(1)
        return chr(int(e[1:], 16)) if len(e) > 1 else _ESCAPED_CONTROL.get(e, e)

    return _paired(_ESCAPE.sub(char, text))


def _numbered(text: str) -> str:
    """``text`` less one level of the escapes that name a character by number and that ``_unescaped`` reads another
    way: ``\\U00000041``, ``\\u{41}`` and octal (``\\101``). A step of its own, as ``\\1`` may also be just "1"."""

    def char(m: re.Match) -> str:
        n = int(m[3], 8) if m[3] else int(m[1] or m[2], 16)
        return chr(n) if n <= sys.maxunicode else m[0]

    return _paired(_NUMBERED.sub(char, text))


def _paired(text: str) -> str:
    """``text`` with each surrogate pair as its character, and half of one as a replacement character: that half
    cannot be hashed."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


# Letters and a symbol that show as nothing: the Hangul fillers (as NFKD leaves them) and the blank Braille cell.
_BLANK = "\u115f\u1160\u2800"


def _plain(text: str) -> str:
    """``text`` in compatibility form, its spaces kept, less every character that is not seen on its own: controls,
    format characters, blanks, and all combining marks. An accent goes too: a secret is made plain the same way, so
    this can only withhold more, and no mark drawn over a letter hides one."""
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text)
        if c.isspace()
        or (c.isprintable() and c not in _BLANK and not unicodedata.category(c).startswith("M"))
    )


def _joined(text: str) -> str:
    """``_plain`` without spaces."""
    return "".join(_plain(text).split())


def _folded(text: str) -> str:
    """``_joined`` without letter case."""
    return _joined(_joined(text).casefold())


_DECODINGS = (urllib.parse.unquote, html.unescape, _unescaped, _numbered)


def _name_forms(steps: Iterable[Callable[[str], str]], *texts: str) -> Optional[Set[str]]:
    """``texts`` and all that ``steps`` make of them, in any order and number; None past ``_NAME_FORMS_MAX`` forms."""
    forms = set(texts)
    todo = list(forms)
    while todo:
        text = todo.pop()
        for step in steps:
            form = step(text)
            if form not in forms:
                forms.add(form)
                todo.append(form)
        if len(forms) > _NAME_FORMS_MAX:
            return None
    return forms


def _shown_name(
    name: Any, passes: List[Any], listed: _HashPass, secret: Set[str], folded: Set[str]
) -> str:
    """An item's name on one line, or withheld. ``secret`` is the spellings of every vault value of any length, and
    ``folded`` the same folded (a value with a space or a quote, a short one, or an ordinary word, is one no pass
    takes). ``listed`` is the pass over the whole list as loaded, which also has values the vault has since lost. A
    name is withheld when any form of it holds one of them, or is one the redactor, with ``passes``, would change. Its
    forms come of decoding and making plain, each fed to the other. The redactor gets those with their spaces kept: it
    reads words run together as a token."""
    if not isinstance(name, str) or not name.strip():
        return "<no name>"
    shown = " ".join("".join(c if c.isprintable() else " " for c in name).split())
    spaced = _name_forms((*_DECODINGS, _plain), name, shown)
    # _joined keeps the letter case an escape needs ("\N" is N, "\n" a new line).
    forms = _name_forms((*_DECODINGS, _joined, _folded), name, shown)
    if spaced is None or forms is None:
        return _NAME_WITHHELD
    for text in forms:
        plain = _folded(text)
        if any(v in text for v in secret) or any(v in plain for v in folded):
            return _NAME_WITHHELD
    # A value the vault lost has no spelling to compare: its hash is looked for in every form, with a cue or without.
    if any(listed.spans(text, all_cued=True) for text in spaced | forms):
        return _NAME_WITHHELD
    if any(_redact_with(passes, text) != text for text in spaced):
        return _NAME_WITHHELD
    return shown


def _attribute(path: str) -> Tuple[List[str], str]:
    """(item lines, summary). The cheap checks come first: no vault call is made for a bad key, file or config."""
    why = None
    try:
        key, strong, cue = _load_hashes()
        # Rows are matched with the vault's own values (below); the list as loaded judges names.
        name_list = _HashPass(key, strong, cue, _load_prefixes(key, strong))
    except SecretPatternsUnavailable:
        why = "the vault hash list, its key or its prefix file is missing, unusable or not of one build (run build)"
    if why is not None:
        raise AttributeFailed(EXIT_KEY, why)
    listed = strong | cue
    # A list with a prefix file carries a mark only its own key makes; one without can be checked only by its values.
    marked = _prefix_marks(key, None)[0] in listed
    rows, is_open = _rows(path)
    _config, passes = _pattern_passes()

    try:
        items = _vault_items()
    except BuildFailed as exc:
        why = str(exc)
    if why is not None:
        raise AttributeFailed(EXIT_VAULT, why)
    words = dictionary_words()
    owned = []  # (item, the hashes of its values)
    values: Dict[str, str] = {}
    always, by_cue = set(), set()
    for it in items:
        mine = set()
        for v, kind in secret_fields([it], words):
            h = vault_hash(key, v)
            mine.add(h)
            values[h] = v
            (by_cue if context_only(v, kind, words) else always).add(h)
        if mine:
            owned.append((it, mine))
    if not values:
        raise AttributeFailed(EXIT_VAULT, "the vault answered no secret field")
    by_cue -= always  # as build() lists them: strong for one item is strong for all
    missing = len(values.keys() - listed)
    if not marked and missing == len(values):
        raise AttributeFailed(
            EXIT_KEY, "the key does not match the vault hash list, or the list is stale (run build)"
        )

    lengths = _prefix_lengths((values[h] for h in always), key)
    prefixes = {p: tuple(sorted(ns)) for p, ns in lengths.items()}
    whole = _RecordingPass(key, frozenset(always), frozenset(by_cue), prefixes)
    counts: Dict[int, int] = {}
    own_pass: Dict[int, _HashPass] = {}
    matched_rows = 0
    for texts in rows:
        met = _hashes_met(whole, texts)
        before = sum(counts.values())
        for n, (_it, mine) in enumerate(owned):
            if met.isdisjoint(mine):
                continue
            # Met is not yet a match (an ordinary word needs its cue): the item's own values decide, in the same pass.
            if n not in own_pass:
                own_pass[n] = _HashPass(
                    key, frozenset(mine & always), frozenset(mine & by_cue), prefixes
                )
            if any(own_pass[n].spans(t, cued) for t, cued in texts):
                counts[n] = counts.get(n, 0) + 1
        matched_rows += sum(counts.values()) > before

    found = []
    name_passes = [*passes, (whole, [HASH_KIND])]
    whole.met = set()
    secret = {s for v, _kind in secret_fields(items, words, any_length=True) for s in _spellings(v)}
    folded = {f for f in map(_folded, secret) if f}
    for n, count in counts.items():
        it = owned[n][0]
        raw_id = it.get("id")
        shown_id = raw_id if isinstance(raw_id, str) and _ITEM_ID.fullmatch(raw_id) else "<no id>"
        found.append(
            (shown_id, _shown_name(it.get("name"), name_passes, name_list, secret, folded), count)
        )
    found.sort(key=lambda f: (-f[2], f[0]))
    return (
        [f"{i}\t{name}\t{count}" for i, name, count in found],
        f"{len(found)} items match, in {matched_rows} of {len(rows)} rows"
        + (f"; {missing} vault values are not on the list yet (run build)" if missing else "")
        + ("; the rows file is open to other users (chmod 600 it)" if is_open else ""),
    )


def _print_lines(lines: List[str], stream: Any = None) -> None:
    stream = stream or sys.stdout
    try:
        stream.write("".join(ln + "\n" for ln in lines))
        stream.flush()
    except OSError:
        # What is still buffered would fail again at exit, and Python would exit 120: let it go nowhere.
        out = stream.fileno()
        null = os.open(os.devnull, os.O_WRONLY)
        if null != out:  # they are one when the stream was closed
            try:
                os.dup2(null, out)
            finally:
                os.close(null)
        raise


def attribute(path: str) -> int:
    """Print the vault items whose values occur in the rows of the JSONL file ``path``, one line each: id, TAB, name,
    TAB, number of rows (most first). The exit codes are in the module docstring; nothing is printed on stdout until
    every row has been judged, but output that fails part way may be partly out."""
    try:
        lines, summary = _attribute(path)
        _print_lines(lines)
        code = 0
    except AttributeFailed as exc:
        summary, code = str(exc), exc.code
    except Exception as exc:  # noqa: BLE001 -- fail closed; its type only, its text may hold a value
        summary, code = f"failed ({type(exc).__name__})", EXIT_OTHER
    # stderr is None when it was closed from the start, and print() would then write to stdout.
    if sys.stderr is not None:
        try:
            _print_lines([f"vault_hashes attribute: {summary}"], sys.stderr)
        except OSError:
            pass  # nobody reads it; the item lines and the exit code stand
    return code


def diff() -> int:
    """Report-only: how far the list on disk is from the vault now, as counts. It never writes, replaces or
    creates the list, its key or a temp file of either, and never makes a key (a list with no key, or no list,
    has nothing to compare). The vault CLI's own ``sync`` does update the CLI's local copy of the vault. Exit 0
    when every vault secret is listed in its tier, 1 when the list is stale (a vault secret missing, or listed in
    the other tier, or a prefix file missing, unreadable or not the one the list names, which redaction refuses
    until a rebuild), 4 when it cannot tell. The list's two prefix-file entries are never counted as vault
    values; with a mismatched prefix file the list's generation entry cannot be told apart, and is left out of
    the count of listed values no longer in the vault."""
    list_path, key_path = _hash_files()
    if not (os.path.lexists(list_path) and os.path.lexists(key_path)):
        raise BuildFailed("no list or no key to compare with (run build); list and key untouched")
    try:
        key, strong, cue = _load_hashes()
    except SecretPatternsUnavailable as exc:
        # A fixed line and the error's type only: never the exception's text (xreview r1 on #676).
        raise BuildFailed(
            f"the list or key on disk is unusable ({type(exc).__name__}); "
            "`status` shows its age; rebuild with `build`"
        ) from None
    age_h = (time.time() - os.stat(list_path).st_mtime) / 3600
    items = _vault_items()
    want_strong, want_cue = (frozenset(x) for x in _entries(items, key))
    if not want_strong and not want_cue:
        raise BuildFailed("no secret field found; nothing compared")
    # The prefix-file entries are not vault values (mempalace.redact, VAULT_PREFIX_FILE). A build writes both or
    # neither: the mark, and the generation of the file it wrote. With that file missing, unreadable or replaced,
    # the generation on the list is one entry this cannot recognise: it is left out of ``gone``.
    prefix_path = _prefix_file()
    has_file = os.path.lexists(prefix_path)
    try:
        mark, gen = _prefix_marks(key, read_private(prefix_path) if has_file else None)
    except (OSError, ValueError, SecretPatternsUnavailable):
        mark, gen = _prefix_marks(key, None)
    named = mark in strong
    prefix_ok = gen in strong if named else not has_file
    listed = (strong | cue) - {mark, gen}
    missing = len((want_strong | want_cue) - listed)
    retier = len((want_strong & cue) | (want_cue & strong))
    gone = max(0, len(listed - (want_strong | want_cue)) - (1 if named and not prefix_ok else 0))
    stale = missing or retier or not prefix_ok
    print(
        f"vault_hashes diff: {'STALE' if stale else 'current'}: {missing} vault secrets not on the list, "
        f"{retier} listed in the other tier, {gone} listed values no longer in the vault; "
        f"list built {age_h:.1f} h ago from {len(items)} items now in the vault; list and key untouched"
        + (
            ""
            if prefix_ok
            else "; the prefix file is missing, unreadable or not the one the list names "
            "(redaction refuses the list until `build`)"
        )
    )
    return EXIT_STALE if stale else 0


def status(max_age_h: Optional[float] = None) -> int:
    list_path, _key_path = _hash_files()
    try:
        st = os.stat(list_path)
        with open(list_path, "r", encoding="ascii") as f:
            n = sum(1 for _ in f) - 1
    except OSError:
        print("vault_hashes: no list")
        return 1
    age_h = (time.time() - st.st_mtime) / 3600
    stale = max_age_h is not None and age_h > max_age_h
    print(
        f"vault_hashes: {n} hashes, built {age_h:.1f} h ago, mode {st.st_mode & 0o777:o}"
        + (f"; STALE: older than {max_age_h:g} h" if stale else "")
    )
    return EXIT_STALE if stale else 0


def _guarded(fn, what: str) -> int:
    try:
        return fn()
    except BuildFailed as exc:
        print(f"vault_hashes: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        # A disk, permission or input failure: its type only, never its text (it may hold a path or a value).
        print(f"vault_hashes: {what} failed ({type(exc).__name__}); old list kept", file=sys.stderr)
        return EXIT_FAILED


USAGE = (
    "usage: python -m mempalace.vault_hashes build | refresh | diff | status [--max-age HOURS] "
    "| attribute ROWS.jsonl"
)


def main(argv: List[str]) -> int:
    if argv == ["build"]:
        return _guarded(build, "build")
    if argv == ["refresh"]:
        return _guarded(refresh, "refresh")
    if argv == ["diff"]:
        return _guarded(diff, "diff")
    if argv == ["status"]:
        return status()
    if len(argv) == 3 and argv[:2] == ["status", "--max-age"]:
        try:
            hours = float(argv[2])
        except ValueError:
            hours = -1.0
        if 0 < hours < float("inf"):  # NaN fails both comparisons
            return status(hours)
    if len(argv) == 2 and argv[0] == "attribute":
        return attribute(argv[1])
    print(USAGE, file=sys.stderr)
    return 22


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
