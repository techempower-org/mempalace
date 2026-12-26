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

### `purge_stored_form_llm_closets`

```python
def purge_stored_form_llm_closets(closets_col, stored_source_file: str, page: int = 1000) -> None
```

Delete the LLM-generated closets keyed from ``stored_source_file``, the path as a drawer stores it, in any
wing or room.

Closet regeneration writes its closets under the drawers' stored source_file, so on a redacted path the write
boundary keys them from that stored form, not from the path as mined. :func:`purge_file_closets` by the drawers'
key does not select them. Call this before a regeneration writes, so that neither a shorter rewrite's numbered
tail nor the closets of a wing or room the drawers have left survive (CodeRabbit 5058911973 and Oracle round 2
on #822). Only rows whose ``generated_by`` starts with ``llm:`` go: those keyed from the stored path, and keyless
legacy ones stored under it exactly. Together these cover the LLM closets main's stored-path delete reached. A
keyless legacy row under a placeholder path is otherwise left as an unknown file's (xreview r5 on #815), but an
LLM closet is derived, and the regeneration that drops it writes this file's again.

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
