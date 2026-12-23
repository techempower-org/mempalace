# `mempalace.dream.inventory`

Source: [`mempalace/dream/inventory.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/dream/inventory.py)

Dream day 1: an inventory that needs no model.

Three checks, each read-only, each emitting proposals for a reviewer:

* ``oversized-index``: a memory folder's ``MEMORY.md`` over its line or byte cap, which the
  harness truncates when it loads the index (200 lines / 25 KB by default).
* ``no-mechanism``: a standing rule in a ``CLAUDE.md`` that names no mechanism (a hook, a gate,
  a test, a timer, a generated page) and carries no dated "none yet" line. A rule that does
  nothing is prose, and prose is what lets a rule die in a transcript.
* ``near-duplicate``: two feedback memories whose embeddings are this close, by the palace's own
  embedder (the daemon's ``/embed``), so a reviewer can merge them.

Nothing here writes to an input. The report goes to ``--out`` as ``YYYY-MM-DD.json`` and
``YYYY-MM-DD.md``. Inputs may be private (memory folders, CLAUDE.md files): keep ``--out``
somewhere private too.

    python -m mempalace.dream inventory --memory-root ~/.claude/projects \
        --claude-md ~/.claude/CLAUDE.md --out &lt;private dir>

## Classes

### `class Memory`

### `class Proposal`

#### `as_dict`

```python
def as_dict(self) -> Dict[str, object]
```

## Functions

### `parse_memory`

```python
def parse_memory(path: Path) -> Optional[Memory]
```

A memory file's frontmatter and body; None when it has no frontmatter. ``type`` is read at
the top level or under ``metadata:``, the two shapes the harness has written.

### `memory_folders`

```python
def memory_folders(root: Path) -> List[Path]
```

Every ``&lt;project>/memory`` folder one level under ``root`` (no deeper walk), each real
folder once. A project run from two checkouts (``~/srv/&lt;x>`` and ``~/Projects/&lt;x>``) gets two
harness folders, and one ``memory`` is often a symlink to the other: read through both, every
memory would pair with itself at similarity 1.0, and merging such a "pair" would delete the
only copy. A real folder wins over a symlink to it; otherwise the first in sorted order.

### `memory_files_with_links`

```python
def memory_files_with_links(root: Path) -> List[Tuple[Path, Tuple[Path, ...]]]
```

Every memory file under :func:`memory_folders`, each real file once, with the other names it
was found under. One memory kept in several projects as symlinks to one file is one memory, not
copies of it (Flow b811d413): read through every link, it paired with itself at 1.0 and read
"detected" every night. A real file wins over a link to it, else the first in folder order; a
dangling link or a link cycle is skipped. The order of the files kept is unchanged.

### `memory_files`

```python
def memory_files(root: Path) -> List[Path]
```

The paths of :func:`memory_files_with_links`: each real memory file once.

### `read_memories`

```python
def read_memories(root: Path) -> List[Memory]
```

### `oversized_indexes`

```python
def oversized_indexes(root: Path, max_lines: int = INDEX_MAX_LINES, max_bytes: int = INDEX_MAX_BYTES) -> List[Proposal]
```

### `is_rule`

```python
def is_rule(block: str) -> bool
```

### `origin_url`

```python
def origin_url(repo: Path) -> Optional[str]
```

The repo's origin remote as host/owner/name (scheme, user, ``.git`` and case of the host dropped), read
from ``.git/config`` without running git; None when there is none.

### `discover_claude_md`

```python
def discover_claude_md(projects_root: Path, collapsed: Optional[List[str]] = None) -> List[Path]
```

``&lt;projects_root>/*/CLAUDE.md``, one level down, skipping git worktrees (their ``.git`` is
a file): a worktree's CLAUDE.md is a copy of its repo's, and would repeat every proposal.
Full clones of one repo (one origin remote) are read once too (2026-12-04: two emberburrito
clones tripled its flags): the clone whose folder is named after the repo is kept, else the
first by name; the dropped folders are appended to ``collapsed`` for the night's report.

### `block_key`

```python
def block_key(block: str) -> str
```

The digest a verdict on this block is kept under (:mod:`.rules`): its own text, trailing spaces
ignored, so any edit to the words makes a new key and retires the old verdict.

### `rule_blocks`

```python
def rule_blocks(text: str) -> Iterable[tuple]
```

(line number, lead, block text) for each top-level bold bullet: the bullet and its
continuation lines, up to the next top-level bullet, heading or blank-line-then-text.

### `unmechanised_rules`

```python
def unmechanised_rules(paths: Sequence[Path]) -> List[Proposal]
```

### `near_duplicates`

```python
def near_duplicates(memories: Sequence[Memory], embed: Embedder, threshold: float = NEAR_DUPLICATE) -> List[Proposal]
```

Pairs of feedback memories whose cosine similarity is at least ``threshold``.

### `daemon_embedder`

```python
def daemon_embedder(url: Optional[str] = None, api_key: Optional[str] = None) -> Embedder
```

The palace's own embedder through palace-daemon ``POST /embed`` (no model loaded here).
``PALACE_DAEMON_URL`` and ``PALACE_API_KEY`` from the environment by default.

### `run`

```python
def run(memory_root: Path, claude_md: Sequence[Path], embed: Optional[Embedder] = None, threshold: float = NEAR_DUPLICATE) -> List[Proposal]
```

### `render_markdown`

```python
def render_markdown(proposals: Sequence[Proposal], day: str) -> str
```

### `write_report`

```python
def write_report(proposals: Sequence[Proposal], out_dir: Path, day: Optional[str] = None)
```
