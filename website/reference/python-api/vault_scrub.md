# `mempalace.vault_scrub`

Source: [`mempalace/vault_scrub.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/vault_scrub.py)

Blank vault values out of old session transcripts, keeping every other byte (Flow 49bccf86, Sen 2026-12-13).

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

## Classes

### `class LiveCheckFailed(Exception)`

A host's processes could not all be read: --apply does nothing (the message never names the host).

### `class FileResult`

#### `has_spans`

```python
def has_spans(self) -> bool
```

### `class Totals`

#### `count`

```python
def count(self, status: str) -> int
```

## Functions

### `hash_pass`

```python
def hash_pass() -> 'R._HashPass'
```

The writer's own vault-hash pass (both tiers: listed values, and context-only words after a credential cue).

### `scrub_line`

```python
def scrub_line(line: str, hp) -> Tuple[str, int, bool]
```

(record with every vault span replaced, spans replaced, unsafe). An unsafe record is returned unchanged: it
parsed as JSON before and would not after.

### `records`

```python
def records(text: str) -> List[str]
```

JSONL records, each with its LF: split at LF only (str.splitlines would split inside a JSON string at U+2028,
U+0085, \x1c ...).

### `scrub_text`

```python
def scrub_text(text: str, hp) -> Tuple[str, int, int, int]
```

(new text, records changed, spans replaced, unsafe records).

### `live_session_ids`

```python
def live_session_ids(hosts: Iterable[str], runner: Optional[Callable] = None) -> Set[str]
```

Every session id in a running process's argv or cwd, on this host and on each of ``hosts``. Raises
LiveCheckFailed (naming a host by its position only) when a host cannot be read, any process on it could not be
read, or it shows no process at all.

### `session_ids_of`

```python
def session_ids_of(path: Path) -> Set[str]
```

Every session id in the path as it will be opened: a relative path is joined to the working directory (never
collapsed: ".." is refused later), so a file under a session directory is matched however it was named.

### `scrub_file`

```python
def scrub_file(path: Path, hp, apply: bool, min_idle_s: float, live_ids: Set[str] = frozenset(), now: Optional[float] = None, live_check: Optional[Callable[[], Set[str]]] = None) -> FileResult
```

### `iter_paths`

```python
def iter_paths(paths: Iterable[str]) -> Iterable[Tuple[Path, Optional[str]]]
```

(path, None) for each file to judge, or (argument, error class) when finding its files failed: the error is
reported by class only, so a path holding a value never reaches a message.

### `run`

```python
def run(paths: Iterable[str], apply: bool = False, min_idle_s: float = MIN_IDLE_S, hp = None, live_check: Optional[Callable[[], Set[str]]] = None) -> Totals
```

Judge (and with ``apply`` replace) every file. ``apply`` needs ``live_check`` (the running sessions on every
syncing host, LiveCheckFailed when one cannot be read): it runs before the first file and again right before
each rename, so no caller can write without the process checks.

### `path_tag`

```python
def path_tag(path: str) -> str
```

### `shown`

```python
def shown(path: str, hp) -> str
```

--show-paths: the escaped path with any vault value the matcher finds in it replaced (every run of letters,
digits and "_" is checked too). A value the matcher does not find would be printed: hence --show-paths is
opt-in.

### `main`

```python
def main(argv: Optional[List[str]] = None) -> int
```
