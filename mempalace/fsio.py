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
  after the check above still cannot redirect the write.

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


def read_regular_bytes(path: PathLike) -> bytes:
    """Read the regular file at ``path``, refusing anything else.

    Fork addition. The open does not follow a link (``O_NOFOLLOW``) and does
    not wait for a FIFO's writer (``O_NONBLOCK``), and the type is checked on
    the descriptor, so a name swapped after an ``lstat`` check is refused
    here too rather than read through.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(str(path), flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, f"{path} is not a regular file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd != -1:
            os.close(fd)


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
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        else:  # Windows before 3.13
            os.chmod(path, mode)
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
