# `mempalace.jsonl_checkpoint`

Source: [`mempalace/jsonl_checkpoint.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/jsonl_checkpoint.py)

Incremental read of a growing Claude Code ``.jsonl`` transcript.

A live session only appends to its transcript, yet every mine re-read the
whole file twice (the normalize pass and the ``authored_at`` pass): on
familiar 2026-12-12 that was 30-48 MB/s of reads for files of 479 MB and
279 MB (flow row a6cabee8). This module keeps, per transcript, the parse
state at the last complete line it read, and the next mine reads only the
bytes after it.

What is stored is a pure function of the file's bytes: the
:class:`~mempalace.normalize._ClaudeCodeFold` state (messages and
tool_use_map) and the newest ``timestamp``, both at a byte offset that ends
on a line feed. Nothing about the palace is in it, so a mine that fails
after the read leaves a checkpoint that is still true, and the drawer
reconcile in ``convo_miner._file_chunks_locked`` is unchanged.

A checkpoint is used only when all of these still hold, else it is deleted
and the file is read in full:

* same device and inode (``vault_scrub`` and any other atomic rewrite
  rename a new file into place, so they never match),
* the file is at least as long as the offset,
* a fingerprint of the bytes before the offset matches: the first and the
  last 4 KiB before it and seven evenly spaced 4 KiB windows in between
  (an in-place truncate-and-rewrite of the same length that changes no
  sampled window is not detected: that is the limit of not re-reading),
* the same parser: a hash of ``normalize.py`` and this file, so any edit to
  the parse invalidates every stored state without a version to bump,
* the same ``verbatim`` setting and the same real path.

A checkpoint that has not moved for 30 days (a finished or deleted session)
is removed the next time any checkpoint is written.

The read stops at the last line feed: a partial last line (a write still in
progress) is parsed for this pass's result, exactly as a full read would
parse it, but it is not folded into the stored state, so the next pass
reads it again once it is complete.

Lines are decoded one by one the way the full readers decode the stream:
``utf-8-sig`` / ``replace`` for the parse (the BOM only at byte 0),
``utf-8`` / ``ignore`` for the timestamps, and universal newlines (a lone
CR splits a line too). A line feed byte is never inside a UTF-8 sequence,
so decoding per line gives the stream's text.

The checkpoint holds transcript text, so it is written 0600 in a 0700
directory, and :func:`drop_checkpoint` lets a rewriter of a transcript
(``vault_scrub``) remove the stored copy along with the file's old bytes.

## Functions

### `checkpoint_dir`

```python
def checkpoint_dir() -> str
```

### `checkpoint_path`

```python
def checkpoint_path(source_file: str, verbatim: bool) -> str
```

### `drop_checkpoint`

```python
def drop_checkpoint(source_file: str) -> None
```

Remove every stored state for ``source_file``. Never raises.

### `read_claude_code_jsonl`

```python
def read_claude_code_jsonl(source_file: str, verbatim: bool = False, save: bool = True) -> Optional[Tuple[str, Optional[str]]]
```

``(transcript, authored_at)`` for a Claude Code ``.jsonl``, reading only
the bytes after the stored checkpoint; None when the caller must use the
full readers (another suffix, another format, an unreadable file).

``transcript`` equals ``normalize_conversations(source_file, verbatim)[0]``
and ``authored_at`` equals ``convo_miner._extract_authored_at(source_file)``
for the bytes read.
