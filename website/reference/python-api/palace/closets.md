# `mempalace.palace.closets`

Source: [`mempalace/palace/closets.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/palace/closets.py)

## Functions

### `build_closet_lines`

```python
def build_closet_lines(source_file, drawer_ids, content, wing, room, drawer_metas = None)
```

Build compact closet pointer lines from drawer content.

Returns a LIST of lines (not joined). Each line is one complete topic
pointer — never split across closets.

Legacy format (3 segments): ``topic|entities|→drawer_ids``
Tier 6a format (4 segments): ``topic|entities|YYYY-MM-DD:Lstart-Lend|→drawer_ids``

When ``drawer_metas`` is provided and the first meta carries both
``line_start``/``line_end`` plus a parseable ``filed_at``, the 4-segment
form is emitted so retrieval can jump to the right span. Otherwise the
legacy 3-segment form is used — backward compat for drawers filed before
Tier 6a and for direct callers that don't have metadata handy.

### `purge_file_closets`

```python
def purge_file_closets(closets_col, source_file: str) -> None
```

Delete every closet associated with ``source_file``.

Call this before ``upsert_closet_lines`` on a re-mine so stale topics
from a prior schema/version don't survive in the closet collection.
Mirrors the drawer-purge step in process_file(): a closet's
``source_file`` is rewritten at the write boundary as a drawer's is, so
the closets are found by literal ``source_key``, then keyless rows by the
literal path (CodeRabbit 5058461651 on #822), never by the stored form,
which other paths can share. When that read fails, it falls back to main's
delete by the path, so a shorter rewrite cannot leave the old numbered
tail behind a purge that did nothing (CodeRabbit 6513304984 on #822);
not for a path holding a redaction placeholder, which may be another
file's stored form (CodeRabbit 6513688413 and Oracle redesign round 2 on
#822): that purge deletes nothing.

### `purge_stored_path_closets`

```python
def purge_stored_path_closets(closets_col, stored_source_file: str) -> None
```

Delete every closet stored under ``stored_source_file``, the path as drawers store it: main's delete, for
closet regeneration only (docs/superpowers/specs/2026-12-25-closet-ownership-design.md, rules 2 and 3).

Regeneration groups every drawer stored under this path, whatever its key, and writes one closet set for the
group. So every closet this deletes is written again from the same drawers: the regex closets of each file in
the group, the LLM closets of the path in any wing or room, and keyless legacy ones. A re-mine, which rewrites
one file only, uses :func:`purge_file_closets` (by the file's key) instead.

### `upsert_closet_lines`

```python
def upsert_closet_lines(closets_col, closet_id_base, lines, metadata)
```

Write topic lines to closets, packed greedily without splitting a line.

Closets are deterministically numbered (``..._01``, ``..._02``, …) and
each ``upsert`` fully overwrites the prior content at that ID. Callers
are expected to ``purge_file_closets`` first when re-mining a source
file so stale-numbered closets from larger prior runs don't leak.

Returns the number of closets written.
