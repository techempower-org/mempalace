"""No test waits for a spawned lock-holder with its own 500 x 10 ms loop (Flow 4d83534b, follow-up to row c0f021a6 / #814).

#814 added tests/_holder_wait.py (wait_ready: a monotonic deadline that fails at once, with the exit code, when the
holder has died; hold_until: the holder's side) and moved three files to it. Seven ready waits and three release
waits still gave the child 5 s: on gpu0 at load 10 three of them went red in mp#825's full suite ("lock holder did not
become ready") though the same code was green at 09:50 and passes alone. This test fails for any
``for _ in range(500)`` loop in tests/ whose body polls ``os.path.exists`` and sleeps 0.01 (a ready or release wait).
"""

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent
LOOP = re.compile(r"for _ in range\(500\):\n(?:[^\n]*\n){0,4}?[^\n]*sleep\(0\.01\)")


def test_no_test_polls_a_ready_or_release_file_for_five_seconds():
    bad = []
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        for m in LOOP.finditer(text):
            if "exists" in m.group(0):
                bad.append(f"{path.name}:{text.count(chr(10), 0, m.start()) + 1}")
    assert not bad, (
        "inline 5 s waits for a holder (use _holder_wait.wait_ready / hold_until): "
        + ", ".join(bad)
    )
