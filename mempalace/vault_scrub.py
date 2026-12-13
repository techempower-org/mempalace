"""Blank vault values out of session transcripts, keeping every other byte (Flow 49bccf86, Sen 2026-12-13 14:22).

The palace redacts a vault value on the way in (``mempalace.redact``'s vault-hash pass) and the daily palace-secrets
check redacts what older drawers still hold. The source transcripts (``~/.claude/projects/**/*.jsonl``) keep the raw
values and sync to every host. This tool replaces exactly the spans the writer's own vault-hash pass finds with the
writer's own placeholder, ``[redacted vault listed]``, and changes nothing else:

- each line is judged on its own; a line whose replacement would stop it parsing as JSON (when it parsed before) is
  left as it was and counted;
- the placeholder holds no quote, backslash or control character, so a value inside a JSON string stays a string;
- a file is rewritten through a new file in the same directory (created exclusively, the original's mode), its
  access and modification times copied, then renamed over the original; only when it has the same number of lines,
  and when the original has not changed since it was read (size and mtime);
- a file modified less than ``--min-idle`` seconds ago (a live session appends to it) is skipped, as is anything
  that is not a regular file.

Nothing is printed but paths and counts. Dry run by default: ``--apply`` writes.

Usage: ``python -m mempalace.vault_scrub [--apply] [--min-idle SECONDS] PATH...`` (a directory is walked for
``*.jsonl``).
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from . import redact as R

PLACEHOLDER = R._placeholder(R.HASH_KIND, "")
MIN_IDLE_S = 7200


@dataclass
class FileResult:
    path: str
    status: str  # "clean", "would-scrub", "scrubbed", "skipped: <why>"
    lines: int = 0  # lines changed (or that would change)
    spans: int = 0
    unsafe: int = 0  # lines left alone: the change would break their JSON


@dataclass
class Totals:
    files: List[FileResult] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for f in self.files if f.status == status)


def hash_pass() -> "R._HashPass":
    """The writer's own vault-hash pass (both tiers: listed values, and context-only words after a credential cue)."""
    key, strong, contextual = R._load_hashes()
    return R._HashPass(key, strong, contextual)


def scrub_line(line: str, hp) -> Tuple[str, int, bool]:
    """(line with every vault span replaced, spans replaced, unsafe). An unsafe line is returned unchanged: it parsed
    as JSON before and would not after."""
    body = line[:-1] if line.endswith("\n") else line
    spans = hp.spans(body)
    if not spans:
        return line, 0, False
    out, pos = [], 0
    for s, e in spans:
        out.append(body[pos:s])
        out.append(PLACEHOLDER)
        pos = e
    out.append(body[pos:])
    new = "".join(out)
    try:
        json.loads(body)
        parsed_before = True
    except ValueError:
        parsed_before = False
    if parsed_before:
        try:
            json.loads(new)
        except ValueError:
            return line, 0, True
    return new + line[len(body) :], len(spans), False


def _sig(st: os.stat_result) -> Tuple[int, int, int]:
    return st.st_ino, st.st_size, st.st_mtime_ns


def scrub_file(
    path: Path, hp, apply: bool, min_idle_s: float, now: Optional[float] = None
) -> FileResult:
    p = str(path)
    try:
        st = os.lstat(path)
    except OSError as exc:
        return FileResult(p, f"skipped: {type(exc).__name__}")
    if not stat.S_ISREG(st.st_mode):
        return FileResult(p, "skipped: not a regular file")
    now = time.time() if now is None else now
    if now - st.st_mtime < min_idle_s:
        return FileResult(p, "skipped: modified recently")
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            old = f.readlines()
    except (OSError, UnicodeDecodeError) as exc:
        return FileResult(p, f"skipped: {type(exc).__name__}")
    new, changed, spans, unsafe = [], 0, 0, 0
    for line in old:
        nl, n, bad = scrub_line(line, hp)
        new.append(nl)
        changed += n > 0
        spans += n
        unsafe += bad
    if not changed:
        return FileResult(p, "clean", 0, 0, unsafe)
    if not apply:
        return FileResult(p, "would-scrub", changed, spans, unsafe)
    if len(new) != len(old):  # cannot happen: one line out per line in; checked before any write
        return FileResult(p, "skipped: line count changed", changed, spans, unsafe)
    tmp = path.with_name(f".{path.name}.scrub-{os.getpid()}")
    fd = os.open(
        tmp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        stat.S_IMODE(st.st_mode),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.writelines(new)
            f.flush()
            os.fsync(f.fileno())
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        try:
            now_st = os.lstat(path)
        except OSError as exc:
            return FileResult(p, f"skipped: {type(exc).__name__}", changed, spans, unsafe)
        if _sig(now_st) != _sig(st):
            return FileResult(p, "skipped: changed while read", changed, spans, unsafe)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    return FileResult(p, "scrubbed", changed, spans, unsafe)


def iter_paths(paths: Iterable[str]) -> Iterable[Path]:
    for raw in paths:
        p = Path(raw)
        if p.is_dir() and not p.is_symlink():
            yield from sorted(q for q in p.rglob("*.jsonl"))
        else:
            yield p


def run(
    paths: Iterable[str], apply: bool = False, min_idle_s: float = MIN_IDLE_S, hp=None
) -> Totals:
    hp = hp if hp is not None else hash_pass()
    totals = Totals()
    for path in iter_paths(paths):
        totals.files.append(scrub_file(path, hp, apply, min_idle_s))
    return totals


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m mempalace.vault_scrub", description=__doc__.splitlines()[0]
    )
    ap.add_argument("paths", nargs="+")
    ap.add_argument(
        "--apply", action="store_true", help="write (default: a dry run that only counts)"
    )
    ap.add_argument(
        "--min-idle",
        type=float,
        default=MIN_IDLE_S,
        help="skip files modified more recently (seconds)",
    )
    ap.add_argument(
        "--list", action="store_true", help="one line per file that has (or had) vault spans"
    )
    args = ap.parse_args(argv)
    try:
        totals = run(args.paths, args.apply, args.min_idle)
    except R.SecretPatternsUnavailable as exc:
        print(
            f"vault_scrub: the vault hash list is not usable ({type(exc).__name__}); nothing done",
            file=sys.stderr,
        )
        return 4
    hit = [f for f in totals.files if f.lines]
    if args.list:
        for f in hit:
            print(f"{f.status}\t{f.lines}\t{f.spans}\t{f.unsafe}\t{f.path}")
    skipped = [f for f in totals.files if f.status.startswith("skipped")]
    print(
        f"vault_scrub ({'apply' if args.apply else 'dry run'}): {len(totals.files)} files; "
        f"{len(hit)} with vault spans ({sum(f.lines for f in hit)} lines, {sum(f.spans for f in hit)} spans); "
        f"{totals.count('scrubbed')} scrubbed; {len(skipped)} skipped; "
        f"{sum(f.unsafe for f in totals.files)} lines left alone (JSON would break)"
    )
    for why in sorted({f.status for f in skipped}):
        print(f"  {why}: {sum(1 for f in skipped if f.status == why)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
