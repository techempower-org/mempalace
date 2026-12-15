# `mempalace.fsio`

Source: [`mempalace/fsio.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/fsio.py)

File publishing that never writes through a link it was not asked to follow.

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

## Functions

### `is_regular_or_absent`

```python
def is_regular_or_absent(path: PathLike) -> bool
```

Whether ``path`` is a regular file or nothing at all.

Tells a writer that opening ``path`` creates or replaces a file of its
own: a symbolic link (dangling or not), a directory, a FIFO or a device
there is not. ``exists()`` and ``is_file()`` follow links, so they cannot
make that distinction; this uses ``lstat``.

### `open_regular`

```python
def open_regular(path: PathLike, flags: int = os.O_RDONLY, mode: int = 438) -> int
```

Open ``path`` and return the descriptor only if it is a regular file there.

Fork addition. The open does not follow a link (``O_NOFOLLOW``) and does
not wait for a FIFO's other end (``O_NONBLOCK``). Then the descriptor
must be a regular file and the very inode ``lstat`` finds at the name:
that refuses a FIFO or device (even one whose other end is already
open), a link on a platform without ``O_NOFOLLOW`` (the open followed
it, but the name is a link), and a name swapped between the open and
the check. Anything refused is closed and raised as ``OSError``.

### `read_regular_bytes`

```python
def read_regular_bytes(path: PathLike, *, max_bytes: Optional[int] = None) -> bytes
```

Read the regular file at ``path`` (all of it, or ``max_bytes``).

### `read_regular_text`

```python
def read_regular_text(path: PathLike, *, max_chars: Optional[int] = None) -> str
```

Read the regular file at ``path`` as UTF-8, undecodable bytes replaced.

Universal newlines, as ``Path.read_text`` and ``open(path)`` give; never
the locale's codec.

### `unlink_quietly`

```python
def unlink_quietly(path: PathLike) -> None
```

### `fsync_directory`

```python
def fsync_directory(directory: PathLike) -> None
```

Make a rename in ``directory`` durable, where the platform allows it.

### `write_target`

```python
def write_target(path: PathLike) -> Path
```

The file a write should replace, following a symlink to it.

### `open_new_temp_file`

```python
def open_new_temp_file(directory: PathLike, prefix: str, suffix: str = '', *, mode: int = 384)
```

Create one new file under ``directory`` and return ``(fd, path)``.

``O_EXCL`` under a random name, and ``O_NOFOLLOW``: a file or link
someone else left in the directory is never reused or written through.

### `atomic_publish`

```python
def atomic_publish(path: PathLike, write_body: Callable[[Any], None], *, private: bool = True, follow_symlinks: bool = True) -> None
```

Replace ``path`` with what ``write_body`` writes, or leave it untouched.

``write_body`` gets a UTF-8 text handle. The file is 0600 unless
``private`` is false, which keeps the mode of the regular file being
replaced, as ``open(path, "w")`` would, and leaves a new file's mode to
the umask. With ``follow_symlinks`` false a link at ``path`` is replaced
rather than written through. Any failure propagates without truncating
``path``; a run killed before the rename leaves its temporary file.

### `atomic_write_json`

```python
def atomic_write_json(path: PathLike, payload: Any, *, private: bool = True, follow_symlinks: bool = True) -> None
```

Serialize ``payload`` (indented, UTF-8, non-ASCII kept) into ``path``.

### `atomic_write_text`

```python
def atomic_write_text(path: PathLike, text: str, *, private: bool = True, follow_symlinks: bool = True) -> None
```

Replace ``path`` with ``text``. Same rules as ``atomic_write_json``.
