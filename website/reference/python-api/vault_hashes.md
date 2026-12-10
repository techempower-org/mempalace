# `mempalace.vault_hashes`

Source: [`mempalace/vault_hashes.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/vault_hashes.py)

Build the vault hash list that ``mempalace.redact`` checks every write against (Flow 462f3772).

    python -m mempalace.vault_hashes build     # one vault CLI ``list items`` call; prints counts only
    python -m mempalace.vault_hashes status    # the list's age and size; prints no hash

Every secret field of every vault item (a login's password and TOTP seed, every hidden custom field, a card's
number and code, an identity's SSN, passport and licence numbers) of 6+ characters, trimmed and as is, is written
as ``vault_hash(key, value)`` (HMAC-SHA256, 16 bytes) to ``&lt;config dir>/vault-hashes`` (0600) under a v2 header; a
word-shaped login password or hidden field (``word_shaped``) is written ``c &lt;hex>``, matched only after a
credential cue.
The config dir must be a directory only this user can write. The key, 32 random bytes, is made once in
``&lt;config dir>/vault-hash.key`` (0600) and kept across rebuilds: it is written whole to a private temp file and
published with ``link()``, which never replaces an existing key, so a concurrent builder sees no key or a whole
one; an existing key is reused only if it is a regular 0600 file of this user holding exactly 32 bytes as hex.
A key is made only after the vault has answered, and never beside a list whose key is gone (that list is
refused: remove it to start over), so no list is ever paired with a key it was not hashed under. No value, no item name and no hash is printed or logged; the CLI's stdout is parsed in memory and dropped. The
list is replaced atomically (a 0600 temp file in the same directory, then a rename), so a reader sees the old list
or the new one. A build killed between those steps (SIGKILL, power loss) can leave ``vault-hashes.tmp.&lt;pid>``
(0600, hashes only) beside the list; the next build removes such leftovers. A failed build (the vault, the disk,
permissions, a malformed answer) prints one line to stderr naming at most the error's type, leaves the old list
in place and exits 4. It needs a POSIX system (no-follow open, a uid); elsewhere it refuses.

## Classes

### `class BuildFailed(Exception)`

A build that cannot finish; its message is a fixed line holding no value, name or hash.

## Functions

### `secret_values`

```python
def secret_values(items: Iterable[Any]) -> List[str]
```

Every secret string in a ``bw list items`` answer (parsed JSON), as is and trimmed, 6..512 characters.

### `secret_fields`

```python
def secret_fields(items: Iterable[Any]) -> List[Tuple[str, bool]]
```

(value, free-text) for every secret string: free-text is True for a login password or a hidden field
(a person chose it, so it can be an ordinary word), False for a TOTP seed, a card or an identity number
(never demoted to context-only).

### `dictionary_words`

```python
def dictionary_words(paths: Iterable[str] = _DICTIONARIES) -> frozenset
```

Lower-cased words of every dictionary file present (none present: an empty set).

### `word_shaped`

```python
def word_shaped(value: str, words: frozenset) -> bool
```

A value listed context-only (when free-text): one-case letters up to 12 long, or a dictionary word.

### `build`

```python
def build() -> int
```

### `status`

```python
def status() -> int
```

### `main`

```python
def main(argv: List[str]) -> int
```
