# `mempalace.mine_phase`

Source: [`mempalace/mine_phase.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/mine_phase.py)

Report which phase a running mine is in, for whoever spawned it (#548).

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
-USR1 &lt;pid>`` writes every thread's stack to ``&lt;phase file>.stack``. The dump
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

## Functions

### `report`

```python
def report(phase: str, **counts) -> None
```

Record that the mine is now in ``phase``, with optional counts.
