"""The lock tests' waits outlast a slow holder (row c0f021a6).

A spawned holder re-imports mempalace before it takes the lock; on a gate host at load 5-15
that took over 5 s, and the tests waited 5 s (500 x 10 ms) for it, then failed with "holder
failed to acquire lock in time". The holder side also gave up after 5 s and released the lock
while the parent was still asserting it was held. Both waits are now bounded generously and
fail with a message that names the load.
"""

from __future__ import annotations

import os
import threading
import time

import test_palace_locks as PL
import test_repair_lock_safety as RL

SLOW_S = 5.6  # just past the old 500 x 10 ms bound


def _later(path: str, delay: float) -> threading.Thread:
    def go():
        time.sleep(delay)
        open(path, "w").close()

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def test_the_parent_waits_past_five_seconds_for_a_slow_holder(tmp_path):
    ready = str(tmp_path / "ready")
    _later(ready, SLOW_S)
    assert RL._wait_for(ready), "gave up on a holder that became ready after 5.6 s"


def test_the_holder_keeps_the_lock_until_the_parent_releases_it(tmp_path):
    """The holder must not release on its own clock: the parent may still be asserting."""
    palace = str(tmp_path / "palace")
    ready, release = str(tmp_path / "ready"), str(tmp_path / "release")
    _later(release, SLOW_S)
    t0 = time.monotonic()
    assert PL._hold_lock(palace, ready, release) == 0
    held = time.monotonic() - t0
    assert os.path.exists(ready)
    assert held >= SLOW_S - 0.05, f"the holder released after {held:.2f}s, before the release flag"


def test_a_holder_that_never_signals_fails_with_the_load_named(tmp_path):
    import pytest

    from _holder_wait import wait_ready

    with pytest.raises(AssertionError) as e:
        wait_ready(str(tmp_path / "never"), bound=0.2)
    assert "load average" in str(e.value) and "0.2" in str(e.value)


def test_a_holder_that_died_fails_at_once_with_its_exit_code(tmp_path):
    import multiprocessing

    import pytest

    from _holder_wait import wait_ready

    p = multiprocessing.get_context("spawn").Process(target=os._exit, args=(3,))
    p.start()
    p.join(timeout=60)
    t0 = time.monotonic()
    with pytest.raises(AssertionError) as e:
        wait_ready(str(tmp_path / "never"), proc=p, bound=60)
    assert time.monotonic() - t0 < 5
    assert "exit code 3" in str(e.value)
