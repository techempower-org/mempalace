#!/usr/bin/env python3
"""The only reader of render-drift-pr.sh's token file, and the only thing that starts ``gh`` for it.

    render_drift_gh.py check                 the token file can be used
    render_drift_gh.py where PATH            a token may be kept at PATH (the file itself is not looked at)
    render_drift_gh.py private DIR           other accounts cannot write DIR or swap a part of its path
    render_drift_gh.py absent FILE...        the token is in none of these files
    render_drift_gh.py gh ARG...             become ``gh ARG...`` with the token in its environment

The token file is ``$RENDER_DRIFT_TOKEN_FILE``. It is a secret at rest, and the boundary is another account on the
host; a process of the same account can read it anyway. So it is used only when it is a regular file of ours with
mode 0600 and one name, in a directory of ours, below directories that only root or we can change. The path is opened
part by part from "/", never through a link, and each part is checked on the descriptor that the next step uses:
nothing can be swapped between the check and the read. What does not fit is refused, never repaired, and no message
holds the token or a path. Nothing here writes.

Standard library only; run it with ``python3 -I``.
"""

from __future__ import annotations

import os
import re
import stat
import sys

# a token is one line of this alphabet; compared as bytes, so a NUL or a second newline counts
TOKEN = re.compile(rb"([A-Za-z0-9_]{1,255})\n?")
# trees that are copied to other hosts, and directories everyone can write
SYNCED = (".claude", "Projects")
TEMPORARY = ("/tmp", "/var/tmp")
# what would make gh talk to another host, use another login, or print what it sends
DROPPED = (
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST",
    "GH_DEBUG",
    "DEBUG",
)


class Refused(Exception):
    """args[0] says why, without the path or the content."""


def _parts(path: str) -> list[str]:
    parts = path.split("/")
    if parts[0] or len(parts) < 2 or any(p in ("", ".", "..") for p in parts[1:]):
        raise Refused("its path is not absolute and canonical")
    return parts[1:]


def _forbidden() -> dict[tuple[int, int], str]:
    """The places a token may not be in, by device and inode: a link or a second mount is the same place."""
    found = {}
    for place in [os.path.join(os.path.expanduser("~"), d) for d in SYNCED] + list(TEMPORARY):
        try:
            st = os.stat(place)
        except FileNotFoundError:
            continue
        found[st.st_dev, st.st_ino] = (
            "a synced tree" if place not in TEMPORARY else "a temp directory"
        )
    return found


def open_dir(path: str, *, token: bool) -> int:
    """A descriptor of the directory ``path``, each part of the way checked. ``token``: also as a token's home."""
    forbidden = _forbidden() if token else {}
    parts = _parts(path)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for i in range(len(parts) + 1):
            st = os.fstat(fd)
            own = i == len(parts)
            if st.st_uid != os.getuid() and (own or st.st_uid != 0):
                raise Refused("a directory on its path belongs to another account")
            if st.st_mode & 0o022 and (own or not st.st_mode & stat.S_ISVTX):
                raise Refused("other accounts can write a directory on its path")
            if (st.st_dev, st.st_ino) in forbidden:
                raise Refused(f"it is in {forbidden[st.st_dev, st.st_ino]}")
            if own:
                return fd
            try:
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
                below = os.open(parts[i], flags, dir_fd=fd)
            except OSError as e:
                raise Refused("a part of its path is missing, a link or no directory") from e
            os.close(fd)
            fd = below
        raise AssertionError("unreachable")
    except BaseException:
        os.close(fd)
        raise


def read_token(path: str) -> bytes:
    _parts(path)
    parent, name = os.path.split(path)
    dir_fd = open_dir(parent, token=True)
    try:
        try:
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd
            )
        except OSError as e:
            raise Refused("there is none that can be opened, or it is a link") from e
    finally:
        os.close(dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise Refused("it is no regular file with one name")
        if st.st_uid != os.getuid():
            raise Refused("it is not ours")
        if stat.S_IMODE(st.st_mode) != 0o600:
            raise Refused("its mode is not 0600")
        content = os.read(fd, 1024)
    finally:
        os.close(fd)
    m = TOKEN.fullmatch(content)
    if m is None:
        raise Refused("it does not hold one token on one line")
    return m.group(1)


def may_be_at(path: str) -> None:
    """Refuse a place by the directories that exist on the way to it; the file itself is not looked at."""
    parts = _parts(path)
    forbidden, home = _forbidden(), os.path.expanduser("~")
    if any(path.startswith(d + "/") for d in TEMPORARY) or any(
        path.startswith(f"{home}/{d}/") for d in SYNCED
    ):
        raise Refused("it is in a synced tree or a temp directory")
    for i in range(1, len(parts)):
        try:
            st = os.stat("/" + "/".join(parts[:i]))
        except OSError:
            return
        if (st.st_dev, st.st_ino) in forbidden:
            raise Refused(f"it is in {forbidden[st.st_dev, st.st_ino]}")


def main(argv: list[str]) -> int:
    what, args = (argv[0] if argv else ""), argv[1:]
    subject = "the token file"
    try:
        if what == "where" and len(args) == 1:
            may_be_at(args[0])
        elif what == "private" and len(args) == 1:
            subject = "the work directory"
            os.close(open_dir(args[0], token=False))
        elif what in ("check", "absent", "gh"):
            token = read_token(os.environ.get("RENDER_DRIFT_TOKEN_FILE", ""))
            if what == "absent":
                for name in args:
                    with open(name, "rb") as f:
                        if token in f.read():
                            print(
                                "render-drift: what would be sent contains the token",
                                file=sys.stderr,
                            )
                            return 1
            elif what == "gh":
                env = {k: v for k, v in os.environ.items() if k not in DROPPED}
                env["GH_TOKEN"] = token.decode("ascii")
                os.execvpe("gh", ["gh", *args], env)
        else:
            print(
                "usage: render_drift_gh.py check | where PATH | private DIR | absent FILE... | gh ARG...",
                file=sys.stderr,
            )
            return 2
    except Refused as e:
        print(f"render-drift: {subject} is refused: {e.args[0]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
