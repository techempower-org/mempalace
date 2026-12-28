"""Rule candidates: user lines that read as standing rules, listed for review (#584).

A rule said once in a session ("we should use the good dragon voices") is in
the palace verbatim, but nobody searches for it until it has already been
broken. At mining time the convo miner hands every newly filed chunk, and the
user's messages as :func:`mempalace.normalize.collect_user_messages` gathered
them, to :func:`flag_chunks`; each line of a user message that reads like a
standing rule is appended, as stored and with the id of the drawer holding it,
to a per-day review list ``rule-candidates-YYYY-MM-DD.md``. A reviewer turns
each one into a memory plus a mechanism, or ticks it off. ``mempalace rules
--since YYYY-MM-DD`` prints the lists.

The check runs on the messages, not on the rendered chunk text, because the
transcript marks only the first line of a user message with ``>``: a rule on
its third line sits next to the assistant's reply with nothing to tell them
apart, and an assistant blockquote starts with ``>`` without being the
user's. A format with no role record (a plain ``>``-quoted text file) falls
back to the ``>`` lines of the chunks.

The list is a prompt for a review, not a capture of the rules: the check is a
handful of words, so it lists lines that are no rule ("never mind") and misses
a rule phrased without them ("please stop announcing progress").

Nothing here touches the palace: the list is a local markdown file, and any
failure is logged and swallowed so it can never fail a mine. The file holds no
more than the shared palace does: a line is listed as its drawer stores it,
with secrets redacted (:mod:`mempalace.redact`), a line with any part in a
private drawer is not listed, and only the owner can read the lists (their
directory is made 0700 and the files written are 0600, also when they exist).
It is not filtered by wing: a consumer that sends a list to a cloud model must
apply the knowledge-graph runner's skip wings and private path prefixes itself.

Environment:

* ``MEMPALACE_RULE_CANDIDATES=0`` turns flagging off.
* ``MEMPALACE_RULE_CANDIDATES_DIR`` is where the lists go
  (default ``~/.mempalace/rule_candidates``).
* ``MEMPALACE_RULE_MEMORY_GLOB`` is where existing memories live
  (default ``~/.claude/projects/*/memory/*.md``); a candidate whose words
  cover an existing memory's ``name:`` slug is dropped as already a rule.
"""

from __future__ import annotations

import bisect
import contextlib
import difflib
import glob
import hashlib
import logging
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

# Phrasings that read as a standing rule. Word-bounded so "every" does not
# match "everything" and "never" does not match "nevertheless".
RULE_PATTERN = re.compile(
    r"\b(?:always|never|every|we should use|standing rule|from now on|i thought we)\b",
    re.IGNORECASE,
)

FILE_PREFIX = "rule-candidates-"
SEEN_FILE = ".seen"
# held while a mine reads .seen and appends: two palaces can share the directory (CodeRabbit on #658)
LOCK_FILE = ".lock"
_SLUG_TYPE_WORDS = {"feedback", "project", "user", "reference", "memory"}
_NAME_RE = re.compile(r"^name:\s*(.+?)\s*$", re.MULTILINE)
_WORD_RE = re.compile(r"[a-z0-9]+")


def enabled() -> bool:
    value = os.environ.get("MEMPALACE_RULE_CANDIDATES", "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def candidates_dir() -> Path:
    raw = os.environ.get("MEMPALACE_RULE_CANDIDATES_DIR") or "~/.mempalace/rule_candidates"
    return Path(raw).expanduser()


def _reads_as_rule(text: str) -> bool:
    """Whether one line of the user's reads as a standing rule.

    Harness-injected turns (``<task-notification>``, ``<system-reminder>``,
    ``[Request interrupted ...]``) are not the user's words and never match. A
    compaction summary and a skill's or command's body carry no such mark in
    their text: :mod:`mempalace.normalize` keeps them out by their record.
    """
    text = text.strip()
    if not text or text[0] in "<[":
        return False
    return bool(RULE_PATTERN.search(text))


def candidate_lines(content: str) -> list:
    """Return the ``>`` lines of ``content`` that read as a standing rule, verbatim.

    The fallback for a transcript with no role record. Only the first line
    of a user turn carries the ``>`` marker, so a rule on a later line of a
    multi-line message is missed here, and an assistant blockquote is taken
    for the user's. When the user's messages are known, :func:`rule_lines`
    checks every line of them instead.
    """
    return [
        line for line in content.splitlines() if line.startswith(">") and _reads_as_rule(line[1:])
    ]


_OPEN_TAG_RE = re.compile(r"^<([A-Za-z][\w:-]*)[^>]*>")
_CLOSE_TAG_RE = re.compile(r"</([A-Za-z][\w:-]*)>")


def _injected_line_indexes(lines: list) -> set:
    """Indexes of the lines inside complete harness-injected blocks.

    A block opens on a line that starts with ``<tag ...>`` and closes on the
    first later (or the same) line holding ``</tag>``. Every line from the
    opener through the closer is harness text (``<task-notification>``,
    ``<system-reminder>``). An opener with no closer in the message is not a
    complete block: only its own line is skipped, by :func:`_reads_as_rule`.
    """
    # Each tag's closer lines, found in one pass: an opener with no closer (a pasted ``<br>``) then costs a lookup,
    # not a search of the rest of the message (CodeRabbit on #658: 12,000 such lines took 2.7 s).
    closers: dict = {}
    for j, line in enumerate(lines):
        for name in _CLOSE_TAG_RE.findall(line):
            at = closers.setdefault(name, [])
            if not at or at[-1] != j:
                at.append(j)
    skip: set = set()
    i, n = 0, len(lines)
    while i < n:
        m = _OPEN_TAG_RE.match(lines[i].strip())
        if m:
            at = closers.get(m.group(1), ())
            k = bisect.bisect_left(at, i)
            end = at[k] if k < len(at) else None
            if end is not None:
                skip.update(range(i, end + 1))
                i = end + 1
                continue
        i += 1
    return skip


def rule_lines(user_messages: Iterable[str]) -> list:
    """Return every line of the user's messages that reads as a standing rule.

    Each line is returned as it stands in the transcript: the first line of a
    message carries the ``> `` marker, the later lines are bare. Lines inside
    a complete harness-injected block are not the user's and are skipped.
    """
    out = []
    for text in user_messages:
        lines = str(text).splitlines()
        skip = _injected_line_indexes(lines)
        for i, raw in enumerate(lines):
            if i not in skip and _reads_as_rule(raw):
                out.append(f"> {raw}" if i == 0 else raw)
    return out


# What str.splitlines() ends a line on.
_LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")


# How many leading characters key the index of line starts (_FileChunks._starts_by_prefix); a shorter line is searched.
_PREFIX = 8


class _FileChunks:
    """A file's chunks as one text, to find the drawer that holds a line.

    The chunker cuts a long unit into slices that concatenate back to it, so
    a line cut across drawers is whole again in the joined text, and the
    drawers holding it are exactly the ones its span overlaps.
    """

    def __init__(self, file_chunks, changed_ids):
        self.items = list(file_chunks)
        self.changed = [drawer_id in changed_ids for _chunk, _room, drawer_id in self.items]
        self.contents = [chunk.get("content") or "" for chunk, _room, _drawer_id in self.items]
        self.text = "".join(self.contents)
        self.starts = [0]
        for content in self.contents:
            self.starts.append(self.starts[-1] + len(content))
        # Runs of consecutive changed chunks, as (start, end) in the joined
        # text: only a line overlapping one is new, so only there is searched.
        self.runs: list = []
        for i, is_changed in enumerate(self.changed):
            if not is_changed:
                continue
            if self.runs and i and self.changed[i - 1]:
                self.runs[-1] = (self.runs[-1][0], self.starts[i + 1])
            else:
                self.runs.append((self.starts[i], self.starts[i + 1]))
        self.found_to = 0  # where the last line found ends
        self._line_starts: Optional[dict] = None  # built on the first search, see _starts_by_prefix

    def _starts_in(self, low: int, high: int) -> bool:
        i = bisect.bisect_left(self.starts, low)
        return i < len(self.starts) and self.starts[i] <= high

    def _is_whole_line(self, start: int, end: int) -> bool:
        """Whether only blanks stand between the span and a line break or a drawer's edge."""
        before = start
        while before and self.text[before - 1] in " \t":
            before -= 1
        after = end
        while after < len(self.text) and self.text[after] in " \t":
            after += 1
        return (self._starts_in(before, start) or self.text[before - 1] in _LINE_BREAKS) and (
            self._starts_in(end, after) or self.text[after] in _LINE_BREAKS
        )

    def locate(self, line: str) -> Optional[tuple]:
        """``(first, last, offset)`` of the chunks holding ``line`` and where it starts in them.

        ``None`` when no changed chunk holds any of it (the drawer is
        unchanged this pass), or when part of it is in no chunk given here
        (a private one).

        The lines come in the order of the transcript, so each search starts
        where the last line found ends, and what stands before is searched only
        when that finds nothing: a file whose every chunk changed is read about
        once, not once per line.
        """
        text = line.strip()
        if not text:
            return None
        at = self._find(text, self.found_to, len(self.text))
        if at is None:
            at = self._find(text, 0, self.found_to)
        if at is None:
            return None
        self.found_to = at + len(text)
        first = bisect.bisect_right(self.starts, at) - 1
        last = bisect.bisect_left(self.starts, self.found_to) - 1
        return first, last, at - self.starts[first]

    def _starts_by_prefix(self) -> dict:
        """Every place a whole line can start, keyed by its first ``_PREFIX`` characters, in order.

        A whole line starts at the first non-blank after a line break or a drawer's edge (``_is_whole_line``), so
        these are the only places a search need look at. A line no changed drawer holds (a private section's, whose
        chunks are not given) is then a dictionary miss, not a search of the file (CodeRabbit on #658).
        """
        if self._line_starts is None:
            text, index = self.text, {}
            edges = set(self.starts[:-1])
            edges.update(i + 1 for i, c in enumerate(text) if c in _LINE_BREAKS)
            for edge in sorted(edges):
                at = edge
                while at < len(text) and text[at] in " \t":
                    at += 1
                if at < len(text):
                    starts = index.setdefault(str(text[at : at + _PREFIX]), [])
                    if not starts or starts[-1] != at:
                        starts.append(at)
            self._line_starts = index
        return self._line_starts

    def _in_changed_run(self, start: int, end: int) -> bool:
        i = bisect.bisect_left(self.runs, (end,)) - 1
        return i >= 0 and start < self.runs[i][1]

    def _find(self, text: str, low: int, high: int) -> Optional[int]:
        """Where ``text`` stands as a whole line in ``low:high``, overlapping a changed run: the first such place."""
        if len(text) < _PREFIX:
            return self._scan(text, low, high)
        starts = self._starts_by_prefix().get(text[:_PREFIX], ())
        for at in starts[bisect.bisect_left(starts, low) :]:
            if at + len(text) > high:
                break
            if (
                self.text.startswith(text, at)
                and self._in_changed_run(at, at + len(text))
                and self._is_whole_line(at, at + len(text))
            ):
                return at
        return None

    def _scan(self, text: str, low: int, high: int) -> Optional[int]:
        """:meth:`_find` by searching each changed run, for a line shorter than the index's key."""
        for run_start, run_end in self.runs:
            end = min(high, run_end + len(text) - 1)
            at = self.text.find(text, max(low, run_start - len(text) + 1), end)
            while at != -1:
                if self._is_whole_line(at, at + len(text)):
                    return at
                at = self.text.find(text, at + 1, end)
        return None

    def drawer(self, first: int, last: int) -> tuple:
        """The ``(room, drawer_id)`` of the first changed chunk of the span."""
        i = next(i for i in range(first, last + 1) if self.changed[i])
        return self.items[i][1], self.items[i][2]


def _as_stored(window: str, offset: int, line: str, cache: dict) -> Optional[str]:
    """``line``, which starts at ``offset`` of ``window``, with its secrets redacted.

    The palace redacts a drawer as it is written, after the chunk left the
    miner, so the raw line may hold what the palace does not. ``window`` is
    the text of the drawer (or drawers) holding the line: a secret is often
    known only by what stands beside it. ``None`` when the redaction took the
    line, or joined lines so that this one can no longer be told apart.
    """
    from .redact import redact

    if window not in cache:
        cache[window] = redact(window)
    clean = cache[window]
    if clean == window:
        return line
    raw_lines, clean_lines = window.splitlines(), clean.splitlines()
    if len(raw_lines) == len(clean_lines):
        out = clean_lines[len((window[:offset] + ".").splitlines()) - 1]
    elif line.strip() in {text.strip() for text in clean_lines}:
        out = line
    else:
        return None
    return out if RULE_PATTERN.search(out) else None


def _line_offset(content: str, line: str) -> int:
    """Where ``line``, one of ``content``'s lines, starts in it."""
    offset = 0
    for raw in content.splitlines(keepends=True):
        if raw.splitlines()[0] == line:
            break
        offset += len(raw)
    return offset


def _open_private(path, mode: str):
    """Open ``path`` for writing, readable by its owner only, also when it already exists."""
    fh = open(path, mode, encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600))
    try:
        os.fchmod(fh.fileno(), 0o600)
    except BaseException:
        fh.close()
        raise
    return fh


def _slug_words(slug: str) -> list:
    words = _WORD_RE.findall(slug.lower())
    return [w for w in words if len(w) >= 3 and w not in _SLUG_TYPE_WORDS]


def memory_slugs(pattern: Optional[str] = None) -> list:
    """The ``name:`` slug of every memory file matching ``pattern``."""
    pattern = (
        pattern
        or os.environ.get("MEMPALACE_RULE_MEMORY_GLOB")
        or "~/.claude/projects/*/memory/*.md"
    )
    slugs = []
    for path in glob.glob(os.path.expanduser(pattern)):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                head = fh.read(2048)
        except OSError:
            continue
        m = _NAME_RE.search(head)
        if m:
            slugs.append(m.group(1).strip("'\""))
    return slugs


def matching_slug(line: str, slugs: Iterable[str]) -> Optional[str]:
    """The first slug whose words (two or more) all appear, fuzzily, in ``line``."""
    words = set(_WORD_RE.findall(line.lower()))
    if not words:
        return None
    for slug in slugs:
        need = _slug_words(slug)
        if len(need) < 2:
            continue
        if all(w in words or difflib.get_close_matches(w, words, n=1, cutoff=0.8) for w in need):
            return slug
    return None


def _key(line: str) -> str:
    norm = " ".join(line.lstrip(">").split()).lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def flag_chunks(
    items,
    wing: str,
    source_file: str,
    today: Optional[date] = None,
    user_messages: Optional[Iterable[str]] = None,
    file_chunks=None,
) -> int:
    """Append rule candidates from ``items`` (``(chunk, room, drawer_id)``) to today's list.

    ``user_messages`` is what :func:`mempalace.normalize.collect_user_messages`
    gathered while the file was normalized. With it, every line of every user
    message is checked and an assistant blockquote is never taken for the
    user's; a candidate is listed only when one of ``items`` holds it, so an
    unchanged drawer, or a sensitive chunk planned out of the pass, is never
    listed. ``None``, or an empty list whose ``had_roles`` is unset (a format
    with no role record), falls back to the ``>`` lines of the chunks; an
    empty list with ``had_roles`` set (no user turn at all) lists nothing.

    ``file_chunks`` is every chunk of the file in order, the same tuples as
    ``items`` (the default when not given). The chunker cuts a long line
    across drawers, and only the whole sequence says which drawers hold it.
    Leave the privately filed ones out: a line with a part in one of them is
    then not found, so it is not listed.

    Returns the number of entries written. Never raises.
    """
    try:
        if not enabled() or "/subagents/" in str(source_file).replace("\\", "/").lower():
            # A subagent's user turns are its orchestrator's prompt, not the user's. The scanner takes the
            # directory in any case ("Subagents", convo_miner), so this does too (CodeRabbit on #658).
            return 0
        found = []
        cache: dict = {}
        if user_messages or getattr(user_messages, "had_roles", False):
            items = list(items)
            chunks = _FileChunks(
                items if file_chunks is None else file_chunks,
                {drawer_id for _chunk, _room, drawer_id in items},
            )
            for line in dict.fromkeys(rule_lines(user_messages)):
                where = chunks.locate(line)
                if where is None:
                    continue
                first, last, offset = where
                window = "".join(chunks.contents[first : last + 1])
                stored = _as_stored(window, offset, line, cache)
                if stored is not None:
                    found.append((stored, *chunks.drawer(first, last)))
        else:
            for chunk, room, drawer_id in items:
                content = chunk.get("content") or ""
                for line in candidate_lines(content):
                    stored = _as_stored(content, _line_offset(content, line), line, cache)
                    if stored is not None:
                        found.append((stored, room, drawer_id))
        if not found:
            return 0
        return _write(found, wing, source_file, today or date.today())
    except Exception:
        logger.debug("rule-candidate flagging failed for %s", source_file, exc_info=True)
        return 0


def _write(found, wing, source_file, today) -> int:
    from .redact import redact

    out_dir = candidates_dir()
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(out_dir, 0o700)
    except OSError:
        pass  # another user's directory: the lists themselves are still the owner's only
    source_name = redact(Path(str(source_file)).name)
    with _list_lock(out_dir):
        return _write_locked(found, wing, out_dir, source_name, today)


@contextlib.contextmanager
def _list_lock(out_dir: Path):
    """Hold the list directory's lock: two mines into different palaces can share the directory, and their own locks
    do not serialize the .seen read, the check and the appends (CodeRabbit on #658)."""
    from .palace import _lock_mine_lock_file, _open_mine_lock_file, _unlock_mine_lock_file

    lock = _open_mine_lock_file(str(out_dir / LOCK_FILE), create=True)
    try:
        _lock_mine_lock_file(lock, blocking=True)
        try:
            yield
        finally:
            _unlock_mine_lock_file(lock)
    finally:
        lock.close()


def _write_locked(found, wing, out_dir, source_name, today) -> int:
    seen_path = out_dir / SEEN_FILE
    try:
        seen = set(seen_path.read_text(encoding="utf-8").split())
    except OSError:
        seen = set()
    slugs = None
    entries = []
    keys = []
    for line, room, drawer_id in found:
        key = _key(line)
        if key in seen:
            continue
        seen.add(key)
        keys.append(key)
        if slugs is None:
            slugs = memory_slugs()
        if matching_slug(line, slugs):
            continue  # already a memory: remembered as seen, not listed
        entries.append(f"- [ ] `{drawer_id}` · {wing}/{room} · {source_name}\n  {line}\n")
    if entries:
        day_path = out_dir / f"{FILE_PREFIX}{today.isoformat()}.md"
        new = not day_path.exists()
        with _open_private(day_path, "a") as fh:
            if new:
                fh.write(f"# Rule candidates {today.isoformat()}\n\n")
            fh.write("".join(entries))
    if keys:
        with _open_private(seen_path, "a") as fh:
            fh.write("\n".join(keys) + "\n")
    return len(entries)


def list_files(since: Optional[date] = None) -> list:
    """Per-day list files dated on or after ``since``, oldest first."""
    files = []
    for path in sorted(candidates_dir().glob(f"{FILE_PREFIX}*.md")):
        try:
            day = date.fromisoformat(path.stem[len(FILE_PREFIX) :])
        except ValueError:
            continue
        if since is None or day >= since:
            files.append(path)
    return files


def run_list(since: Optional[str]) -> int:
    """CLI: print every rule-candidate list dated on or after ``since`` (YYYY-MM-DD)."""
    try:
        # "" is no date: refused, never read as no --since (CodeRabbit on #658)
        since_day = date.fromisoformat(since) if since is not None else None
    except ValueError:
        print(f"--since wants YYYY-MM-DD, got {since!r}", file=sys.stderr)
        return 2
    files = list_files(since_day)
    if not files:
        print(f"No rule candidates since {since} in {candidates_dir()}", file=sys.stderr)
        return 0
    for path in files:
        sys.stdout.write(path.read_text(encoding="utf-8"))
        sys.stdout.write("\n")
    return 0
