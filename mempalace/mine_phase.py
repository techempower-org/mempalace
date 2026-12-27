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

Unset, every call is a no-op. Reporting must never break a mine, so every
failure here is swallowed.
"""

from __future__ import annotations

import faulthandler
import json
import os
import signal
import time

ENV_VAR = "MEMPALACE_MINE_PHASE_FILE"

# Within one phase, rewrite at most this often. A phase change always writes.
_MIN_INTERVAL_S = 2.0

_state = {"phase": None, "since": 0.0, "written": 0.0}

# The open stack file faulthandler writes into (it keeps the fd, so the file
# object must outlive the mine), or False once arming has been tried and failed;
# and its path, for every later record (the file object's ``name`` is the fd).
_stack = {"file": None, "path": None}


def _arm_stack_dump(path: str):
    """Arm ``SIGUSR1`` to dump all thread stacks to ``<path>.stack``; once.

    Returns the stack file's path, or None where it cannot be armed (no
    SIGUSR1 or faulthandler.register on this platform, or the open failed).
    """
    if _stack["file"] is False:
        return None
    if _stack["file"] is not None:
        return _stack["path"]
    stack_path = f"{path}.stack"
    try:
        if not (hasattr(faulthandler, "register") and hasattr(signal, "SIGUSR1")):
            raise OSError("no SIGUSR1 stack dump on this platform")
        # O_NOFOLLOW: never write through a link planted at the stack name.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        f = os.fdopen(os.open(stack_path, flags, 0o600), "w", encoding="utf-8")
        try:
            faulthandler.register(signal.SIGUSR1, file=f, all_threads=True, chain=False)
        except (OSError, RuntimeError, ValueError):
            f.close()
            raise
    except (OSError, RuntimeError, ValueError):
        _stack["file"] = False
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
    record = {
        "phase": phase,
        "since": round(_state["since"], 3),
        "updated": round(now, 3),
        "pid": os.getpid(),
    }
    stack_path = _arm_stack_dump(path)
    if stack_path is not None:
        record["stack_file"] = stack_path
        record["stack_signal"] = "SIGUSR1"
    record.update(counts)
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
