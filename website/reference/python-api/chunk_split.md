# `mempalace.chunk_split`

Source: [`mempalace/chunk_split.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/chunk_split.py)

Split a drawer's text for storage without cutting a secret in two (#667).

The backend redacts each stored document on its own (#596). A text above ``chunk_size``
split at fixed offsets reaches it as pieces, so a secret across a cut is judged as two
fragments, and each can be too short for its rule. Here the whole text is redacted once
first, and only then split: a secret is already its placeholder when the cut is chosen.

The cut itself lands on whitespace near ``chunk_size`` when there is any in the last
quarter of the chunk, and never inside a placeholder, so a reader of one chunk sees whole
words and whole placeholders. A run with no whitespace in that window (a long hash, a
wall of one character) is still cut at ``chunk_size``: its secrets, if any, were replaced
before the cut.

## Functions

### `storage_chunks`

```python
def storage_chunks(text: str, chunk_size: int) -> list
```

``text`` redacted as a whole, then split into documents of at most ``chunk_size`` characters.

A placeholder longer than the room left in a chunk that it starts may overrun ``chunk_size``
by its own length rather than be cut; placeholders are tens of characters, chunks hundreds.

### `legacy_chunk_count`

```python
def legacy_chunk_count(text: str, chunk_size: int) -> int
```

How many chunks the fixed-offset split before #667 made of ``text`` (for idempotency probes).
