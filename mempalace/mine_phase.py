"""Report which phase a running mine is in, for whoever spawned it (#548).

A drainer-spawned ``mempalace mine`` once waited 11 h 26 m at ~0 % CPU and
left no line in any log: its stdout and stderr are piped and only read when
it exits, so anything it printed was invisible while it mattered. The
spawner's own heartbeat (palace-daemon #304) can say *that* a mine is idle,
not *where*.

This module closes that gap with a file, not a stream. When
``MEMPALACE_MINE_PHASE_FILE`` names a path, :func:`report` rewrites it with a
small JSON object -- the phase, when that phase began, when the file was last
written, the pid, and any counts the caller passes. The spawner reads it on
its own schedule. A stuck mine shows up as one ``phase`` whose ``updated``
stops advancing; ``since`` says how long it has been in that phase.

The phase says *where*, not *what it is waiting on*. The 11-hour wait left
no stack either: ``strace`` lost the race and ``py-spy`` was not installed.
So the first report also arms :mod:`faulthandler` on ``SIGUSR1``: ``kill
-USR1 <pid>`` writes every thread's stack to ``<phase file>.stack``. The dump
runs from C, so it works while the main thread is blocked in a socket read,
needs no ptrace permission and no extra tool. The record names the file and
the signal (``stack_file``, ``stack_signal``) so the spawner need not guess.

Signal only a mine whose record has ``stack_file``. Where the dump could not
be armed the record lacks it, ``SIGUSR1`` keeps its default action, and that
action ends the mine. It is armed only in a directory that belongs to the
miner's user and that nobody else can write to, and the stack file is made
fresh for each mine: whatever had its name is removed, never opened. Give each
mine a phase file of its own. With a shared one the record and the stack file
are the last mine's, and an earlier mine's dump can no longer be read. A child
the mine forks inherits the handler and the open file, so signalling the child
writes its stack into the same file: signal the ``pid`` in the record. A record
outlives its mine and a pid can be used again: signal only while that pid is
still this mine, a process that started before the record's ``updated``.

Unset, every call is a no-op. Reporting must never break a mine, so every
failure here is swallowed.
"""

from __future__ import annotations

import faulthandler
import json
import logging
import os
import signal
import time

logger = logging.getLogger(__name__)

ENV_VAR = "MEMPALACE_MINE_PHASE_FILE"

# Within one phase, rewrite at most this often. A phase change always writes.
_MIN_INTERVAL_S = 2.0

_state = {"phase": None, "since": 0.0, "written": 0.0}

# The open stack file faulthandler writes into (it keeps the fd, so the file
# object must outlive the mine), or False once arming has been tried and failed;
# and its path, for every later record (the file object's ``name`` is the fd).
_stack = {"file": None, "path": None}


def _create_stack_file(stack_path: str) -> int:
    """Create ``stack_path`` anew and return its fd; an earlier entry of that name is removed first.

    Raises OSError unless the directory is the miner's own: owned by this
    user, not writable by group or others, and named directly.
    """
    folder, name = os.path.split(stack_path)
    dir_fd = os.open(folder or ".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dir_fd)
        if st.st_uid != os.geteuid() or st.st_mode & 0o022:
            raise PermissionError("the phase directory is not the miner's own")
        try:
            os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        return os.open(name, flags, 0o600, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)


def _arm_stack_dump(path: str, phase: str):
    """Arm ``SIGUSR1`` to dump all thread stacks to ``<path>.stack``; once.

    Returns the stack file's path, or None where it cannot be armed: no
    SIGUSR1 or faulthandler.register on this platform, a directory that is
    not the miner's own, or a failed open. The last two log one warning.
    """
    if _stack["file"] is False:
        return None
    if _stack["file"] is not None:
        return _stack["path"]
    if not (hasattr(faulthandler, "register") and hasattr(signal, "SIGUSR1")):
        _stack["file"] = False
        return None
    try:
        # Absolute, so a later record still names this file after a change of directory.
        stack_path = os.path.join(os.getcwd(), f"{path}.stack")
        f = os.fdopen(_create_stack_file(stack_path), "w", encoding="utf-8")
        try:
            faulthandler.register(signal.SIGUSR1, file=f, all_threads=True, chain=False)
        except (OSError, RuntimeError, ValueError):
            f.close()
            raise
    except (OSError, RuntimeError, ValueError):
        _stack["file"] = False
        logger.warning("mine phase %s: SIGUSR1 stack dump not armed", phase)
        return None
    _stack["file"] = f
    _stack["path"] = stack_path
    return stack_path


def report(phase: str, **counts) -> None:
    """Record that the mine is now in ``phase``, with optional counts."""
    path = os.environ.get(ENV_VAR, "").strip()
    if not path:
        return
    now = time.time()
    if phase != _state["phase"]:
        _state["phase"] = phase
        _state["since"] = now
    elif now - _state["written"] < _MIN_INTERVAL_S:
        return
    # Counts first: none of them replaces a field the spawner acts on.
    record = {k: v for k, v in counts.items() if k not in ("stack_file", "stack_signal")}
    record.update(
        phase=phase,
        since=round(_state["since"], 3),
        updated=round(now, 3),
        pid=os.getpid(),
    )
    stack_path = _arm_stack_dump(path, phase)
    if stack_path is not None:
        record["stack_file"] = stack_path
        record["stack_signal"] = "SIGUSR1"
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        # O_EXCL | O_NOFOLLOW: never write through a link planted at the tmp
        # name. Pointed at a shared directory, a plain open() would clobber
        # whatever the link targets (the pid in the name is guessable).
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(tmp, flags, 0o600), "w", encoding="utf-8") as f:
            json.dump(record, f)
        os.replace(tmp, path)
        _state["written"] = now
    except (OSError, TypeError, ValueError):
        try:
            os.unlink(tmp)
        except OSError:
            pass
