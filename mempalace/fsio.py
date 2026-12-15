"""File publishing that never writes through a link it was not asked to follow.

A subset of upstream's ``mempalace/fsio.py``, with its names and signatures
(951b14bf and 1dc2ce4a), so a later port of the whole module replaces this
one rather than renaming its callers. The fork has no fsio otherwise
(docs/UPSTREAM-SYNC-2026-12-14.md). What is here is what ``mempalace init``
needs to write into a project directory the user may not control:

- ``is_regular_or_absent`` decides by ``lstat``, so a symbolic link (dangling
  or not), a FIFO, a device or a directory is seen as what it is;
- ``atomic_write_text`` / ``atomic_write_json`` publish through a new
  temporary file renamed over the target. With ``follow_symlinks`` false a
  link at the target is replaced, never written through, so a link planted
  after the check above still cannot redirect the write;
- ``open_regular`` (and ``read_regular_bytes`` / ``read_regular_text`` on
  it) is a fork addition: every open of a project file on the init path.

Threat model: content planted in the project before ``init`` runs (a link,
a FIFO or a device under one of the names init opens), and the leaf name
only. The project directory and its parents are the ones the user named,
and a process racing ``init`` inside a directory it can write (swapping the
temporary name between its creation and the rename, or a parent directory)
is out of scope: such a process already writes as someone the directory
trusts. The checks after the ``lstat`` guard (``O_NOFOLLOW``, the descriptor
checks) narrow such races but do not close them: without ``O_NOFOLLOW`` a
late dangling link can still have its target created, and a late device can
be opened, before the descriptor is refused.

Left out against upstream: the in-place fallback for a directory that
refuses a new name (a publish here raises instead, leaving the old file as
it was) and the Windows rename retries.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path
from typing import Any, Callable, Optional, Union

PathLike = Union[str, "os.PathLike[str]"]

TEMP_NAME_ATTEMPTS = 100

# Module constants so a test can run the platform-without-O_NOFOLLOW path.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


def is_regular_or_absent(path: PathLike) -> bool:
    """Whether ``path`` is a regular file or nothing at all.

    Tells a writer that opening ``path`` creates or replaces a file of its
    own: a symbolic link (dangling or not), a directory, a FIFO or a device
    there is not. ``exists()`` and ``is_file()`` follow links, so they cannot
    make that distinction; this uses ``lstat``.
    """
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def _refuse_non_regular_leaf(name: str) -> None:
    """Raise unless ``name`` is a regular file or absent, before any open.

    Without ``O_NOFOLLOW`` an ``O_CREAT`` open follows a dangling link and
    creates its target outside the project before any check on the
    descriptor can run. (A separate function so a test can stand in for a
    link swapped in just after this check.)
    """
    try:
        before = os.lstat(name)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(before.st_mode):
        raise OSError(errno.EINVAL, f"{name} is not a regular file")


def open_regular(path: PathLike, flags: int = os.O_RDONLY, mode: int = 0o666) -> int:
    """Open ``path`` and return the descriptor only if it is a regular file there.

    Fork addition. The open does not follow a link (``O_NOFOLLOW``) and does
    not wait for a FIFO's other end (``O_NONBLOCK``). Then the descriptor
    must be a regular file and the very inode ``lstat`` finds at the name:
    that refuses a FIFO or device (even one whose other end is already
    open), a link on a platform without ``O_NOFOLLOW`` (the open followed
    it, but the name is a link), and a name swapped between the open and
    the check. Anything refused is closed and raised as ``OSError``.
    """
    name = str(path)
    _refuse_non_regular_leaf(name)
    # ``O_NOFOLLOW`` and the checks below cover a name swapped after that.
    fd = os.open(name, flags | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY, mode)
    try:
        opened = os.fstat(fd)
        try:
            at_name = os.lstat(name)
        except OSError:
            at_name = None
        if (
            not stat.S_ISREG(opened.st_mode)
            or at_name is None
            or not stat.S_ISREG(at_name.st_mode)
            or (at_name.st_dev, at_name.st_ino) != (opened.st_dev, opened.st_ino)
        ):
            raise OSError(errno.EINVAL, f"{name} is not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_regular_bytes(path: PathLike, *, max_bytes: Optional[int] = None) -> bytes:
    """Read the regular file at ``path`` (all of it, or ``max_bytes``)."""
    fd = open_regular(path)
    with os.fdopen(fd, "rb") as handle:
        return handle.read() if max_bytes is None else handle.read(max_bytes)


def read_regular_text(path: PathLike, *, max_chars: Optional[int] = None) -> str:
    """Read the regular file at ``path`` as UTF-8, undecodable bytes replaced.

    Universal newlines, as ``Path.read_text`` and ``open(path)`` give; never
    the locale's codec.
    """
    fd = open_regular(path)
    with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read() if max_chars is None else handle.read(max_chars)


def unlink_quietly(path: PathLike) -> None:
    try:
        os.unlink(str(path))
    except OSError:
        pass


def fsync_directory(directory: PathLike) -> None:
    """Make a rename in ``directory`` durable, where the platform allows it."""
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_target(path: PathLike) -> Path:
    """The file a write should replace, following a symlink to it."""
    path = Path(path)
    try:
        is_link = stat.S_ISLNK(os.lstat(str(path)).st_mode)
    except FileNotFoundError:
        return path
    if is_link:
        return Path(os.path.realpath(str(path)))
    return path


def _existing_mode(path: Path) -> Optional[int]:
    """The permission bits of the regular file at ``path``, or None.

    ``lstat`` so a link at ``path`` reports nothing: a publish that does not
    follow links replaces it, and one that does has already resolved it.
    """
    try:
        st = os.lstat(str(path))
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return stat.S_IMODE(st.st_mode)


def open_new_temp_file(directory: PathLike, prefix: str, suffix: str = "", *, mode: int = 0o600):
    """Create one new file under ``directory`` and return ``(fd, path)``.

    ``O_EXCL`` under a random name, and ``O_NOFOLLOW``: a file or link
    someone else left in the directory is never reused or written through.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    directory = str(directory)
    for _ in range(TEMP_NAME_ATTEMPTS):
        candidate = os.path.join(directory, f"{prefix}{os.urandom(6).hex()}{suffix}")
        try:
            return os.open(candidate, flags, mode), candidate
        except FileExistsError:
            continue
    raise FileExistsError(
        errno.EEXIST,
        f"no usable temporary file name found in {directory} after {TEMP_NAME_ATTEMPTS} attempts",
    )


def _fchmod_quiet(fd: int, path: str, mode: int) -> None:
    # Only on the descriptor: a chmod by name could follow whatever is at the
    # temporary name by now. Without ``fchmod`` (Windows before 3.13, where
    # a mode is only the read-only bit) the umask default stands.
    if not hasattr(os, "fchmod"):
        return
    try:
        os.fchmod(fd, mode)
    except (OSError, NotImplementedError):
        pass


def atomic_publish(
    path: PathLike,
    write_body: Callable[[Any], None],
    *,
    private: bool = True,
    follow_symlinks: bool = True,
) -> None:
    """Replace ``path`` with what ``write_body`` writes, or leave it untouched.

    ``write_body`` gets a UTF-8 text handle. The file is 0600 unless
    ``private`` is false, which keeps the mode of the regular file being
    replaced, as ``open(path, "w")`` would, and leaves a new file's mode to
    the umask. With ``follow_symlinks`` false a link at ``path`` is replaced
    rather than written through. Any failure propagates without truncating
    ``path``; a run killed before the rename leaves its temporary file.
    """
    path = write_target(path) if follow_symlinks else Path(path)
    # A replacement is a new inode: without this, a 0600 file the user had
    # locked down would come back at the umask default after every save.
    keep = 0o600 if private else _existing_mode(path)
    fd, tmp = open_new_temp_file(
        path.parent, prefix=f".{path.name}.", suffix=".tmp", mode=0o666 if keep is None else keep
    )
    handle = None
    try:
        if keep is not None:
            # Set before the write, and on the descriptor rather than the
            # name: ``os.open`` applied the umask to the creation mode, and
            # this is where the file keeps its predecessor's bits.
            _fchmod_quiet(fd, tmp, keep)
        handle = os.fdopen(fd, "w", encoding="utf-8")
        with handle:
            write_body(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        if handle is None:
            os.close(fd)
        unlink_quietly(tmp)
        raise
    fsync_directory(path.parent)


def atomic_write_json(
    path: PathLike, payload: Any, *, private: bool = True, follow_symlinks: bool = True
) -> None:
    """Serialize ``payload`` (indented, UTF-8, non-ASCII kept) into ``path``."""
    atomic_publish(
        path,
        lambda handle: json.dump(payload, handle, indent=2, ensure_ascii=False),
        private=private,
        follow_symlinks=follow_symlinks,
    )


def atomic_write_text(
    path: PathLike, text: str, *, private: bool = True, follow_symlinks: bool = True
) -> None:
    """Replace ``path`` with ``text``. Same rules as ``atomic_write_json``."""
    atomic_publish(
        path, lambda handle: handle.write(text), private=private, follow_symlinks=follow_symlinks
    )
