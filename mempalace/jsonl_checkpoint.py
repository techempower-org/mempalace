"""Incremental read of a growing Claude Code ``.jsonl`` transcript.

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
  directory (``<key>.lock``). The miner holds both from the load to the save,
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
"""

from __future__ import annotations

import contextlib
import fcntl
import gzip
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import stat
import time
from pathlib import Path
from typing import Optional, Tuple

from . import normalize as _normalize

logger = logging.getLogger(__name__)

CHECKPOINT_FORMAT = 3
# Below this a full read is cheap, and no transcript text is copied to disk.
CHECKPOINT_MIN_BYTES = 4 * 1024 * 1024
# A checkpoint written longer ago than this belongs to a finished (or
# deleted) session: it is dropped on load and pruned, so its copy of the text
# does not linger. Should that session grow again, one full read rebuilds it.
STALE_AFTER_S = 30 * 86400
# A temp file older than this is a crashed write.
_TMP_STALE_S = 86400
# How long a miner waits for another holder of a transcript's lock (another
# mine of the same file, or a scrub) before reading without a checkpoint.
MINE_LOCK_TIMEOUT_S = 60.0
# How long a rewriter (vault_scrub) waits for it before leaving the file alone.
SCRUB_LOCK_TIMEOUT_S = 5.0
_WINDOW = 4096
_INNER_WINDOWS = 7
_MAGIC = b"MPCK3\n"
_KINDS = ("u", "h", "l")
_MAC_HEX = 64
_KEY_NAME = "checkpoint.key"
_KEY_BYTES = 32
_CKPT_SUFFIX = ".ckpt"
_LOCK_SUFFIX = ".lock"
_TMP_SUFFIX = ".tmp"
_ROLES = ("user", "assistant")
# Universal newlines, as a text-mode read applies them: CRLF, CR and LF all
# end a line.
_NEWLINES = re.compile(r"\r\n|\r|\n")

_parser_id_cache: Optional[str] = None


class CheckpointError(OSError):
    """The checkpoint store cannot be used safely. The message never names a path."""


class CheckpointDirUnsafe(CheckpointError):
    pass


class CheckpointBusy(CheckpointError):
    pass


class CheckpointDropFailed(CheckpointError):
    pass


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


def _stem(source_file: str) -> str:
    return hashlib.sha256(_key_path(source_file).encode("utf-8", "surrogateescape")).hexdigest()[
        :32
    ]


def _ckpt_name(source_file: str, verbatim: bool) -> str:
    return f"{_stem(source_file)}.{int(bool(verbatim))}{_CKPT_SUFFIX}"


def checkpoint_path(source_file: str, verbatim: bool) -> str:
    return os.path.join(checkpoint_dir(), _ckpt_name(source_file, verbatim))


# ── the private directory and the files in it ─────────────────────────────


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _ancestor_ok(st) -> bool:
    """An ancestor nobody else can rename the store out of: a directory owned
    by root or this user, not group- or other-writable unless sticky."""
    return (
        stat.S_ISDIR(st.st_mode)
        and st.st_uid in (0, os.geteuid())
        and (not st.st_mode & 0o022 or bool(st.st_mode & stat.S_ISVTX))
    )


def _open_child(fd: int, part: str) -> int:
    try:
        return os.open(part, _DIR_FLAGS, dir_fd=fd)
    except FileNotFoundError:
        raise
    except OSError as exc:  # a symlink (ELOOP) or not a directory (ENOTDIR)
        raise CheckpointDirUnsafe("the mine checkpoint directory is not private") from exc


def _open_private_dir(create: bool = True) -> int:
    """A descriptor on the checkpoint directory, reached from ``/`` one
    component at a time (``openat``, ``O_NOFOLLOW``): every ancestor must
    pass :func:`_ancestor_ok`, and the directory itself must be owned by this
    user with mode 0700. A missing component is created (``mkdir`` 0700, then
    opened without following links, then ``fchmod`` on that descriptor: no
    chmod by path). Raises :class:`CheckpointDirUnsafe`, or
    FileNotFoundError when ``create`` is False and it does not exist."""
    parts = [part for part in os.path.abspath(checkpoint_dir()).split(os.sep) if part]
    if not parts:
        raise CheckpointDirUnsafe("the mine checkpoint directory is not private")
    fd = os.open("/", _DIR_FLAGS)
    try:
        for i, part in enumerate(parts):
            if not _ancestor_ok(os.fstat(fd)):
                raise CheckpointDirUnsafe("the mine checkpoint directory is not private")
            created = False
            try:
                child = _open_child(fd, part)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    created = True
                except FileExistsError:
                    pass
                child = _open_child(fd, part)
            os.close(fd)
            fd = child
            if created and i == len(parts) - 1:
                st = os.fstat(fd)
                if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid():
                    os.fchmod(fd, 0o700)  # whatever the umask
        st = os.fstat(fd)
        if (
            not stat.S_ISDIR(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o700
        ):
            raise CheckpointDirUnsafe("the mine checkpoint directory is not private")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _store_at_path(dfd: int) -> bool:
    """Whether the checkpoint path still leads (through a protected ancestry)
    to the directory ``dfd`` is open on: false once it was moved away."""
    try:
        fd = _open_private_dir(create=False)
    except OSError:
        return False
    try:
        a, b = os.fstat(fd), os.fstat(dfd)
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    finally:
        os.close(fd)


def _flock_wait(fd: int, timeout: float) -> bool:
    """Take an exclusive flock on ``fd`` within ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)


def _unlock_quiet(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        logger.warning("mine checkpoint: releasing the transcript lock failed", exc_info=True)


def _open_private_file(dfd: int, name: str) -> int:
    """Open ``name`` in the directory for reading: no symlink, a regular file
    owned by this user, mode 0600, one link. FileNotFoundError when absent,
    CheckpointError when present but not trusted."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise CheckpointError("an untrusted file in the checkpoint directory") from exc
    st = os.fstat(fd)
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.geteuid()
        or stat.S_IMODE(st.st_mode) != 0o600
        or st.st_nlink != 1
    ):
        os.close(fd)
        raise CheckpointError("an untrusted file in the checkpoint directory")
    return fd


def _write_new(dfd: int, data: bytes) -> str:
    """Write ``data`` to a fresh temp name in the directory (O_EXCL, 0600),
    synced. Returns the name; the caller renames or links it."""
    tmp = f".{secrets.token_hex(12)}{_TMP_SUFFIX}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    try:
        os.fchmod(fd, 0o600)  # whatever the umask
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        _unlink(dfd, tmp)
        raise
    os.close(fd)
    return tmp


def _write_new_stream(dfd: int, write) -> str:
    """As :func:`_write_new`, the content written by ``write(file)``."""
    tmp = f".{secrets.token_hex(12)}{_TMP_SUFFIX}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    try:
        os.fchmod(fd, 0o600)  # whatever the umask
        with os.fdopen(os.dup(fd), "wb") as out:
            write(out)
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        _unlink(dfd, tmp)
        raise
    os.close(fd)
    return tmp


def _unlink(dfd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("mine checkpoint: a stale file could not be removed", exc_info=True)


def _key(dfd: int) -> bytes:
    """The directory's HMAC key, created on first use (32 random bytes,
    0600, published with a link so two creators cannot both win)."""
    for _attempt in range(3):
        try:
            fd = _open_private_file(dfd, _KEY_NAME)
        except FileNotFoundError:
            tmp = _write_new(dfd, secrets.token_bytes(_KEY_BYTES))
            try:
                os.link(tmp, _KEY_NAME, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            except FileExistsError:
                pass
            finally:
                _unlink(dfd, tmp)
            continue
        try:
            key = os.read(fd, _KEY_BYTES + 1)
        finally:
            os.close(fd)
        if len(key) != _KEY_BYTES:
            raise CheckpointError("the checkpoint key is malformed")
        return key
    raise CheckpointError("the checkpoint key could not be created")


def _open_lock(dfd: int, name: str) -> int:
    """Open (creating) a transcript's lock file with the checks every file in
    the directory gets: no symlink, no blocking on a special file, a regular
    file owned by this user, mode 0600 (set on creation, whatever the umask),
    one link. -1 when the name vanished between the two opens. Raises
    CheckpointError for a lock file that is not private."""
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    created = False
    try:
        fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dfd)
        created = True
    except FileExistsError:
        try:
            fd = os.open(name, flags, dir_fd=dfd)
        except FileNotFoundError:
            return -1
        except OSError as exc:  # a symlink (ELOOP) and the like
            raise CheckpointError("its mine checkpoint lock is not private") from exc
    try:
        if created:
            os.fchmod(fd, 0o600)
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o600
            or st.st_nlink != 1
        ):
            raise CheckpointError("its mine checkpoint lock is not private")
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextlib.contextmanager
def _source_lock(source_file: str, timeout: float):
    """Hold the transcript's lock; yields the directory descriptor.
    Raises CheckpointBusy after ``timeout`` seconds, CheckpointDirUnsafe."""
    dfd = _open_private_dir()
    name = _stem(source_file) + _LOCK_SUFFIX
    deadline = time.monotonic() + timeout
    lock_fd = -1
    try:
        while True:
            lock_fd = _open_lock(dfd, name)
            if lock_fd == -1:
                continue  # removed between two opens (by hand): open again
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(lock_fd)
                lock_fd = -1
                if time.monotonic() >= deadline:
                    raise CheckpointBusy("its mine checkpoint is in use") from None
                time.sleep(0.05)
                continue
            # Lock files are never unlinked by this module; if one was removed
            # by hand after we opened it, hold only the file the name links to.
            held = os.fstat(lock_fd)
            try:
                cur = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                cur = None
            if cur is not None and (cur.st_dev, cur.st_ino) == (held.st_dev, held.st_ino):
                break
            os.close(lock_fd)
            lock_fd = -1
        yield dfd
    finally:
        # Never raises: a rewriter's work inside the block is done by now, and
        # an error here must not turn it into a failure (vault_scrub r3).
        for fd in (lock_fd, dfd):
            if fd != -1:
                try:
                    os.close(fd)
                except OSError:
                    logger.warning("mine checkpoint: closing the lock failed", exc_info=True)


def _fsync_dir(dfd: int) -> None:
    os.fsync(dfd)


def _drop_in(dfd: int, source_file: str) -> None:
    """Unlink both stored states of ``source_file``; raises on failure."""
    for verbatim in (False, True):
        try:
            os.unlink(_ckpt_name(source_file, verbatim), dir_fd=dfd)
        except FileNotFoundError:
            pass


@contextlib.contextmanager
def checkpoint_dropped(
    source_file: str, timeout: Optional[float] = None, source_fd: Optional[int] = None
):
    """For a rewriter of a transcript (``vault_scrub``): hold the
    transcript's lock with its checkpoints already removed. Rewrite the file
    inside the block; no miner can save a checkpoint until it ends.

    Raises :class:`CheckpointBusy`, :class:`CheckpointDropFailed` or
    :class:`CheckpointDirUnsafe` (messages never name a path): the caller
    must then leave the transcript alone and report it."""
    if timeout is None:
        timeout = SCRUB_LOCK_TIMEOUT_S
    with contextlib.ExitStack() as held:
        if source_fd is not None:
            # The transcript's own inode is locked first (the miner does the
            # same, in the same order): this excludes a miner even if the
            # checkpoint directory was moved and replaced meanwhile.
            if not _flock_wait(source_fd, timeout):
                raise CheckpointBusy("its mine checkpoint is in use")
            held.callback(_unlock_quiet, source_fd)
        dfd = held.enter_context(_source_lock(source_file, timeout))
        try:
            _drop_in(dfd, source_file)
            # The unlinks reach the disk before the caller's rewrite does: a
            # power loss must not bring the old text back beside a scrubbed file.
            _fsync_dir(dfd)
        except OSError as exc:
            logger.warning("mine checkpoint: removal failed (%s)", type(exc).__name__)
            raise CheckpointDropFailed("its mine checkpoint could not be removed") from exc
        if not _store_at_path(dfd):
            raise CheckpointDirUnsafe("the mine checkpoint directory moved")
        yield


def drop_checkpoint(source_file: str, timeout: Optional[float] = None) -> bool:
    """Remove every stored state for ``source_file`` under its lock. Returns
    False (and logs a warning) when that failed; never raises."""
    try:
        src = os.open(source_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        src = None
    try:
        with checkpoint_dropped(source_file, timeout, source_fd=src):
            return True
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning("mine checkpoint: not removed (%s)", exc)
        return False
    finally:
        if src is not None:
            os.close(src)


def _prune_in(dfd: int, now: float) -> None:
    try:
        names = os.listdir(dfd)
    except OSError:
        return
    for name in names:
        if name.endswith(_CKPT_SUFFIX):
            limit = STALE_AFTER_S
        elif name.endswith(_TMP_SUFFIX):
            limit = _TMP_STALE_S
        else:
            # Never a lock file: unlinking one can let two holders in (a pruner
            # holding the old inode removes the name of its replacement), and a
            # lock file holds no text. Never the key.
            continue
        try:
            st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except OSError:
            continue
        if now - st.st_mtime < limit:
            continue
        _unlink(dfd, name)


def prune_checkpoints(now: Optional[float] = None) -> None:
    """Remove checkpoints written more than 30 days ago (and crashed temps).
    Lock files and the key are kept. Every mine calls this. Never raises."""
    try:
        dfd = _open_private_dir(create=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.warning("mine checkpoint: prune skipped (%s)", exc)
        return
    try:
        _prune_in(dfd, time.time() if now is None else now)
    finally:
        os.close(dfd)


# ── the record ─────────────────────────────────────────────────────────────


def _is_int(x) -> bool:
    return type(x) is int


def _valid_header(rec) -> bool:
    if not isinstance(rec, dict):
        return False
    try:
        if not (
            _is_int(rec["format"])
            and isinstance(rec["parser"], str)
            and isinstance(rec["path"], str)
            and type(rec["verbatim"]) is bool
            and _is_int(rec["dev"])
            and _is_int(rec["ino"])
            and _is_int(rec["offset"])
            and rec["offset"] > 0
            and isinstance(rec["fingerprint"], str)
            and type(rec["saved_at"]) in (int, float)
            and math.isfinite(rec["saved_at"])
            and (rec["latest"] is None or isinstance(rec["latest"], str))
            and isinstance(rec["open"], list)
            and len(rec["open"]) <= 2
            and isinstance(rec["open_harness"], list)
            and all(_is_int(i) and 0 <= i < len(rec["open"]) for i in rec["open_harness"])
            and isinstance(rec["tool_use_map"], list)
            and isinstance(rec["pieces"], list)
        ):
            return False
        for item in rec["open"]:
            if not (
                isinstance(item, list)
                and len(item) == 2
                and item[0] in _ROLES
                and isinstance(item[1], str)
                and item[1]
            ):
                return False
        for item in rec["tool_use_map"]:
            # keys are the truthy, hashable JSON scalars the parser stores
            if not (
                isinstance(item, list)
                and len(item) == 2
                and type(item[0]) in (str, int, float, bool)
                and item[0]
            ):
                return False
        for item in rec["pieces"]:
            # a user or harness piece is a message's text, never empty
            if not (
                isinstance(item, list)
                and len(item) == 2
                and item[0] in _KINDS
                and _is_int(item[1])
                and item[1] >= (0 if item[0] == "l" else 1)
            ):
                return False
    except (KeyError, TypeError):
        return False
    return True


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


def _decompressed_cap(source_size: int) -> int:
    return 4 * source_size + (1 << 20)


def _load(
    dfd: int, source_file: str, verbatim: bool, st, fd: int, now: float, *, keep: bool = False
):
    """The stored (fold, pieces, tsfold, offset) if it is authentic and still
    describes this file; otherwise None, and a stale or bad checkpoint is
    deleted. With keep=True (a save's second pass, which re-reads a checkpoint
    the first pass already accepted) nothing is deleted: an I/O error there
    leaves the old checkpoint for the next read (CodeRabbit on #779)."""
    name = _ckpt_name(source_file, verbatim)

    def drop() -> None:
        if not keep:
            _unlink(dfd, name)

    try:
        cfd = _open_private_file(dfd, name)
    except FileNotFoundError:
        return None
    except OSError:
        drop()
        return None
    cap = _decompressed_cap(st.st_size)
    try:
        with os.fdopen(cfd, "rb") as raw, gzip.GzipFile(fileobj=raw, mode="rb") as gz:
            got = _read_record(dfd, gz, cap)
    except Exception:  # BadGzipFile, EOFError, zlib.error, OSError
        got = None
    if got is None:
        drop()
        return None
    rec, pieces = got
    offset = rec["offset"]
    try:
        ok = (
            rec["format"] == CHECKPOINT_FORMAT
            and rec["parser"] == _parser_id()
            and rec["path"] == _key_path(source_file)
            and rec["verbatim"] is bool(verbatim)
            and rec["dev"] == st.st_dev
            and rec["ino"] == st.st_ino
            and offset <= st.st_size
            and 0 <= now - rec["saved_at"] < STALE_AFTER_S
            and rec["fingerprint"] == _fingerprint(fd, offset)
        )
    except OSError:
        ok = False
    if not ok:
        drop()
        return None
    fold = _normalize._ClaudeCodeFold(
        verbatim=verbatim,
        messages=[(role, text) for role, text in rec["open"]],
        tool_use_map={k: v for k, v in rec["tool_use_map"]},
        harness=rec["open_harness"],
    )
    return fold, pieces, _TimestampFold(rec["latest"]), offset


def _read_record(dfd: int, gz, cap: int):
    """``(header, pieces)`` from the decompressed stream ``gz`` if its size,
    schema and MAC are good, else None. Read a piece at a time: nothing is
    held twice."""
    try:
        key = _key(dfd)
    except OSError:
        return None
    mac = hmac.new(key, digestmod=hashlib.sha256)
    if gz.read(len(_MAGIC)) != _MAGIC:
        return None
    mac.update(_MAGIC)
    left = cap - len(_MAGIC)
    line = gz.readline(left + 1)
    if not line.endswith(b"\n") or len(line) > left:
        return None
    left -= len(line)
    mac.update(line)
    try:
        rec = json.loads(line.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not _valid_header(rec):
        return None
    if sum(n for _, n in rec["pieces"]) + 1 + _MAC_HEX > left:
        return None
    pieces = []
    for kind, n in rec["pieces"]:
        data = gz.read(n)
        if len(data) != n:
            return None
        mac.update(data)
        try:
            pieces.append((kind, data.decode("utf-8", "surrogatepass")))
        except UnicodeDecodeError:
            return None
        del data
    trailer = gz.read(1 + _MAC_HEX + 1)
    mac.update(b"\n")  # the separator is signed too: the MAC covers every byte before it
    want = mac.hexdigest().encode("ascii")
    if len(trailer) != 1 + _MAC_HEX or trailer[:1] != b"\n":
        return None
    if not hmac.compare_digest(trailer[1:], want):
        return None
    return rec, pieces


def _utf8_len(text: str) -> int:
    return len(text) if text.isascii() else len(text.encode("utf-8", "surrogatepass"))


def _save(
    dfd,
    source_file,
    verbatim,
    st,
    fd,
    offset,
    pieces,
    open_messages,
    open_harness,
    tool_use_map,
    latest,
    now,
) -> bool:
    """Publish the state at ``offset``: the closed blocks' ``pieces`` and the
    last block's ``open_messages`` (``open_harness``: the indexes of those the
    harness wrote). Called under the transcript's lock;
    returns False (nothing written) when the path no longer names the inode
    that was read. Written as a stream, a piece at a time."""
    try:
        cur = os.stat(source_file, follow_symlinks=False)
    except OSError:
        return False
    if (cur.st_dev, cur.st_ino) != (st.st_dev, st.st_ino):
        return False
    if not _store_at_path(dfd):
        # The directory was moved away: what is written into it could not be
        # found (or dropped) through the path again.
        return False
    rec = {
        "format": CHECKPOINT_FORMAT,
        "parser": _parser_id(),
        "path": _key_path(source_file),
        "verbatim": bool(verbatim),
        "dev": st.st_dev,
        "ino": st.st_ino,
        "offset": offset,
        "fingerprint": _fingerprint(fd, offset),
        "saved_at": now,
        "latest": latest,
        "open": [[role, text] for role, text in open_messages],
        "open_harness": open_harness,
        "tool_use_map": [[k, v] for k, v in tool_use_map.items()],
        "pieces": [[kind, _utf8_len(text)] for kind, text in pieces],
    }
    head = json.dumps(rec, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
    mac = hmac.new(_key(dfd), digestmod=hashlib.sha256)

    def write(out) -> None:
        with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=1, mtime=0) as gz:
            for chunk in (_MAGIC, head):
                mac.update(chunk)
                gz.write(chunk)
            for _, text in pieces:
                data = text.encode("utf-8", "surrogatepass")
                mac.update(data)
                gz.write(data)
            mac.update(b"\n")
            gz.write(b"\n" + mac.hexdigest().encode("ascii"))

    tmp = _write_new_stream(dfd, write)
    try:
        os.replace(tmp, _ckpt_name(source_file, verbatim), src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        _unlink(dfd, tmp)
        raise
    try:
        os.fsync(dfd)
    except OSError:
        pass
    return True


# ── the read ───────────────────────────────────────────────────────────────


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


def read_claude_code_jsonl(
    source_file: str, verbatim: bool = False, save: bool = True
) -> Optional[Tuple[str, Optional[str]]]:
    """``(transcript, authored_at)`` for a Claude Code ``.jsonl``, reading only
    the bytes after the stored checkpoint; None when the caller must use the
    full readers (another suffix, another format, an unreadable file).

    ``transcript`` equals ``normalize_conversations(source_file, verbatim)[0]``
    and ``authored_at`` equals ``convo_miner._extract_authored_at(source_file)``
    for the bytes read, under the append-only contract in the module
    docstring. When the checkpoint store cannot be used (not private, its
    lock held too long) the file is read in full, in one pass, and nothing is
    stored. With ``save=False`` (a preview) the store is not touched at all: no
    directory, no lock file, no prune; the file is read in full.
    """
    return _read(source_file, verbatim, save, 0)[0]


def read_bounded(
    source_file: str,
    max_new_bytes: int,
    verbatim: bool = False,
    save: bool = True,
    stat_out: Optional[dict] = None,
) -> Tuple[Optional[Tuple[str, Optional[str]]], bool]:
    """``(result, partial)``: :func:`read_claude_code_jsonl`, parsing at most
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
    """
    result, partial, saved = _read(source_file, verbatim, save, max_new_bytes, stat_out)
    if partial and not saved:
        # Read again without the bound: a piece that left no checkpoint would
        # be read again forever.
        result, partial, saved = _read(source_file, verbatim, save, 0, stat_out)
    return result, partial


def _read(source_file, verbatim, save, max_new_bytes, stat_out=None):
    """``(result, partial, saved)``; see :func:`read_bounded`."""
    if Path(source_file).suffix != ".jsonl":
        return None, False, False
    now = time.time()
    try:
        fh = _normalize._open_transcript_file(
            source_file, _normalize.JSONL_STREAM_MAX_BYTES, binary=True
        )
    except (IOError, OSError):
        return None, False, False
    with fh, contextlib.ExitStack() as held:
        dfd = None
        if not save:
            # A preview (mine --dry-run) writes nothing: no store directory, no
            # lock file, no prune. It reads the file in full, as when the store
            # cannot be used.
            return _read_locked(fh, None, source_file, verbatim, save, now, 0, stat_out)
        try:
            # Lock order, as in checkpoint_dropped: the transcript's inode,
            # then the checkpoint lock.
            if not _flock_wait(fh.fileno(), MINE_LOCK_TIMEOUT_S):
                raise CheckpointBusy("its mine checkpoint is in use")
            held.callback(_unlock_quiet, fh.fileno())
            dfd = held.enter_context(_source_lock(source_file, MINE_LOCK_TIMEOUT_S))
        except OSError as exc:
            logger.warning("mine checkpoint: not used for this read (%s)", exc)
            dfd = None
        if dfd is not None:
            _prune_in(dfd, now)
        return _read_locked(fh, dfd, source_file, verbatim, save, now, max_new_bytes, stat_out)


def _read_locked(fh, dfd, source_file, verbatim, save, now, max_new_bytes, stat_out=None):
    fd = fh.fileno()
    st = os.fstat(fd)
    if stat_out is not None:
        stat_out["mtime"] = st.st_mtime  # the stat that bounds this read at st_size
    size = st.st_size
    can_save = dfd is not None and save and size >= CHECKPOINT_MIN_BYTES
    loaded = _load(dfd, source_file, verbatim, st, fd, now) if dfd is not None else None
    if loaded is not None:
        fold, prefix, tsfold, offset = loaded
        loaded = None
    else:
        fold = _normalize._ClaudeCodeFold(verbatim=verbatim)
        prefix, tsfold, offset = [], _TimestampFold(), 0
    fh.seek(offset)
    pos = offset
    complete_end = offset
    partial = b""
    # A bounded read stops at the first line boundary this far in; only a read
    # that saves its checkpoint there may stop early (read_bounded).
    stop = offset + max_new_bytes if (max_new_bytes > 0 and can_save) else size
    cut_early = False
    while pos < size:
        if pos >= stop:
            cut_early = True
            break
        raw = fh.readline(size - pos)
        if not raw:
            break
        if not raw.endswith(b"\n"):
            partial = raw
            break
        _feed_line(fold, tsfold, raw, at_start=pos == 0)
        pos += len(raw)
        complete_end = pos

    # the state at complete_end (the messages are immutable tuples)
    messages, tool_use_map, latest = list(fold.messages), dict(fold.tool_use_map), tsfold.latest
    harness = set(fold.harness)
    if partial:
        _feed_line(fold, tsfold, partial, at_start=complete_end == 0)
    if not prefix and len(fold.messages) < 2:
        # Not a Claude Code session (or not yet two messages): the full
        # readers decide, exactly as before.
        return None, False, False
    # The stored pieces are dropped as they are rendered (user text is stored raw, so a read that kept
    # them held three transcripts at once: the stored text, the rendered text and the join; #759 r1).
    # A save takes them in a second pass from the checkpoint, unchanged under the lock held here.
    stored = len(prefix)
    pieces = prefix + _normalize._transcript_pieces(fold.messages, harness=fold.harness)
    prefix = None
    transcript = _normalize._render_pieces_draining(pieces)
    saved = False
    if can_save and complete_end > offset:
        cut = _normalize._final_block_start(messages)
        if stored:
            again = _load(dfd, source_file, verbatim, st, fd, now, keep=True)
            prefix = again[1] if again is not None and again[3] == offset else None
            again = None
        else:
            prefix = []
        if prefix is None or len(prefix) != stored:
            # Not expected under the lock; a read in full next time costs time, not data.
            logger.warning("mine checkpoint: the stored pieces could not be read again; not saved")
            return (transcript, tsfold.latest), cut_early, False
        closed = prefix + _normalize._transcript_pieces(messages[:cut], False, harness)
        prefix = None
        try:
            # _save says False, without raising, when it published nothing (the path no longer names the
            # inode read, or the store moved): a bounded piece is then read again without the bound.
            saved = _save(
                dfd,
                source_file,
                verbatim,
                st,
                fd,
                complete_end,
                closed,
                messages[cut:],
                sorted(i - cut for i in harness if i >= cut),
                tool_use_map,
                latest,
                now,
            )
        except OSError:
            logger.warning("mine checkpoint: write failed", exc_info=True)
    return (transcript, tsfold.latest), cut_early, saved
