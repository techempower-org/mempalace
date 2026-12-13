"""Blank vault values out of old session transcripts, keeping every other byte (Flow 49bccf86, Sen 2026-12-13).

The palace redacts a vault value on the way in (``mempalace.redact``'s vault-hash pass) and the daily palace-secrets
check redacts what older drawers still hold. The source transcripts (``~/.claude/projects/**/*.jsonl``) keep the raw
values and sync to every host. This tool replaces exactly the spans the writer's own vault-hash pass finds with the
writer's own placeholder, ``[redacted vault listed]``, and changes nothing else:

- each line is judged on its own; a line whose replacement would stop it parsing as JSON (when it parsed before) is
  left as it was and counted, and the file reported ``partial`` (some spans left) or ``unsafe`` (none replaced);
- the placeholder holds no quote, backslash or control character, so a value inside a JSON string stays a string.

Which transcripts (Sen 15:39, option B): old ones only, by these rules:

1. last modified more than ``--min-idle`` seconds ago (7 days by default);
2. no running process on any syncing host names the session: a session id (any UUID in the path) found in a
   process's argv or working directory on this host or on a ``--hosts`` host (read over ssh) skips the file; a host
   that cannot be read stops ``--apply`` altogether;
3. a regular file owned by this uid, reached through no symbolic link: the path is walked one directory at a time
   from ``/`` with no-follow opens (``..`` and ``.`` refused), and every later step uses that directory descriptor.

How a file is replaced: its text is read through a no-follow descriptor and the read is checked (the bytes read equal
the size, and the file's inode, size and mtime have not moved); the scrubbed text goes to a temp file created
exclusively in the same directory, its mode set with ``fchmod``, synced; then the original is stat'ed again and the
temp file renamed over it only if the original's inode, size and mtime are unchanged; the directory is synced. The
new file keeps a fresh mtime (Sen 15:39, rule 4), so Syncthing sends it as the newer copy rather than making a conflict
copy; run on one host (familiar) only.

**Residual race, accepted (Sen 15:39, rule 5):** nothing on this host or another can be made to wait. A session
resumed in the moment between the last stat and the rename, appending to the original, loses that append (it lands
on the replaced inode). The rules above (7 days idle, no process naming the session) make that window a session
resumed within microseconds of a check that found it idle for a week and named by no process.

Output: counts; ``--list`` adds one line per file with vault spans, naming it by a short hash of its path (``--show-
paths`` prints the escaped path instead, with any vault value the matcher finds in it replaced: a value the matcher
does not find would be printed). Arguments are never echoed. Dry run by default: ``--apply`` writes.

Usage: ``python -m mempalace.vault_scrub [--apply] [--min-idle S] [--hosts h1,h2] [--list] [--show-paths] PATH...``
(a directory is walked for ``*.jsonl``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Set, Tuple

from . import redact as R

PLACEHOLDER = R._placeholder(R.HASH_KIND, "")
MIN_IDLE_S = 7 * 86400
# The other hosts of the claude-config Syncthing folder (familiar runs the scrub).
SYNC_HOSTS = ("katana", "serialhub", "gpu0", "gpu1")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Every process's working directory and argv, NUL-free, one process per line (read by this host and over ssh).
_PROC_SCAN = 'for p in /proc/[0-9]*; do readlink "$p/cwd" 2>/dev/null; tr "\\0" " " < "$p/cmdline" 2>/dev/null; echo; done'


class LiveCheckFailed(Exception):
    """A host's processes could not be read: --apply does nothing."""


@dataclass
class FileResult:
    path: str
    status: str  # clean | would-scrub | would-scrub (partial) | scrubbed | partial | unsafe | skipped: <why>
    lines: int = 0  # lines changed (or that would change)
    spans: int = 0  # spans replaced (or that would be)
    unsafe: int = 0  # lines left alone: the change would break their JSON
    error: str = ""  # an error after the rename: the file WAS replaced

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


# ---- which sessions are live ----


def _ids_in(text: str) -> Set[str]:
    return set(_UUID.findall(text))


def live_session_ids(hosts: Iterable[str], runner=None) -> Set[str]:
    """Every session id (UUID) in a running process's argv or cwd, on this host and on each of ``hosts`` (ssh).
    Raises LiveCheckFailed when a host cannot be read."""
    runner = runner or _run_scan
    ids = _ids_in(runner(None))
    for h in hosts:
        ids |= _ids_in(runner(h))
    return ids


def _run_scan(host: Optional[str]) -> str:
    cmd = (
        ["sh", "-c", _PROC_SCAN]
        if host is None
        else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, _PROC_SCAN]
    )
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LiveCheckFailed(f"{host or 'this host'}: {type(exc).__name__}") from None
    if out.returncode != 0 or not out.stdout:
        raise LiveCheckFailed(f"{host or 'this host'}: exit {out.returncode}")
    return out.stdout


def session_ids_of(path: Path) -> Set[str]:
    return _ids_in(str(path))


# ---- the walk and the replacement ----


def _open_parent(path: Path) -> Tuple[int, str]:
    """(descriptor on the file's directory, file name), walking from / one component at a time with no-follow opens.
    Raises ValueError for a component that is empty, . or .., or a link on the way."""
    raw = str(path)
    if not os.path.isabs(raw):
        raw = os.path.join(os.getcwd(), raw)  # never abspath: it would collapse ".." lexically
    parts = raw.split("/")[1:]
    if not parts or any(c in ("", ".", "..") for c in parts):
        raise ValueError("a path component is empty, . or ..")
    dfd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for c in parts[:-1]:
            nfd = os.open(c, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
    except OSError:
        os.close(dfd)
        raise ValueError("a symbolic link on the path") from None
    return dfd, parts[-1]


def _sig(st: os.stat_result) -> Tuple[int, int, int, int]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _read_all(fd: int, size: int) -> bytes:
    chunks, pos = [], 0
    while pos < size:
        b = os.pread(fd, min(1 << 20, size - pos), pos)
        if not b:
            break
        chunks.append(b)
        pos += len(b)
    return b"".join(chunks)


def scrub_file(
    path: Path,
    hp,
    apply: bool,
    min_idle_s: float,
    live_ids: Set[str] = frozenset(),
    now: Optional[float] = None,
) -> FileResult:
    p = str(path)
    if session_ids_of(path) & live_ids:
        return FileResult(p, "skipped: its session is named by a running process")
    try:
        dfd, name = _open_parent(path)
    except ValueError as exc:
        return FileResult(p, f"skipped: {exc}")
    except OSError as exc:
        return FileResult(p, f"skipped: {type(exc).__name__}")
    try:
        return _scrub_in(dfd, name, p, hp, apply, min_idle_s, now)
    except (OSError, ValueError) as exc:
        return FileResult(p, f"skipped: {type(exc).__name__}")
    finally:
        os.close(dfd)


def _scrub_in(
    dfd: int, name: str, p: str, hp, apply: bool, min_idle_s: float, now: Optional[float]
) -> FileResult:
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except OSError as exc:
        return FileResult(p, f"skipped: {type(exc).__name__}")
    if stat.S_ISLNK(st.st_mode):
        return FileResult(p, "skipped: a symbolic link on the path")
    if not stat.S_ISREG(st.st_mode):
        return FileResult(p, "skipped: not a regular file")
    if st.st_uid != os.getuid():
        return FileResult(p, "skipped: not this user's file")
    now = time.time() if now is None else now
    if now - st.st_mtime < min_idle_s:
        return FileResult(p, "skipped: modified recently")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    try:
        if _sig(os.fstat(fd)) != _sig(st):
            return FileResult(p, "skipped: changed while read")
        raw = _read_all(fd, st.st_size)
        # every result, clean ones too, stands on a whole, unchanged read
        if len(raw) != st.st_size or _sig(os.fstat(fd)) != _sig(st):
            return FileResult(p, "skipped: changed while read")
        new, changed, spans, unsafe = scrub_text(raw.decode("utf-8"), hp)
        res = FileResult(p, "clean", changed, spans, unsafe)
        if not changed:
            res.status = "unsafe" if unsafe else "clean"
            return res
        if not apply:
            res.status = "would-scrub (partial)" if unsafe else "would-scrub"
            return res
        return _replace(dfd, name, st, new.encode("utf-8"), res)
    finally:
        os.close(fd)


def _replace(dfd: int, name: str, st: os.stat_result, data: bytes, res: FileResult) -> FileResult:
    tmp = f".{name}.scrub-{os.getpid()}"
    tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    committed = False
    try:
        os.fchmod(tfd, stat.S_IMODE(st.st_mode))
        view = memoryview(data)
        while view:
            view = view[os.write(tfd, view) :]
        os.fsync(tfd)
        # the last look before the rename (Sen 15:39, rule 3): anything moved, the file is left as it is
        if _sig(os.stat(name, dir_fd=dfd, follow_symlinks=False)) != _sig(st):
            res.status = "skipped: changed while read"
            return res
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        committed = True
        res.status = "partial" if res.unsafe else "scrubbed"
        os.fsync(dfd)
        return res
    except OSError as exc:
        if not committed:
            raise
        res.error = type(exc).__name__  # replaced, but not known to be durable
        return res
    finally:
        os.close(tfd)
        if not committed:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except FileNotFoundError:
                pass


# ---- the run and the report ----


def iter_paths(paths: Iterable[str]) -> Iterable[Path]:
    for raw in paths:
        p = Path(raw)
        if p.is_dir() and not p.is_symlink():
            yield from sorted(q for q in p.rglob("*.jsonl"))
        else:
            yield p


def run(
    paths: Iterable[str],
    apply: bool = False,
    min_idle_s: float = MIN_IDLE_S,
    hp=None,
    live_ids: Set[str] = frozenset(),
) -> Totals:
    hp = hp if hp is not None else hash_pass()
    totals = Totals()
    for path in iter_paths(paths):
        totals.files.append(scrub_file(path, hp, apply, min_idle_s, live_ids))
    return totals


def path_tag(path: str) -> str:
    return "path#" + hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def shown(path: str, hp) -> str:
    """--show-paths: the escaped path with any vault value the matcher finds in it replaced (every run of letters,
    digits and "_" is checked too). A value the matcher does not find would be printed: hence --show-paths is
    opt-in."""
    split = re.sub(r"[^A-Za-z0-9_]", " ", path)  # same length: spans map straight back
    spans = sorted(set(hp.spans(path)) | set(hp.spans(split)))
    out, pos = [], 0
    for s, e in spans:
        s = max(s, pos)
        if s >= e:
            continue
        out.append(path[pos:s])
        out.append(PLACEHOLDER)
        pos = e
    out.append(path[pos:])
    return ascii("".join(out))


class _QuietParser(argparse.ArgumentParser):
    """An argument error is reported without echoing the arguments (one might hold a value)."""

    def error(self, message):
        self.exit(2, f"{self.prog}: bad arguments (see --help)\n")


def main(argv: Optional[List[str]] = None) -> int:
    ap = _QuietParser(prog="python -m mempalace.vault_scrub", description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument(
        "--apply", action="store_true", help="write (default: a dry run that only counts)"
    )
    ap.add_argument(
        "--min-idle", type=float, default=MIN_IDLE_S, help="skip files modified more recently (s)"
    )
    ap.add_argument(
        "--hosts",
        default=",".join(SYNC_HOSTS),
        help="other hosts whose processes are checked (ssh)",
    )
    ap.add_argument(
        "--list", action="store_true", help="one line per file with vault spans (replaced or not)"
    )
    ap.add_argument(
        "--show-paths", action="store_true", help="name files by escaped path, not by a path hash"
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
    live: Set[str] = set()
    if args.apply:
        hosts = [h for h in args.hosts.split(",") if h]
        try:
            live = live_session_ids(hosts)
        except LiveCheckFailed as exc:
            print(
                f"vault_scrub: cannot read running processes ({exc}); nothing done", file=sys.stderr
            )
            return 5
    totals = run(args.paths, args.apply, args.min_idle, hp, live)
    hit = [f for f in totals.files if f.has_spans]
    if args.list:
        for f in hit:
            label = shown(f.path, hp) if args.show_paths else path_tag(f.path)
            err = f"\terror after the rename: {f.error}" if f.error else ""
            print(f"{f.status}\t{f.lines}\t{f.spans}\t{f.unsafe}\t{label}{err}")
    skipped = [f for f in totals.files if f.status.startswith("skipped")]
    print(
        f"vault_scrub ({'apply' if args.apply else 'dry run'}): {len(totals.files)} files; "
        f"{len(hit)} with vault spans ({sum(f.lines for f in hit)} lines, {sum(f.spans for f in hit)} spans); "
        f"{totals.count('scrubbed')} scrubbed, {totals.count('partial')} partial, {totals.count('unsafe')} unsafe; "
        f"{len(skipped)} skipped; {sum(f.unsafe for f in totals.files)} lines left alone (JSON would break); "
        f"{sum(1 for f in totals.files if f.error)} replaced with an error after the rename"
    )
    for why in sorted({f.status for f in skipped}):
        print(f"  {why}: {sum(1 for f in skipped if f.status == why)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
