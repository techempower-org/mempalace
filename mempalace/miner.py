#!/usr/bin/env python3
"""
miner.py — Files everything into the palace.

Reads mempalace.yaml from the project directory to know the wing + rooms.
Routes each file to the right room based on content.
Stores verbatim chunks as drawers. No summaries. Ever.
"""

import errno
import os
import re
import sys
import shlex
import hashlib
import fnmatch
import logging
import stat
import tempfile
from pathlib import Path
from datetime import datetime
from collections import defaultdict
from typing import Optional

from .entity_detector import _apply_known_systems_prepass, _get_coca_filter
from .palace import (
    NORMALIZE_VERSION,
    SKIP_DIRS,
    MineValidationError,
    _candidate_entity_words,
    _open_collection_or_explain,
    _validate_palace_fts5_after_mine,
    build_closet_lines,
    file_already_mined,
    get_closets_collection,
    get_collection,
    mine_lock,
    mine_palace_lock,
    mine_yield_point,
    palace_write_serial,
    prefetch_complete_mtimes,
    print_files_failed,
    purge_file_closets,
    raise_if_files_failed,
    upsert_closet_lines,
)

# Module-level import so tests can patch it as
# ``mempalace.miner.compute_hallways_for_wing``. The integration call
# lives at the end of _mine_impl, alongside the existing
# ``_compute_topic_tunnels_for_wing`` post-mine block.
from .collision_scan import assert_no_collisions
from .hallways import compute_hallways_for_wing
from .backends.judged import (
    JUDGED_KEYS,
    carry_from_snapshot,
    legacy_stored_form_count,
    snapshot_judged,
    source_row_ids,
)
from .ids import source_key
from .ids import ID_RECIPE, make_drawer_id_from_chunk

# Re-exported: callers and tests import these from the miner (#2676).
from .project_config import PROJECT_CONFIG_FILENAMES, find_project_config  # noqa: F401
from .source_identity import source_directory_identity

logger = logging.getLogger("mempalace_mcp")


def _path_within_root(path: Path, root: Path) -> bool:
    try:
        path.expanduser().resolve().relative_to(root.expanduser().resolve())
        return True
    except (OSError, ValueError):
        return False


_ROOT_FD_OPEN = os.open in getattr(os, "supports_dir_fd", set())
_DIR_NO_FOLLOW = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _parts_under_root(filepath: Path, root: Path) -> Optional[tuple[str, ...]]:
    """The names from ``root`` down to ``filepath``, or None when ``filepath`` is not below ``root``.

    Tried against the root as named and as resolved, so a file named through either form is found; no
    name may be empty, ``.`` or ``..``."""
    path = Path(os.path.abspath(filepath.expanduser()))
    for base in (Path(os.path.abspath(root.expanduser())), root.expanduser().resolve()):
        try:
            parts = path.relative_to(base).parts
        except ValueError:
            continue
        return parts if parts and all(p not in ("", ".", "..") for p in parts) else None
    return None


def _open_under_root(filepath: Path, root: Path, flags: int) -> int:
    """Open ``filepath`` relative to a verified root directory fd, with ``flags``.

    The root is opened once as a directory. Each directory below it is opened from its parent's fd with
    ``O_NOFOLLOW | O_DIRECTORY``, and the file from the last one with ``flags`` (which carry
    ``O_NOFOLLOW``). So every name on the path is a plain directory or file under the root when it is
    opened. Raises ``OSError`` when it is not, or when ``filepath`` is not below ``root``. Where ``open``
    takes no ``dir_fd`` (Windows) the file is opened by its path, as before."""
    if not _ROOT_FD_OPEN:
        return os.open(filepath, flags)
    parts = _parts_under_root(filepath, root)
    if parts is None:
        raise OSError(errno.ENOENT, "not below the mine root", str(filepath))
    dfd = os.open(root.expanduser().resolve(), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for name in parts[:-1]:
            parent, dfd = dfd, os.open(name, _DIR_NO_FOLLOW, dir_fd=dfd)
            os.close(parent)
        return os.open(parts[-1], flags, dir_fd=dfd)
    finally:
        os.close(dfd)


def _read_text_no_follow(filepath: Path, root: Path) -> Optional[tuple[str, float]]:
    """Read ``filepath`` and return ``(content, mtime)`` from the SAME
    ``fstat()`` call that validated the file, so callers never need a
    separate, later ``os.path.getmtime()`` that could observe a file
    modified in between (see #22: a stale re-stat lets appended content
    be silently and permanently skipped).

    The file is opened relative to a verified root directory fd (:func:`_open_under_root`)."""
    if not _path_within_root(filepath, root):
        return None
    # O_NONBLOCK is what makes the S_ISREG check below reachable. Opening a
    # FIFO for reading parks in the kernel until a writer shows up, so
    # without it the fstat never runs and a named pipe carrying a
    # READABLE_EXTENSIONS suffix wedges the mine forever. With it the open
    # returns immediately and the *file type* decides — no errno guesswork,
    # and a FIFO that does have a live writer is rejected just the same.
    # Linux open(2): "this flag has no effect for regular files and block
    # devices". POSIX leaves it unspecified outside FIFOs and special files,
    # and one Linux case is not a no-op — see the EAGAIN branch below.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = -1
    try:
        try:
            fd = _open_under_root(filepath, root, flags)
        except OSError as exc:
            # A reader that breaks a write lease gets EAGAIN when it passes
            # O_NONBLOCK, where a blocking open waits out lease-break-time
            # and succeeds. The kernel grants leases on regular files only
            # (F_SETLEASE on a pipe fails EINVAL), so re-check the type and
            # then read it the way this code did before the flag existed;
            # dropping it would silently lose a file that used to be mined.
            if exc.errno != errno.EAGAIN or not stat.S_ISREG(os.lstat(filepath).st_mode):
                raise
            fd = _open_under_root(filepath, root, flags & ~getattr(os, "O_NONBLOCK", 0))
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_SIZE:
            return None
        mtime = st.st_mtime
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
            fd = -1
            return f.read(), mtime
    except OSError:
        return None
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


PHP_EXTENSIONS = {
    # Compound Blade templates such as ``view.blade.php`` are covered by the
    # final ``.php`` suffix.
    ".php",
    ".php3",
    ".php4",
    ".php5",
    ".php7",
    ".php8",
    ".phtml",
    ".phps",
    ".phpt",
    ".inc",
    ".aw",
    ".fcgi",
    ".ctp",
    ".module",
    ".install",
    ".profile",
    ".theme",
    ".engine",
    ".twig",
    ".blade",
    ".tpl",
    ".latte",
    ".volt",
}

READABLE_EXTENSIONS = {
    ".txt",
    ".md",
    ".py",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".html",
    ".css",
    ".java",
    ".go",
    ".rs",
    ".swift",
    ".kt",
    ".kts",
    ".rb",
    ".sh",
    ".csv",
    ".sql",
    ".toml",
    ".tex",
    ".bib",
    # C / C++
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".cc",
    ".cxx",
    ".inl",
    # C# / .NET
    ".cs",
    ".csproj",
    ".sln",
    ".razor",
    ".cshtml",
    # Dynamics 365 Business Central (AL language) source, #278.
    ".al",
    # PowerShell scripts, the Windows counterpart of ``.sh`` above.
    ".ps1",
} | PHP_EXTENSIONS

SKIP_FILENAMES = {
    "entities.json",
    "mempalace.yaml",
    "mempalace.yml",
    "mempal.yaml",
    "mempal.yml",
    ".gitignore",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
}

# Re-export the shared defaults from ``config`` so legacy callers that
# import ``CHUNK_SIZE`` / ``CHUNK_OVERLAP`` / ``MIN_CHUNK_SIZE`` from
# ``mempalace.miner`` keep working unchanged. Single source of truth
# lives in ``config.DEFAULT_CHUNK_*`` (upstream #1024).
from .config import (  # noqa: E402  (kept here for the legacy alias)
    DEFAULT_CHUNK_SIZE as CHUNK_SIZE,
    DEFAULT_CHUNK_OVERLAP as CHUNK_OVERLAP,
    DEFAULT_MIN_CHUNK_SIZE as MIN_CHUNK_SIZE,
)

DRAWER_UPSERT_BATCH_SIZE = 1000  # canonical fork knob — used by add_drawers()
# Alias for upstream PR #1085's name; same semantic (ChromaDB hard cap is
# 5461). Fork keeps the more conservative 1000 default for embedding-pass
# memory headroom; raise it toward 5000 if mining throughput is a
# bottleneck.
CHROMA_BATCH_LIMIT = DRAWER_UPSERT_BATCH_SIZE
MAX_FILE_SIZE = 500 * 1024 * 1024  # 500 MB — skip files larger than this.
# A safety rail against pathological generated artifacts (lockfiles not in
# SKIP_FILENAMES, vendored data dumps, etc.). Originally 500 to bound ONNX
# runtime `bad allocation` errors on Windows (#1296), but at CHUNK_SIZE=800
# that capped legitimate long-form content (#1455: full-text scholarly
# editions, novels) at ~400 KB. The new default leaves two orders of
# magnitude of safety margin against the original lockfile case
# (~1124 chunks for `pnpm-lock.yaml` per #1296) while not touching
# hand-written prose. Per-ONNX-call exposure is bounded by
# `DRAWER_UPSERT_BATCH_SIZE` (1000 chunks/batch) regardless of this cap,
# so the cap is a per-file admission rail, not a per-batch limit. Lower
# this via `MEMPALACE_MAX_CHUNKS_PER_FILE` or
# `mempalace mine --max-chunks-per-file N` if you hit ONNX bad_alloc on
# Windows; set to 0 to disable the cap entirely.
MAX_CHUNKS_PER_FILE = 50_000
# Long Claude Code sessions and large transcript exports routinely exceed
# 10 MB. The cap exists as a defensive rail against pathological binary
# files, not as a limit on legitimate text. Per-drawer size is bounded
# by CHUNK_SIZE, but larger sources still produce proportionally more
# drawers and therefore more storage, embedding, and processing work —
# and file reads are not streamed (the whole content is loaded into
# memory before chunking), so memory use scales with source size too.


def _resolve_max_chunks_per_file(override: Optional[int] = None) -> int:
    """Resolve the effective per-file chunk cap.

    Precedence: ``override`` (CLI flag) > ``MEMPALACE_MAX_CHUNKS_PER_FILE``
    env var > module-level ``MAX_CHUNKS_PER_FILE`` default. A sentinel
    value of ``0`` (from any source) disables the cap entirely. Negative
    values from either source emit a stderr warning and fall back to the
    module default so a misconfigured ``--max-chunks-per-file=-500`` typo
    (meaning "no, don't lower it that much") does not silently disable
    the cap and OOM on a generated artifact.
    """
    if override is not None:
        if override < 0:
            print(
                f"  ! WARNING: --max-chunks-per-file={override} is negative; "
                f"using default {MAX_CHUNKS_PER_FILE}",
                file=sys.stderr,
            )
            return MAX_CHUNKS_PER_FILE
        return int(override)
    raw = os.environ.get("MEMPALACE_MAX_CHUNKS_PER_FILE")
    if raw is None:
        return MAX_CHUNKS_PER_FILE
    try:
        val = int(raw)
    except ValueError:
        print(
            f"  ! WARNING: MEMPALACE_MAX_CHUNKS_PER_FILE={raw!r} is not an integer; "
            f"using default {MAX_CHUNKS_PER_FILE}",
            file=sys.stderr,
        )
        return MAX_CHUNKS_PER_FILE
    if val < 0:
        print(
            f"  ! WARNING: MEMPALACE_MAX_CHUNKS_PER_FILE={val} is negative; "
            f"using default {MAX_CHUNKS_PER_FILE}",
            file=sys.stderr,
        )
        return MAX_CHUNKS_PER_FILE
    return val


# =============================================================================
# IGNORE MATCHING
# =============================================================================


class GitignoreMatcher:
    """Lightweight matcher for one directory's .gitignore patterns."""

    def __init__(self, base_dir: Path, rules: list):
        self.base_dir = base_dir
        self.rules = rules

    @staticmethod
    def _parse_rules(lines):
        """Parse an iterable of raw pattern strings into a list of rule dicts.

        Shared by :meth:`from_dir` and :meth:`from_patterns` so both paths
        stay in sync with the gitignore parsing semantics.
        """
        rules = []
        for raw_line in lines:
            line = str(raw_line).strip()
            if not line:
                continue

            if line.startswith("\\#") or line.startswith("\\!"):
                line = line[1:]
            elif line.startswith("#"):
                continue

            negated = line.startswith("!")
            if negated:
                line = line[1:]

            anchored = line.startswith("/")
            if anchored:
                line = line.lstrip("/")

            dir_only = line.endswith("/")
            if dir_only:
                line = line.rstrip("/")

            if not line:
                continue

            rules.append(
                {
                    "pattern": line,
                    "anchored": anchored,
                    "dir_only": dir_only,
                    "negated": negated,
                }
            )
        return rules

    @classmethod
    def from_dir(cls, dir_path: Path):
        gitignore_path = dir_path / ".gitignore"
        if not gitignore_path.is_file():
            return None

        try:
            lines = gitignore_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            return None

        rules = cls._parse_rules(lines)
        if not rules:
            return None
        return cls(dir_path, rules)

    @classmethod
    def from_patterns(cls, base_dir: Path, patterns):
        """Create a matcher from an explicit list of gitignore-inspired pattern strings.

        Supports a gitignore-inspired subset of pattern syntax for
        ``exclude_patterns`` in ``mempalace.yaml``.  Patterns are parsed by
        the same rule parser used for ``.gitignore`` files, so familiar
        constructs (trailing ``/`` for dir-only, leading ``/`` for anchoring,
        ``!`` negation, ``**`` globs) work as expected.  Full gitignore
        semantics are not guaranteed for every edge case.

        ``patterns`` must be a list of strings.  A single string is coerced
        to a one-element list for convenience.  Non-string entries are
        converted via ``str()``.
        """
        if isinstance(patterns, str):
            patterns = [patterns]
        rules = cls._parse_rules(patterns)
        if not rules:
            return None
        return cls(base_dir, rules)

    def matches(self, path: Path, is_dir: bool = None):
        try:
            relative = path.relative_to(self.base_dir).as_posix().strip("/")
        except ValueError:
            return None

        if not relative:
            return None

        if is_dir is None:
            is_dir = path.is_dir()

        ignored = None
        for rule in self.rules:
            if self._rule_matches(rule, relative, is_dir):
                ignored = not rule["negated"]
        return ignored

    def _rule_matches(self, rule: dict, relative: str, is_dir: bool) -> bool:
        pattern = rule["pattern"]
        parts = relative.split("/")
        pattern_parts = pattern.split("/")

        if rule["dir_only"]:
            target_parts = parts if is_dir else parts[:-1]
            if not target_parts:
                return False
            if rule["anchored"] or len(pattern_parts) > 1:
                return self._match_from_root(target_parts, pattern_parts)
            return any(fnmatch.fnmatch(part, pattern) for part in target_parts)

        if rule["anchored"] or len(pattern_parts) > 1:
            return self._match_from_root(parts, pattern_parts)

        return any(fnmatch.fnmatch(part, pattern) for part in parts)

    def _match_from_root(self, target_parts: list, pattern_parts: list) -> bool:
        """Whether ``pattern_parts`` matches a prefix of ``target_parts``.

        ``**`` spans zero or more path segments. A pattern that is consumed
        before the path is matches (an ignored directory covers everything
        under it); a path that is consumed first matches only if what is
        left of the pattern is all ``**``.

        Solved as a table over (path index, pattern index), so the cost is
        the product of the two lengths. The obvious recursion branches on
        every ``**`` and is exponential in the number of ``**`` segments: a
        ``.gitignore`` line of a dozen of them, in a repository the user
        only cloned, kept ``mempalace mine`` busy for minutes.
        """
        # Adjacent ``**`` segments mean the same as one.
        pattern = [
            part
            for index, part in enumerate(pattern_parts)
            if not (part == "**" and index and pattern_parts[index - 1] == "**")
        ]
        n, m = len(target_parts), len(pattern)
        # match[i][j]: target_parts[i:] is matched by pattern[j:].
        match = [[False] * (m + 1) for _ in range(n + 1)]
        for i in range(n + 1):
            match[i][m] = True
        for j in range(m - 1, -1, -1):
            match[n][j] = pattern[j] == "**" and match[n][j + 1]
        for i in range(n - 1, -1, -1):
            segment = target_parts[i]
            for j in range(m - 1, -1, -1):
                part = pattern[j]
                if part == "**":
                    match[i][j] = match[i][j + 1] or match[i + 1][j]
                else:
                    match[i][j] = fnmatch.fnmatch(segment, part) and match[i + 1][j + 1]
        return match[0][0]


def load_gitignore_matcher(dir_path: Path, cache: dict):
    """Load and cache one directory's .gitignore matcher."""
    if dir_path not in cache:
        cache[dir_path] = GitignoreMatcher.from_dir(dir_path)
    return cache[dir_path]


def _repo_common_dir(project_path: Path) -> Optional[Path]:
    """Resolve the Git directory holding a checkout's shared exclude file."""
    git_dir = project_path / ".git"
    if git_dir.is_file():
        marker = git_dir.read_text(encoding="utf-8", errors="surrogateescape").strip()
        if not marker.startswith("gitdir:") or not marker[7:].strip():
            return None
        git_dir = project_path / marker[7:].strip()
    elif not git_dir.is_dir():
        return None
    try:
        common = (
            (git_dir / "commondir").read_text(encoding="utf-8", errors="surrogateescape").strip()
        )
    except FileNotFoundError:
        return git_dir
    return git_dir / common if common else None


def load_repo_exclude_matcher(project_path: Path, cache: dict):
    """Cache common Git excludes, anchored at the checkout's project root.

    Linked worktrees point to their administration directory through a
    ``.git`` file, then to the shared Git directory through ``commondir``.
    Its exclude patterns have lower precedence than per-directory gitignores.
    The tuple cache key keeps these rules separate from directory matchers.
    """
    cache_key = (project_path, "git_info_exclude")
    if cache_key not in cache:
        try:
            common = _repo_common_dir(project_path)
            lines = (
                (common / "info" / "exclude").read_text(encoding="utf-8", errors="surrogateescape")
                if common is not None
                else ""
            )
        except OSError:
            cache[cache_key] = None
        else:
            cache[cache_key] = GitignoreMatcher.from_patterns(project_path, lines.splitlines())
    return cache[cache_key]


def is_gitignored(path: Path, matchers: list, is_dir: bool = False) -> bool:
    """Apply active .gitignore matchers in ancestor order; last match wins."""
    ignored = False
    for matcher in matchers:
        decision = matcher.matches(path, is_dir=is_dir)
        if decision is not None:
            ignored = decision
    return ignored


def should_skip_dir(dir_path: Path) -> bool:
    """Skip known generated/cache directories before gitignore matching.

    Takes the full directory path so layout-dependent cases can be detected:

    - Any directory whose basename is in ``SKIP_DIRS`` (e.g. ``.worktrees``),
      or ends in ``.egg-info``, is skipped outright.
    - A ``worktrees`` directory is skipped ONLY when it sits directly under a
      ``.claude`` directory (``<project>/.claude/worktrees/``). That is the
      Claude Code worktree layout containing duplicate checkouts. A
      genuine ``src/worktrees`` Python package is NOT under ``.claude`` and
      still mines.
    """
    dirname = dir_path.name
    if dirname in SKIP_DIRS or dirname.endswith(".egg-info"):
        return True
    if dirname == "worktrees" and dir_path.parent.name == ".claude":
        return True
    return False


def normalize_include_paths(include_ignored: list) -> set:
    """Normalize comma-parsed include paths into project-relative POSIX strings."""
    normalized = set()
    for raw_path in include_ignored or []:
        candidate = str(raw_path).strip().strip("/")
        if candidate:
            normalized.add(Path(candidate).as_posix())
    return normalized


def is_exact_force_include(path: Path, project_path: Path, include_paths: set) -> bool:
    """Return True when a path exactly matches an explicit include override."""
    if not include_paths:
        return False

    try:
        relative = path.relative_to(project_path).as_posix().strip("/")
    except ValueError:
        return False

    return relative in include_paths


def is_force_included(path: Path, project_path: Path, include_paths: set) -> bool:
    """Return True when a path or one of its ancestors/descendants was explicitly included."""
    if not include_paths:
        return False

    try:
        relative = path.relative_to(project_path).as_posix().strip("/")
    except ValueError:
        return False

    if not relative:
        return False

    for include_path in include_paths:
        if relative == include_path:
            return True
        if relative.startswith(f"{include_path}/"):
            return True
        if include_path.startswith(f"{relative}/"):
            return True

    return False


def _apply_exclude_patterns_to_prescanned_files(
    files: list, project_path: Path, exclude_patterns: list, include_ignored: list
) -> list:
    """Filter a caller-provided (already-scanned) file list by exclude_patterns.

    scan_project() applies exclude_patterns itself, but a caller that passes
    its own pre-scanned ``files`` list bypasses that -- so callers reusing a
    scan (e.g. the init double-scan) still need per-project exclusions
    applied here. force_include paths are preserved, matching scan_project's
    own precedence.
    """
    include_paths = normalize_include_paths(include_ignored)
    exclude_matcher = GitignoreMatcher.from_patterns(project_path, exclude_patterns)
    if exclude_matcher is None:
        return files
    return [
        file_path
        for file_path in files
        if is_force_included(file_path, project_path, include_paths)
        or exclude_matcher.matches(file_path, is_dir=False) is not True
    ]


# =============================================================================
# CONFIG
# =============================================================================


def load_config(project_dir: str) -> dict:
    """Load the project config from ``project_dir``.

    Resolution order is :data:`PROJECT_CONFIG_FILENAMES`: ``mempalace.yaml``,
    ``mempalace.yml``, then the legacy ``mempal.yaml`` and ``mempal.yml``.
    Without any of them the auto-detected defaults are returned.
    """
    import yaml

    resolved_project_dir = Path(project_dir).expanduser().resolve()
    config_path = find_project_config(resolved_project_dir)
    if config_path is None:
        from .config import normalize_wing_name

        # Normalize the dirname-derived fallback wing the same way
        # ``cmd_init`` and ``room_detector_local`` do — otherwise a
        # hyphenated project mined without a yaml file lands under a
        # raw-name wing while ``topics_by_wing`` was keyed under the
        # normalized slug, silently dropping every topic tunnel
        # (the no-yaml branch of issue #1194).
        wing_name = normalize_wing_name(resolved_project_dir.name)
        print(
            f"  No mempalace.yaml found in {resolved_project_dir} "
            f"— using auto-detected defaults (wing='{wing_name}'). "
            "Directories with the same basename will share a wing; "
            "add mempalace.yaml to disambiguate.",
            file=sys.stderr,
        )
        return {
            "wing": wing_name,
            "rooms": [
                {
                    "name": "general",
                    "description": "All project files",
                    "keywords": ["general"],
                }
            ],
        }
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


# =============================================================================
# FILE ROUTING — which room does this file belong to?
# =============================================================================

_TOKEN_SPLIT = re.compile(r"[-_./]+")


def _tokens(value: str) -> set:
    """Split ``value`` into lowercased tokens bounded by ``-``, ``_``, ``.`` or ``/``."""
    return {t for t in _TOKEN_SPLIT.split(value.lower()) if t}


def _name_matches(a: str, b: str) -> bool:
    """Return True when ``a`` and ``b`` match as equal strings or as
    separator-bounded tokens of each other.

    Prevents incidental substring collisions (e.g., ``"views" in "interviews"``)
    that a raw ``in`` check would produce, while preserving the intended
    match for real tokens (e.g., ``"frontend"`` in ``"frontend-app"``).
    """
    a = a.lower()
    b = b.lower()
    if a == b:
        return True
    return b in _tokens(a) or a in _tokens(b)


def detect_room(filepath: Path, content: str, rooms: list, project_path: Path) -> str:
    """
    Route a file to the right room.
    Priority:
    1. Folder path exactly matches a room name or keyword
    2. Filename exactly matches a room name or keyword
    3. Content keyword scoring (word-boundary matching)
    4. Fallback: "general"

    Fork-ahead: stricter than upstream's substring-match. Fork tests in
    test_miner.py guarantee that a folder named ``components`` does NOT
    route to a room whose keyword is ``component`` (substring would match);
    a folder named ``src`` does not match anything just because ``src`` is
    a substring of other words; and content scoring uses word boundaries
    so ``api`` in ``capital`` doesn't bump the backend score.
    """
    relative = str(filepath.relative_to(project_path)).lower()
    filename = filepath.stem.lower()
    # Use more content for keyword scoring: full file up to 10KB, else first 5KB
    scan_limit = len(content) if len(content) <= 10000 else 5000
    content_lower = content[:scan_limit].lower()

    # Priority 1: folder path exactly matches room name or keywords
    path_parts = relative.replace("\\", "/").split("/")
    for part in path_parts[:-1]:  # skip filename itself
        for room in rooms:
            candidates = [room["name"].lower()] + [k.lower() for k in room.get("keywords", [])]
            if any(_name_matches(part, c) for c in candidates):
                return room["name"]

    # Priority 2: filename matches room name or keyword (token-bounded, #1004)
    for room in rooms:
        candidates = [room["name"].lower()] + [k.lower() for k in room.get("keywords", [])]
        if any(_name_matches(filename, c) for c in candidates):
            return room["name"]

    # Priority 3: keyword scoring with word-boundary matching
    scores = defaultdict(int)
    for room in rooms:
        keywords = room.get("keywords", []) + [room["name"]]
        for kw in keywords:
            count = len(re.findall(r"\b" + re.escape(kw.lower()) + r"\b", content_lower))
            scores[room["name"]] += count

    if scores:
        best = max(scores, key=scores.get)
        if scores[best] > 0:
            return best

    return "general"


# =============================================================================
# CHUNKING
# =============================================================================


def chunk_text(
    content: str,
    source_file: str,
    chunk_size: int = None,
    chunk_overlap: int = None,
    min_chunk_size: int = None,
    *,
    symbol_header_prefix=None,
) -> list:
    """
    Split content into drawer-sized chunks.
    Tries to split on paragraph/line boundaries.
    Returns list of {"content": str, "chunk_index": int, "line_start": int, "line_end": int}

    ``line_start`` / ``line_end`` are 1-indexed line numbers in the stripped
    source, giving an approximate locator for where the chunk came from.
    Closet pointers (Tier 6a) use this to emit ``YYYY-MM-DD:L42-L78`` segments
    so retrieval can jump straight to the right span without opening the
    whole drawer.

    Optional ``chunk_size`` / ``chunk_overlap`` / ``min_chunk_size`` params
    override module-level defaults when provided (upstream #1024).

    Args:
        content: text to chunk.
        source_file: file path used for room/topic inference and (when
            ``symbol_header_prefix`` is supplied) chunk enrichment.
        chunk_size: max chars per chunk; falls back to ``CHUNK_SIZE``.
        chunk_overlap: chars of overlap between adjacent chunks; falls back
            to ``CHUNK_OVERLAP``.
        min_chunk_size: minimum chunk size; drops trailing fragments shorter
            than this. Falls back to ``MIN_CHUNK_SIZE``.
        symbol_header_prefix: optional callable
            ``(chunk_text, source_file, chunk_index) -> str``. When
            supplied, the returned header is prepended to each chunk
            with a blank line separator before storage. Lets AST-lite
            symbol enrichment (function names, class paths, imports)
            and similar representation-axis experiments stack on this
            code path without forking it. Default ``None`` preserves
            original behavior exactly. Discussed in
            MemPalace/mempalace#1384.

    Returns:
        list of ``{"content": str, "chunk_index": int}``.
    """
    if chunk_size is None:
        chunk_size = CHUNK_SIZE
    if chunk_overlap is None:
        chunk_overlap = CHUNK_OVERLAP
    if min_chunk_size is None:
        min_chunk_size = MIN_CHUNK_SIZE

    # Defensive invariant guard. ``MempalaceConfig.chunk_*`` already
    # enforces these and falls back to defaults on bad config.json
    # values, but ``chunk_text`` is a public function — direct callers
    # (tests, library users, future caller paths) might still pass
    # values that would loop forever. Fail fast and loud rather than
    # hang. See review feedback on #1024.
    if not isinstance(chunk_size, int) or chunk_size <= 0:
        raise ValueError(f"chunk_size must be a positive int, got {chunk_size!r}")
    if not isinstance(chunk_overlap, int) or chunk_overlap < 0:
        raise ValueError(f"chunk_overlap must be a non-negative int, got {chunk_overlap!r}")
    if chunk_overlap > chunk_size // 2:
        # The windowing loop pulls ``end`` back to a boundary only when that
        # boundary is past ``start + chunk_size // 2`` (the rfind guards below),
        # so a pulled chunk always spans more than ``chunk_size // 2`` chars.
        # ``start = end - chunk_overlap`` therefore advances only while
        # ``chunk_overlap <= chunk_size // 2``; a larger overlap makes ``start``
        # stall or move backward and the loop spins forever on short-line
        # content (#2056). The largest safe value is ``chunk_size // 2`` (half,
        # rounded down for odd sizes), which still advances and stays allowed.
        raise ValueError(
            f"chunk_overlap ({chunk_overlap}) must be at most chunk_size // 2 "
            f"({chunk_size // 2}); a larger overlap can loop forever on "
            f"short-line content (#2056)"
        )
    if not isinstance(min_chunk_size, int) or min_chunk_size < 0:
        raise ValueError(f"min_chunk_size must be a non-negative int, got {min_chunk_size!r}")

    # Clean up
    content = content.strip()
    if not content:
        return []

    chunks = []
    start = 0
    chunk_index = 0

    # Running newline tallies for the 1-indexed (line_start, line_end)
    # locators emitted below. These replace the previous per-chunk
    # ``content.count("\n", 0, pos)`` full-prefix rescans, which were O(pos)
    # each and O(N*K) over K chunks: a 287 MB / ~433k-chunk file scanned
    # ~1.2e14 bytes and ran for days, indistinguishable from a hang (#2054).
    # ``start`` and ``end`` each advance monotonically for any
    # ``chunk_overlap < chunk_size // 2`` (the default 800/100 config and
    # every sane override), so counting only the newly-scanned span is O(N)
    # total. Each position sequence keeps its own anchor; a backward step
    # (a paragraph-boundary pull under a pathological near-``chunk_size``
    # overlap, or a negative index) falls back to the exact full-prefix
    # count. That fallback is defensive and does not fire on a terminating
    # mine: the current windowing cannot send a filed chunk's ``start``
    # backward without also entering a pre-existing infinite loop (overlap
    # >= chunk_size // 2), so the else-branches read as uncovered. They keep
    # every value byte-identical to the old form if the windowing ever gains
    # a loop guard that admits backward steps.
    _nl_before_start = 0
    _start_anchor = 0
    _nl_before_end = 0
    _end_anchor = 0

    while start < len(content):
        end = min(start + chunk_size, len(content))

        # Try to break at paragraph boundary
        if end < len(content):
            newline_pos = content.rfind("\n\n", start, end)
            if newline_pos > start + chunk_size // 2:
                end = newline_pos
            else:
                newline_pos = content.rfind("\n", start, end)
                if newline_pos > start + chunk_size // 2:
                    end = newline_pos

        chunk = content[start:end].strip()
        if len(chunk) >= min_chunk_size:
            if symbol_header_prefix is not None:
                header = symbol_header_prefix(chunk, source_file, chunk_index)
                if header:
                    chunk = f"{header}\n\n{chunk}"
            # Tier 6a — 1-indexed line range in the stripped source.
            # Approximate locator (±1 at boundaries is fine for "jump to
            # roughly here"); exact-quote positioning is a future tier.
            # ``str.count`` with bounds (not slicing) still avoids allocating
            # a substring per chunk, the original PR #1579 review concern
            # (gemini-code-assist, medium priority). The incremental anchors
            # additionally avoid rescanning the whole prefix each time, the
            # actual O(N*K) cost (#2054). Two anchors because ``start`` and
            # ``end`` are distinct monotonic sequences; a backward step
            # re-derives the value exactly from position 0.
            if start >= _start_anchor:
                _nl_before_start += content.count("\n", _start_anchor, start)
                _start_anchor = start
                line_start = _nl_before_start + 1
            else:
                line_start = content.count("\n", 0, start) + 1
            if end >= _end_anchor:
                _nl_before_end += content.count("\n", _end_anchor, end)
                _end_anchor = end
                line_end = _nl_before_end + 1
            else:
                line_end = content.count("\n", 0, end) + 1
            chunks.append(
                {
                    "content": chunk,
                    "chunk_index": chunk_index,
                    "line_start": line_start,
                    "line_end": line_end,
                }
            )
            chunk_index += 1

        start = end - chunk_overlap if end < len(content) else end

    return chunks


# =============================================================================
# PALACE — ChromaDB operations
# =============================================================================


_ENTITY_REGISTRY_PATH = os.path.join(os.path.expanduser("~"), ".mempalace", "known_entities.json")
_ENTITY_REGISTRY_CACHE: dict = {"mtime": None, "names": frozenset(), "raw": {}}
_ENTITY_EXTRACT_WINDOW = 5000  # chars of content scanned for capitalized words
_ENTITY_METADATA_LIMIT = 25  # max entities packed into the metadata field


def _refresh_known_entities_cache() -> None:
    """Reload ``~/.mempalace/known_entities.json`` into the module cache if
    its mtime changed since the last read. Shared by ``_load_known_entities``
    (flat set) and ``_load_known_entities_raw`` (category dict), so callers
    can pick whichever shape they need without duplicating the mtime-gated
    disk read.
    """
    try:
        mtime = os.path.getmtime(_ENTITY_REGISTRY_PATH)
    except OSError:
        if _ENTITY_REGISTRY_CACHE["mtime"] is not None:
            _ENTITY_REGISTRY_CACHE["mtime"] = None
            _ENTITY_REGISTRY_CACHE["names"] = frozenset()
            _ENTITY_REGISTRY_CACHE["raw"] = {}
        return

    if _ENTITY_REGISTRY_CACHE["mtime"] == mtime:
        return

    names: set = set()
    raw: dict = {}
    try:
        import json

        with open(_ENTITY_REGISTRY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            raw = data
            for cat_key, cat in data.items():
                # Special wing-keyed map — its inner values are topic
                # names but its outer keys are wings, which must NOT be
                # surfaced as known entities. Pull the topic names out
                # explicitly instead of treating it as a generic category.
                if cat_key == "topics_by_wing" and isinstance(cat, dict):
                    for topic_list in cat.values():
                        if isinstance(topic_list, list):
                            names.update(str(n) for n in topic_list if n)
                    continue
                if isinstance(cat, list):
                    names.update(str(n) for n in cat if n)
                elif isinstance(cat, dict):
                    names.update(str(k) for k in cat.keys() if k)
    except Exception:
        names = set()
        raw = {}

    _ENTITY_REGISTRY_CACHE["mtime"] = mtime
    _ENTITY_REGISTRY_CACHE["names"] = frozenset(names)
    _ENTITY_REGISTRY_CACHE["raw"] = raw


def _load_known_entities() -> frozenset:
    """Flat set of every known entity name (across all categories).

    Cached by mtime; invalidated when the registry file changes.
    """
    _refresh_known_entities_cache()
    return _ENTITY_REGISTRY_CACHE["names"]


def _load_known_entities_raw() -> dict:
    """Full category-dict view of the registry, shape
    ``{"category": ["Name1", ...], ...}``. Cached by mtime.

    Consumed by modules (e.g., fact_checker) that need to reason about
    categories rather than a flat name set. Never returns a mutable
    reference to the cache — callers get a shallow copy.
    """
    _refresh_known_entities_cache()
    return dict(_ENTITY_REGISTRY_CACHE["raw"])


def _set_wing_topics(existing: dict, wing_key: str, topics_for_wing: list, coerce) -> None:
    """Update ``existing['topics_by_wing'][wing_key]`` to the deduped list.

    Replaces (does not union) the wing's topic list — re-running ``init``
    should reflect the user's latest confirmation rather than accumulate
    stale labels. Empty input drops the wing entry; an empty map drops
    the ``topics_by_wing`` key entirely.
    """
    topics_map = existing.get("topics_by_wing")
    if not isinstance(topics_map, dict):
        topics_map = {}
    seen_lower: set = set()
    ordered: list = []
    for n in topics_for_wing:
        name = coerce(n)
        if not name:
            continue
        key = name.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        ordered.append(name)
    if ordered:
        topics_map[wing_key] = ordered
    else:
        topics_map.pop(wing_key, None)
    if topics_map:
        existing["topics_by_wing"] = topics_map
    else:
        existing.pop("topics_by_wing", None)


def _registry_write_target(registry_path):
    """The file a registry write should replace, following a symlink to it.

    A registry kept in a dotfiles checkout is reached through a link, and
    ``write_text`` wrote through it. Replacing the link itself would leave the
    real file holding what it held and send this merge, and every later one,
    somewhere the user is not looking, so the temporary file and the rename
    both happen at the target instead. ``realpath`` follows the whole chain
    rather than one link, which is the file the reader would have got.

    A link this call cannot ``lstat`` is not reported as "not a link": that
    reading would send the write through ``os.replace`` and put a regular file
    where the link was. The error is raised instead, since the caller has to
    write somewhere and there is no safe guess about where.
    """
    try:
        is_link = stat.S_ISLNK(os.lstat(str(registry_path)).st_mode)
    except FileNotFoundError:
        return registry_path
    if is_link:
        return Path(os.path.realpath(str(registry_path)))
    return registry_path


# ``mkstemp`` is not usable where a permission error has to reach the caller.
# On Windows it treats ``PermissionError`` as a name collision and tries the
# next candidate, up to ``tempfile.TMP_MAX`` of them. That constant is 20 on
# Python 3.13 and later, and ``os.TMP_MAX`` -- 2_147_483_647 -- on 3.12 and
# earlier, where the sweep runs for hours at roughly 21_000 names a second and
# reads as a hang. Both callers below need the error instead: it is how they
# learn the directory takes no new names. (#2530)
_TEMP_NAME_ATTEMPTS = 8


def _open_new_temp_file(directory, prefix: str, suffix: str = ""):
    """Create one new file under ``directory`` and return ``(fd, path)``.

    Only a name already taken is retried, and only ``_TEMP_NAME_ATTEMPTS``
    times. Every other ``OSError`` -- ``EPERM``, ``EACCES``, ``EROFS`` among
    them -- is raised for the caller to act on, which is what ``mkstemp``
    cannot be relied on to do. Exhausting the attempts raises
    ``FileExistsError``, as ``mkstemp`` does.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    names = tempfile._get_candidate_names()
    for _ in range(_TEMP_NAME_ATTEMPTS):
        candidate = os.path.join(str(directory), f"{prefix}{next(names)}{suffix}")
        try:
            return os.open(candidate, flags, 0o600), candidate
        except FileExistsError:
            continue
    raise FileExistsError(
        errno.EEXIST,
        f"no usable temporary file name found in {directory} after {_TEMP_NAME_ATTEMPTS} attempts",
    )


def _keep_unmergeable_registry(registry_path) -> Optional[str]:
    """Move a registry this call could not merge aside, keeping its bytes.

    Renaming needs the directory rather than the file, so a registry whose
    contents did not parse is preserved whole, and the caller is left with a
    free name to write. ``FileNotFoundError`` from the rename is the one
    outcome that establishes there was nothing to keep; every other failure
    leaves the file where it is and is raised, because a registry that could
    not be moved is not one to write over. A directory that will not take a
    new name raises here for the same reason.

    Returns the path the old registry now lives at, or ``None`` when there
    was no file there.
    """

    registry_path = _registry_write_target(registry_path)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    fd, target = _open_new_temp_file(
        registry_path.parent,
        prefix=f"{registry_path.name}.unreadable-{stamp}-",
    )
    os.close(fd)
    try:
        os.replace(str(registry_path), target)
    except FileNotFoundError:
        _unlink_quietly(target)
        return None
    except OSError:
        _unlink_quietly(target)
        raise
    return target


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _fsync_directory(directory) -> None:
    """Make the rename itself durable.

    ``EntityRegistry.save`` spells out why: on ext4 the kernel can acknowledge
    a rename and, after a crash, come back to the temporary file present and
    the target still holding the old bytes. Windows cannot open a directory
    this way at all, and answering nothing there is the same as answering
    nothing on a filesystem that does not implement it.
    """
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


def _write_registry_in_place(registry_path, payload: dict) -> None:
    """Write the registry without the rename, for a directory that refuses one.

    This is ``develop``'s write. It is kept for the one case where the atomic
    write cannot run at all, since a merge that is lost outright is worse than
    a merge that is not crash-safe.
    """
    import json as _json

    with open(registry_path, "w", encoding="utf-8") as f:
        _json.dump(payload, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(registry_path, 0o600)
    except (OSError, NotImplementedError):
        pass


def _publish_registry(registry_path, payload: dict) -> None:
    """Write ``payload`` to ``registry_path`` through a temporary file.

    The rename is what publishes it, so an interrupted write cannot leave the
    registry empty or half-serialized, which is where the unreadable files
    this module now preserves came from. ``EntityRegistry.save`` writes its own
    registry this way, down to the directory ``fsync`` that makes the rename
    survive a crash; ``migrate._apply_topics_by_wing_renames`` writes this same
    file through a temporary file and a rename as well.

    The temporary file carries this process's pid rather than a random suffix,
    so two concurrent ``mempalace init`` runs never share one. A run killed
    between the write and the rename leaves that file behind, and nothing here
    removes it. ``O_NOFOLLOW`` keeps a symlink dropped at that name from being
    written through, and anything else in the way of that name sends the write
    to a name the directory picks rather than to a write without the rename.

    A directory that will not take a name it chose itself is the one case that
    falls back to writing in place: a read-only ``~/.mempalace`` whose registry
    is still writable is what reaches it, and ``develop`` merged into it
    without complaint.
    """
    import json as _json

    registry_path = _registry_write_target(registry_path)
    tmp = str(registry_path.with_name(f"{registry_path.name}.tmp-{os.getpid()}"))
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
        if os.fstat(fd).st_nlink > 1:
            # A hard link at that name is not a symlink, so ``O_NOFOLLOW`` lets
            # it through, and truncating through it would empty a file nobody
            # named here. The truncate happens below, after this has ruled that
            # out, and the write goes to a name the directory chose instead.
            os.close(fd)
            raise OSError(errno.EMLINK, "temporary name has another link", tmp)
    except OSError:
        # This errno belongs to the name, not to the directory. An orphan
        # another user's run left at that name, a directory dropped there, and
        # a symlink planted there all answer the way a directory that takes no
        # new names answers, and giving up the rename on that reading is how
        # the atomic write turns itself off where it was needed. Ask the
        # directory for a name of its own instead: what it says about a name
        # it chooses is about the directory.
        try:
            fd, tmp = _open_new_temp_file(
                registry_path.parent,
                prefix=f".{registry_path.name}.",
                suffix=".tmp",
            )
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            _write_registry_in_place(registry_path, payload)
            print(
                f"  ! {registry_path.parent} would not take a temporary file, so "
                f"{registry_path.name} was written in place and an interrupted write "
                "can truncate it",
                file=sys.stderr,
            )
            return
    try:
        # The mode is set before anything is written rather than after: under a
        # umask that clears the owner's write bit, ``O_CREAT`` leaves the file
        # at 0400, and one left behind by a killed run is then a name its own
        # owner cannot open next time.
        try:
            os.chmod(tmp, 0o600)
        except (OSError, NotImplementedError):
            pass
        os.ftruncate(fd, 0)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            _json.dump(payload, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        _unlink_quietly(tmp)
        raise
    try:
        os.replace(tmp, str(registry_path))
    except BaseException as exc:
        if not isinstance(exc, OSError):
            # A signal between the write and the rename leaves the temporary
            # file behind for no reason: nothing has been published yet.
            _unlink_quietly(tmp)
            raise
        # Opening a temporary file that already exists needs the file, not the
        # directory, so a run that reused an orphan at the pid name never asked
        # the directory anything. The rename is where the directory answers,
        # and a read-only one answers here rather than above.
        if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            _unlink_quietly(tmp)
            raise
        # The temporary file holds this merge, complete and fsynced. Removing
        # it before writing in place would trade a finished copy for a write
        # that truncates first, so it is removed after that write returns, and
        # named if it could not be.
        try:
            _write_registry_in_place(registry_path, payload)
        except BaseException:
            # That write truncates before it serializes, so what was there is
            # gone whether or not this one finished.
            print(
                f"  ! {registry_path.name} was not written and may have been "
                f"truncated; {tmp} holds what this call was asked to save",
                file=sys.stderr,
            )
            raise
        _unlink_quietly(tmp)
        if os.path.exists(tmp):
            # Removing it needs the directory too, which is what just refused.
            print(
                f"  ! {tmp} holds a copy of what was written and could not be "
                "removed; nothing here removes it later either",
                file=sys.stderr,
            )
        print(
            f"  ! {registry_path.parent} would not take the rename, so "
            f"{registry_path.name} was written in place and an interrupted write "
            "can truncate it",
            file=sys.stderr,
        )
        return
    _fsync_directory(registry_path.parent)


def _registry_to_merge_into(registry_path) -> Optional[dict]:
    """The registry to merge into, or ``None`` when nothing may be written.

    The merge rewrites the file whole, so folding a read that did not conclude
    into an empty dict is what erased every category the registry held. Only
    ``FileNotFoundError`` establishes that there is no registry here. A
    truncated write, a byte that is not UTF-8, a hand-edit that lost a brace
    and a file this process may not read are four different answers, and none
    of them says the registry was empty.

    A registry that reads but is not a JSON object is renamed aside first, and
    the empty dict returned then starts a fresh one beside its bytes. A
    registry that could not be read at all, or could not be moved aside,
    answers ``None``: what is in memory at that point is one call's entities,
    and writing those over a registry nobody read is how a permission bit
    turns into a lost registry.

    Printed rather than logged: the one caller is ``mempalace init``, which
    configures no logging handler.
    """
    import json as _json

    try:
        raw = registry_path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        print(
            f"  ! Not writing {registry_path}: it exists and could not be read "
            f"({exc}), so it is not overwritten",
            file=sys.stderr,
        )
        return None
    try:
        # ``utf-8-sig`` rather than ``utf-8``: a BOM is what a Windows editor
        # leaves on an otherwise valid registry, and ``json.loads`` on bytes
        # accepts one, so decoding by hand has to accept it too.
        loaded = _json.loads(raw.decode("utf-8-sig"))
    except ValueError:
        # Both failures this catches are ValueErrors: JSONDecodeError for
        # text that is not JSON, UnicodeDecodeError for bytes that are not
        # UTF-8. Catching only the first is what let the second out of this
        # call and into ``mempalace init`` as a traceback.
        loaded = None
    if isinstance(loaded, dict):
        return loaded
    try:
        kept_at = _keep_unmergeable_registry(registry_path)
    except OSError as exc:
        print(
            f"  ! Not writing {registry_path}: it does not parse and could not be "
            f"moved aside ({exc}), so it is not overwritten",
            file=sys.stderr,
        )
        return None
    if kept_at is not None:
        print(
            f"  ! Registry at {registry_path} does not parse; "
            f"kept it as {kept_at} and started a new one",
            file=sys.stderr,
        )
    return {}


def add_to_known_entities(entities_by_category: dict, wing: str = None) -> Optional[str]:
    """Union ``entities_by_category`` into ``~/.mempalace/known_entities.json``.

    Accepts ``{category: [names]}`` shape as produced by ``mempalace init``
    and merges into the registry the miner reads at mine time. Existing
    categories are preserved untouched unless also present in the input;
    for categories present in both, entries are unioned case-insensitively
    without changing the on-disk ordering of pre-existing names.

    If a category is stored on-disk as ``{name: code}`` (the alternate
    miner-supported shape, used by dialect-style configs), new names are
    added as keys with ``None`` values so existing code mappings aren't
    overwritten. A later compress pass can assign codes.

    When ``wing`` is provided AND ``entities_by_category`` contains a
    ``topics`` list, those topics are also recorded under
    ``topics_by_wing[wing]`` (case-insensitive dedup, preserving the
    casing of the first observed name). This is the signal source for
    ``palace_graph.compute_topic_tunnels`` at mine time. Topics for a
    wing are *replaced*, not unioned, so a re-run of ``init`` reflects
    the user's latest confirmation rather than accumulating stale labels
    indefinitely.

    The in-process cache is invalidated on write so same-process callers
    (notably ``cmd_init`` → ``cmd_mine`` in sequence) see the update
    immediately instead of waiting for a mtime re-check.

    Returns the registry path as a string for logging, or ``None`` when the
    registry was left alone and nothing was written, so a caller does not
    report an update that did not happen.
    """
    from pathlib import Path as _Path

    registry_path = _Path(_ENTITY_REGISTRY_PATH)
    registry_path.parent.mkdir(parents=True, exist_ok=True)

    # A registry this call cannot merge into is kept rather than written over,
    # and ``None`` here means nothing was written at all.
    existing = _registry_to_merge_into(registry_path)
    if existing is None:
        return None

    def _coerce_name(value):
        if not value:
            return None
        name = str(value)
        return name if name else None

    # Separate the topics_by_wing key from regular categories so we don't
    # treat it as a flat name-list elsewhere in this function.
    topics_for_wing = None
    if wing and isinstance(wing, str) and wing.strip():
        topics_for_wing = entities_by_category.get("topics") or []

    for category, names in entities_by_category.items():
        if category == "topics_by_wing":
            # Reserved key — managed separately below.
            continue
        if not isinstance(names, list) or not names:
            continue
        current = existing.get(category)
        if isinstance(current, list):
            seen_lower = {str(n).lower() for n in current}
            for n in names:
                name = _coerce_name(n)
                if not name:
                    continue
                if name.lower() not in seen_lower:
                    current.append(name)
                    seen_lower.add(name.lower())
        elif isinstance(current, dict):
            seen_lower = {str(name).lower() for name in current}
            for n in names:
                name = _coerce_name(n)
                if not name or name.lower() in seen_lower:
                    continue
                current[name] = None
                seen_lower.add(name.lower())
        else:
            # Missing or unrecognized shape — seed as a fresh list, deduped
            seen: set = set()
            ordered: list = []
            for n in names:
                name = _coerce_name(n)
                if not name:
                    continue
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                ordered.append(name)
            existing[category] = ordered

    if topics_for_wing is not None:
        _set_wing_topics(existing, wing.strip(), topics_for_wing, _coerce_name)

    _publish_registry(registry_path, existing)

    # Invalidate in-process cache so later calls in the same run see the write.
    _ENTITY_REGISTRY_CACHE["mtime"] = None
    _ENTITY_REGISTRY_CACHE["names"] = frozenset()
    _ENTITY_REGISTRY_CACHE["raw"] = {}

    return str(registry_path)


def get_topics_by_wing() -> dict:
    """Return ``topics_by_wing`` from the global registry as a dict.

    Returns ``{}`` if the registry is missing, malformed, or has no
    ``topics_by_wing`` key. Casing is preserved from disk; callers that
    need case-insensitive comparison should normalize themselves.
    """
    raw = _load_known_entities_raw()
    topics_map = raw.get("topics_by_wing")
    if not isinstance(topics_map, dict):
        return {}
    out: dict = {}
    for wing, topics in topics_map.items():
        if not isinstance(wing, str) or not wing.strip():
            continue
        if isinstance(topics, list):
            cleaned = [str(t) for t in topics if isinstance(t, str) and t.strip()]
            if cleaned:
                out[wing.strip()] = cleaned
    return out


_HALL_KEYWORDS_CACHE = None


def detect_hall(content: str) -> str:
    """Route content to a hall based on keyword scoring.

    Halls connect rooms within a wing — they categorize the TYPE of content
    (emotional, technical, family, etc.) while rooms categorize the TOPIC.
    """
    global _HALL_KEYWORDS_CACHE
    if _HALL_KEYWORDS_CACHE is None:
        from .config import MempalaceConfig

        _HALL_KEYWORDS_CACHE = MempalaceConfig().hall_keywords
    content_lower = content[:3000].lower()

    scores = {}
    for hall, keywords in _HALL_KEYWORDS_CACHE.items():
        score = sum(1 for kw in keywords if kw in content_lower)
        if score > 0:
            scores[hall] = score

    if scores:
        return max(scores, key=scores.get)
    return "general"


def _extract_entities_for_metadata(content: str) -> str:
    """Extract entity names from content for metadata tagging.

    Combines the user's known-entity registry (cached across calls) with
    capitalized words appearing ≥2 times in the first ``_ENTITY_EXTRACT_WINDOW``
    chars. Filters out the closet stoplist (``When``, ``After``, ``The``, …)
    so sentence-starters don't masquerade as proper nouns.

    Returns semicolon-separated string suitable for ChromaDB metadata
    filtering. The list is truncated to ``_ENTITY_METADATA_LIMIT`` entries
    *before* joining so a name is never cut in half.
    """
    import re

    from .palace import _ENTITY_STOPLIST

    matched: set = set()

    known = _load_known_entities()
    for name in known:
        # Case-insensitive match — mirrors entity_detector.py's init-time
        # behavior so a known entity like "Aya" tags drawers that mention
        # "aya" / "AYA" / "Aya". Without re.IGNORECASE, lowercase mentions
        # in chat transcripts and voice-typed content get silently untagged.
        if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", content, re.IGNORECASE):
            matched.add(name)

    coca_filter = _get_coca_filter()
    window = content[:_ENTITY_EXTRACT_WINDOW]
    # Tier 3 linguistics cleanup — known-systems compound pre-pass. Detects
    # multi-word product names atomically and masks them from the window so
    # the single-word extraction below doesn't decompose them into their
    # constituent tokens (which would then either get COCA-filtered or
    # appear as wrongly-attributed standalone entities).
    working_window, compound_counts = _apply_known_systems_prepass(window)
    words = _candidate_entity_words(working_window)
    freq: dict = dict(compound_counts)
    for w in words:
        if w in _ENTITY_STOPLIST:
            continue
        # Tier 2 linguistics cleanup — drop common English content words
        # ("Code", "Line", "Note", "Phase", …) from per-drawer entity
        # metadata so they don't poison hallways/tunnels/search.
        if w.lower() in coca_filter:
            continue
        freq[w] = freq.get(w, 0) + 1
    for w, c in freq.items():
        if c >= 2 and len(w) > 2:
            matched.add(w)

    if not matched:
        return ""
    # Truncate the *list*, not the joined string — never split a name.
    capped = sorted(matched)[:_ENTITY_METADATA_LIMIT]
    return ";".join(capped)


# ─────────────────────────────────────────────────────────────────────────────
# Tier 6a content-date extraction
#
# Hierarchy (first match wins):
#   1. Filename — ISO regex on stem, then dateutil fuzzy parse for natural-
#      language formats (handles "April-6th-2011-notes", "Nov-8-2024", etc.)
#   2. YAML frontmatter — date / created / published field
#   3. Content body, first ~10 lines:
#        a. ISO regex (YYYY-MM-DD / YYYY/MM/DD / YYYY.MM.DD)
#        b. Slash dates with locale auto-disambiguation
#           (if any day > 12 appears in the file, lock locale to DD/MM)
#        c. dateutil fuzzy parse for natural-language ("November 8, 2024",
#           "April 6th 2011", "8 Nov 2024", etc.)
#   4. Filesystem mtime (os.path.getmtime)
#   5. None — caller falls back to filed_at
#
# The "approximate locator" philosophy applies: this is a metadata enrichment
# that makes closet pointers honest for content with embedded dates, NOT a
# bulletproof timeline-reconstruction tool. Files with no date markers
# anywhere and no filesystem mtime return None (caller uses filed_at).
# ─────────────────────────────────────────────────────────────────────────────


_ORDINAL_SUFFIX_RE = re.compile(r"\b(\d+)(st|nd|rd|th)\b", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")

# Gate for dateutil fallback. A candidate string must match ONE of these
# patterns to be considered a real date — otherwise dateutil's fuzzy mode
# would hallucinate dates from any digit-bearing text (Igor's reproductions
# on PR #1584: "tmp_random_file_5" → 2026-05-05, "Version 3.3.6" → 2006-03-03,
# "Tested with 1000 drawers" → 1000-05-22, etc.). The fuzzy=True flag is
# never set — dateutil only runs in strict mode on a substring we've
# already validated.
#
# Three accepted shapes (all require a 4-digit year explicitly):
#   1. Numeric: 4-digit year + separator + 1-2 digit month + separator + 1-2 digit day
#      ("2024-11-08", "2024 11 08", "2024/06/15", "2024.11.08")
#   2. Month-name + day + year: "November 8 2024", "Nov 8 2024", "Apr 6 2011"
#   3. Day + month-name + year: "8 November 2024", "8 Nov 2024", "6 April 2011"
#
# Partial dates ("2024-06", "notes.2024", "Nov 8", "April 6") are
# DELIBERATELY rejected — without all three components we'd fall back to
# padding from today's date, which is hallucination, not extraction.
_MONTH_NAME = (
    r"(?:january|february|march|april|may|june|july|august|"
    r"september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)"
)
_VALID_DATE_RE = re.compile(
    r"(?:"
    # Shape 1: YYYY sep MM sep DD (sep = - / . or whitespace)
    r"\b\d{4}[-/.\s]+\d{1,2}[-/.\s]+\d{1,2}\b"
    r"|"
    # Shape 2: month-name + day + year
    r"\b" + _MONTH_NAME + r"\.?[-\s]+\d{1,2}(?:st|nd|rd|th)?[,\s-]+\d{4}\b"
    r"|"
    # Shape 3: day + month-name + year
    r"\b\d{1,2}(?:st|nd|rd|th)?[-\s]+" + _MONTH_NAME + r"\.?[,\s-]+\d{4}\b"
    r")",
    re.IGNORECASE,
)


def _try_iso_match(text: str) -> Optional[str]:
    """Try to extract YYYY-MM-DD from text via the ISO regex. Returns ISO string or None."""
    m = _ISO_DATE_RE.search(text)
    if not m:
        return None
    try:
        from datetime import date

        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except (ValueError, TypeError):
        return None


def _try_filename_date(source_file: str) -> Optional[str]:
    """Extract date from filename stem.

    ISO regex first (catches the canonical ``2024-11-08*`` diary pattern).
    Then a strict regex gate (``_VALID_DATE_RE``) screens for complete
    natural-language dates before invoking dateutil. ``fuzzy=True`` is
    NOT used — it hallucinates dates on any digit-bearing input. Junk
    filenames like ``tmp_random_file_5`` or ``notes.2024`` return None
    so the caller falls through to frontmatter / content / mtime.
    """
    try:
        stem = Path(source_file).stem
    except (TypeError, ValueError):
        return None
    if not stem:
        return None

    # ISO direct: "2024-11-08", "2024-11-08-notes", etc.
    iso = _try_iso_match(stem)
    if iso:
        return iso

    # Natural language: "April-6th-2011-notes", "Nov-8-2024", etc.
    # Preprocess: strip ordinals, dashes/underscores → spaces.
    normalized = _ORDINAL_SUFFIX_RE.sub(r"\1", stem).replace("-", " ").replace("_", " ")

    # Gate: require a complete date pattern. Without this, dateutil would
    # accept any digit-bearing junk and fabricate a date.
    m = _VALID_DATE_RE.search(normalized)
    if not m:
        return None

    try:
        from dateutil import parser as dateutil_parser

        # Parse the matched substring only, no fuzzy mode.
        dt = dateutil_parser.parse(m.group(0))
        return dt.strftime("%Y-%m-%d")
    except (ValueError, OverflowError, ImportError):
        return None
    except Exception:
        # dateutil can raise unexpected exceptions on weird input; treat as no match.
        return None


def _try_frontmatter_date(content: str) -> Optional[str]:
    """Extract date from YAML frontmatter date / created / published field.

    Uses ``str.find`` to locate the closing ``\\n---`` delimiter and slices
    the frontmatter directly. The earlier implementation split the entire
    file into lines just to scan the first handful — wasteful on large
    files. Per PR #1579 review (gemini-code-assist, medium priority).
    """
    if not content:
        return None
    stripped = content.lstrip()
    if not stripped.startswith("---"):
        return None

    # Locate the closing "\n---" without materializing a line-list.
    end_pos = stripped.find("\n---", 3)
    if end_pos == -1:
        return None

    frontmatter_text = stripped[3:end_pos].strip()
    if not frontmatter_text:
        return None

    try:
        import yaml

        data = yaml.safe_load(frontmatter_text)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    for field in ("date", "created", "published"):
        value = data.get(field)
        if value is None:
            continue
        # yaml.safe_load may parse ISO dates as datetime.date/datetime objects directly.
        if hasattr(value, "strftime"):
            return value.strftime("%Y-%m-%d")
        # Otherwise parse via dateutil.
        try:
            from dateutil import parser as dateutil_parser

            dt = dateutil_parser.parse(str(value))
            return dt.strftime("%Y-%m-%d")
        except (ValueError, OverflowError, ImportError):
            continue
        except Exception:
            continue
    return None


def _try_content_body_date(content: str) -> Optional[str]:
    """Scan first ~10 lines of content body for a date.

    Order within the scan:
      1. ISO regex (highest signal)
      2. Slash dates with locale auto-disambiguation (DD/MM vs MM/DD)
      3. dateutil fuzzy for natural-language ("November 8, 2024" etc.)

    Uses ``str.find`` to skip frontmatter and bounded ``str.split(..., 10)``
    to bound the head extraction — never materializes a full line-list on a
    large file. Per PR #1579 review (gemini-code-assist, medium priority).
    """
    if not content:
        return None

    stripped = content.lstrip()

    # Skip frontmatter if present, using ``find`` instead of full split.
    if stripped.startswith("---"):
        end_fm = stripped.find("\n---", 3)
        if end_fm != -1:
            eol = stripped.find("\n", end_fm + 1)
            if eol != -1:
                stripped = stripped[eol + 1 :]

    # Bounded split — maxsplit=10 caps the work to 10 newline scans rather
    # than splitting the entire file just to look at the first 10 lines.
    head = "\n".join(stripped.split("\n", 10)[:10])
    if not head:
        return None

    # 1. ISO regex — explicit, highest confidence.
    iso = _try_iso_match(head)
    if iso:
        return iso

    # 2. Slash dates with locale auto-disambiguation.
    slash_matches = _SLASH_DATE_RE.findall(head)
    if slash_matches:
        # If any first-number > 12, the locale MUST be DD/MM (otherwise that
        # number couldn't be a month). Lock it for ALL dates in this file.
        is_dd_mm = any(int(m[0]) > 12 for m in slash_matches)
        first = slash_matches[0]
        a, b, y = int(first[0]), int(first[1]), int(first[2])
        if y < 100:
            # Two-digit year — stdlib convention: 70-99 → 19xx, 00-69 → 20xx.
            y = 1900 + y if y >= 70 else 2000 + y
        try:
            from datetime import date

            if is_dd_mm:
                return date(y, b, a).isoformat()
            return date(y, a, b).isoformat()
        except (ValueError, TypeError):
            pass  # Fall through to dateutil fuzzy.

    # 3. dateutil natural-language fallback. Strict regex gate first
    # (no fuzzy=True) — without it, dateutil hallucinates dates from any
    # digit-bearing text. The gate requires a complete year+month+day
    # pattern OR a month-name + day + year combination.
    m = _VALID_DATE_RE.search(head)
    if not m:
        return None
    try:
        from dateutil import parser as dateutil_parser

        dt = dateutil_parser.parse(m.group(0))
        return dt.strftime("%Y-%m-%d")
    except (ValueError, OverflowError, ImportError):
        return None
    except Exception:
        return None


def _try_mtime_date(source_file: str) -> Optional[str]:
    """Filesystem mtime → ISO date."""
    try:
        mtime = os.path.getmtime(source_file)
    except (OSError, TypeError):
        return None
    try:
        return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
    except (OSError, ValueError, OverflowError):
        return None


def _extract_content_date(source_file: str, content: str) -> Optional[str]:
    """Extract a content date from source_file or content.

    Returns ISO 'YYYY-MM-DD' string, or None if no date can be determined.
    See module-level comment block for the full hierarchy + design rationale.
    """
    return _extract_content_date_with_source(source_file, content)[0]


def _extract_content_date_with_source(source_file: str, content: str) -> tuple[Optional[str], str]:
    """Return the inferred date and its evidence source, not verified authorship.

    Preserve the existing extraction precedence. ``unknown`` means no date
    was found; callers must not treat filing time as an extracted date.
    """
    # 1. Filename
    result = _try_filename_date(source_file)
    if result:
        return result, "filename"

    # 2. YAML frontmatter
    result = _try_frontmatter_date(content)
    if result:
        return result, "frontmatter"

    # 3. Content body
    result = _try_content_body_date(content)
    if result:
        return result, "body"

    # 4. Filesystem mtime
    result = _try_mtime_date(source_file)
    if result:
        return result, "mtime"

    # 5. Nothing found — caller falls back to filed_at.
    return None, "unknown"


def _build_drawer_metadata(
    wing: str,
    room: str,
    source_file: str,
    chunk_index: int,
    agent: str,
    content: str,
    source_mtime: Optional[float],
    line_start: Optional[int] = None,
    line_end: Optional[int] = None,
    content_date: Optional[str] = None,
    novelty_tag: Optional[str] = None,
    chunk_total: Optional[int] = None,
    content_date_source: Optional[str] = None,
    source_dir_ino: Optional[str] = None,
) -> dict:
    """Build the metadata dict for one drawer without upserting.

    Split out from ``add_drawer`` so ``process_file`` can batch all chunks
    of a file into a single ``collection.upsert`` — one embedding forward
    pass per batch instead of per chunk.

    Tier 6a — ``line_start`` / ``line_end`` are optional 1-indexed line
    numbers in the source file. ``content_date`` is the optional ISO date
    extracted from filename / frontmatter / content body / mtime. When
    passed, they're stored in metadata so closet pointers can carry
    "where in the source" + "when the content is from" info. When omitted
    (legacy callers, pre-Tier-6a drawers), the keys are absent from the
    returned dict and downstream code falls back to ``filed_at`` for the
    date and the 3-segment closet pointer format.

    ``content_date_source`` records which extraction tier supplied the
    date: filename, frontmatter, body, or mtime. A supplied date with no
    recorded source is marked ``unknown``, never inferred retroactively.

    ``source_dir_ino`` — the inode of the directory this file was read
    from, as ``source_identity`` takes it. ``sync`` compares it against the
    inode answering at the moment the verdict is formed, so a volume that is
    away, a volume mounted in its place, and a bind mount over it all fail to
    corroborate a removal. ``None`` when the directory could not be stat'ed,
    and the key is then absent, which leaves that drawer exactly where it
    was.

    ``chunk_total`` — the total number of chunks this mining pass expects
    to write for ``source_file`` (see #21). Every chunk of the same pass
    carries the same value so ``file_already_mined`` can tell "N of N
    batches committed" from "crashed after batch 1 of N", instead of
    treating any surviving drawer with a matching mtime as proof the file
    is fully mined. ``None`` for legacy callers (e.g. ``add_drawer``,
    which is inherently a single atomic write with no partial-batch risk).
    """
    metadata = {
        "wing": wing,
        "room": room,
        "source_file": source_file,
        "chunk_index": chunk_index,
        "added_by": agent,
        "filed_at": datetime.now().isoformat(),
        "normalize_version": NORMALIZE_VERSION,
        "id_recipe": ID_RECIPE,
    }
    if source_mtime is not None:
        metadata["source_mtime"] = source_mtime
    if line_start is not None:
        metadata["line_start"] = line_start
    if line_end is not None:
        metadata["line_end"] = line_end
    if content_date:
        metadata["content_date"] = content_date
        metadata["content_date_source"] = content_date_source or "unknown"
    if chunk_total is not None:
        metadata["chunk_total"] = chunk_total
    if source_dir_ino:
        metadata["source_dir_ino"] = source_dir_ino
    metadata["hall"] = detect_hall(content)
    entities = _extract_entities_for_metadata(content)
    if entities:
        metadata["entities"] = entities
    if novelty_tag is not None:
        metadata["novelty_tag"] = novelty_tag
    return metadata


def add_drawer(
    collection, wing: str, room: str, content: str, source_file: str, chunk_index: int, agent: str
):
    """Add one drawer to the palace.

    Returns a dict ``{"id": drawer_id, "warnings": [...]}``. ``warnings``
    is a list of human-readable strings — empty when the room is one of
    the canonical 7 (see ``mempalace.room_taxonomy``). Per #86 a non-
    canonical room is accepted and surfaced via the warning instead of
    rejected at the backend.
    """
    from .novelty_wiring import compute_novelty_tag
    from .room_taxonomy import validate_room

    drawer_id = make_drawer_id_from_chunk(wing, room, source_file, chunk_index)
    try:
        source_mtime = os.path.getmtime(source_file)
    except OSError:
        source_mtime = None
    novelty_tag = compute_novelty_tag(collection, wing, room, content)
    # An external caller's drawer names a source file the same way a mined one
    # does, and ``sync`` decides both by the same rule (#2320).
    source_dir_ino = source_directory_identity(source_file)
    metadata = _build_drawer_metadata(
        wing,
        room,
        source_file,
        chunk_index,
        agent,
        content,
        source_mtime,
        novelty_tag=novelty_tag,
        source_dir_ino=source_dir_ino,
    )
    collection.upsert(
        documents=[content],
        ids=[drawer_id],
        metadatas=[metadata],
    )
    return {"id": drawer_id, "warnings": validate_room(room)}


def add_drawers(collection, wing, room, chunks, source_file, agent):
    """Batch-insert multiple drawers in one ChromaDB call per sub-batch.

    Collects all chunks into batch lists and upserts them in groups of
    ``DRAWER_UPSERT_BATCH_SIZE`` (alias of ``CHROMA_BATCH_LIMIT``, kept
    so existing fork tests that ``monkeypatch.setattr(miner,
    "DRAWER_UPSERT_BATCH_SIZE", N)`` still drive the sub-batch loop).
    Returns ``(drawers_added, batch_ids, warnings)`` where ``warnings``
    is a list of room-taxonomy warning strings (empty when ``room`` is
    canonical; see ``mempalace.room_taxonomy``). The room is shared
    across every chunk in a batch, so a single warning per call is
    sufficient — no per-drawer fan-out.
    """
    from .novelty_wiring import compute_novelty_tag
    from .room_taxonomy import validate_room

    warnings = validate_room(room)
    try:
        source_mtime = os.path.getmtime(source_file)
    except OSError:
        source_mtime = None

    joined_content = "".join(c["content"] for c in chunks)
    file_content_date = _extract_content_date(source_file, joined_content)
    file_novelty_tag = (
        compute_novelty_tag(collection, wing, room, joined_content) if chunks else None
    )

    batch_docs = []
    batch_ids = []
    batch_metas = []

    for chunk in chunks:
        drawer_id = f"drawer_{wing}_{room}_{hashlib.sha256((source_file + str(chunk['chunk_index'])).encode()).hexdigest()[:24]}"
        metadata = _build_drawer_metadata(
            wing,
            room,
            source_file,
            chunk["chunk_index"],
            agent,
            chunk["content"],
            source_mtime,
            line_start=chunk.get("line_start"),
            line_end=chunk.get("line_end"),
            content_date=file_content_date,
            novelty_tag=file_novelty_tag,
        )
        batch_docs.append(chunk["content"])
        batch_ids.append(drawer_id)
        batch_metas.append(metadata)

    if not batch_docs:
        return 0, [], warnings

    drawers_added = 0
    for i in range(0, len(batch_docs), DRAWER_UPSERT_BATCH_SIZE):
        collection.upsert(
            documents=batch_docs[i : i + DRAWER_UPSERT_BATCH_SIZE],
            ids=batch_ids[i : i + DRAWER_UPSERT_BATCH_SIZE],
            metadatas=batch_metas[i : i + DRAWER_UPSERT_BATCH_SIZE],
        )
        drawers_added += len(batch_docs[i : i + DRAWER_UPSERT_BATCH_SIZE])

    return drawers_added, batch_ids, warnings


# =============================================================================
# PROCESS ONE FILE
# =============================================================================


def _prefetched_as_mined(source_file: str, mined_mtimes: Optional[dict]) -> bool:
    """True when the prefetched groups prove ``file_already_mined()`` would
    return True: a complete group's stored mtime matches the file's on-disk
    mtime within the same 1 ms tolerance. False means "ask the palace", never
    "not mined".
    """
    if not mined_mtimes:
        return False
    stored = mined_mtimes.get(source_file)
    if not stored:
        return False
    try:
        current_mtime = os.path.getmtime(source_file)
    except OSError:
        return False
    return any(abs(mtime - current_mtime) < 0.001 for mtime in stored)


def process_file(
    filepath: Path,
    project_path: Path,
    collection,
    wing: str,
    rooms: list,
    agent: str,
    dry_run: bool,
    closets_col=None,
    chunk_size: int = None,
    chunk_overlap: int = None,
    min_chunk_size: int = None,
    max_chunks_per_file: Optional[int] = None,
    room_resolver: Optional[callable] = None,
    mined_mtimes: Optional[dict] = None,
) -> tuple:
    """Read, chunk, route, and file one file.

    Returns ``(drawer_count, room_name, skip_reason)``. ``skip_reason`` is
    ``None`` on success and on every non-chunk-cap skip path: already
    filed (pre- or post-lock re-check), unreadable (``OSError``), or
    too-short content (below ``min_chunk_size``). It is ``"chunk_cap"``
    when the per-file chunk cap aborted the file. Callers use the tag to
    surface a separate counter in the mine summary (see #1455). It is
    ``"purge_failed"`` when the stale-drawer purge raised: the file was not
    mined, and the mine counts it as an error rather than a skip.

    ``mined_mtimes`` is :func:`prefetch_complete_mtimes`'s map for this
    mine. A file it proves already filed is skipped without querying the
    palace; any other file goes through ``file_already_mined()``.
    """
    effective_min = min_chunk_size if min_chunk_size is not None else MIN_CHUNK_SIZE

    # Skip if already filed
    source_file = str(filepath)
    if not dry_run and (
        _prefetched_as_mined(source_file, mined_mtimes)
        or file_already_mined(collection, source_file, check_mtime=True)
    ):
        return 0, "general", None

    read_result = _read_text_no_follow(filepath, project_path)
    if read_result is None:
        return 0, "general", None
    content, read_mtime = read_result

    content = content.strip()
    if len(content) < effective_min:
        return 0, "general", None

    room = detect_room(filepath, content, rooms, project_path)
    if room_resolver is not None:
        room = room_resolver(room)
    chunks = chunk_text(
        content,
        source_file,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        min_chunk_size=min_chunk_size,
    )

    effective_cap = _resolve_max_chunks_per_file(max_chunks_per_file)
    if effective_cap > 0 and len(chunks) > effective_cap:
        # Skip notice goes to stderr alongside the existing symlink-skip
        # warning style (see ``scan_project``'s ``SKIP: <rel> (symlink)``
        # line). This keeps ``mempalace mine ... > out.log 2> err.log``
        # piping coherent: degraded outcomes on stderr, progress on stdout.
        print(
            f"  ! [skip] {filepath.name[:50]:50} produced {len(chunks)} chunks "
            f"(> {effective_cap}); raise via --max-chunks-per-file or "
            f"MEMPALACE_MAX_CHUNKS_PER_FILE (set 0 to disable), or add to "
            f"SKIP_FILENAMES if this is a generated artifact",
            file=sys.stderr,
        )
        return 0, room, "chunk_cap"

    if dry_run:
        print(f"    [DRY RUN] {filepath.name} -> room:{room} ({len(chunks)} drawers)")
        return len(chunks), room, None

    # Lock this file so concurrent agents don't interleave delete+insert.
    # Without the lock, two agents can both pass file_already_mined(),
    # both delete, and both insert — creating duplicates or losing data.
    with mine_lock(source_file):
        # Re-check after acquiring lock — another agent may have just finished
        if file_already_mined(collection, source_file, check_mtime=True):
            return 0, room, None

        # Purge stale drawers for this file before re-inserting the fresh chunks.
        # Converts modified-file re-mines from upsert-over-existing-IDs (which hits
        # hnswlib's thread-unsafe updatePoint path and can segfault on macOS ARM
        # with chromadb 0.6.3) into a clean delete+insert, bypassing the update
        # path entirely.
        #
        # A failed purge must abort this file's mine attempt rather than fall
        # through to upsert: proceeding would either leave stale tail entries
        # as permanent orphans (old chunk count > new) or silently overwrite
        # only the overlapping chunk_index positions (not a real re-mine) --
        # see #23. Returning here (without touching source_mtime/chunk_total)
        # leaves the old drawers' stored mtime untouched, so the next mine
        # still sees a mismatch against the current on-disk mtime and retries.
        #
        # It is a failure, not a skip: tagged so the mine counts it as an
        # error and does not report success.
        #
        # Judged-class keys survive the rebuild (#639); see _purge_for_rebuild.
        # A failed read aborts like a failed purge, so a flag is never dropped.
        try:
            judged = _purge_for_rebuild(collection, source_file, wing, room, chunks)
        except Exception as exc:
            print(
                f"  ! [error] {filepath.name[:50]:50} stale-drawer purge failed "
                f"({exc!r}); leaving existing drawers untouched, will retry "
                f"on the next mine",
                file=sys.stderr,
            )
            logger.debug("Stale-drawer purge failed for %s", source_file, exc_info=True)
            return 0, room, "purge_failed"

        # Batch chunks into bounded upserts so the embedding model sees many
        # chunks per forward pass without building one huge Chroma/SQLite
        # request for pathological files. A bad chunk can fail its sub-batch;
        # that is the deliberate trade-off for amortizing embedding overhead.
        from .room_taxonomy import validate_room

        room_warnings = validate_room(room)
        for _w in room_warnings:
            logger.warning("room taxonomy: %s (source=%s)", _w, source_file)

        # source_mtime is the mtime paired with the content actually read
        # above (from _read_text_no_follow's own fstat), not a fresh re-stat
        # here -- see #22. Re-statting separately can observe a file that was
        # appended to between the read and this point, stamping drawers with
        # an mtime that doesn't match what was actually chunked; the next
        # mine's freshness check then sees stored-mtime == current-disk-mtime
        # and silently, permanently skips the appended tail.
        source_mtime = read_mtime

        # Which directory this file is being read from, taken as its inode
        # so ``sync`` can ask the same question later. Nothing is written to
        # the source tree for this. A directory that cannot be stat'ed answers
        # None and the drawers carry no identity, which is what every drawer
        # filed before this looked like.
        source_dir_ino = source_directory_identity(filepath)

        # Tier 6a content-date: extract once per file (not per chunk) and
        # share across all chunks. Reads filename / frontmatter / content /
        # mtime hierarchy. Returns None when nothing usable found → caller
        # falls back to filed_at downstream.
        file_content_date, file_content_date_source = _extract_content_date_with_source(
            source_file, content
        )

        from .novelty_wiring import compute_novelty_tag

        file_novelty_tag = compute_novelty_tag(collection, wing, room, content)

        drawers_added = 0
        all_metas: list = []
        written_ids: list = []
        upserts_tried = 0  # spec rule 6: no cleanup before this run's first write
        try:
            for batch_start in range(0, len(chunks), DRAWER_UPSERT_BATCH_SIZE):
                batch_docs: list = []
                batch_ids: list = []
                batch_metas: list = []
                for chunk in chunks[batch_start : batch_start + DRAWER_UPSERT_BATCH_SIZE]:
                    drawer_id = make_drawer_id_from_chunk(
                        wing, room, source_file, chunk["chunk_index"]
                    )
                    batch_docs.append(chunk["content"])
                    batch_ids.append(drawer_id)
                    batch_metas.append(
                        _build_drawer_metadata(
                            wing,
                            room,
                            source_file,
                            chunk["chunk_index"],
                            agent,
                            chunk["content"],
                            source_mtime,
                            line_start=chunk.get("line_start"),
                            line_end=chunk.get("line_end"),
                            content_date=file_content_date,
                            novelty_tag=file_novelty_tag,
                            chunk_total=len(chunks),
                            content_date_source=file_content_date_source,
                            source_dir_ino=source_dir_ino,
                        )
                    )
                assert_no_collisions(list(zip(batch_ids, batch_metas)), collection)
                batch_metas = carry_from_snapshot(judged, batch_ids, batch_docs, batch_metas)
                # recorded before the call (a batch that raised may have written part of itself), and only
                # the ids absent before it: a row an earlier run stored under one of them is not this run's to
                # delete (Sen 00:15, xreview r1 on #815)
                present = _present_ids(collection, batch_ids, source_file)
                written_ids.extend(i for i in batch_ids if i not in present)
                upserts_tried += 1
                _upsert_over_kept(
                    collection, judged, batch_ids, batch_docs, batch_metas, source_file
                )
                drawers_added += len(batch_docs)
                all_metas.extend(batch_metas)
        except Exception:
            # A successful earlier batch has the source's current mtime (and
            # often chunk_total). Leaving those drawers behind would make the
            # next run skip this incomplete rebuild when chunk_total is absent
            # on legacy rows, and would leave partial content searchable until
            # the next mine. The source lock prevents this cleanup from
            # deleting another miner's work for the same file. (#2122) A
            # judged row stays (see _purge_failed_write).
            if upserts_tried:
                _purge_failed_write(collection, source_file, written_ids, closets_col, len(chunks))
            raise

        # Build closet — the searchable index pointing to these drawers.
        # Purge unconditionally: the old drawers this closet pointed at were
        # already deleted above regardless of how many chunks survived this
        # pass's own length filter, so a re-mine that ends up with zero filed
        # drawers must still end up with zero closets, not stale ones
        # dangling on deleted drawer IDs (see #24). Only the closet
        # rebuild itself is conditional on there being new drawers to point at.
        if closets_col:
            purge_file_closets(closets_col, source_file)
        if closets_col and drawers_added > 0:
            drawer_ids = [
                make_drawer_id_from_chunk(wing, room, source_file, c["chunk_index"]) for c in chunks
            ]
            closet_lines = build_closet_lines(
                source_file,
                drawer_ids,
                content,
                wing,
                room,
                drawer_metas=all_metas,
            )
            closet_id_base = (
                f"closet_{wing}_{room}_{hashlib.sha256(source_file.encode()).hexdigest()[:24]}"
            )
            entities = _extract_entities_for_metadata(content)
            closet_meta = {
                "wing": wing,
                "room": room,
                "source_file": source_file,
                "drawer_count": drawers_added,
                "filed_at": datetime.now().isoformat(),
                "normalize_version": NORMALIZE_VERSION,
            }
            if entities:
                closet_meta["entities"] = entities
            upsert_closet_lines(closets_col, closet_id_base, closet_lines, closet_meta)

    return drawers_added, room, None


# =============================================================================
# PARALLEL-PREPARE / SERIAL-WRITE SPLIT
# =============================================================================
#
# ``process_file`` (above) is the sequential one-shot path and stays the
# canonical implementation for ``workers <= 1``. For ``workers > 1`` the
# work is split into two halves so a ThreadPoolExecutor can run the
# read-only / CPU-bound prep concurrently while the embedding write stays
# strictly serial on the main thread.
#
# The correctness invariant: embedding happens inside
# ``collection.upsert(documents=...)`` (the backend embeds documents on
# write). Keeping every ``upsert`` on the main thread therefore keeps the
# ONNX / encoder path single-threaded regardless of worker count — the
# thread-safety gate from issue #330. Threads only do the embedding-free
# prep (read, route, chunk, id-compute), which is where a cold mine spends
# its CPU on a multi-core box.


def _report_legacy(n: int, source_file: str) -> int:
    """Log ``n``, the legacy rows under this source's redacted form with no source_key (counted before any delete):
    they are kept, since any file whose path redacts the same could own them (Sen 02:41). The log names the key,
    never the path."""
    if n:
        logger.warning(
            "%d legacy row(s) under a redacted path with no source_key kept for source key %s: written before "
            "source keys, their file is unknown; never deleted by guess",
            n,
            source_key(source_file)[:16],
        )
    return n


def _purge_source(collection, source_file: str, spare=(), judged=None) -> None:
    """Delete the source's rows by literal reads only: one delete where ``source_key`` is its key (always issued, so
    a backend whose delete fails fails the purge, as main's literal delete did), then the rows under its literal
    path with no key, by id, as main deletes them (Sen 02:41). A row of another file has another key and stays.

    With ``spare`` (ids), the rows read are deleted by id, less those: the rebuild's judged drawers that the fresh
    chunks reuse stay until their own batch replaces them (:func:`_upsert_over_kept`, Flow 57ff65be).

    With ``judged`` (the rebuild's snapshot of the source's judged rows), a row the snapshot read as unjudged is
    deleted only while it still holds no judgment (:func:`_delete_unjudged`): a verdict triage commits after the
    snapshot read stays with its drawer. A row the snapshot read as judged goes as before, unless spared."""
    # every read first: a failed read raises before anything is deleted (xreview r3 on #815)
    ids = source_row_ids(collection, source_file)
    legacy = legacy_stored_form_count(collection, source_file)
    if judged is not None and not ids:
        # nothing read to spare: the one keyed delete is still issued, so a failing backend fails the purge
        collection.delete(where={"source_key": source_key(source_file)})
    elif judged is not None:
        # the conditional delete first: on a backend whose delete_where_keys_absent reads, then deletes, a failed
        # read raises before any row is gone, so the judged rows are not deleted by id ahead of it
        _delete_unjudged(collection, [i for i in ids if i not in judged])
        _delete_ids(collection, [i for i in ids if i in judged and i not in spare])
    elif spare:
        _delete_ids(collection, [i for i in ids if i not in spare])
    else:
        collection.delete(where={"source_key": source_key(source_file)})
        _delete_ids(collection, ids)
    _report_legacy(legacy, source_file)


def _upsert_over_kept(
    collection, judged: dict, ids: list, documents: list, metadatas: list, source_file
) -> None:
    """One write batch. A judged drawer the rebuild kept (``judged`` holds it and this batch reuses its id) is
    deleted just before the upsert that replaces it, so the fresh row holds no key of the old one (an upsert merges
    metadata on chroma), and is put back from the snapshot when that upsert raises: the verdict is never only in
    memory across a failed write (Flow 57ff65be; CodeRabbit 6512372623 on #822). On a backend that carries in place
    ``judged`` is empty and this is the plain upsert."""
    kept = [i for i in ids if i in judged]
    _delete_ids(collection, kept)
    try:
        collection.upsert(documents=documents, ids=ids, metadatas=metadatas)
    except Exception:
        if kept:
            try:
                _delete_ids(collection, kept)  # a part the failed call wrote
                collection.upsert(
                    documents=[judged[i][0] for i in kept],
                    ids=kept,
                    metadatas=[judged[i][1] for i in kept],
                )
            except Exception:
                logger.warning(
                    "Failed to put back %d judged drawer(s) of %s after upsert error; their verdicts are lost",
                    len(kept),
                    source_file,
                    exc_info=True,
                )
        raise


def _delete_ids(collection, ids: list) -> None:
    """Delete ``ids`` in one call, as main deletes a source's rows (its literal-path delete, the judged rebuild's
    stale ids): a delete that fails leaves them all, so a judged snapshot taken before is never half used
    (CodeRabbit 5054363014)."""
    if ids:
        collection.delete(ids=list(ids))


def _delete_unjudged(collection, ids: list) -> None:
    """Delete each of ``ids`` that still holds no judgment (none of ``JUDGED_KEYS``), tested by the delete itself
    where the backend can (postgres: one conditional DELETE), so a verdict triage commits after the caller's read
    is never deleted with its drawer (CodeRabbit 6513966476 on #822). A collection without the method is read,
    then deleted by id."""
    if not ids:
        return
    conditional = getattr(collection, "delete_where_keys_absent", None)
    if conditional is not None:
        conditional(list(ids), JUDGED_KEYS)
    else:
        _delete_ids(collection, _unjudged(collection, ids))


def _unjudged(collection, ids: list) -> list:
    """The ids among ``ids`` whose stored row holds no judgment (none of ``JUDGED_KEYS``). Raises when the
    answer does not line up, so a failed read spares every row."""
    if not ids:
        return []
    got = collection.get(ids=list(ids), include=["metadatas"])
    rids = got.get("ids") or []
    metas = got.get("metadatas") or []
    if len(rids) != len(metas):
        raise ValueError("unjudged: metadata does not line up with ids")
    return [i for i, m in zip(rids, metas) if not any(k in (m or {}) for k in JUDGED_KEYS)]


def _unstamped(collection, ids: list) -> list:
    """The ids among ``ids`` whose stored row has no ``chunk_total``. Raises when the answer does not line up, so
    a failed read stamps nothing."""
    if not ids:
        return []
    got = collection.get(ids=list(ids), include=["metadatas"])
    rids = got.get("ids") or []
    metas = got.get("metadatas") or []
    if len(rids) != len(metas):
        raise ValueError("unstamped: metadata does not line up with ids")
    return [i for i, m in zip(rids, metas) if (m or {}).get("chunk_total") is None]


def _purge_unjudged_source(collection, source_file: str) -> None:
    """:func:`_purge_source` for a failed write: the source's rows by the same literal reads, by id, sparing a row
    that holds a judgment (Sen 19:1x on #822). Every read first: a failed read deletes nothing (xreview r3 on
    #815)."""
    ids = source_row_ids(collection, source_file)
    legacy = legacy_stored_form_count(collection, source_file)
    _delete_unjudged(collection, ids)
    _report_legacy(legacy, source_file)


def _present_ids(collection, ids: list, source_file: str) -> set:
    """The ids of ``ids`` already stored, read before a batch's upsert so failed-write cleanup deletes only what
    this run created. A failed read does not fail the write (spec rule 6; CodeRabbit 6513688413 on #822): on a
    delete-and-reinsert rebuild the judged snapshot lives only in memory until the upsert, so raising here lost it.
    Every id of the batch then counts as this run's, which deletes nothing more: the cleanup deletes only unjudged
    rows by id, and its source purge deletes every unjudged row of the file anyway."""
    try:
        return set(collection.get(ids=ids, include=[])["ids"])
    except Exception:
        logger.warning(
            "New-id read failed for %s; counting every id of the batch as this run's",
            source_file,
            exc_info=True,
        )
        return set()


def _purge_failed_write(
    collection, source_file: str, written_ids: list, closets_col=None, chunk_total=None
) -> None:
    """Compensation for a write whose upsert raised, on both write paths (row 4edd1f72).

    The ids this run created go first, then the source's other rows (literal ``source_key``, then keyless rows
    under the literal path), then its closets; each step logs and goes on when it fails. A row that holds a
    judgment stays (Sen 19:1x, CodeRabbit 5058461646 on #822): the verdict lives only on its drawer, so the
    retry could not recreate it, and on a backend that rewrites reused rows in place (postgres) the drawer is
    the one triage judged. Unjudged stale content is still purged, so no mixed unjudged rows are left, and
    ``chunk_total`` keeps an incomplete file eligible for the retry either way: each row the cleanup keeps gets
    a ``chunk_total`` in place when it has none, judgment untouched: this attempt's count, raised above the number
    of rows kept when they are as many, so a kept legacy row never makes the incomplete file look mined (CodeRabbit
    5058812931 and 6513304984 on #822, row 550b28ca). A kept row that already has a
    ``chunk_total`` keeps it: that total belongs to the revision that wrote the row, and this attempt's count could
    certify a different revision (spec rule 5, docs/superpowers/specs/2026-12-25-closet-ownership-design.md). The
    closets go only when the file is left eligible for a retry (spec rule 7)."""
    if written_ids:
        try:
            _delete_unjudged(collection, written_ids)
        except Exception:
            logger.warning(
                "Failed to delete this run's drawers by id after upsert error for %s",
                source_file,
                exc_info=True,
            )
    try:
        _purge_unjudged_source(collection, source_file)
    except Exception:
        logger.warning(
            "Failed to clean partial drawers after upsert error for %s",
            source_file,
            exc_info=True,
        )
    if chunk_total:
        try:
            kept = source_row_ids(collection, source_file)
            unstamped = _unstamped(collection, kept)
            if unstamped:
                # above the number of rows kept, so they can never add up to a complete file (spec rule 5)
                total = max(chunk_total, len(kept) + 1)
                collection.update(
                    ids=unstamped, metadatas=[{"chunk_total": total} for _ in unstamped]
                )
        except Exception:
            logger.warning(
                "Failed to mark kept drawers incomplete after upsert error for %s",
                source_file,
                exc_info=True,
            )
    if closets_col:
        # spec rule 7 (CodeRabbit 6513688413 on #822): a file the cleanup leaves looking mined gets no retry to
        # rebuild its closets, so it keeps them; they index the drawers it kept. A failed read purges, as before.
        try:
            still_mined = file_already_mined(collection, source_file, check_mtime=True)
        except Exception:
            still_mined = False
        if still_mined:
            logger.debug("Kept closets of %s: the failed write left it looking mined", source_file)
        else:
            purge_file_closets(closets_col, source_file)


def _purge_for_rebuild(collection, source_file: str, wing: str, room: str, chunks: list) -> dict:
    """Clear a changed source's stale drawers before its fresh chunks go in; the judged snapshot to carry.

    On a backend whose upsert carries the judged keys stored at write time (postgres: inside its
    INSERT ... ON CONFLICT), only the source's drawers the fresh chunks do not reuse are deleted, and the
    rest are rewritten in place by the upsert, which carries their verdicts atomically: a triage write
    made while the mine runs is neither undone nor lost (xreview r1 of #752). Elsewhere every drawer of
    the source is deleted, as before, after its judged rows are read (:func:`snapshot_judged`) to be
    carried onto the fresh chunks, except a judged drawer whose id the fresh chunks reuse: it stays
    until its own batch replaces it, and is put back if that batch fails (:func:`_upsert_over_kept`,
    Flow 57ff65be), so a failed write never leaves its verdict only in memory. A verdict written
    between that read and the insert is the stated bound of those backends' non-atomic carry. Any
    failed or incomplete read raises before anything is deleted.

    The source's drawers are found by literal reads only (:func:`mempalace.backends.judged.source_row_ids`):
    those with its ``source_key``, and those under its literal path with no key, as main. A file whose path the
    write boundary rewrote loses its obsolete rows too; a row of another file has another key. Legacy rows under
    a redacted form with no key are counted and logged, never deleted (Sen 02:41)."""
    if getattr(collection, "_upsert_carries_judged", False):
        keep = {
            make_drawer_id_from_chunk(wing, room, source_file, c["chunk_index"]) for c in chunks
        }
        stale = [i for i in source_row_ids(collection, source_file) if i not in keep]
        # read before the delete, as every read
        legacy = legacy_stored_form_count(collection, source_file)
        _delete_ids(collection, stale)
        _report_legacy(legacy, source_file)
        return {}
    # keyed by id: only the source's fresh ids read it, so a row of another file found here carries nothing
    judged = snapshot_judged(collection, {"source_key": source_key(source_file)})
    for rid, row in snapshot_judged(collection, {"source_file": source_file}).items():
        judged.setdefault(rid, row)
    # a judged drawer the fresh chunks reuse stays until its batch replaces it (Flow 57ff65be): the snapshot alone
    # lived only in memory, so a write that failed first lost the verdict; one whose chunk is gone goes, as before
    reused = {make_drawer_id_from_chunk(wing, room, source_file, c["chunk_index"]) for c in chunks}
    _purge_source(collection, source_file, spare={i for i in judged if i in reused}, judged=judged)
    return judged


class _PreparedFile:
    """Result of :func:`_prepare_file` — everything the serial write needs.

    Holds only embedding-free, read-only computation: the file content,
    its routed room, the chunk list, and the filesystem-derived
    ``source_mtime`` / ``content_date``. The novelty tag, metadata build,
    collision scan, ``upsert`` and closet build are deliberately NOT here —
    they touch the backend (shared mutable state) and run serially in
    :func:`_write_prepared`.
    """

    __slots__ = ("filepath", "content", "room", "chunks", "source_mtime", "content_date")

    def __init__(self, filepath, content, room, chunks, source_mtime, content_date):
        self.filepath = filepath
        self.content = content
        self.room = room
        self.chunks = chunks
        self.source_mtime = source_mtime
        self.content_date = content_date


def _prepare_file(
    filepath: Path,
    project_path: Path,
    rooms: list,
    chunk_size: int = None,
    chunk_overlap: int = None,
    min_chunk_size: int = None,
    max_chunks_per_file: Optional[int] = None,
    room_resolver: Optional[callable] = None,
) -> tuple:
    """Thread-safe, embedding-free prep half of :func:`process_file`.

    Reads the file, routes it to a room, chunks it, and resolves the
    filesystem-derived dates — none of which touch the backend or embed
    anything, so this is safe to run across a ThreadPoolExecutor.

    Returns ``(prepared, skip_reason)`` where ``prepared`` is a
    :class:`_PreparedFile` on success or ``None`` on a skip (unreadable,
    too short, empty after chunking, or over the chunk cap). ``skip_reason``
    mirrors :func:`process_file`: ``None`` for ordinary skips, ``"chunk_cap"``
    when the per-file chunk cap aborted the file.

    The already-mined check is intentionally NOT done here — it queries the
    backend and must run under ``mine_lock`` in the serial write half, so
    it is performed in :func:`_write_prepared` exactly as ``process_file``
    does.
    """
    effective_min = min_chunk_size if min_chunk_size is not None else MIN_CHUNK_SIZE
    source_file = str(filepath)

    # The reader of process_file: no link is followed, and the mtime comes from
    # the fstat of the file it read. A stat after chunking would stamp text
    # appended in between as mined, and no later mine would read it (#22).
    read_result = _read_text_no_follow(filepath, project_path)
    if read_result is None:
        return None, None
    content, source_mtime = read_result

    content = content.strip()
    if len(content) < effective_min:
        return None, None

    room = detect_room(filepath, content, rooms, project_path)
    if room_resolver is not None:
        room = room_resolver(room)
    chunks = chunk_text(
        content,
        source_file,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        min_chunk_size=min_chunk_size,
    )

    effective_cap = _resolve_max_chunks_per_file(max_chunks_per_file)
    if effective_cap > 0 and len(chunks) > effective_cap:
        print(
            f"  ! [skip] {filepath.name[:50]:50} produced {len(chunks)} chunks "
            f"(> {effective_cap}); raise via --max-chunks-per-file or "
            f"MEMPALACE_MAX_CHUNKS_PER_FILE (set 0 to disable), or add to "
            f"SKIP_FILENAMES if this is a generated artifact",
            file=sys.stderr,
        )
        return None, "chunk_cap"

    if not chunks:
        return None, None

    content_date = _extract_content_date(source_file, content)

    return (
        _PreparedFile(filepath, content, room, chunks, source_mtime, content_date),
        None,
    )


def _write_prepared(
    prepared: "_PreparedFile",
    collection,
    wing: str,
    agent: str,
    closets_col=None,
) -> tuple:
    """Serial, main-thread write half of :func:`process_file`.

    Performs the embedding write for a single already-prepared file, in the
    broad order ``process_file`` uses once it has chunks in hand: already-mined
    skip check, ``mine_lock``, post-lock re-check, stale-drawer purge, novelty
    tag, batched ``assert_no_collisions`` + ``collection.upsert``, then the
    closet build. A batch whose upsert raises is cleaned up as in
    ``process_file`` (row 4edd1f72, :func:`_purge_failed_write`): the ids
    this run created, then the source's other rows, then its closets, a
    judged row always kept, and the error is raised; every drawer carries
    ``chunk_total``. It still
    differs in one way: on success the closets are purged only when new
    drawers went in.

    MUST be called from a single thread (the main thread). Every embedding
    forward pass happens inside the ``upsert`` calls below, so serializing
    this keeps the encoder single-threaded (issue #330).

    Returns ``(drawer_count, room)`` mirroring the success contract of
    ``process_file``; ``drawer_count == 0`` means the post-lock re-check
    found the file already filed by a peer.
    """
    source_file = str(prepared.filepath)
    room = prepared.room
    content = prepared.content
    chunks = prepared.chunks

    # Skip if already filed (matches process_file's pre-lock check).
    if file_already_mined(collection, source_file, check_mtime=True):
        return 0, room

    with mine_lock(source_file):
        # Re-check after acquiring lock — another agent may have just finished.
        if file_already_mined(collection, source_file, check_mtime=True):
            return 0, room

        # Read the judged-class keys before the purge and carry them onto the
        # fresh rows (#639), as process_file does. Without the snapshot the
        # purge would drop every flag, so a failed read leaves the stored
        # drawers as they are; their old mtime makes the next mine retry.
        try:
            judged = _purge_for_rebuild(collection, source_file, wing, room, chunks)
        except Exception as exc:
            print(
                f"  ! [error] {prepared.filepath.name[:50]:50} judged-key read or purge failed "
                f"({exc!r}); leaving existing drawers untouched, will retry "
                f"on the next mine",
                file=sys.stderr,
            )
            logger.debug("Judged-key read failed for %s", source_file, exc_info=True)
            return 0, room

        from .room_taxonomy import validate_room

        room_warnings = validate_room(room)
        for _w in room_warnings:
            logger.warning("room taxonomy: %s (source=%s)", _w, source_file)

        from .novelty_wiring import compute_novelty_tag

        file_novelty_tag = compute_novelty_tag(collection, wing, room, content)

        drawers_added = 0
        all_metas: list = []
        written_ids: list = []
        upserts_tried = 0  # spec rule 6: no cleanup before this run's first write
        try:
            for batch_start in range(0, len(chunks), DRAWER_UPSERT_BATCH_SIZE):
                batch_docs: list = []
                batch_ids: list = []
                batch_metas: list = []
                for chunk in chunks[batch_start : batch_start + DRAWER_UPSERT_BATCH_SIZE]:
                    drawer_id = make_drawer_id_from_chunk(
                        wing, room, source_file, chunk["chunk_index"]
                    )
                    batch_docs.append(chunk["content"])
                    batch_ids.append(drawer_id)
                    batch_metas.append(
                        _build_drawer_metadata(
                            wing,
                            room,
                            source_file,
                            chunk["chunk_index"],
                            agent,
                            chunk["content"],
                            prepared.source_mtime,
                            line_start=chunk.get("line_start"),
                            line_end=chunk.get("line_end"),
                            content_date=prepared.content_date,
                            novelty_tag=file_novelty_tag,
                            chunk_total=len(chunks),
                        )
                    )
                assert_no_collisions(list(zip(batch_ids, batch_metas)), collection)
                batch_metas = carry_from_snapshot(judged, batch_ids, batch_docs, batch_metas)
                # recorded before the call, and only the ids absent before it, as in process_file
                present = _present_ids(collection, batch_ids, source_file)
                written_ids.extend(i for i in batch_ids if i not in present)
                upserts_tried += 1
                _upsert_over_kept(
                    collection, judged, batch_ids, batch_docs, batch_metas, source_file
                )
                drawers_added += len(batch_docs)
                all_metas.extend(batch_metas)
        except Exception:
            # The same compensation as process_file (row 4edd1f72): an earlier
            # batch's drawers carry the source's current mtime, so left behind
            # they would let the next mine take the incomplete file as mined.
            # The source lock keeps this from reaching another miner's work.
            if upserts_tried:
                _purge_failed_write(collection, source_file, written_ids, closets_col, len(chunks))
            raise

        if closets_col and drawers_added > 0:
            drawer_ids = [
                make_drawer_id_from_chunk(wing, room, source_file, c["chunk_index"]) for c in chunks
            ]
            closet_lines = build_closet_lines(
                source_file,
                drawer_ids,
                content,
                wing,
                room,
                drawer_metas=all_metas,
            )
            closet_id_base = (
                f"closet_{wing}_{room}_{hashlib.sha256(source_file.encode()).hexdigest()[:24]}"
            )
            entities = _extract_entities_for_metadata(content)
            closet_meta = {
                "wing": wing,
                "room": room,
                "source_file": source_file,
                "drawer_count": drawers_added,
                "filed_at": datetime.now().isoformat(),
                "normalize_version": NORMALIZE_VERSION,
            }
            if entities:
                closet_meta["entities"] = entities
            purge_file_closets(closets_col, source_file)
            upsert_closet_lines(closets_col, closet_id_base, closet_lines, closet_meta)

    return drawers_added, room


# =============================================================================
# SCAN PROJECT
# =============================================================================


def _skip(message: str, explain: bool) -> bool:
    """Emit a ``SKIP:`` line when the caller asked for one, and return False.

    ``scan_project`` walks thousands of files, so its filename/extension/
    gitignore rejections are deliberately silent — a per-file line per
    ignored artifact would bury the mine output. A caller that named ONE
    file has no such problem and every reason to be told why nothing
    happened, so ``scan_single_file`` turns the same lines on.
    """
    if explain:
        try:
            print(f"  SKIP: {message}", file=sys.stderr)
        except OSError:
            pass
    return False


def file_passes_scan_gates(
    filepath: Path,
    project_path: Path,
    *,
    matchers: list = None,
    include_paths: set = None,
    exclude_matcher=None,
    explain: bool = False,
) -> bool:
    """Decide whether one candidate file may be mined.

    Extracted verbatim from :func:`scan_project`'s walk so that a mine of a
    single named file applies exactly the same gates as that file would meet
    inside a directory walk — there is no second policy to drift out of sync.

    ``matchers`` is the ancestor-ordered list of active ``.gitignore``
    matchers (empty disables the gitignore gate, which is what
    ``--no-gitignore`` does). ``explain`` makes the otherwise-silent
    rejections print a ``SKIP:`` line.
    """
    matchers = matchers or []
    include_paths = include_paths or set()
    force_include = is_force_included(filepath, project_path, include_paths)
    exact_force_include = is_exact_force_include(filepath, project_path, include_paths)

    if not force_include and filepath.name in SKIP_FILENAMES:
        return _skip(f"{filepath.name} (mempalace-generated or lockfile)", explain)
    if filepath.suffix.lower() not in READABLE_EXTENSIONS and not exact_force_include:
        return _skip(
            f"{filepath.name} (suffix {filepath.suffix or '<none>'} is not a readable "
            "text extension; pass --include-ignored <project-relative-path> to "
            "force it)",
            explain,
        )
    if matchers and not force_include:
        if is_gitignored(filepath, matchers, is_dir=False):
            return _skip(
                f"{filepath.name} (.gitignore; pass --no-gitignore or "
                "--include-ignored <project-relative-path> to mine it anyway)",
                explain,
            )
    # Skip files matching project-level exclude_patterns (mempalace.yaml).
    # force_include paths bypass this check so callers can selectively
    # re-include files that would otherwise be excluded.
    if not force_include and exclude_matcher and exclude_matcher.matches(filepath, is_dir=False):
        return _skip(f"{filepath.name} (mempalace.yaml exclude_patterns)", explain)
    # Skip symlinks — prevents following links to /dev/urandom, etc.
    if filepath.is_symlink():
        try:
            rel = filepath.relative_to(project_path).as_posix()
        except ValueError:
            rel = filepath.name
        try:
            print(f"  SKIP: {rel} (symlink)", file=sys.stderr)
        except OSError:
            pass
        return False
    # Skip files exceeding size limit, or those whose stat() raises
    # (permission denied, racing delete, broken symlink that survived
    # the earlier is_symlink check). Both branches log to stderr to
    # match the SKIP: (symlink) line above; silent drops at this
    # gate were the original #923 complaint.
    try:
        file_stat = filepath.stat()
        # Reject anything that is not a regular file before it can
        # reach a reader. os.walk lists FIFOs, sockets and device
        # nodes as plain filenames and the extension filter above
        # decides by name, so ``notes.md`` can be a named pipe.
        # stat() itself never blocks on one; opening it can.
        if not stat.S_ISREG(file_stat.st_mode):
            print(
                f"  SKIP: {filepath.name} (not a regular file)",
                file=sys.stderr,
            )
            return False
        file_size = file_stat.st_size
        if file_size > MAX_FILE_SIZE:
            print(
                f"  SKIP: {filepath.name} ({file_size / (1024 * 1024):.1f} MB)"
                f" exceeds {MAX_FILE_SIZE // (1024 * 1024)} MB limit",
                file=sys.stderr,
            )
            return False
    except OSError as exc:
        # Prefer ``exc.strerror`` so the path isn't duplicated in the
        # output (PermissionError stringifies to
        # ``[Errno 13] Permission denied: '<path>'`` and the path is
        # already in the SKIP prefix). Falls back to the default repr
        # when strerror is unset.
        print(
            f"  SKIP: {filepath.name} (stat error: {exc.strerror or exc})",
            file=sys.stderr,
        )
        return False
    return True


def scan_project(
    project_dir: str,
    respect_gitignore: bool = True,
    include_ignored: list = None,
    exclude_patterns: list = None,
) -> list:
    """Return list of all readable file paths under ``project_dir``.

    Skips symlinks and oversized files. Each skipped symlink is logged to
    ``sys.stderr`` with a ``  SKIP: <relative-path> (symlink)`` line so the
    caller can tell why a directory looks empty after walking.

    When ``respect_gitignore`` is set, both per-directory ``.gitignore``
    files AND the repository-level ``<project>/.git/info/exclude`` are
    honoured (see :func:`load_repo_exclude_matcher`). The repo-level file is
    anchored at the project root so its patterns prune the entire tree —
    this is what keeps a git-worktree that a user excluded locally from being
    double-mined as a duplicate wing (MemPalace/mempalace#2599).
    In addition to gitignore, known build/cache directories and Claude Code
    worktree locations (``.worktrees/``, ``.claude/worktrees/``) are always
    pruned via :func:`should_skip_dir`, independent of ``respect_gitignore``.
    """
    project_path = Path(project_dir).expanduser().resolve()
    files = []
    active_matchers = []
    matcher_cache = {}
    include_paths = normalize_include_paths(include_ignored)
    exclude_matcher = GitignoreMatcher.from_patterns(project_path, exclude_patterns or [])

    # Honour the repo-level ``.git/info/exclude`` across the whole tree. It is
    # anchored at the project root, so it survives the per-directory pruning
    # of per-directory matchers below (those are dropped as we descend past
    # their directory, but the root matcher stays because the root is always
    # an ancestor). Only applies under gitignore, matching ``.gitignore``.
    if respect_gitignore:
        repo_exclude_matcher = load_repo_exclude_matcher(project_path, matcher_cache)
        if repo_exclude_matcher is not None:
            active_matchers.append(repo_exclude_matcher)

    for root, dirs, filenames in os.walk(project_path):
        root_path = Path(root)

        if respect_gitignore:
            active_matchers = [
                matcher
                for matcher in active_matchers
                if root_path == matcher.base_dir or matcher.base_dir in root_path.parents
            ]
            current_matcher = load_gitignore_matcher(root_path, matcher_cache)
            if current_matcher is not None:
                active_matchers.append(current_matcher)

        dirs[:] = [
            d
            for d in dirs
            if is_force_included(root_path / d, project_path, include_paths)
            or not should_skip_dir(root_path / d)
        ]
        if respect_gitignore and active_matchers:
            dirs[:] = [
                d
                for d in dirs
                if is_force_included(root_path / d, project_path, include_paths)
                or not is_gitignored(root_path / d, active_matchers, is_dir=True)
            ]
        if exclude_matcher:
            dirs[:] = [
                d
                for d in dirs
                if is_force_included(root_path / d, project_path, include_paths)
                or exclude_matcher.matches(root_path / d, is_dir=True) is not True
            ]

        for filename in filenames:
            filepath = root_path / filename
            if file_passes_scan_gates(
                filepath,
                project_path,
                matchers=active_matchers if respect_gitignore else [],
                include_paths=include_paths,
                exclude_matcher=exclude_matcher,
            ):
                files.append(filepath)
    return files


# =============================================================================
# SCAN ONE FILE
# =============================================================================

# Directories that mark the root of a project when walking up from a file.
# ``.git`` is a directory in a normal clone and a FILE in a linked worktree,
# so membership is tested with ``exists()``, never ``is_dir()``.
PROJECT_ROOT_MARKERS = (".git", "mempalace.yaml", "mempal.yaml")


def resolve_project_root(path) -> Path:
    """Return the project directory a single mined file belongs to.

    A directory mine gets its wing from the directory it was handed and its
    rooms from paths relative to it. A single-file mine has no such argument,
    and answering "which project is this file in?" with "the directory it
    happens to sit in" would file ``<repo>/docs/notes/CLAUDE.md`` under a wing
    called ``notes``. So walk up to the nearest ancestor carrying a project
    marker (``.git`` / ``mempalace.yaml`` / ``mempal.yaml``) — the same two
    things ``load_config`` and the rest of the toolchain already treat as "a
    project lives here" — and fall back to the file's own directory when the
    file is loose on disk and belongs to no project at all.

    Nearest marker wins, so a subproject with its own ``mempalace.yaml``
    inside a larger git repo keeps its own wing.
    """
    target = Path(path).expanduser()
    try:
        target = target.resolve()
    except OSError:
        target = Path(os.path.abspath(str(target)))
    start = target if target.is_dir() else target.parent
    for candidate in (start, *start.parents):
        for marker in PROJECT_ROOT_MARKERS:
            if (candidate / marker).exists():
                return candidate
    return start


def scan_single_file(
    filepath,
    project_path,
    respect_gitignore: bool = True,
    include_ignored: list = None,
    exclude_patterns: list = None,
) -> list:
    """Return ``[path]`` for one explicitly named file, or ``[]`` if a gate rejects it.

    The single-file counterpart of :func:`scan_project`. It applies the very
    same per-file gates — via the shared :func:`file_passes_scan_gates` — so a
    file mined by name behaves exactly as it would have inside a directory
    walk: same extension whitelist, same ``SKIP_FILENAMES``, same
    ``.gitignore`` and ``exclude_patterns`` handling, same symlink / regular
    file / size checks, same ``--include-ignored`` override.

    The one difference is voice. ``scan_project``'s rejections are silent
    because a tree walk would otherwise drown the mine in them; here the
    operator named this one file and got nothing back, so every rejection
    explains itself on stderr.

    ``.gitignore`` matchers are collected from ``project_path`` down to the
    file's own directory, in ancestor order, which is the state the walk would
    have accumulated by the time it reached that directory.
    """
    # NOT resolved yet: resolving would replace a symlink with its target and
    # the symlink gate below would never fire. ``abspath`` normalizes ``..``
    # without following links.
    target = Path(os.path.abspath(os.path.expanduser(str(filepath))))
    root = Path(project_path).expanduser().resolve()

    matchers = []
    if respect_gitignore:
        cache = {}
        chain = [target.parent]
        while chain[-1] != root and chain[-1].parent != chain[-1]:
            chain.append(chain[-1].parent)
        for directory in reversed(chain):
            matcher = load_gitignore_matcher(directory, cache)
            if matcher is not None:
                matchers.append(matcher)

    if not file_passes_scan_gates(
        target,
        root,
        matchers=matchers,
        include_paths=normalize_include_paths(include_ignored),
        exclude_matcher=GitignoreMatcher.from_patterns(root, exclude_patterns or []),
        explain=True,
    ):
        return []
    # Safe to resolve now — the final component is known not to be a symlink,
    # and the drawers this file already has are keyed by its resolved path
    # (that is what ``scan_project`` produces), which the re-mine must match
    # for the delete-then-insert replace to find them.
    return [target.resolve()]


# =============================================================================
# MAIN: MINE
# =============================================================================


def mine(
    project_dir: str,
    palace_path: str,
    wing_override: str = None,
    agent: str = "mempalace",
    limit: int = 0,
    dry_run: bool = False,
    respect_gitignore: bool = True,
    include_ignored: list = None,
    files: list = None,
    max_chunks_per_file: Optional[int] = None,
    workers: int = 1,
    compute_derived: bool = True,
    *,
    collection=None,
    closets_collection=None,
):
    """Mine a project directory — or one file inside a project — into the palace.

    ``project_dir`` normally names a directory and the whole tree is walked.
    When it names a single regular file, only that file is mined (#451): the
    project it belongs to is found by walking up to the nearest ``.git`` /
    ``mempalace.yaml`` (:func:`resolve_project_root`) and supplies the wing
    and the relative path room detection keys off, so a file is filed exactly
    where a directory mine would have filed it. The file's existing drawers
    are replaced, not duplicated — ``process_file`` deletes by ``source_file``
    before inserting — and an unchanged file is still skipped on its stored
    mtime, so re-queuing one costs nothing. This is the targeted re-index
    path: re-mining a 111 MB corpus to refresh one edited CLAUDE.md holds the
    palace write lock for hours.

    ``workers`` controls parallelism of the read/chunk/route prep half.
    The default ``1`` runs the unchanged sequential path (zero behaviour
    change). When ``> 1``, files are prepared across a thread pool while
    every backend write (embedding ``upsert`` + closet build) stays serial
    on the main thread — see :func:`_prepare_file` / :func:`_write_prepared`
    and issue #330 for why the encoder must stay single-threaded.

    ``files`` may optionally be a pre-scanned list of file paths from
    :func:`scan_project`. When provided, the corpus walk is skipped — the
    caller (e.g. ``init`` showing a file-count estimate before the mine
    prompt) avoids walking the tree twice. When ``None`` (the default),
    ``mine`` walks the tree itself just like before.

    The same block is ALSO skipped, with no flag, whenever the mine upserted
    zero drawers. The count that matters is **drawers upserted, not files
    processed**: since palace-daemon#262 most drain mines walk their files
    and upsert nothing because the stored ``source_mtime`` still matches, so
    a files-processed test would almost never fire. Measured on the palace
    host, one such no-op mine still spent 14+ minutes at 3.5 GB here.

    ``compute_derived`` controls the post-mine derived-analytics block
    (cross-wing topic tunnels, within-wing hallways, cross-wing entity
    tunnels). It defaults to ``True`` -- existing callers see no change.
    Pass ``False`` when the mine is small and targeted: those three steps
    cost O(wing), not O(change), so a hook-driven sweep of a handful of
    files otherwise pays for the whole wing (#474 measured 29+ min of CPU
    and 1.6-4.1 GB of RSS for a 31-file memory sweep, holding the
    exclusive mine lock throughout). The drawers written are identical
    either way; only the derived graph is left un-refreshed.

    ``max_chunks_per_file`` overrides the per-file chunk cap (see
    :func:`_resolve_max_chunks_per_file`). ``None`` defers to
    ``MEMPALACE_MAX_CHUNKS_PER_FILE`` or ``MAX_CHUNKS_PER_FILE``; ``0``
    disables the cap entirely (#1455).

    ``collection`` / ``closets_collection`` let a single-client host
    (e.g. palace-daemon) write through its own already-open backend handle
    instead of constructing a second one. When ``collection`` is supplied:

      - the internal ``get_collection(palace_path)`` call is skipped;
      - ``mine_palace_lock(palace_path)`` is NOT acquired (the caller
        guarantees exclusivity around its own client);
      - the post-mine FTS5 ``_validate_palace_fts5_after_mine`` step is
        skipped because it would call ``_close_chroma_handles`` against
        the caller's still-open client and reopen sqlite3 read-only —
        the caller can run its own integrity check on its own schedule.

    If ``collection`` is supplied but ``closets_collection`` is not, the
    closet upserts use the same injected collection's backend the same
    way the non-injected path would (via ``get_closets_collection`` on
    the live palace path) — so callers that only have a drawers handle
    are still served correctly.

    Existing positional/keyword callers see no behaviour change: when
    both kwargs are omitted, ``mine`` walks exactly the original code
    path (construct client, acquire lock, validate at end).
    """
    inject_handles = collection is not None or closets_collection is not None

    if dry_run:
        return _mine_impl(
            project_dir,
            palace_path,
            wing_override=wing_override,
            agent=agent,
            limit=limit,
            dry_run=dry_run,
            respect_gitignore=respect_gitignore,
            include_ignored=include_ignored,
            files=files,
            max_chunks_per_file=max_chunks_per_file,
            workers=workers,
            compute_derived=compute_derived,
            collection=collection,
            closets_collection=closets_collection,
        )

    if inject_handles:
        # Caller owns the client + exclusivity. Skipping the lock here is
        # the whole point of the injection path (issue #261): opening a
        # second PersistentClient against the same chroma path corrupts
        # the log store, so the daemon needs to route mines through its
        # existing handle without us second-guessing.
        return _mine_impl(
            project_dir,
            palace_path,
            wing_override=wing_override,
            agent=agent,
            limit=limit,
            dry_run=dry_run,
            respect_gitignore=respect_gitignore,
            include_ignored=include_ignored,
            files=files,
            max_chunks_per_file=max_chunks_per_file,
            workers=workers,
            compute_derived=compute_derived,
            collection=collection,
            closets_collection=closets_collection,
        )

    # MineAlreadyRunning propagates so the CLI can render a clear holder-aware
    # message and exit non-zero. In-process callers (tests, library users) that
    # expect to coexist with another writer should handle the exception.
    with mine_palace_lock(palace_path):
        return _mine_impl(
            project_dir,
            palace_path,
            wing_override=wing_override,
            agent=agent,
            limit=limit,
            dry_run=dry_run,
            respect_gitignore=respect_gitignore,
            include_ignored=include_ignored,
            files=files,
            max_chunks_per_file=max_chunks_per_file,
            workers=workers,
            compute_derived=compute_derived,
        )


def _mine_files_concurrently(
    *,
    files: list,
    workers: int,
    account: callable,
    project_path: Path,
    collection,
    closets_col,
    wing: str,
    agent: str,
    rooms: list,
    cfg_chunk_size,
    cfg_chunk_overlap,
    cfg_min_chunk_size,
    effective_chunk_cap,
    room_resolver,
) -> None:
    """Run the parallel-prepare / serial-write mine loop.

    Embedding-free prep (:func:`_prepare_file`) runs across a
    ``ThreadPoolExecutor``; the backend write (:func:`_write_prepared`) runs
    on THIS (main) thread as each future completes. Because every
    ``collection.upsert`` — and therefore every embedding forward pass —
    stays on the main thread, the encoder is single-threaded no matter how
    many workers prepare files in parallel (issue #330).

    ``account`` is the per-file folding callback from ``_mine_impl``; it
    returns True once the newly-mined ``limit`` is reached, at which point
    we stop draining further results.

    A file that raises during PREP is logged and skipped (counted via
    ``account`` with ``drawers == 0``) so one unreadable/oversized file
    cannot abort the whole mine. A failure during the serial WRITE
    propagates, mirroring the sequential path where an unexpected
    ``process_file`` exception aborts the mine with a partial-progress
    summary and a non-zero exit (data-integrity signal, not silent loss).
    """
    import concurrent.futures

    # 1-based completion index for progress parity with the sequential
    # path. Futures complete out of order, so this is "how many we've
    # drained so far", not the file's position in ``files``.
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        future_to_file = {
            pool.submit(
                _prepare_file,
                filepath,
                project_path,
                rooms,
                chunk_size=cfg_chunk_size,
                chunk_overlap=cfg_chunk_overlap,
                min_chunk_size=cfg_min_chunk_size,
                max_chunks_per_file=effective_chunk_cap,
                room_resolver=room_resolver,
            ): filepath
            for filepath in files
        }
        try:
            for future in concurrent.futures.as_completed(future_to_file):
                filepath = future_to_file[future]
                completed += 1
                try:
                    prepared, skip_reason = future.result()
                except concurrent.futures.CancelledError:
                    # Cancelled after a limit-hit break drained enough files.
                    continue
                except Exception:
                    # Prep failure for one file must not sink the others. The
                    # room label is unused for a zero-drawer skip; "general"
                    # mirrors process_file's skip return shape.
                    logger.warning(
                        "Concurrent prep failed for %s — skipping", filepath, exc_info=True
                    )
                    account(completed, filepath, 0, "general", None)
                    continue

                if prepared is None:
                    # Ordinary skip (unreadable / too short / over chunk cap).
                    account(completed, filepath, 0, "general", skip_reason)
                    continue

                # Serial write on the main thread — keeps embedding single-threaded.
                drawers, room = _write_prepared(
                    prepared,
                    collection=collection,
                    wing=wing,
                    agent=agent,
                    closets_col=closets_col,
                )
                if account(completed, filepath, drawers, room, None):
                    # Limit reached — stop draining. The finally block cancels
                    # any not-yet-started prep so we don't read files we'll
                    # never write.
                    break
        finally:
            # Don't wait on outstanding prep when bailing early — cancelled
            # futures return immediately, running ones are bounded by a
            # single file read+chunk.
            pool.shutdown(wait=False, cancel_futures=True)


def _mine_impl(  # noqa: C901 — injected-handle branches push complexity one tick over the pre-existing ceiling; see issue #261
    project_dir: str,
    palace_path: str,
    wing_override: str = None,
    agent: str = "mempalace",
    limit: int = 0,
    dry_run: bool = False,
    respect_gitignore: bool = True,
    include_ignored: list = None,
    files: list = None,
    max_chunks_per_file: Optional[int] = None,
    workers: int = 1,
    compute_derived: bool = True,
    *,
    collection=None,
    closets_collection=None,
):
    from .config import MempalaceConfig

    writes_at_start = palace_write_serial()
    injected_collection = collection is not None

    # ``project_dir`` may name a single regular file (#451). Targeted
    # re-index of one curated document — a project's CLAUDE.md after a claim
    # in it was refuted — must not require re-walking the whole tree and
    # holding the palace write lock for the duration. The file still has to
    # be mined AS PART OF ITS PROJECT: wing and room detection both key off
    # the project root, never off the file's own directory or name.
    target = Path(project_dir).expanduser()
    single_file = files is None and target.is_file()
    if single_file:
        project_path = resolve_project_root(target)
        config = load_config(str(project_path))
    else:
        project_path = target.resolve()
        config = load_config(project_dir)
    palace_config = MempalaceConfig()

    cfg_chunk_size = palace_config.chunk_size
    cfg_chunk_overlap = palace_config.chunk_overlap
    cfg_min_chunk_size = palace_config.min_chunk_size
    room_resolver = palace_config.resolve_room if palace_config.room_aliases else None

    wing = wing_override or config["wing"]
    rooms = config.get("rooms", [{"name": "general", "description": "All project files"}])
    exclude_patterns = config.get("exclude_patterns", [])

    if files is None and single_file:
        files = scan_single_file(
            target,
            project_path,
            respect_gitignore=respect_gitignore,
            include_ignored=include_ignored,
            exclude_patterns=exclude_patterns,
        )
    elif files is None:
        files = scan_project(
            project_dir,
            respect_gitignore=respect_gitignore,
            include_ignored=include_ignored,
            exclude_patterns=exclude_patterns,
        )
    elif exclude_patterns:
        files = _apply_exclude_patterns_to_prescanned_files(
            files, project_path, exclude_patterns, include_ignored
        )

    from .embedding import describe_device

    # Resolved before the header: an explicit device torch cannot use warns
    # here, so the warning is printed above the header, not inside it.
    device = describe_device()
    print(f"\n{'=' * 55}")
    print("  MemPalace Mine")
    print(f"{'=' * 55}")
    print(f"  Wing:    {wing}")
    print(f"  Rooms:   {', '.join(r['name'] for r in rooms)}")
    limit_suffix = f" (limit: {limit} new)" if limit > 0 else ""
    if single_file:
        print(f"  File:    {target} (targeted re-index)")
    print(f"  Files:   {len(files)}{limit_suffix}")
    print(f"  Palace:  {palace_path}")
    print(f"  Device:  {device}")
    if dry_run:
        print("  DRY RUN -- nothing will be filed")
    if not respect_gitignore:
        print("  .gitignore: DISABLED")
    if include_ignored:
        print(f"  Include: {', '.join(sorted(normalize_include_paths(include_ignored)))}")
    print(f"{'-' * 55}\n")

    if not dry_run:
        if collection is None:
            collection = get_collection(palace_path)
        closets_col = (
            closets_collection
            if closets_collection is not None
            else get_closets_collection(palace_path)
        )
        # One sqlite pass instead of one get(where=source_file) per file,
        # which costs ~0.1 s each on a 1M-drawer palace (#2684). None on
        # other backends: every file then takes the per-file check.
        mined_mtimes = prefetch_complete_mtimes(collection, [str(f) for f in files])
    else:
        collection = None
        closets_col = None
        mined_mtimes = None

    total_drawers = 0
    files_mined = 0
    files_skipped = 0
    files_skipped_chunk_cap = 0
    files_failed: list = []
    files_processed = 0
    last_file = None
    room_counts = defaultdict(int)
    effective_chunk_cap = _resolve_max_chunks_per_file(max_chunks_per_file)

    # Concurrency is opt-in (workers > 1) and never applies to dry-run, which
    # is a pure read/print path with no backend writes to serialize. workers
    # <= 1 keeps the exact original sequential code path below — zero
    # behaviour change for every existing caller.
    use_workers = workers and workers > 1 and not dry_run

    def _account(i: int, filepath: Path, drawers: int, room: str, skip_reason) -> bool:
        """Fold one file's outcome into the running counters.

        Shared by both the sequential and concurrent paths so the summary
        arithmetic is identical regardless of worker count. Returns True
        when the ``limit`` of newly-mined files has been reached and the
        caller should stop submitting/processing more files.
        """
        nonlocal total_drawers, files_mined, files_skipped
        nonlocal files_skipped_chunk_cap, files_processed, last_file
        files_processed = i
        last_file = filepath.name
        # All zero-drawer outcomes increment ``files_skipped`` in both
        # modes so the summary "Files processed" arithmetic and the
        # residual-skip counter stay honest under ``--dry-run`` too. The
        # chunk-cap counter is partitioned out for its dedicated
        # summary line (see #1455 + Gemini review on PR #1554). A file
        # that failed is neither skipped nor mined.
        if skip_reason == "purge_failed":
            files_failed.append(str(filepath))
        elif drawers == 0:
            files_skipped += 1
            if skip_reason == "chunk_cap":
                files_skipped_chunk_cap += 1
        else:
            total_drawers += drawers
            room_counts[room] += 1
            files_mined += 1
            if not dry_run:
                print(f"  + [{i:4}/{len(files)}] {filepath.name[:50]:50} +{drawers}")
            if limit > 0 and files_mined >= limit:
                return True
        return False

    try:
        if not use_workers:
            for i, filepath in enumerate(files, 1):
                if injected_collection:
                    # The caller owns this collection: never swap it for the module cache.
                    mine_yield_point()
                else:
                    collection, closets_col = _yield_and_reopen(
                        palace_path, collection, closets_col
                    )
                try:
                    drawers, room, skip_reason = process_file(
                        filepath=filepath,
                        project_path=project_path,
                        collection=collection,
                        wing=wing,
                        rooms=rooms,
                        agent=agent,
                        dry_run=dry_run,
                        closets_col=closets_col,
                        chunk_size=cfg_chunk_size,
                        chunk_overlap=cfg_chunk_overlap,
                        min_chunk_size=cfg_min_chunk_size,
                        # Pass the already-resolved int so ``process_file``'s
                        # ``override is not None`` branch skips the env re-read;
                        # otherwise a malformed env var would emit its warning
                        # per file.
                        max_chunks_per_file=effective_chunk_cap,
                        room_resolver=room_resolver,
                        mined_mtimes=mined_mtimes,
                    )
                except KeyboardInterrupt:
                    # Re-raise so the outer handler prints the summary; we
                    # capture the last-attempted file via last_file below.
                    last_file = filepath.name
                    raise
                if _account(i, filepath, drawers, room, skip_reason):
                    break
        else:
            _mine_files_concurrently(
                files=files,
                workers=workers,
                account=_account,
                project_path=project_path,
                collection=collection,
                closets_col=closets_col,
                wing=wing,
                agent=agent,
                rooms=rooms,
                cfg_chunk_size=cfg_chunk_size,
                cfg_chunk_overlap=cfg_chunk_overlap,
                cfg_min_chunk_size=cfg_min_chunk_size,
                effective_chunk_cap=effective_chunk_cap,
                room_resolver=room_resolver,
            )

        if not dry_run and compute_derived and not total_drawers:
            print("\n  Derived graph: skipped — this mine filed no drawers")

        if not dry_run:
            # #474: these three derived analytics cost O(wing), not
            # O(change). Measured on the palace host: a 31-file memory
            # sweep spent 29+ min CPU and 1.6-4.1 GB RSS here, holding the
            # exclusive mine lock with twelve more sweeps queued behind it.
            # A sweep of a few memory files does not need the cross-wing
            # graph at all, so the cheapest fix is to not do the work.
            #
            # All three are gated together on purpose: they are a chain
            # (entity tunnels read the hallways the step above wrote), and
            # skipping only the two tunnel steps would leave the hallways
            # load + full rewrite -- most of the I/O -- in place.
            #
            # ``total_drawers == 0`` short-circuits without any flag: a mine
            # that filed nothing has nothing to recompute for. Measured on
            # the palace host, a requeued CLAUDE.md mine wrote zero drawers
            # (every drawer still carried the earlier filed_at, so the
            # stored-mtime check skipped the file) and still spent 14+
            # minutes at 3.5 GB here. Note this is a TRADE, not a free win:
            # ``_compute_entity_tunnels_for_wing`` reads every wing's
            # hallways, so a no-op mine of wing A could in principle have
            # picked up a cross-wing tunnel created by a mine of wing B.
            # The next mine of A that actually files something -- or a full
            # recompute -- picks it up, which is a fair price for not
            # burning 14 minutes and 3.5 GB to rewrite identical output.
            if compute_derived and total_drawers:
                from .config import MempalaceConfig

                graph_config = MempalaceConfig(palace_path=palace_path)
                # The three steps live in recompute_derived_graph so this block
                # and `mempalace tunnels --rebuild` cannot drift into two
                # different ideas of what "the derived graph" is (#486 review).
                _derived = recompute_derived_graph(wing, collection=collection, config=graph_config)
                for _key, _noun, _unit in _DERIVED_GRAPH_REPORT:
                    _err = _derived["errors"].get(_key)
                    if _err is not None:
                        # A derived analytic must never fail a mine — the drawer
                        # write already committed. Degrade quietly.
                        print(
                            f"\n  WARNING: {_noun} computation skipped — {_err}",
                            file=sys.stderr,
                        )
                    elif _derived[_key]:
                        _head, _tail = _unit.split(": ", 1)
                        print(f"\n  {_head}: +{_derived[_key]} {_tail}")

            if not injected_collection:
                # Skip when the caller owns the client (issue #261). The
                # validator closes the chroma cache and reopens sqlite3
                # read-only — which would slam shut the daemon's still-open
                # PersistentClient and force a reopen. Callers that inject
                # a collection are responsible for their own integrity
                # checks on whatever schedule fits their lifecycle.
                _validate_palace_fts5_after_mine(palace_path, writes_since=writes_at_start)

        print(f"\n{'=' * 55}")
        print("  Done.")
        print(f"  Files processed: {files_processed - files_skipped - len(files_failed)}")
        print_files_failed(files_failed)
        # The residual skip bucket label depends on mode: dry-run bypasses
        # the already-mined check, so the only paths producing (0, room,
        # None) under dry_run are OSError / too-short / post-lock re-check
        # (and re-check itself is unreachable when nothing is being
        # written). Outside dry_run, the dominant case is "already filed".
        residual_label = (
            "Files skipped (read error or too short)"
            if dry_run
            else "Files skipped (already filed or other)"
        )
        print(f"  {residual_label}: {max(0, files_skipped - files_skipped_chunk_cap)}")
        if files_skipped_chunk_cap > 0:
            # ``effective_chunk_cap`` is necessarily > 0 here: ``process_file``
            # only emits the ``"chunk_cap"`` skip_reason when its own
            # ``effective_cap > 0`` guard passes (see ``process_file``).
            print(
                f"  Files skipped (chunk cap {effective_chunk_cap}): {files_skipped_chunk_cap} "
                f"(raise via --max-chunks-per-file or MEMPALACE_MAX_CHUNKS_PER_FILE; "
                f"set 0 to disable)"
            )
        print(f"  Drawers filed: {total_drawers}")
        _print_room_counts(room_counts)
        print('\n  Next: mempalace search "what you\'re looking for"')
        print(f"{'=' * 55}\n")
    except KeyboardInterrupt:
        # Idempotent re-mine: deterministic drawer IDs mean already-filed
        # drawers upsert to the same row on next run, so partial progress
        # is safe to leave in place. A second Ctrl-C during this print
        # propagates to the default handler — we don't try to catch
        # everything.
        print("\n\n  Mine interrupted.")
        print(f"    files_processed: {files_processed}/{len(files)}")
        print(f"    drawers_filed:   {total_drawers}")
        print(f"    last_file:       {last_file or '<none>'}")
        print(
            f"\n  Re-run `mempalace mine {shlex.quote(project_dir)}` to resume — "
            "already-filed drawers are\n  upserted idempotently and will not duplicate.\n"
        )
        sys.exit(130)
    except MineValidationError:
        # End-of-mine FTS5 validation failed (#1537). The loop completed
        # successfully; cmd_mine prints the recovery banner. Don't print a
        # "Mine aborted" partial-progress summary here: the mine didn't
        # abort mid-loop, the post-write integrity check did, and the
        # double-banner would mislead the operator.
        raise
    except Exception as exc:
        # Without this, an arbitrary exception (ONNX bad_alloc, chromadb HNSW
        # error, OS fault) propagates and the process exits with no completion
        # banner — the operator sees only the final progress line and assumes
        # the mine succeeded (#1296). Print the partial-progress summary the
        # way we do for KeyboardInterrupt, then re-raise so the original
        # traceback still surfaces and the exit code is non-zero.
        print("\n\n  Mine aborted by exception.")
        print(f"    files_processed: {files_processed}/{len(files)}")
        print(f"    drawers_filed:   {total_drawers}")
        print(f"    last_file:       {last_file or '<none>'}")
        print(f"    error:           {type(exc).__name__}: {exc}")
        print(
            f"\n  Re-run `mempalace mine {shlex.quote(project_dir)}` after addressing "
            "the cause — already-filed\n  drawers are upserted idempotently and will "
            "not duplicate.\n"
        )
        raise
    finally:
        # Clean up the hooks-side PID lock if it points at us. Stale
        # entries already pass _pid_alive() == False on POSIX, but
        # actively removing the file makes the state observable
        # (callers can stat it) and avoids accidental PID reuse on
        # short-lived test runs. Only remove if the file claims our
        # own PID — never another process's.
        _cleanup_mine_pid_file()

    # After the summary, so the operator still sees what was filed.
    raise_if_files_failed(files_failed, files_processed)


def _print_room_counts(room_counts) -> None:
    print("\n  By room:")
    for room, count in sorted(room_counts.items(), key=lambda x: x[1], reverse=True):
        print(f"    {room:20} {count} files")


def _yield_and_reopen(palace_path, collection, closets_col):
    """Pass a file boundary, reopening the collections if requests ran in it.

    A request in the hub's handoff may close the backend under these handles
    (a search resets the Chroma caches after a transient index error).
    Reopening returns the cached collection when nothing closed it. A dry run
    holds no collections and gets ``None`` back.
    """
    if not mine_yield_point() or collection is None:
        return collection, closets_col
    return get_collection(palace_path), get_closets_collection(palace_path)


def _cleanup_mine_pid_file() -> None:
    """Remove this process's per-target PID slot on exit.

    Hook-spawned mines receive ``MEMPALACE_MINE_PID_FILE`` in their env
    pointing at the slot the hook claimed for them
    (``~/.mempalace/hook_state/mine_pids/mine_<sha>.pid``). When the
    subprocess exits — cleanly, on error, or via Ctrl-C — it removes its
    own slot so the next hook fire isn't briefly fooled by a stale PID
    before ``_pid_alive`` returns False.

    Only delete the slot if it claims our own PID; any other PID is left
    alone (it could belong to an unrelated mine that just claimed the
    same slot via a stale-reclaim race).
    """
    pid_file_env = os.environ.get("MEMPALACE_MINE_PID_FILE", "")
    if not pid_file_env:
        return
    try:
        pid_file = Path(pid_file_env)
        if not pid_file.exists():
            return
        recorded = pid_file.read_text().strip()
        # PID file format: "{pid} {unix_timestamp}" (timestamp added in
        # #1552 for stale-by-age detection).  Old-format files (bare
        # "{pid}") are also handled: split on whitespace and take the
        # first token as the PID.
        pid_token = recorded.split()[0] if recorded else ""
        if pid_token and pid_token.isdigit() and int(pid_token) == os.getpid():
            pid_file.unlink()
    except OSError:
        # Best-effort cleanup; never fail the mine over PID bookkeeping.
        pass


# (metadata key, noun used in the warning, label used in the count line)
_DERIVED_GRAPH_REPORT = (
    ("topic_tunnels", "topic tunnel", "Topic tunnels: cross-wing link(s)"),
    ("hallways", "hallway", "Hallways: within-wing entity link(s)"),
    ("entity_tunnels", "entity tunnel", "Entity tunnels: cross-wing entity link(s)"),
)


def recompute_derived_graph(wing: str, *, collection=None, config=None) -> dict:
    """Recompute one wing's derived graph. THE definition of those steps.

    Three steps, in order, because they are a chain:

    1. cross-wing **topic** tunnels — link this wing to any other sharing a
       confirmed TOPIC label;
    2. within-wing **hallways** — link entities that co-occur in drawers
       across this wing's rooms;
    3. cross-wing **entity** tunnels — derived from the hallway records
       step 2 just materialized.

    Every step is independently fault-tolerant: a derived analytic must never
    take down its caller. For the post-mine block that is because the drawer
    write has already committed; for ``mempalace tunnels --rebuild`` it is
    because a partial refresh beats none. Failures land in ``errors`` keyed by
    step rather than raising, and the caller decides how loudly to say so.

    Returns ``{"topic_tunnels": int, "hallways": int, "entity_tunnels": int,
    "errors": {step: Exception}}``; a step that failed has a count of 0 and an
    entry in ``errors``.

    Both the post-mine block and the rebuild verb call this, so a fourth
    derived step cannot land in one and be forgotten in the other.
    """
    out: dict = {"topic_tunnels": 0, "hallways": 0, "entity_tunnels": 0, "errors": {}}

    try:
        out["topic_tunnels"] = _compute_topic_tunnels_for_wing(wing, config=config)
    except Exception as e:
        out["errors"]["topic_tunnels"] = e

    try:
        out["hallways"] = len(compute_hallways_for_wing(wing, col=collection, config=config))
    except Exception as e:
        out["errors"]["hallways"] = e

    try:
        out["entity_tunnels"] = _compute_entity_tunnels_for_wing(wing, config=config)
    except Exception as e:
        out["errors"]["entity_tunnels"] = e

    return out


def _compute_topic_tunnels_for_wing(wing: str, config=None) -> int:
    """Drop tunnels between ``wing`` and every other wing that shares
    confirmed topics, honoring the ``topic_tunnel_min_count`` config knob.

    Returns the number of tunnels created or refreshed. Zero means no
    overlap found (or the registry has no ``topics_by_wing`` map yet).
    """
    from .config import MempalaceConfig
    from .palace_graph import topic_tunnels_for_wing

    topics_map = get_topics_by_wing()
    if not topics_map or wing not in topics_map:
        return 0
    cfg = config or MempalaceConfig()
    min_count = cfg.topic_tunnel_min_count
    created = topic_tunnels_for_wing(wing, topics_map, min_count=min_count, config=cfg)
    return len(created)


def _compute_entity_tunnels_for_wing(wing: str, config=None) -> int:
    """Drop tunnels between ``wing`` and every other wing that shares an
    entity via the within-wing hallway primitive.

    Streams hallway records (``mempalace.hallways.iter_hallways``) and
    materializes cross-wing tunnels for any entity that has hallways in
    this wing AND at least one other wing. Tunnels use ``kind="entity"``
    and the synthetic endpoint room ``entity:<name>`` so they're
    distinguishable from explicit and topic tunnels at read time but
    interchangeable with them via the standard ``list_tunnels`` /
    ``follow_tunnels`` API.

    Returns the number of tunnels created or refreshed. Zero means no
    eligible entity exists in this wing yet (or no hallway records do).
    """
    from .hallways import iter_hallways
    from .palace_graph import entity_tunnels_for_wing

    # Streamed, not list_hallways(): one pass is all entity_tunnels_for_wing
    # makes, and the full list of 2.6M records does not fit in the palace
    # daemon's 8G cgroup (#551). An empty stream yields no tunnels, the same
    # result as the old early return.
    created = entity_tunnels_for_wing(wing, iter_hallways(config=config), config=config)
    return len(created)


# =============================================================================
# STATUS
# =============================================================================


def status(palace_path: str):
    """Show what's been filed in the palace.

    Tallies drawers by wing/room directly from ``chroma.sqlite3`` so a routine
    status check never cold-loads the HNSW vector index — a load that costs
    tens of seconds of CPU per call on large palaces (#1681). Falls back to the
    ChromaDB client path when the sqlite read is unavailable (missing DB,
    un-bootstrapped collection, or an unexpected schema); the fallback also
    emits the state-specific guidance for absent/empty palaces.
    """
    from .backends.chroma import _sqlite_wing_room_counts, hnsw_capacity_status

    counts = _sqlite_wing_room_counts(palace_path, "mempalace_drawers")
    if counts is not None:
        total, wing_rooms = counts
        _print_status(total, wing_rooms)
        return

    col = _open_collection_or_explain(palace_path)
    if col is None:
        return

    # Preflight HNSW divergence before falling back to the ChromaDB client
    # path: count() on a diverged segment can hit the #1222 SIGSEGV/panic
    # class, which a try/except around count() cannot catch. This fallback
    # only runs when the direct sqlite read above was unavailable, so it's
    # the one place in this function that still touches count() directly.
    capacity_info = hnsw_capacity_status(palace_path, "mempalace_drawers")
    if capacity_info.get("diverged"):
        print(f"\n  HNSW index is diverged: {capacity_info.get('message', '')}")
        print("  Run `mempalace repair --mode from-sqlite --archive-existing` first.")
        return

    # Fast path: single-pass metadata fetch for backends that expose
    # get_all_metadata() (#1796). Avoids the O(n^2) offset loop below.
    get_all = getattr(col, "get_all_metadata", None)
    if callable(get_all):
        metas = get_all()
        wing_rooms: dict = defaultdict(lambda: defaultdict(int))
        for m in metas:
            m = m or {}
            wing_rooms[m.get("wing", "?")][m.get("room", "?")] += 1
        _print_status(len(metas), wing_rooms)
        return

    # Count by wing and room — paginate to avoid SQLite "too many SQL
    # variables" error on large palaces (see #802, #850).
    total = col.count()
    wing_rooms: dict = defaultdict(lambda: defaultdict(int))
    batch_size = 5000
    offset = 0
    while offset < total:
        r = col.get(limit=batch_size, offset=offset, include=["metadatas"])
        batch = r["metadatas"]
        if not batch:
            break
        for m in batch:
            m = m or {}
            wing_rooms[m.get("wing", "?")][m.get("room", "?")] += 1
        offset += len(batch)

    _print_status(total, wing_rooms)


def _describe_device_or_none() -> Optional[str]:
    """The embedding device label for status output, or None if it cannot be resolved."""
    from .embedding import describe_device

    try:
        return describe_device()
    except Exception:
        return None


def _print_status(total: int, wing_rooms: dict[str, dict[str, int]]) -> None:
    """Render the wing/room histogram shared by both status code paths."""
    print(f"\n{'=' * 55}")
    print(f"  MemPalace Status -- {total} drawers")
    device = _describe_device_or_none()
    if device:
        print(f"  Device:  {device}")
    print(f"{'=' * 55}\n")
    for wing, rooms in sorted(wing_rooms.items()):
        print(f"  WING: {wing}")
        for room, count in sorted(rooms.items(), key=lambda x: x[1], reverse=True):
            print(f"    ROOM: {room:20} {count:5} drawers")
        print()
    print(f"{'=' * 55}\n")
