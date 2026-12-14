"""Incremental read of a growing Claude Code ``.jsonl`` transcript.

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
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Optional, Tuple

from . import normalize as _normalize

logger = logging.getLogger(__name__)

CHECKPOINT_FORMAT = 1
# Below this a full read is cheap, and no transcript text is copied to disk.
CHECKPOINT_MIN_BYTES = 4 * 1024 * 1024
_WINDOW = 4096
_INNER_WINDOWS = 7
# A checkpoint that has not moved for this long belongs to a finished (or
# deleted) session: it is removed, so its copy of the text does not linger.
# Should that session grow again, one full read rebuilds it.
STALE_AFTER_S = 30 * 86400
# Universal newlines, as a text-mode read applies them: CRLF, CR and LF all
# end a line.
_NEWLINES = re.compile(r"\r\n|\r|\n")

_parser_id_cache: Optional[str] = None


def checkpoint_dir() -> str:
    return os.environ.get("MEMPALACE_MINE_CHECKPOINT_DIR") or os.path.join(
        os.path.expanduser("~"), ".mempalace", "mine_checkpoints"
    )


def _parser_id() -> str:
    global _parser_id_cache
    if _parser_id_cache is None:
        h = hashlib.sha256()
        for path in (_normalize.__file__, __file__):
            h.update(Path(path).read_bytes())
        _parser_id_cache = h.hexdigest()
    return _parser_id_cache


def _key_path(source_file: str) -> str:
    return os.path.realpath(source_file)


def checkpoint_path(source_file: str, verbatim: bool) -> str:
    key = f"{_key_path(source_file)}\0{int(bool(verbatim))}"
    return (
        os.path.join(
            checkpoint_dir(),
            hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:32],
        )
        + ".json.gz"
    )


def drop_checkpoint(source_file: str) -> None:
    """Remove every stored state for ``source_file``. Never raises."""
    for verbatim in (False, True):
        try:
            os.unlink(checkpoint_path(source_file, verbatim))
        except OSError:
            pass


class _TimestampFold:
    """``convo_miner._extract_authored_at`` as a fold: the newest string
    ``timestamp`` among the lines."""

    __slots__ = ("latest",)

    def __init__(self, latest: Optional[str] = None):
        self.latest = latest

    def feed(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            ts = json.loads(line).get("timestamp")
        except (ValueError, TypeError, AttributeError):
            return
        # ISO-8601 timestamps are strings; guard against a non-string
        # ``timestamp`` so a malformed line can't raise TypeError on compare.
        if isinstance(ts, str) and (self.latest is None or ts > self.latest):
            self.latest = ts


def _fingerprint(fd: int, offset: int) -> str:
    starts = {0, max(0, offset - _WINDOW)}
    starts.update(offset * k // (_INNER_WINDOWS + 1) for k in range(1, _INNER_WINDOWS + 1))
    h = hashlib.sha256(str(offset).encode())
    for start in sorted(starts):
        n = min(_WINDOW, offset - start)
        data = os.pread(fd, n, start) if n > 0 else b""
        if len(data) != max(n, 0):
            raise OSError("short read")
        h.update(f"|{start}:".encode())
        h.update(data)
    return h.hexdigest()


def _feed_line(fold, tsfold: _TimestampFold, raw: bytes, at_start: bool) -> None:
    if at_start:
        # utf-8-sig drops a BOM at the start of the stream only
        text = raw.decode("utf-8-sig", "replace")
    else:
        text = raw.decode("utf-8", "replace")
    for piece in _NEWLINES.split(text):
        fold.feed(piece)
    for piece in _NEWLINES.split(raw.decode("utf-8", "ignore")):
        tsfold.feed(piece)


def _load(path: str, source_file: str, verbatim: bool, st, fd: int):
    """The stored (fold, tsfold, offset) if it still describes this file;
    otherwise None, and a stale checkpoint is deleted."""
    try:
        with gzip.open(path, "rt", encoding="ascii") as fh:
            rec = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, EOFError):
        _unlink(path)
        return None
    try:
        offset = rec["offset"]
        ok = (
            rec.get("format") == CHECKPOINT_FORMAT
            and rec.get("parser") == _parser_id()
            and rec.get("path") == _key_path(source_file)
            and rec.get("verbatim") is bool(verbatim)
            and rec.get("dev") == st.st_dev
            and rec.get("ino") == st.st_ino
            and isinstance(offset, int)
            and 0 < offset <= st.st_size
            and rec.get("fingerprint") == _fingerprint(fd, offset)
        )
        if not ok:
            _unlink(path)
            return None
        fold = _normalize._ClaudeCodeFold(
            verbatim=verbatim,
            messages=[(role, text) for role, text in rec["messages"]],
            tool_use_map={k: v for k, v in rec["tool_use_map"]},
        )
        return fold, _TimestampFold(rec["latest"]), offset
    except (KeyError, TypeError, ValueError, OSError):
        _unlink(path)
        return None


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _prune(directory: str, keep: str) -> None:
    """Remove checkpoints (and temp files) untouched for STALE_AFTER_S."""
    cutoff = time.time() - STALE_AFTER_S
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for entry in entries:
        if entry.path == keep or not (
            entry.name.endswith(".json.gz") or entry.name.endswith(".tmp")
        ):
            continue
        try:
            if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                os.unlink(entry.path)
        except OSError:
            pass


def _save(path, source_file, verbatim, st, fd, offset, messages, tool_use_map, latest) -> None:
    rec = {
        "format": CHECKPOINT_FORMAT,
        "parser": _parser_id(),
        "path": _key_path(source_file),
        "verbatim": bool(verbatim),
        "dev": st.st_dev,
        "ino": st.st_ino,
        "offset": offset,
        "fingerprint": _fingerprint(fd, offset),
        "latest": latest,
        "messages": messages,
        "tool_use_map": [[k, v] for k, v in tool_use_map.items()],
    }
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd_out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with (
            os.fdopen(fd_out, "wb") as raw,
            gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=1, mtime=0) as gz,
        ):
            gz.write(json.dumps(rec, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise
    _prune(directory, keep=path)


def read_claude_code_jsonl(
    source_file: str, verbatim: bool = False, save: bool = True
) -> Optional[Tuple[str, Optional[str]]]:
    """``(transcript, authored_at)`` for a Claude Code ``.jsonl``, reading only
    the bytes after the stored checkpoint; None when the caller must use the
    full readers (another suffix, another format, an unreadable file).

    ``transcript`` equals ``normalize_conversations(source_file, verbatim)[0]``
    and ``authored_at`` equals ``convo_miner._extract_authored_at(source_file)``
    for the bytes read.
    """
    if Path(source_file).suffix != ".jsonl":
        return None
    try:
        fh = _normalize._open_transcript_file(
            source_file, _normalize.JSONL_STREAM_MAX_BYTES, binary=True
        )
    except (IOError, OSError):
        return None
    with fh:
        fd = fh.fileno()
        st = os.fstat(fd)
        size = st.st_size
        cp_path = checkpoint_path(source_file, verbatim)
        loaded = _load(cp_path, source_file, verbatim, st, fd)
        if loaded is not None:
            fold, tsfold, offset = loaded
        else:
            fold, tsfold, offset = (
                _normalize._ClaudeCodeFold(verbatim=verbatim),
                _TimestampFold(),
                0,
            )
        fh.seek(offset)
        pos = offset
        complete_end = offset
        partial = b""
        while pos < size:
            raw = fh.readline(size - pos)
            if not raw:
                break
            if not raw.endswith(b"\n"):
                partial = raw
                break
            _feed_line(fold, tsfold, raw, at_start=pos == 0)
            pos += len(raw)
            complete_end = pos

        state = (list(fold.messages), dict(fold.tool_use_map), tsfold.latest)
        if partial:
            _feed_line(fold, tsfold, partial, at_start=complete_end == 0)
        transcript = fold.result()
        if transcript is None:
            # Not a Claude Code session (or not yet two messages): the full
            # readers decide, exactly as before.
            return None
        if save and complete_end > offset and size >= CHECKPOINT_MIN_BYTES:
            try:
                _save(cp_path, source_file, verbatim, st, fd, complete_end, *state)
            except OSError:
                logger.debug("Checkpoint write failed for a transcript", exc_info=True)
        return transcript, tsfold.latest
