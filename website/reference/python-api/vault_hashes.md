# `mempalace.vault_hashes`

Source: [`mempalace/vault_hashes.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/vault_hashes.py)

Build the vault hash list that ``mempalace.redact`` checks every write against (Flow 462f3772).

    python -m mempalace.vault_hashes build     # one ``bw --nointeraction list items``; prints counts only
    python -m mempalace.vault_hashes status    # the list's age and size; prints no hash

Every secret field of every vault item (a login's password and TOTP seed, every hidden custom field, a card's
number and code, an identity's SSN, passport and licence numbers) of 6+ characters, trimmed and as is, is written
as ``vault_hash(key, value)`` (HMAC-SHA256, 8 bytes) to ``&lt;config dir>/vault-hashes`` (0600) under a v1 header.
The key, 32 random bytes, is made once in ``&lt;config dir>/vault-hash.key`` (0600, created exclusively) and kept
across rebuilds. No value, no item name and no hash is ever printed, logged or written anywhere else; the CLI's
stdout is parsed in memory and dropped. The list is replaced atomically (a temp file in the same directory, then a
rename), so a reader sees the old list or the new one, never part of one. A vault that cannot answer leaves the old
list in place and exits 4.

## Functions

### `secret_values`

```python
def secret_values(items: Iterable[Any]) -> List[str]
```

Every secret string in a ``bw list items`` answer (parsed JSON), as is and trimmed, 6..512 characters.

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
