"""A test temp root whose ancestors are private, wherever the tester's TMPDIR sits.

The mine checkpoint store refuses a directory any of whose ancestors another
user could rename it out of (``jsonl_checkpoint._ancestor_ok``: owned by root
or this user, not group- or other-writable unless sticky). That check is right,
but a TMPDIR under a group-writable directory made the checkpoint and
vault-scrub tests fail with "not private": the suite depended on where TMPDIR
sits. conftest asks :func:`private_tmp_root` once, before it isolates HOME, and
prints :func:`header_line` for its answer.
"""

from __future__ import annotations

import os
import stat
import tempfile


def chain_private(path: str, top: str = os.sep) -> bool:
    """True when every directory from ``path`` up to ``top`` (both included)
    passes the checkpoint store's ancestor rule. ``top`` bounds the walk for
    tests; the real check runs to ``/``."""
    if not hasattr(os, "geteuid"):
        return True  # no POSIX ownership to check (Windows)
    p, top = os.path.abspath(path), os.path.abspath(top)
    while True:
        try:
            st = os.stat(p)
        except OSError:
            return False
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, os.geteuid()):
            return False
        if st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
            return False
        parent = os.path.dirname(p)
        if p == top or parent == p:
            return True
        p = parent


def default_candidates() -> list[str]:
    """A private directory in the real user cache (on disk; read before
    conftest isolates HOME, made 0700 if missing), then $XDG_RUNTIME_DIR and
    /tmp, which are often RAM-backed and small, so they come last."""
    cands = []
    cache = os.path.expanduser("~/.cache")
    if cache != "~/.cache":
        try:
            d = os.path.join(cache, "mempalace-tests")
            os.makedirs(d, mode=0o700, exist_ok=True)
            cands.append(d)
        except OSError:
            pass
    return cands + [os.environ.get("XDG_RUNTIME_DIR") or "", "/tmp"]


def private_tmp_root(tmpdir=None, candidates=None, top: str = os.sep) -> tuple[str | None, str]:
    """(root, state). "default": TMPDIR's chain is private and nothing changes
    (root None). "relocated": root is the first candidate whose chain is
    private, to put the session's HOME and pytest's basetemp under. "none":
    neither TMPDIR's chain nor any candidate's is private (root None; the
    checkpoint tests will fail). ``tmpdir``, ``candidates`` and ``top`` default
    to the real TMPDIR, :func:`default_candidates` and ``/``; tests pass their
    own. The candidates are only listed when TMPDIR's chain is not private."""
    if chain_private(tempfile.gettempdir() if tmpdir is None else tmpdir, top):
        return None, "default"
    for c in default_candidates() if candidates is None else candidates:
        if c and os.path.isdir(c) and chain_private(c, top):
            return c, "relocated"
    return None, "none"


def header_line(state: str) -> str | None:
    """The one report-header line for a state: the reason, never the paths."""
    if state == "relocated":
        return (
            "mempalace tests: TMPDIR has a group- or other-writable ancestor, which the mine "
            "checkpoint store refuses; HOME and the test temp dirs use a private temp root instead"
        )
    if state == "none":
        return (
            "mempalace tests: TMPDIR has a group- or other-writable ancestor and no private temp "
            'root was found; the mine checkpoint and vault-scrub tests will fail with "not private"'
        )
    return None
