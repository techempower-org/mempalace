# `mempalace.jsonl_checkpoint`

Source: [`mempalace/jsonl_checkpoint.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/jsonl_checkpoint.py)

Incremental read of a growing Claude Code ``.jsonl`` transcript.

A live session only appends to its transcript, yet every mine re-read the
whole file twice (the normalize pass and the ``authored_at`` pass): on
familiar 2026-12-12 that was 30-48 MB/s of reads for files of 479 MB and
279 MB (flow row a6cabee8). This module keeps, per transcript, the parse
state at the last complete line it read, and the next mine reads only the
bytes after it.

What is stored is a function of the file's bytes, at a byte offset that
ends on a line feed: the transcript of the blocks that can no longer change
(every block but the last; see ``normalize._final_block_start``) as pieces,
the :class:`~mempalace.normalize._ClaudeCodeFold` state of the last block
(its one or two messages, which of them the harness wrote, and
tool_use_map), and the newest ``timestamp``.
Nothing about the palace is in it, so a mine that fails after the read leaves
a checkpoint that is still true, and the drawer reconcile in
``convo_miner._file_chunks_locked`` is unchanged.

A resume's peak is about 2x the transcript it returns, plus O(tail), whether
the text is mostly assistant and tool output or mostly user turns (measured
with tracemalloc, tests/test_mine_resume_memory.py): each stored piece is
dropped once it is rendered into the transcript, and a save reads the stored
pieces again from the checkpoint, a second pass under the same lock. Keeping
them through the join held the stored text, the rendered user text and the
transcript at once, about 3x for user-heavy text.
Format 2 stored every message and rebuilt the whole fold: the decompressed
record and the parsed one at once, the message list, a re-join of all of it,
and on save a second serialisation, about 7x the transcript at its peak. Now
the closed blocks stay pieces of text: assistant and tool text literal, user
text raw (the speller reads the entity registry's known names, which change
between mines, so user turns are spellchecked at read time, as in a full
read). The record is read and written as a stream, a piece at a time, and the
pieces are joined once, into the transcript. ``tool_use_map`` (id -> tool
name) still grows with the file; it is small beside the text.

The contract: sources are append-only
-------------------------------------
A resumed read equals a full read when the bytes before the offset have not
changed since the checkpoint was written. That is checked, not proved:

* same device and inode (``vault_scrub`` and any other atomic rewrite
  rename a new file into place, so they never match),
* the file is at least as long as the offset (a truncate is caught),
* a fingerprint of the bytes before the offset matches: the first and the
  last 4 KiB before it and seven evenly spaced 4 KiB windows in between,
* the same parser: a hash of ``normalize.py`` and this file, so any edit to
  the parse invalidates every stored state without a version to bump,
* the same ``verbatim`` setting and the same real path,
* written less than 30 days ago.

**An edit that keeps the inode and the length and misses every sampled
window is not detected**: the cached text is used as if the file had only
grown. Claude Code only appends to a transcript, and ``vault_scrub`` always
renames (so it is covered); anything that rewrites a transcript in place
must call :func:`drop_checkpoint` first. No full prefix hash is kept: that
would mean reading the whole file again, which is what this module removes.

Anything else fails the check, and the checkpoint is deleted and the file
read in full.

The read stops at the last line feed: a partial last line (a write still in
progress) is parsed for this pass's result, exactly as a full read would
parse it, but it is not folded into the stored state, so the next pass
reads it again once it is complete.

Lines are decoded one by one the way the full readers decode the stream:
``utf-8-sig`` / ``replace`` for the parse (the BOM only at byte 0),
``utf-8`` / ``ignore`` for the timestamps, and universal newlines (a lone
CR splits a line too). A line feed byte is never inside a UTF-8 sequence,
so decoding per line gives the stream's text.

The checkpoint holds transcript text
------------------------------------
* The directory (``~/.mempalace/mine_checkpoints`` or
  ``$MEMPALACE_MINE_CHECKPOINT_DIR``) is reached from ``/`` one component
  at a time without following a link, and every ancestor must be owned by
  root or this user and not group- or other-writable unless sticky (so no
  other user can rename the store away); the directory itself must be owned
  by this user, mode 0700. A missing one is created 0700 and fixed with
  ``fchmod`` on its descriptor, never chmod by path. Otherwise no checkpoint
  is read or written (the transcript is still read in one pass). Every file in it is
  opened relative to that directory's descriptor, never following a symlink,
  and must be a regular file owned by this user, mode 0600, with one link:
  checkpoints, the key and the lock files alike (a lock is opened
  non-blocking, so a FIFO under its name cannot hang the mine).
* A checkpoint is written to a fresh temp name (``O_CREAT|O_EXCL``), synced,
  then renamed into place.
* Each record carries an HMAC-SHA256 under a 32-byte key in the same
  directory (``checkpoint.key``, 0600), over everything before it: a magic
  line, a JSON header line, then the pieces' UTF-8 bytes (lengths in the
  header), then a line feed and the MAC. A record whose MAC, schema or size
  (decompressed: at most 4x the transcript plus 1 MiB) is wrong is deleted
  and the file read in full. The pieces are decoded before the MAC is checked
  (within that size), and none is used unless it holds. The MAC detects corruption and any change made
  without the key; a process running as this user can read the key and
  forge a record, so it is no defence against that user.
* Two locks, always taken in this order: an ``flock`` on the transcript's
  own inode (the open descriptor), then one lock file per transcript in the
  directory (``&lt;key>.lock``). The miner holds both from the load to the save,
  ``vault_scrub`` from dropping the checkpoint to renaming the scrubbed file
  in: a miner cannot publish the old text after the scrub, and because the
  first lock is on the transcript itself, moving the directory away and
  replacing it does not let the two run together. A save is also refused
  when the path no longer leads to the directory it holds (moved away), and
  a scrub stops if the directory moved before its rename. The removal is synced to disk (directory fsync)
  before the rename may happen, so neither a process crash nor a power loss
  leaves the old text beside the scrubbed file; a failed sync counts as a
  failed removal. The save also re-checks, under the lock, that the
  transcript's path still names the inode that was read. Lock files are
  never deleted (they hold no text): deleting one cannot be made race-free.
  The miner holds these locks only while it reads the transcript, takes no
  other lock inside them and calls no ``live_check``; ``vault_scrub`` calls
  its ``live_check`` (a process scan) inside them and takes no other lock,
  so no lock-order cycle exists.
* A checkpoint written more than 30 days ago is dropped when it is next
  loaded, and every mine prunes the directory (checkpoints and crashed temps,
  never locks or the key). Unlinking a file is not secure erasure.

Files under 4 MiB get no checkpoint: a full read of them is cheap.

## Classes

### `class CheckpointError(OSError)`

The checkpoint store cannot be used safely. The message never names a path.

### `class CheckpointDirUnsafe(CheckpointError)`

### `class CheckpointBusy(CheckpointError)`

### `class CheckpointDropFailed(CheckpointError)`

## Functions

### `checkpoint_dir`

```python
def checkpoint_dir() -> str
```

### `checkpoint_path`

```python
def checkpoint_path(source_file: str, verbatim: bool) -> str
```

### `checkpoint_dropped`

```python
def checkpoint_dropped(source_file: str, timeout: Optional[float] = None, source_fd: Optional[int] = None)
```

For a rewriter of a transcript (``vault_scrub``): hold the
transcript's lock with its checkpoints already removed. Rewrite the file
inside the block; no miner can save a checkpoint until it ends.

Raises :class:`CheckpointBusy`, :class:`CheckpointDropFailed` or
:class:`CheckpointDirUnsafe` (messages never name a path): the caller
must then leave the transcript alone and report it.

### `drop_checkpoint`

```python
def drop_checkpoint(source_file: str, timeout: Optional[float] = None) -> bool
```

Remove every stored state for ``source_file`` under its lock. Returns
False (and logs a warning) when that failed; never raises.

### `prune_checkpoints`

```python
def prune_checkpoints(now: Optional[float] = None) -> None
```

Remove checkpoints written more than 30 days ago (and crashed temps).
Lock files and the key are kept. Every mine calls this. Never raises.

### `read_claude_code_jsonl`

```python
def read_claude_code_jsonl(source_file: str, verbatim: bool = False, save: bool = True) -> Optional[Tuple[str, Optional[str]]]
```

``(transcript, authored_at)`` for a Claude Code ``.jsonl``, reading only
the bytes after the stored checkpoint; None when the caller must use the
full readers (another suffix, another format, an unreadable file).

``transcript`` equals ``normalize_conversations(source_file, verbatim)[0]``
and ``authored_at`` equals ``convo_miner._extract_authored_at(source_file)``
for the bytes read, under the append-only contract in the module
docstring. When the checkpoint store cannot be used (not private, its
lock held too long) the file is read in full, in one pass, and nothing is
stored. With ``save=False`` (a preview) the store is not touched at all: no
directory, no lock file, no prune; the file is read in full.

### `read_bounded`

```python
def read_bounded(source_file: str, max_new_bytes: int, verbatim: bool = False, save: bool = True, stat_out: Optional[dict] = None) -> Tuple[Optional[Tuple[str, Optional[str]]], bool]
```

``(result, partial)``: :func:`read_claude_code_jsonl`, parsing at most
about ``max_new_bytes`` new bytes.

The read stops at the first line boundary at least ``max_new_bytes`` past
the checkpoint and saves the checkpoint there; ``result`` is then the read
of the transcript up to that boundary and ``partial`` is True. The next
read resumes at the boundary, so repeated bounded reads of an unchanged
file end with the result one full read gives.

The bound applies only when the checkpoint is saved: a read that cannot
save (a preview, a file under ``CHECKPOINT_MIN_BYTES``, a store it cannot
use, a failed write) has nowhere to resume, so it reads the whole file and
``partial`` is False. ``max_new_bytes`` 0 means no bound.

``stat_out``: when given, the read sets ``stat_out["mtime"]`` to the
``st_mtime`` of the open file it read, from the same ``fstat`` that bounds
the read at ``st_size``. The read stops at that size, so an append after
the stat is not read and leaves the file newer than the stamp: the next
mine reads it. It is not a snapshot: an overwrite or truncation in place
during the read is not covered, nor an mtime that does not advance. A read
again after a failed checkpoint save sets it again from its own stat. Not
set when the file was not opened.
