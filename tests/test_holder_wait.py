"""The lock tests' waits outlast a slow holder (row c0f021a6).

A spawned holder re-imports mempalace before it takes the lock; on a gate host at load 5-15
that took over 5 s, and the tests waited 5 s (500 x 10 ms) for it, then failed with "holder
failed to acquire lock in time". The holder side also gave up after 5 s and released the lock
while the parent was still asserting it was held. Both waits are now bounded generously and
fail with a message that names the load.
"""

from __future__ import annotations

import importlib
import os
import re
import threading
import time
from pathlib import Path

import pytest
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


@pytest.mark.parametrize(
    "module, holder",
    [
        ("test_chroma_collection_lock", "_hold_lock"),
        ("test_cli_source_adapters", "_hold_palace_lock"),
        ("test_convo_miner", "_hold_palace_lock_in_child"),
    ],
)
def test_every_lock_holder_keeps_the_lock_until_released(tmp_path, module, holder):
    """The other lock-holder helpers had their own 500 x 10 ms self-release."""
    hold = getattr(importlib.import_module(module), holder)
    palace = str(tmp_path / "palace")
    ready, release = str(tmp_path / "ready"), str(tmp_path / "release")
    _later(release, SLOW_S)
    t0 = time.monotonic()
    hold(palace, ready, release)
    held = time.monotonic() - t0
    assert os.path.exists(ready)
    assert held >= SLOW_S - 0.05, f"{module}.{holder} released after {held:.2f}s"


# A loop of fixed count that polls a ready or release flag file: the old 5 s wait.
_SPIN = re.compile(r"for _ in range\(\d+\):\s*\n\s*if \S*exists\(\s*\w*(ready|release)\w*\s*\)")


def test_no_lock_test_spins_a_fixed_count_on_a_flag_file():
    here = Path(__file__).parent
    found = [
        f"{p.name}:{src[: m.start()].count(chr(10)) + 1}"
        for p in sorted(here.glob("*.py"))
        if p.name != Path(__file__).name
        for src in [p.read_text(encoding="utf-8")]
        for m in _SPIN.finditer(src)
    ]
    assert not found, f"use _holder_wait.wait_ready / hold_until: {found}"


def test_the_spin_pattern_sees_the_old_waits():
    # Positive control for the scan above: both old shapes match.
    parent = "        for _ in range(500):\n            if os.path.exists(ready):\n"
    holder = "        for _ in range(500):\n            if _os.path.exists(release_flag):\n"
    assert _SPIN.search(parent) and _SPIN.search(holder)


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
