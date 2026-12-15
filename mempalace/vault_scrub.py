"""Blank vault values out of old session transcripts, keeping every other byte (Flow 49bccf86, Sen 2026-12-13).

The palace redacts a vault value on the way in (``mempalace.redact``'s vault-hash pass) and the daily palace-secrets
check redacts what older drawers still hold. The source transcripts (``~/.claude/projects/**/*.jsonl``) keep the raw
values and sync to every host. This tool replaces exactly the spans the writer's own vault-hash pass finds with the
writer's own placeholder, ``[redacted vault listed]``, and changes nothing else:

- each JSONL record (split at LF only: U+2028 and other Unicode separators are legal inside JSON strings) is judged
  on its own; a record whose replacement would stop it parsing as JSON (when it parsed before) is left as it was and
  counted, and the file reported ``partial`` (some spans left) or ``unsafe`` (none replaced);
- the placeholder holds no quote, backslash or control character, so a value inside a JSON string stays a string.

Which transcripts (Sen 15:39, option B): old ones only, by these rules:

1. last modified more than ``--min-idle`` seconds ago (7 days by default);
2. no running process on any syncing host names the session: a session id (any UUID in the path) found in a
   process's argv or working directory, on this host or on a ``--hosts`` host (read over ssh), skips the file. The
   read fails closed: a host where any process's argv could not be read, or no process at all, stops ``--apply``
   (a working directory the kernel hides, as it does for processes that changed privilege, is counted, not failed).
   It runs once before the run and again right before each file is replaced;
3. a regular file owned by this uid inside a private directory: the path is walked from ``/`` one directory at a
   time with no-follow opens (``..``, ``.`` and empty components refused), and some directory on the way must be
   owned by this uid with no group or other access (``~/.claude/projects`` is 0700), so no other user can reach the
   file or the temp file beside it; every later step uses that directory descriptor.

How a file is replaced: it is read through a no-follow descriptor, and the result stands only if the bytes read
equal the size and both the descriptor and the path still show the same inode, size and mtime (for every outcome,
``clean`` included). The scrubbed text goes to a temp file created exclusively in the same directory, its mode set
with ``fchmod``, synced. Right before the rename: the live sessions are read again, the original path must still show
the same inode, size and mtime, and the temp name must still be the file just written; then the rename, and a sync of
the directory. The new file keeps a fresh mtime (Sen 15:39, rule 4), so Syncthing sends it as the newer copy rather
than making a conflict copy; run on one host (familiar) only. An error after the rename (a sync or a close) is
reported with the file as replaced, never as a skip. A temp left by a refused swap is emptied and removed, best
effort: if both fail (or the process dies first) it stays in the private directory and can hold unsafe records it
copied, vault values included.

**Residual race, accepted (Sen 15:39, rule 5):** nothing can be made to wait. A session resumed after the last live
check of a file (a check that found it idle for a week and named by no process) and writing to it before or after
the rename loses that write: before the rename it changes the original (the re-stat catches a change up to the last
stat, not after it); after the rename a descriptor it opened on the original writes to an unlinked inode. Claude Code
appends by opening, writing and closing, so the exposure is a resume and a write inside the seconds between that
file's live check and its rename.

Output: counts; ``--list`` adds one line per file with vault spans, naming it by a short hash of its path (``--show-
paths`` prints the escaped path instead, with any vault value the matcher finds in it replaced: a value the matcher
does not find would be printed). Arguments are never echoed (a host is named by its position). Dry run by default:
``--apply`` writes.

Usage: ``python -m mempalace.vault_scrub [--apply] [--min-idle S] [--hosts h1,h2] [--list] [--show-paths] PATH...``
(a directory is walked for ``*.jsonl``).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Set, Tuple

from . import jsonl_checkpoint as _ckpt
from . import redact as R
from ._proc import safe_child_env

PLACEHOLDER = R._placeholder(R.HASH_KIND, "")
MIN_IDLE_S = 7 * 86400
# The other hosts of the claude-config Syncthing folder (familiar runs the scrub).
SYNC_HOSTS = ("katana", "serialhub", "gpu0", "gpu1")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)

# The process scanner, run by python3 on this host and on each other host (ssh, source on stdin). Every process's
# argv, and the working directory of this user's: the session ids in them, how many processes were read, how many
# argv could not be read (fails the check), and how many of this user's working directories could not be (counted,
# not failed: on familiar 2026-12-13 those were only processes that changed privilege, such as ping, sshd-session,
# ssh-agent, whose /proc/<pid>/cwd the kernel hides from their own user; a Claude Code process is an ordinary one).
# A process that vanished is not counted.
SCAN_SOURCE = r"""
import sys
# `python -` puts the cwd first on sys.path, and the check may run from any
# directory: drop it before anything else is imported (upstream 951b14bf).
if sys.path and sys.path[0] == '': del sys.path[0]
import json, os, re
U = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
ids, read, denied, cwd_hidden, uid = set(), 0, 0, 0, os.getuid()
try:
    pids = [p for p in os.listdir("/proc") if p.isdigit()]
except OSError:
    pids, denied = [], 1
for p in pids:
    try:
        owner = os.stat("/proc/" + p).st_uid
        with open("/proc/" + p + "/cmdline", "rb") as f:
            text = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except (FileNotFoundError, ProcessLookupError):
        continue
    except OSError:
        denied += 1
        continue
    if owner == uid:
        try:
            text += " " + os.readlink("/proc/" + p + "/cwd")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            cwd_hidden += 1
    read += 1
    ids.update(i.lower() for i in U.findall(text))
print(json.dumps({"ids": sorted(ids), "read": read, "denied": denied, "cwd_hidden": cwd_hidden}))
"""


class LiveCheckFailed(Exception):
    """A host's processes could not all be read: --apply does nothing (the message never names the host)."""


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
    stopped: str = (
        ""  # why the run stopped early (a live check failed); files before it are as reported
    )

    def count(self, status: str) -> int:
        return sum(1 for f in self.files if f.status == status)


def hash_pass() -> "R._HashPass":
    """The writer's own vault-hash pass (both tiers: listed values, and context-only words after a credential cue)."""
    key, strong, contextual = R._load_hashes()
    return R._HashPass(key, strong, contextual)


def scrub_line(line: str, hp) -> Tuple[str, int, bool]:
    """(record with every vault span replaced, spans replaced, unsafe). An unsafe record is returned unchanged: it
    parsed as JSON before and would not after."""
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


def records(text: str) -> List[str]:
    """JSONL records, each with its LF: split at LF only (str.splitlines would split inside a JSON string at U+2028,
    U+0085, \\x1c ...)."""
    parts = text.split("\n")
    out = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def scrub_text(text: str, hp) -> Tuple[str, int, int, int]:
    """(new text, records changed, spans replaced, unsafe records)."""
    new, changed, spans, unsafe = [], 0, 0, 0
    for line in records(text):
        nl, n, bad = scrub_line(line, hp)
        new.append(nl)
        changed += n > 0
        spans += n
        unsafe += bad
    return "".join(new), changed, spans, unsafe


# ---- which sessions are live ----


def _run_scan(host: Optional[str]) -> str:
    # The scan is stdlib only, so it runs isolated (-I): neither the cwd nor
    # PYTHONPATH reaches sys.path, and no PYTHON* variable is read. The flag
    # rides on the command line, so it holds on the remote interpreter too,
    # which gets none of this process's environment over ssh.
    cmd = (
        [sys.executable, "-I", "-"]
        if host is None
        else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "python3", "-I", "-"]
    )
    out = subprocess.run(
        cmd,
        input=SCAN_SOURCE,
        capture_output=True,
        text=True,
        timeout=60,
        errors="replace",
        env=safe_child_env() if host is None else None,
    )
    if out.returncode != 0:
        raise OSError(f"exit {out.returncode}")
    return out.stdout


def live_session_ids(hosts: Iterable[str], runner: Optional[Callable] = None) -> Set[str]:
    """Every session id in a running process's argv or cwd, on this host and on each of ``hosts``. Raises
    LiveCheckFailed (naming a host by its position only) when a host cannot be read, any process on it could not be
    read, or it shows no process at all."""
    runner = runner or _run_scan
    targets = [None, *hosts]
    ids: Set[str] = set()
    for i, host in enumerate(targets, 1):
        where = f"host {i} of {len(targets)}"
        try:
            got = json.loads(runner(host))
            read, denied, hidden, found = got["read"], got["denied"], got["cwd_hidden"], got["ids"]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
            raise LiveCheckFailed(f"{where}: {type(exc).__name__}") from None
        # the whole report is checked: anything malformed is a failed check, never an empty set of sessions
        if not (
            all(type(n) is int and n >= 0 for n in (read, denied, hidden))
            and isinstance(found, list)
            and all(isinstance(i, str) and _UUID.fullmatch(i) for i in found)
        ):
            raise LiveCheckFailed(f"{where}: a malformed report")
        if denied or not read:
            raise LiveCheckFailed(f"{where}: {denied} process(es) unreadable, {read} read")
        ids.update(i.lower() for i in found)
    return ids


def session_ids_of(path: Path) -> Set[str]:
    """Every session id in the path as it will be opened: a relative path is joined to the working directory (never
    collapsed: ".." is refused later), so a file under a session directory is matched however it was named."""
    raw = str(path)
    if not os.path.isabs(raw):
        raw = os.path.join(os.getcwd(), raw)
    return {i.lower() for i in _UUID.findall(raw)}


# ---- the walk and the replacement ----


def _open_parent(path: Path) -> Tuple[int, str, bool]:
    """(descriptor on the file's directory, file name, private), walking from / one component at a time with no-follow
    opens; private: some directory on the way is this user's with no group or other access. Raises ValueError for a
    component that is empty, . or .., or a link on the way."""
    raw = str(path)
    if not os.path.isabs(raw):
        raw = os.path.join(os.getcwd(), raw)  # never abspath: it would collapse ".." lexically
    parts = raw.split("/")[1:]
    if not parts or any(c in ("", ".", "..") for c in parts):
        raise ValueError("a path component is empty, . or ..")
    uid, private = os.getuid(), False
    dfd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for c in parts[:-1]:
            nfd = os.open(c, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
            st = os.fstat(dfd)
            if st.st_uid == uid and not st.st_mode & 0o077:
                private = True
    except OSError:
        os.close(dfd)
        raise ValueError("a symbolic link on the path") from None
    return dfd, parts[-1], private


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


def _close(fd: int, errors: List[str]) -> None:
    try:
        os.close(fd)
    except OSError as exc:
        errors.append(f"close: {type(exc).__name__}")


_COMMITTED = ("scrubbed", "partial")


def _check_idle(min_idle_s) -> None:
    """A NaN or infinite threshold would make every comparison false and switch the idle rule off."""
    if not (isinstance(min_idle_s, (int, float)) and math.isfinite(min_idle_s) and min_idle_s >= 0):
        raise ValueError("min_idle_s must be a finite, non-negative number of seconds")


def _idle_arg(text: str) -> float:
    v = float(text)
    _check_idle(v)
    return v


def scrub_file(
    path: Path,
    hp,
    apply: bool,
    min_idle_s: float,
    live_ids: Set[str] = frozenset(),
    now: Optional[float] = None,
    live_check: Optional[Callable[[], Set[str]]] = None,
) -> FileResult:
    p = str(path)
    if apply and live_check is None:
        raise ValueError("apply needs live_check: the running-session check cannot be skipped")
    _check_idle(min_idle_s)
    if session_ids_of(path) & live_ids:
        return FileResult(p, "skipped: its session is named by a running process")
    try:
        dfd, name, private = _open_parent(path)
    except ValueError as exc:
        return FileResult(p, f"skipped: {exc}")
    except OSError as exc:
        return FileResult(p, f"skipped: {type(exc).__name__}")
    errors: List[str] = []
    res = FileResult(p, "skipped: not inside a private directory")
    try:
        if private:
            res = _scrub_in(dfd, name, path, hp, apply, min_idle_s, now, live_check, errors)
    except (OSError, ValueError) as exc:
        if res.status not in _COMMITTED:
            res = FileResult(p, f"skipped: {type(exc).__name__}")
        else:
            errors.append(type(exc).__name__)
    finally:
        _close(dfd, errors)
    if res.status in _COMMITTED and errors and not res.error:
        res.error = "; ".join(errors)
    return res


def _same_path(dfd: int, name: str, st: os.stat_result) -> bool:
    try:
        return _sig(os.stat(name, dir_fd=dfd, follow_symlinks=False)) == _sig(st)
    except OSError:
        return False


def _scrub_in(dfd, name, path, hp, apply, min_idle_s, now, live_check, errors) -> FileResult:
    p = str(path)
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
        # every outcome stands on a whole read of an unchanged file, at the descriptor and at the path
        if (
            len(raw) != st.st_size
            or _sig(os.fstat(fd)) != _sig(st)
            or not _same_path(dfd, name, st)
        ):
            return FileResult(p, "skipped: changed while read")
        new, changed, spans, unsafe = scrub_text(raw.decode("utf-8"), hp)
        res = FileResult(p, "clean", changed, spans, unsafe)
        if not changed:
            res.status = "unsafe" if unsafe else "clean"
            return res
        if not apply:
            res.status = "would-scrub (partial)" if unsafe else "would-scrub"
            return res
        return _replace(
            dfd, name, path, st, new.encode("utf-8"), res, live_check, errors, src_fd=fd
        )
    finally:
        _close(fd, errors)


def _replace(
    dfd,
    name,
    path,
    st,
    data: bytes,
    res: FileResult,
    live_check,
    errors,
    src_fd: Optional[int] = None,
) -> FileResult:
    tmp = f".{name}.scrub-{os.getpid()}"
    tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
    committed = False
    try:
        os.fchmod(tfd, stat.S_IMODE(st.st_mode))
        view = memoryview(data)
        while view:
            view = view[os.write(tfd, view) :]
        os.fsync(tfd)
        with contextlib.ExitStack() as held:
            # the miner's parse checkpoint is a copy of the old text, values included (row a6cabee8): it is removed
            # under the transcript's lock BEFORE the rename, and the lock is held through it, so no miner can publish
            # the old text afterwards and a crash after the rename leaves no copy. A lock held too long, a removal
            # that fails or a checkpoint directory that is not private leaves the file alone, reported and counted.
            try:
                held.enter_context(_ckpt.checkpoint_dropped(str(path), source_fd=src_fd))
            except OSError as exc:
                res.status = (
                    f"skipped: {exc}"
                    if isinstance(exc, _ckpt.CheckpointError)
                    else (f"skipped: mine checkpoint {type(exc).__name__}")
                )
                return res
            # right before the rename (Sen 15:39, rules 2 and 3): live sessions read again; the original unchanged;
            # the temp name still the file just written
            if session_ids_of(path) & live_check():
                res.status = "skipped: its session is named by a running process"
                return res
            if not _same_path(dfd, name, st):
                res.status = "skipped: changed while read"
                return res
            tst = os.stat(tmp, dir_fd=dfd, follow_symlinks=False)
            fst = os.fstat(tfd)
            if (tst.st_dev, tst.st_ino) != (fst.st_dev, fst.st_ino):
                res.status = "skipped: the temp file was replaced"
                return res
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            committed = True
            res.status = "partial" if res.unsafe else "scrubbed"
        try:
            os.fsync(dfd)
        except OSError as exc:
            errors.append(f"directory sync: {type(exc).__name__}")
        return res
    finally:
        if not committed:
            # best effort, never raising: an error here must not replace the one that brought us here (a failed
            # live check has to stop the run). The temp is emptied, then closed and removed. If emptying AND
            # removing both fail (or the process dies first), it stays in the private directory and can hold the
            # unsafe records it copied, vault values included: no stronger promise is made.
            try:
                os.ftruncate(tfd, 0)
            except OSError:
                pass
        _close(tfd, errors if committed else [])
        if not committed:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass


# ---- the run and the report ----


def iter_paths(paths: Iterable[str]) -> Iterable[Tuple[Path, Optional[str]]]:
    """(path, None) for each file to judge, or (argument, error class) when finding its files failed: the error is
    reported by class only, so a path holding a value never reaches a message."""
    for raw in paths:
        p = Path(raw)
        try:
            if p.is_dir() and not p.is_symlink():
                found = sorted(q for q in p.rglob("*.jsonl"))
            else:
                found = [p]
        except (OSError, ValueError) as exc:
            yield p, type(exc).__name__
            continue
        for q in found:
            yield q, None


def run(
    paths: Iterable[str],
    apply: bool = False,
    min_idle_s: float = MIN_IDLE_S,
    hp=None,
    live_check: Optional[Callable[[], Set[str]]] = None,
) -> Totals:
    """Judge (and with ``apply`` replace) every file. ``apply`` needs ``live_check`` (the running sessions on every
    syncing host, LiveCheckFailed when one cannot be read): it runs before the first file and again right before
    each rename, so no caller can write without the process checks."""
    if apply and live_check is None:
        raise ValueError("apply needs live_check: the running-session check cannot be skipped")
    _check_idle(min_idle_s)
    hp = hp if hp is not None else hash_pass()
    totals = Totals()
    try:
        live_ids = live_check() if apply else set()
        for path, err in iter_paths(paths):
            if err:
                totals.files.append(FileResult(str(path), f"skipped: {err}"))
                continue
            totals.files.append(
                scrub_file(path, hp, apply, min_idle_s, live_ids, live_check=live_check)
            )
    except (
        LiveCheckFailed
    ) as exc:  # the rule: a host that cannot be read stops --apply, there and then
        totals.stopped = f"cannot read running processes ({exc})"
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
        "--min-idle",
        type=_idle_arg,
        default=MIN_IDLE_S,
        help="skip files modified more recently (s)",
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
    hosts = [h for h in args.hosts.split(",") if h]

    def live_check() -> Set[str]:
        return live_session_ids(hosts)

    try:
        totals = run(args.paths, args.apply, args.min_idle, hp, live_check if args.apply else None)
    except Exception as exc:  # noqa: BLE001 -- never a traceback: it could carry a path
        print(
            f"vault_scrub: stopped ({type(exc).__name__}); see the files' state with a dry run",
            file=sys.stderr,
        )
        return 6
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
    if totals.stopped:
        done = sum(1 for f in totals.files if f.status in _COMMITTED)
        print(
            f"vault_scrub: stopped: {totals.stopped}; {done} file(s) replaced before it, "
            f"{'nothing done' if not done else 'the rest untouched'}",
            file=sys.stderr,
        )
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
