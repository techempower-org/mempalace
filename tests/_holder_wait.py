"""Waits between a lock test and the holder process it spawns (row c0f021a6).

A spawned holder re-imports mempalace before it takes the lock. On a gate host at load 5-15 that
took over 5 s, and the old 500 x 10 ms waits failed a correct lock. These bounds are generous
because the normal path never reaches them: the parent returns as soon as the ready file
appears, and the holder as soon as the parent writes the release file (always, in a finally).
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

READY_BOUND_S = 120.0
HOLD_BOUND_S = 300.0
_STEP_S = 0.01


def _load() -> str:
    try:
        return "load average %.1f %.1f %.1f" % os.getloadavg()
    except OSError:  # pragma: no cover - no getloadavg on this platform
        return "load average unavailable"


def wait_ready(path: str, proc: Optional[Any] = None, bound: float = READY_BOUND_S) -> None:
    """Return once ``path`` exists. Fail at once if ``proc`` (the holder) has exited, and after
    ``bound`` seconds with the host's load named."""
    deadline = time.monotonic() + bound
    while not os.path.exists(path):
        if proc is not None and not proc.is_alive():
            raise AssertionError(
                f"the holder exited (exit code {proc.exitcode}) before it signalled ready"
            )
        if time.monotonic() >= deadline:
            raise AssertionError(f"the holder was not ready after {bound}s ({_load()})")
        time.sleep(_STEP_S)


def hold_until(release_flag: str, bound: float = HOLD_BOUND_S) -> None:
    """Holder side: keep what is held until the parent writes ``release_flag`` (or ``bound``
    passes, so an abandoned holder still exits)."""
    deadline = time.monotonic() + bound
    while not os.path.exists(release_flag) and time.monotonic() < deadline:
        time.sleep(_STEP_S)
