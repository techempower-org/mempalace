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
def purge_file_closets(closets_col, source_file: str, source_key: str = None) -> None
```

Delete every closet associated with ``source_file``.

Call this before ``upsert_closet_lines`` on a re-mine so stale topics
from a prior schema/version don't survive in the closet collection.
Mirrors the drawer-purge step in process_file(): a closet's
``source_file`` is rewritten at the write boundary as a drawer's is, so
the closets are found by literal ``source_key``, then keyless rows by the
literal path (CodeRabbit 5058461651 on #822), never by the stored form,
which other paths can share. ``source_key``, when given, is the stored key of the drawers whose closets
these are, for a caller that holds only the stored path (closet regeneration, CodeRabbit 5058812937 on
#822); it selects in place of the key of ``source_file``.

### `purge_closet_tail`

```python
def purge_closet_tail(closets_col, closet_id_base, written: int, source_file: str) -> None
```

Delete the numbered closets past ``written`` at ``closet_id_base``, the tail a shorter rewrite at these
deterministic ids leaves, while each next one is held and stored under ``source_file``.

For a caller whose closets are keyed from the stored path, not the path as mined: closet regeneration writes
them under a drawer's stored source_file, so on a redacted path :func:`purge_file_closets` by the drawers' key
does not select them (CodeRabbit 5058911973 on #822). Only the ids this write numbers are read, one at a time,
from ``written + 1``; the first id not held, or held under another stored path, ends the purge. The stored path
alone, which other paths can share, never selects a row here.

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
