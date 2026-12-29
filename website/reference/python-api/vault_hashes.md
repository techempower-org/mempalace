# `mempalace.vault_hashes`

Source: [`mempalace/vault_hashes.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/vault_hashes.py)

Build the vault hash list that ``mempalace.redact`` checks every write against.

    python -m mempalace.vault_hashes build     # a vault CLI ``sync``, then one ``list items``; prints counts, then names
    python -m mempalace.vault_hashes refresh   # a ``sync``, then a build only if a vault item is newer than the list
    python -m mempalace.vault_hashes diff      # report-only: the same fetch, counts of what a build would change
    python -m mempalace.vault_hashes status [--max-age HOURS]   # the list's age and size; exit 1 past HOURS
    python -m mempalace.vault_hashes attribute ROWS.jsonl   # name the vault items whose values occur in the rows

``build`` prints its counts on one line, and on the next the names of the items behind the list's context-only entries
(below): a JSON array, sorted, each name once. They are the items to give a new password. One that has it already is
named as long as its password history holds the old one. A name that may hold a secret is counted, not shown, by the
rule ``attribute`` has for names (next). Of an item nothing but its name is printed: no value, hash, username, URI or
field name.

``attribute`` reads a file of drawer rows, one ``&#123;"id", "document", "metadata", ...}`` JSON object per line, and prints
one line per vault item with a value in them: item id, TAB, item name, TAB, number of rows. It makes the same fetch as
``build``, takes the same fields of each item and matches with the redactor's own hash pass under the list's key; it
writes nothing. No value, hash, field name or row text is printed; counts go to stderr. A name is printed as
``&lt;name withheld>`` when ``redact()`` would change it, or when it holds any vault secret of any length: as it is,
percent-, HTML- or backslash-encoded (more than once too), in other letter case, or split by spaces or invisible
characters. "Percent-encoded" is UTF-8, with no "+" for a space; "backslash-encoded" is ``\uXXXX``, ``\u&#123;X}``,
``\UXXXXXXXX``, ``\xXX``, octal, or a backslash before a character. A listed value the vault no longer has
(replaced, deleted, retired since the build) is known by its hash alone: where the hash pass finds it (6+ characters; no space, quote,
backtick, comma, semicolon, backslash, ``|``, parenthesis, bracket, brace, ``<`` or ``>`` in it), it withholds a name in all those ways but
other letter case. Not recognised in a name: base64,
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

The list goes stale as the vault changes; ``deploy/systemd/mempalace-vault-hashes.&#123;service,timer}`` run ``diff``
(report-only) or ``build`` every 3 h, or ``refresh`` every 10 min with their ``zz-refresh.conf`` drop-ins. The
daemon needs no reload: ``redact.patterns()`` re-reads the list whenever its inode, mtime, ctime or size changes.
The list's mtime is when the build that wrote it began to fetch, so an item revised during a build is newer than it.

Every secret field of every vault item (a login's password, its earlier passwords in ``passwordHistory`` and its TOTP
seed, every hidden custom field (less one the item declares "palace-public"; the same for a login item's UUID password) and every text field under a secret label, a card's number and code, an identity's
SSN, passport and licence numbers, and in an item's notes each "label: value" line under a secret label and each
token-shaped string) of 6+ characters, trimmed and as is, is written
as ``vault_hash(key, value)`` (HMAC-SHA256, 16 bytes) to ``&lt;config dir>/vault-hashes`` (0600) under a v2 header; a
login password or hidden field that is an ordinary word, or all digits and shorter than 9 (``context_only``), is
written ``c &lt;hex>``, matched only after a credential cue. The same build first writes ``&lt;config dir>/vault-hash-prefixes`` (0600): a keyed hash of each
strong value's first 10 characters with the lengths of the values that start that way, never a value, so a strong
value glued inside a longer token is found too; the list then names that file (``mempalace.redact``,
``VAULT_PREFIX_FILE``: its leakage and the generation marks).
The config dir must be a directory only this user can write. The key, 32 random bytes, is made once in
``&lt;config dir>/vault-hash.key`` (0600) and kept across rebuilds: it is written whole to a private temp file and
published with ``link()``, which never replaces an existing key, so a concurrent builder sees no key or a whole
one; an existing key is reused only if it is a regular 0600 file of this user holding exactly 32 bytes as hex.
A key is made only after the vault has answered, and never beside a list whose key is gone (that list is
refused: remove it to start over), so no list is ever paired with a key it was not hashed under. No value, no item name (but as said above for ``build`` and ``attribute``) and no hash is printed or logged; the CLI's stdout is parsed in memory and dropped. The
list is replaced atomically (a 0600 temp file in the same directory, then a rename), so a reader sees the old list
or the new one. A build killed between those steps (SIGKILL, power loss) can leave ``vault-hashes.tmp.&lt;pid>``
(0600, hashes only) beside the list; the next build removes such leftovers. A failed build (the vault, the disk,
permissions, a malformed answer) prints one line to stderr naming at most the error's type, leaves the old list
in place and exits 4. It needs a POSIX system (no-follow open, a uid); elsewhere it refuses.

## Classes

### `class BuildFailed(Exception)`

A build that cannot finish; its message is a fixed line holding no value, name or hash.

### `class AttributeFailed(Exception)`

An ``attribute`` run that cannot finish: an exit code and a fixed line holding no value, name or path.

#### `__init__`

```python
def __init__(self, code: int, line: str)
```

## Functions

### `secret_label`

```python
def secret_label(name: Any) -> bool
```

A custom field's or a note line's label that names a secret, ending with it: the redactor's own rule for a
key name (password, token, api key, client secret, pin, ...) or a vault label for a one-time code (security
code, recovery codes, seed phrase, CVV).

### `token_shaped`

```python
def token_shaped(s: str, words: frozenset = frozenset()) -> bool
```

A note token worth listing: 20+ characters of key-ish alphabet, letters and digits mixed (4+ class changes),
3+ bits of entropy per character. Out: URLs and e-mails (":" and "@" are outside the alphabet), absolute paths,
UUIDs, dotted names with a short part (versions, hostnames, file names), and slugs or relative paths, i.e. any
token one of whose separated parts is a dictionary word of 4+ letters. Over-listing one would redact it in
every drawer, so this is a deliberately partial heuristic: a random token of one class only (all letters, all
digits), or with letters and digits in a few long runs, is left to a labelled note line. With no dictionary
(``words`` empty: no system word list on the host) nothing is token-shaped, since the slug rule cannot run;
labelled note lines are still listed (xreview #680 r2).

### `secret_values`

```python
def secret_values(items: Iterable[Any]) -> List[str]
```

Every secret string in a ``bw list items`` answer (parsed JSON), as is and trimmed, 6..512 characters.

### `secret_fields`

```python
def secret_fields(items: Iterable[Any], words: Optional[frozenset] = None, any_length: bool = False) -> List[Tuple[str, str]]
```

(value, kind) for every secret string. FREE: a login password, current or in its history, a hidden field, a
text field under a secret label or a note's labelled value (a person chose it, so it can be an ordinary word);
FIXED: a TOTP seed, a card or an identity number, a token-shaped string in a note (never demoted to context-only). A
field's label never demotes its value: a label cannot show that a value is public (xreview 2026-12-10).
``words``: ``dictionary_words()``, for a caller that has read them (the slug rule of token_shaped); by default they
are read once, at the first note. ``any_length``: every value that is not blank, also one too short or too long for
the list.

### `dictionary_words`

```python
def dictionary_words(paths: Iterable[str] = _DICTIONARIES) -> frozenset
```

Lower-cased words of every dictionary file present (none present: an empty set).

### `ordinary_word`

```python
def ordinary_word(value: str, words: frozenset) -> bool
```

A word of the system English dictionaries (case-insensitive). No shape rule: a random one-case string is a
real secret (a random 12-letter one holds ~56 bits) and stays matched everywhere.

### `short_digits`

```python
def short_digits(value: str) -> bool
```

All ASCII digits, fewer than _DIGITS_FLOOR of them (a value of 6+ characters: shorter ones are never listed).

### `context_only`

```python
def context_only(value: str, kind: str, words: frozenset) -> bool
```

Listed "c &lt;hex>": a login password or hidden field (FREE) that is an ordinary word or a short digit run.

### `build`

```python
def build() -> int
```

### `refresh`

```python
def refresh() -> int
```

Build when the list may lack a vault item: an item revised since the list's fetch began, revisions that cannot
be read, no list, or a list older than ``_REFRESH_BACKSTOP``. Otherwise only the CLI's ``sync`` runs, and nothing
is decrypted or written.

### `attribute`

```python
def attribute(path: str) -> int
```

Print the vault items whose values occur in the rows of the JSONL file ``path``, one line each: id, TAB, name,
TAB, number of rows (most first). The exit codes are in the module docstring; nothing is printed on stdout until
every row has been judged, but output that fails part way may be partly out.

### `diff`

```python
def diff() -> int
```

Report-only: how far the list on disk is from the vault now, as counts. It never writes, replaces or
creates the list, its key or a temp file of either, and never makes a key (a list with no key, or no list,
has nothing to compare). The vault CLI's own ``sync`` does update the CLI's local copy of the vault. Exit 0
when every vault secret is listed in its tier, 1 when the list is stale (a vault secret missing, or listed in
the other tier, or a prefix file missing, unreadable or not the one the list names, which redaction refuses
until a rebuild), 4 when it cannot tell. The list's two prefix-file entries are never counted as vault
values; with a mismatched prefix file the list's generation entry cannot be told apart, and is left out of
the count of listed values no longer in the vault.

### `status`

```python
def status(max_age_h: Optional[float] = None) -> int
```

### `main`

```python
def main(argv: List[str]) -> int
```
