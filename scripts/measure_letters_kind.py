#!/usr/bin/env python3
"""Measure redact's letters kind (Flow a249396b): how many random digitless base64 keys it misses, and how many
real names it takes.

    python scripts/measure_letters_kind.py [--per-length N] [--seed S] SOURCE_DIR...

Keys: random base64 (standard and URL-safe, padding stripped) of 15, 18, 24, 32 and 36 bytes, kept only when they
hold no digit and no "+", "/" or "=" (the population the letters kind exists for) and, like the kind requires, both
cases and 8+ distinct characters. Names: every distinct run the kind's own pattern (``redact._LETTERS``: 20+ ``[A-Za-z_-]``, both cases,
after a space, "=", a quote or an escape) finds, with 8+ distinct characters, in the .py/.go/.ts/.js/.sh/.md/.kt/.java/.rs/.tsx/.yaml files under each SOURCE_DIR
(skipping .git, node_modules, virtualenvs, build output). Prints rates and counts only, never a run.

The figures in redact.py's comment (2026-12-13) came from this script with --per-length 3000 --seed 7 over the
forge-gateway, memorypalace, palace-daemon, realmwatch and dreamteam checkouts on familiar.
"""

from __future__ import annotations

import argparse
import base64
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from mempalace import redact as R  # noqa: E402

SUFFIXES = (".py", ".go", ".ts", ".js", ".sh", ".md", ".kt", ".java", ".rs", ".tsx", ".yaml")
SKIP = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "__pycache__",
    ".stversions",
    "vendor",
}
# the corpus is cut with the kind's own pattern, so it sees exactly the runs the kind can see (xreview #699 r2)
RUN = R._LETTERS


def taken(s: str) -> bool:
    return R._redact_letters(s) != s


def eligible(s: str) -> bool:
    return any(c.isupper() for c in s) and any(c.islower() for c in s) and len(set(s)) >= 8


def keys(nbytes: int, count: int, rnd: random.Random) -> list[str]:
    out: list[str] = []
    while len(out) < count:
        enc = base64.b64encode if rnd.random() < 0.5 else base64.urlsafe_b64encode
        b = enc(rnd.randbytes(nbytes)).decode().rstrip("=")
        if any(c.isdigit() for c in b) or any(c in "+/=" for c in b) or not eligible(b):
            continue
        out.append(b)
    return out


def names(roots: list[str]) -> set[str]:
    found: set[str] = set()
    for root in roots:
        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in SKIP]
            for f in fn:
                if not f.endswith(SUFFIXES):
                    continue
                try:
                    with open(os.path.join(dp, f), errors="ignore") as fh:
                        text = fh.read(400_000)
                except OSError:
                    continue
                found.update(m.group(0) for m in RUN.finditer(text) if eligible(m.group(0)))
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--per-length", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("roots", nargs="+")
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    for nbytes in (15, 18, 24, 32, 36):
        ks = keys(nbytes, a.per_length, rnd)
        miss = sum(not taken(k) for k in ks)
        print(
            f"{nbytes} bytes (~{len(ks[0])} chars): missed {miss}/{len(ks)} ({miss * 100 / len(ks):.1f}%)"
        )
    ns = names(a.roots)
    fp = sum(taken(n) for n in ns)
    print(f"names: taken {fp}/{len(ns)} ({fp * 100 / max(1, len(ns)):.2f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
