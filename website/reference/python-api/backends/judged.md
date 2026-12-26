# `mempalace.backends.judged`

Source: [`mempalace/backends/judged.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/backends/judged.py)

Judged-class keys survive a write that replaces a drawer's metadata (#639).

A triage run flags a drawer by merging three keys into its metadata (``judged_class``,
``judged_at``, ``judges``; docs/designs/judged-drawer-classes.md). A re-mine re-files the
drawer under the same id with metadata built from the source alone, and a replacing upsert
would drop the flag: a drawer hidden as chatter or stale comes back into search.

The rule, the same on every backend:

1. Each key in :data:`CARRIED_KEYS` that the existing row has and the incoming metadata does
   not set is carried forward. A key the incoming metadata sets wins.
2. When the document changes under a judged drawer and the write brings no new verdict (its
   ``judged_at`` is absent or the same as the stored one), the old verdict no longer covers
   the text: :data:`REJUDGE_KEY` is set to the ``judged_at`` it no longer covers. The flag
   itself stays (a ``secret`` flag keeps the drawer on the secret report).

A drawer needs a re-judge while ``judged_rejudge`` equals its ``judged_at``
(:func:`needs_rejudge`). A later verdict writes a new ``judged_at``, so the mark goes stale
by itself and no write has to delete it.

The postgres backend applies the same rule in its upsert statement; this module is the
reference the other backends call and the tests compare against. Chroma keeps omitted keys on
upsert by itself, so the flag survives there; it does not set the re-judge mark (bound stated in
the change's fork-change entry).

## Functions

### `carry_judged`

```python
def carry_judged(prev_meta: Optional[dict], prev_doc: Optional[str], new_meta: Optional[dict], new_doc: Optional[str]) -> dict
```

The metadata to store when ``new_meta``/``new_doc`` replace an existing row.

``prev_meta`` is None (or empty) when no row exists; ``new_meta`` is then returned as a copy.

### `needs_rejudge`

```python
def needs_rejudge(meta: Optional[dict]) -> bool
```

True when a judged drawer's text changed after its verdict (see the module docstring).

### `snapshot_judged`

```python
def snapshot_judged(collection: Any, where: dict, page: int = 1000) -> dict
```

The judged rows matching ``where``, as ``&#123;id: (document, metadata)}``, read before a purge.

A miner that deletes a source's drawers and files them again (a purge, then an insert)
leaves the backends' upsert nothing to carry from. It reads this snapshot first and passes it
to :func:`carry_from_snapshot` for the fresh rows. Metadata is read page by page; documents
only for the rows that carry a judged key, so a source with no flag costs one metadata read.
A read that fails raises: the caller must not purge then.

### `source_ids`

```python
def source_ids(collection: Any, where: dict, page: int = 1000) -> list
```

Every id matching ``where``, read page by page; raises when an answer does not line up.

### `source_row_ids`

```python
def source_row_ids(collection: Any, source_file: str, page: int = 1000, key: Optional[str] = None) -> list
```

Every id of ``source_file``'s drawers, by literal reads only (row c06dd30a; Sen 02:41): the rows whose
``source_key`` is this path's, and the rows stored under the path itself with no ``source_key`` (written
before it existed; read as main reads them). A row stored under the path with another key is another file's
(one named as this path's redacted form would be, xreview r2 on #815) and is left out. A keyless row under a
path holding a redaction placeholder is a legacy row of an unknown file, even when this file is named so
(xreview r5 on #815): it is not found here, and :func:`legacy_stored_form_count` counts it. Raises when an
answer does not line up. ``key`` is a stored ``source_key`` to select by in place of this path's own (a caller
that holds only the stored, possibly redacted path and its row's key: closet regeneration, CodeRabbit 5058812937
on #822); the keyless read still goes by the literal path, never by a placeholder one.

### `legacy_stored_form_count`

```python
def legacy_stored_form_count(collection: Any, source_file: str, page: int = 1000) -> int
```

How many rows are stored under ``source_file``'s redacted form with no ``source_key``: written before the
key existed, by this file or by any other whose path redacts the same, so never deleted by guess (Sen 02:41);
the miner reports the count. A read that feeds no delete. 0 for a path the boundary stores as is, unless that
path itself holds a placeholder (a file named as another's stored form, xreview r5 on #815).

### `carry_from_snapshot`

```python
def carry_from_snapshot(snapshot: dict, ids: list, documents: list, metadatas: list) -> list
```

Apply :func:`carry_judged` to fresh rows whose id is in a :func:`snapshot_judged` answer.

Rows whose id is not in the snapshot pass through unchanged, and so does the whole batch when
the snapshot is empty. A chunk that no longer exists has no fresh row and gets nothing.

### `carry_judged_batch`

```python
def carry_judged_batch(collection: Any, ids: list, documents: list, metadatas: Optional[list], normalize: Optional[Callable[[Any], str]] = None) -> Optional[list]
```

Apply :func:`carry_judged` to a write batch against the rows ``collection`` holds now.

For backends whose upsert replaces metadata wholesale. One ``get`` by id; rows that do not
exist yet pass through unchanged. Returns ``metadatas`` itself when no stored row carries a
judged key, so an ordinary first mine pays one lookup and no copy.

``normalize`` is the backend's own storage cleaning (NUL bytes, lone surrogates): the incoming
text is compared as it will be stored, so text the backend stores unchanged is not marked.
An id repeated in the batch carries from its earlier occurrence, as a sequential write would.
The caller validates batch lengths first.
