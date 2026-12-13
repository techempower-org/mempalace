"""Blank vault values out of session transcripts, keeping every other byte (Flow 49bccf86, Sen 2026-12-13 14:22).

The palace redacts a vault value on the way in (``mempalace.redact``'s vault-hash pass) and the daily palace-secrets
check redacts what older drawers still hold. The source transcripts (``~/.claude/projects/**/*.jsonl``) keep the raw
values and sync to every host. This tool replaces exactly the spans the writer's own vault-hash pass finds with the
writer's own placeholder, ``[redacted vault listed]``, and changes nothing else:

- each line is judged on its own; a line whose replacement would stop it parsing as JSON (when it parsed before) is
  left as it was, counted, and the file reported ``partial`` (some spans left) or ``unsafe`` (none replaced);
- the placeholder holds no quote, backslash or control character, so a value inside a JSON string stays a string.

A file is only touched when it is a closed transcript of this user's: a regular file owned by this uid, with no
extended attributes, reached through no symbolic link (every directory on its path is checked), unmodified for
``--min-idle`` seconds, and open in no other process on this host (``/proc/*/fd``). Everything after that check goes
through descriptors (a directory descriptor, no-follow opens, ``fstat`` identity), so a swapped path is refused:

- the new text goes to a temp file created exclusively in the same directory; its mode is set with ``fchmod`` (no
  umask), its access and modification times copied, then it is synced;
- it replaces the original only if the original's inode, size and mtime have not moved and still no other process
  holds it; the directory is synced after the rename;
- a descriptor on the original stays open across the rename: bytes appended to it in that window are scrubbed and
  appended to the new file, so nothing written is lost.

A writer on another host writes its own copy; Syncthing then keeps both versions (a conflict copy), so nothing is
lost there either, but that copy keeps the values: run the scrub where no session writes the file.

Output: counts, and with ``--list`` one line per file with spans; a path is shown escaped (``ascii``) with any vault
value in it replaced, so the report never prints a value. Dry run by default: ``--apply`` writes.

Usage: ``python -m mempalace.vault_scrub [--apply] [--min-idle SECONDS] [--list] PATH...`` (a directory is walked
for ``*.jsonl``).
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
from typing import Iterable, List, Optional, Set, Tuple

from . import redact as R

PLACEHOLDER = R._placeholder(R.HASH_KIND, "")
MIN_IDLE_S = 7200


@dataclass
class FileResult:
    path: str
    status: str  # clean | would-scrub | scrubbed | partial | unsafe | skipped: <why>
    lines: int = 0  # lines changed (or that would change)
    spans: int = 0  # spans replaced (or that would be)
    unsafe: int = 0  # lines left alone: the change would break their JSON
    late: int = 0  # bytes appended during the rename, kept (scrubbed)

    @property
    def has_spans(self) -> bool:
        return bool(self.lines or self.unsafe)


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


def scrub_text(text: str, hp) -> Tuple[str, int, int, int]:
    """(new text, lines changed, spans replaced, unsafe lines)."""
    new, changed, spans, unsafe = [], 0, 0, 0
    for line in text.splitlines(keepends=True):
        nl, n, bad = scrub_line(line, hp)
        new.append(nl)
        changed += n > 0
        spans += n
        unsafe += bad
    return "".join(new), changed, spans, unsafe


def _sig(st: os.stat_result) -> Tuple[int, int, int, int]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _no_link_on_path(path: Path) -> bool:
    """No component of the absolute path is a symbolic link."""
    p = Path(os.path.abspath(path))
    for part in [p, *p.parents]:
        try:
            if stat.S_ISLNK(os.lstat(part).st_mode):
                return False
        except OSError:
            return False
    return True


def open_elsewhere(dev: int, ino: int, own_fds: Set[int] = frozenset()) -> bool:
    """Whether a process other than this one holds (dev, ino) open, as far as /proc shows this user's processes."""
    me = str(os.getpid())
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return True  # cannot look: assume a writer
    for pid in pids:
        fd_dir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue  # gone, or another user's (whose writers cannot write this user's 0600-style files anyway)
        for fd in fds:
            if pid == me and int(fd) in own_fds:
                continue
            try:
                st = os.stat(f"{fd_dir}/{fd}")
            except OSError:
                continue
            if (st.st_dev, st.st_ino) == (dev, ino) and pid != me:
                return True
    return False


def _read_fd(fd: int, start: int, end: int) -> bytes:
    chunks, pos = [], start
    while pos < end:
        b = os.pread(fd, min(1 << 20, end - pos), pos)
        if not b:
            break
        chunks.append(b)
        pos += len(b)
    return b"".join(chunks)


def scrub_file(
    path: Path, hp, apply: bool, min_idle_s: float, now: Optional[float] = None
) -> FileResult:
    p = str(path)
    try:
        return _scrub_file(path, hp, apply, min_idle_s, now)
    except (OSError, ValueError) as exc:  # any filesystem surprise: report it, touch nothing more
        return FileResult(p, f"skipped: {type(exc).__name__}")


def _scrub_file(path: Path, hp, apply: bool, min_idle_s: float, now: Optional[float]) -> FileResult:
    p = str(path)
    if not _no_link_on_path(path):
        return FileResult(p, "skipped: a symbolic link on the path")
    parent, name = os.path.dirname(os.path.abspath(path)), os.path.basename(path)
    dfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode):
            return FileResult(p, "skipped: not a regular file")
        if st.st_uid != os.getuid():
            return FileResult(p, "skipped: not this user's file")
        now = time.time() if now is None else now
        if now - st.st_mtime < min_idle_s:
            return FileResult(p, "skipped: modified recently")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        try:
            fst = os.fstat(fd)
            if _sig(fst) != _sig(st):
                return FileResult(p, "skipped: changed while opened")
            if hasattr(os, "listxattr") and os.listxattr(fd):
                return FileResult(p, "skipped: has extended attributes")
            raw = _read_fd(fd, 0, fst.st_size)
            text = raw.decode("utf-8")
            new, changed, spans, unsafe = scrub_text(text, hp)
            res = FileResult(p, "clean", changed, spans, unsafe)
            if not changed:
                res.status = "unsafe" if unsafe else "clean"
                return res
            if not apply:
                res.status = "would-scrub"
                return res
            if open_elsewhere(fst.st_dev, fst.st_ino, {fd, dfd}):
                res.status = "skipped: open in another process"
                return res
            try:
                res.late = _replace(dfd, name, fd, fst, new, hp)
            except ValueError as exc:  # refused before the rename: the original is untouched
                res.status = f"skipped: {exc}"
                return res
            res.status = "partial" if unsafe else "scrubbed"
            return res
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def _replace(dfd: int, name: str, fd: int, fst: os.stat_result, new: str, hp) -> int:
    """Write ``new`` beside ``name`` and rename it over; return the bytes appended to the original during the swap
    (kept, scrubbed). Raises ValueError (nothing replaced) when the original moved or another process opened it."""
    tmp = f".{name}.scrub-{os.getpid()}"
    tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    replaced = False
    try:
        os.fchmod(tfd, stat.S_IMODE(fst.st_mode))
        data = new.encode("utf-8")
        view = memoryview(data)
        while view:
            view = view[os.write(tfd, view) :]
        os.utime(tfd, ns=(fst.st_atime_ns, fst.st_mtime_ns))
        os.fsync(tfd)
        now_st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if _sig(now_st) != _sig(fst) or _sig(os.fstat(fd)) != _sig(fst):
            raise ValueError("changed while read")
        if open_elsewhere(fst.st_dev, fst.st_ino, {fd, dfd, tfd}):
            raise ValueError("opened by another process while read")
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        replaced = True
        os.fsync(dfd)
        # A write that landed on the original between the last check and the rename is still in it: keep it.
        grown = os.fstat(fd).st_size
        if grown <= fst.st_size:
            return 0
        tail = _read_fd(fd, fst.st_size, grown).decode("utf-8", errors="surrogateescape")
        tail_new = scrub_text(tail, hp)[0].encode("utf-8", errors="surrogateescape")
        afd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, dir_fd=dfd)
        try:
            if os.fstat(afd).st_ino != os.fstat(tfd).st_ino:
                raise ValueError(
                    "scrubbed, but the file was replaced again before a late append could be kept"
                )
            os.write(afd, tail_new)
            os.fsync(afd)
        finally:
            os.close(afd)
        return grown - fst.st_size
    finally:
        os.close(tfd)
        if not replaced:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except FileNotFoundError:
                pass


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


def shown(path: str, hp) -> str:
    """A path as printed: any vault value in it replaced, then escaped (no newline or control character survives).
    Stricter than the scrub itself: every run of letters, digits and "_" between other characters is checked too, so
    a value glued into a name by "-" or "." is still not printed."""
    import re

    split = re.sub(r"[^A-Za-z0-9_]", " ", path)  # same length: spans map straight back
    spans = sorted(set(hp.spans(path)) | set(hp.spans(split)))
    out, pos = [], 0
    for s, e in spans:
        if s < pos:
            s = pos
        if s >= e:
            continue
        out.append(path[pos:s])
        out.append(PLACEHOLDER)
        pos = e
    out.append(path[pos:])
    return ascii("".join(out))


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
        "--list", action="store_true", help="one line per file with vault spans (replaced or not)"
    )
    args = ap.parse_args(argv)
    try:
        hp = hash_pass()
    except R.SecretPatternsUnavailable as exc:
        print(
            f"vault_scrub: the vault hash list is not usable ({type(exc).__name__}); nothing done",
            file=sys.stderr,
        )
        return 4
    totals = run(args.paths, args.apply, args.min_idle, hp)
    hit = [f for f in totals.files if f.has_spans]
    if args.list:
        for f in hit:
            print(f"{f.status}\t{f.lines}\t{f.spans}\t{f.unsafe}\t{shown(f.path, hp)}")
    skipped = [f for f in totals.files if f.status.startswith("skipped")]
    print(
        f"vault_scrub ({'apply' if args.apply else 'dry run'}): {len(totals.files)} files; "
        f"{len(hit)} with vault spans ({sum(f.lines for f in hit)} lines, {sum(f.spans for f in hit)} spans); "
        f"{totals.count('scrubbed')} scrubbed, {totals.count('partial')} partial, {totals.count('unsafe')} unsafe; "
        f"{len(skipped)} skipped; {sum(f.unsafe for f in totals.files)} lines left alone (JSON would break); "
        f"{sum(f.late for f in totals.files)} bytes appended during a swap kept"
    )
    for why in sorted({f.status for f in skipped}):
        print(f"  {why}: {sum(1 for f in skipped if f.status == why)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
