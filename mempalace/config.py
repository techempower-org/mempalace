"""
MemPalace configuration system.

Priority: env vars > config file > defaults.

The default config directory follows the XDG Base Directory Specification
(https://specifications.freedesktop.org/basedir-spec/basedir-spec-latest.html)
with back-compat for existing installs:

  1. $MEMPALACE_CONFIG_DIR if set (explicit override, used by tests and CI)
  2. ~/.mempalace if it already exists (existing installs keep working)
  3. $XDG_CONFIG_HOME/mempalace if XDG_CONFIG_HOME is set
  4. ~/.config/mempalace (XDG default fallback)
"""

import errno
import hashlib
import json
import math
import logging
import os
import stat
import re
import sys
import tempfile
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from .write_routing import (
    ResolvedWriteRoutingPolicy,
    RoutingPolicyCandidate,
    WriteRoutingError,
    WriteRoutingPolicy,
    resolve_write_routing_policy,
)

# ── Input validation ──────────────────────────────────────────────────────────
# Shared sanitizers for wing/room/entity names. Prevents path traversal,
# excessively long strings, and special characters that could cause issues
# in file paths, SQLite, or ChromaDB metadata.

MAX_NAME_LENGTH = 128
_SAFE_NAME_RE = re.compile(r"^(?:[^\W_]|[^\W_][\w .'-]{0,126}[^\W_])$")

# MCP clients (e.g. Claude Desktop, WorkBuddy) occasionally relay lone UTF-16
# surrogates (U+D800–U+DFFF) when proxying binary-in-Unicode or corrupted
# clipboard input. Python's ``str.encode('utf-8')`` raises on these, which
# crashes ChromaDB add/upsert with -32000. See issue #1235.
_LONE_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def strip_lone_surrogates(text: str) -> str:
    """Replace lone UTF-16 surrogates with U+FFFD so the string is legal UTF-8 (#1235)."""
    return _LONE_SURROGATE_RE.sub("�", text)


# Tool output mined from real transcripts routinely embeds a NUL character
# (U+0000) — e.g. captured Bash output where a reader raced a background
# writer, or genuine binary/NUL-delimited command output. A document
# containing one is otherwise valid, well-formed text (unlike a lone
# surrogate, which is invalid UTF-8), but handing it to ChromaDB's
# SQLite/FTS5 layer can corrupt the FTS5 inverted index for the *whole*
# collection (``PRAGMA quick_check`` reports "malformed inverted index for
# FTS5 table"), not just fail to store that one document. Stripping it
# before it reaches the chromadb client is the same defense-in-depth this
# module already applies to lone surrogates (#1235) — sanitize input we
# don't control before it reaches a datastore we don't control.
def strip_nul_bytes(text: str) -> str:
    """Replace embedded NUL characters with U+FFFD before ChromaDB storage."""
    return text.replace("\x00", "�")


def normalize_wing_name(name: str) -> str:
    """Lower-case + collapse separators (`-`, ` `) to `_` for wing slugs.

    The same rule is applied by ``init`` when persisting `topics_by_wing`
    and when writing `mempalace.yaml`, so the miner's lookup matches at
    mine time regardless of the source dirname.

    Leading/trailing separators are stripped so a path-encoded dirname like
    ``-home-user-proj`` yields ``home_user_proj`` rather than a leading-
    underscore slug that ``sanitize_name`` (and thus the MCP write tools)
    would reject.
    """
    return name.lower().replace(" ", "_").replace("-", "_").strip("_")


def sanitize_name(value: str, field_name: str = "name") -> str:
    """Validate and sanitize a wing/room/entity name.

    Raises ValueError if the name is invalid.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")

    value = value.strip()

    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(f"{field_name} exceeds maximum length of {MAX_NAME_LENGTH} characters")

    # Block path traversal
    if ".." in value or "/" in value or "\\" in value:
        raise ValueError(f"{field_name} contains invalid path characters")

    # Block null bytes
    if "\x00" in value:
        raise ValueError(f"{field_name} contains null bytes")

    # Enforce safe character set
    if not _SAFE_NAME_RE.match(value):
        raise ValueError(f"{field_name} contains invalid characters")

    return value


def sanitize_kg_value(value: str, field_name: str = "value") -> str:
    """Validate a knowledge-graph entity name (subject or object).

    More permissive than sanitize_name — allows punctuation like commas,
    colons, and parentheses that are common in natural-language KG values.
    Only blocks null bytes and over-length strings.

    Not used for wing/room names (which have filesystem constraints) or
    predicates (which should be simple relationship identifiers).
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")

    value = value.strip()

    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(f"{field_name} exceeds maximum length of {MAX_NAME_LENGTH} characters")

    if "\x00" in value:
        raise ValueError(f"{field_name} contains null bytes")

    return strip_lone_surrogates(value)


# Harness session ids are opaque tokens from whatever agent host wrote the
# drawer (Claude Code sends a UUID). The charset deliberately mirrors the
# live Stop/PreCompact hook's own ``_sanitize_session_id`` in
# palace-daemon ``clients/hook.py`` -- that hook is the writer which
# populates this field in practice, so a second, different rule here would
# give the indexed key two shapes depending on which side normalised it.
_SESSION_ID_STRIP_RE = re.compile(r"[^A-Za-z0-9_-]")


def sanitize_session_id(value) -> str:
    """Reduce a harness session id to a safe, indexable token.

    Returns ``""`` when nothing usable survives. Callers then *omit* the
    metadata key rather than storing a placeholder: an absent key is
    honest, whereas a synthetic ``"unknown"`` is a real id that matches
    nothing and would pool unrelated sessions under one name.

    Strips rather than raises, unlike ``sanitize_name``. ``session_id``
    is a passenger on write paths whose whole job is to not lose a
    memory, so a malformed id must degrade to "unattributed" and never
    fail the write -- the same call ``tool_checkpoint`` already makes
    when its dedup probe errors.
    """
    if not isinstance(value, str):
        return ""
    cleaned = _SESSION_ID_STRIP_RE.sub("", value)[:MAX_NAME_LENGTH]
    # The hook's own fallback is ``return sanitized or "unknown"``, so it
    # can hand us the literal placeholder. Mirroring its charset without
    # mirroring this would store "unknown" as a real id and pool every
    # session whose raw id sanitized to nothing under one name -- the
    # precise harm the "omit, never substitute" rule above exists to
    # prevent, reintroduced from the other side. Checked after the strip
    # so "unknown!!" and padded variants collapse into it too.
    #
    # Deliberately narrow: the bare sentinel only, never a substring, so
    # the guard cannot swallow a real id like "unknown-7f3a".
    if cleaned.casefold() == "unknown":
        return ""
    return cleaned


# ISO-8601 temporal validator for knowledge-graph temporal parameters
# (as_of, valid_from, valid_to, ended).
#
# The KG stores temporal values as TEXT. Lexicographic comparisons are only
# safe when datetime values use one canonical shape. Accept full dates for
# legacy compatibility and exact UTC datetimes for sub-day precision.
#
# Accepted:
#   YYYY-MM-DD
#   YYYY-MM-DDTHH:MM:SSZ
#   YYYY-MM-DDTHH:MM:SS+00:00  (normalized to ...Z)
#
# Rejected:
#   partial dates, naive datetimes, non-UTC timezone offsets, fractional
#   seconds, and SQLite-style space-separated datetimes.
_ISO_DATE_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])$")

_ISO_UTC_DATETIME_RE = re.compile(
    r"^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    r"T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:Z|\+00:00)$"
)


def _validate_iso_temporal_calendar(value: str) -> None:
    """Reject impossible calendar values after regex shape validation."""

    if _ISO_DATE_RE.match(value):
        date.fromisoformat(value)
        return

    if _ISO_UTC_DATETIME_RE.match(value):
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return

    raise ValueError


def sanitize_iso_temporal(value, field_name: str = "date"):
    """Validate an ISO-8601 date or canonical UTC datetime string.

    Accepts ``None`` and ``""`` as pass-through values.

    Accepted non-empty string forms:

    - ``YYYY-MM-DD``
    - ``YYYY-MM-DDTHH:MM:SSZ``
    - ``YYYY-MM-DDTHH:MM:SS+00:00`` normalized to ``...Z``

    Partial dates are rejected because KG queries compare TEXT temporal values.
    Non-canonical datetime forms are rejected because mixed temporal string
    formats can silently return wrong KG query results.
    """

    if value is None or value == "":
        return value
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")

    value = value.strip()

    try:
        _validate_iso_temporal_calendar(value)
    except ValueError:
        raise ValueError(
            f"{field_name}={value!r} is not a valid ISO-8601 date or UTC datetime "
            "(expected YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ)"
        ) from None

    if value.endswith("+00:00"):
        value = f"{value[:-6]}Z"

    return value


def sanitize_iso_date(value, field_name: str = "date"):
    """Backward-compatible wrapper for ISO temporal validation.

    Historically this accepted only full dates. It now also accepts canonical
    UTC datetimes, but the old name is kept so existing imports continue to
    work.
    """

    return sanitize_iso_temporal(value, field_name)


def sanitize_content(value: str, max_length: int = 100_000) -> str:
    """Validate drawer/diary content length."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("content must be a non-empty string")
    if len(value) > max_length:
        raise ValueError(f"content exceeds maximum length of {max_length} characters")
    if "\x00" in value:
        raise ValueError("content contains null bytes")
    return strip_lone_surrogates(value)


# ── XDG Base Directory resolution ─────────────────────────────────────────────

# Files that mark a ~/.mempalace directory as a real legacy install rather
# than an empty/leftover directory. Any one is enough for back-compat.
_LEGACY_MARKERS = ("config.json", "people_map.json")


def _has_legacy_install(legacy: Path) -> bool:
    """Return True if ``legacy`` is a real legacy install, not an empty dir.

    A bare ``palace`` directory created by some other tool should not hijack
    the XDG path, so the palace sub-directory only counts when it contains
    an actual ChromaDB store (``chroma.sqlite3``).
    """
    if any((legacy / marker).is_file() for marker in _LEGACY_MARKERS):
        return True
    return (legacy / "palace" / "chroma.sqlite3").is_file()


def _default_config_dir() -> Path:
    """Return the default config directory.

    See the module docstring for the resolution order.
    """
    env_dir = os.environ.get("MEMPALACE_CONFIG_DIR")
    if env_dir and env_dir.strip():
        return Path(env_dir).expanduser()

    legacy = Path.home() / ".mempalace"
    if legacy.is_dir() and _has_legacy_install(legacy):
        return legacy

    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg and xdg.strip():
        xdg_path = Path(xdg).expanduser()
        # Per XDG spec, relative paths must be ignored as invalid.
        if xdg_path.is_absolute():
            return xdg_path / "mempalace"

    return Path.home() / ".config" / "mempalace"


# DEPRECATED: kept only for backward compatibility with external importers.
# This constant is frozen at the legacy location and is NOT XDG-aware — prefer
# MempalaceConfig().palace_path in new code.
DEFAULT_PALACE_PATH = os.path.expanduser("~/.mempalace/palace")
DEFAULT_COLLECTION_NAME = "mempalace_drawers"
DEFAULT_BACKEND = "chroma"
DEFAULT_EMBEDDINGGEMMA2_REVISION = "914f7f89142e33e77833254d9c9b90c3cef7303b"
logger = logging.getLogger(__name__)

# JSON sidecars that live inside the palace dir (#488). Code that puts a fresh palace dir in place of the old one
# (migrate, an in-place repair rebuild) copies these across, as it does the KG SQLite.
PALACE_SIDECAR_FILES = ("tunnels.json", "hallways.json")
_SIDECAR_OUTSIDE_WARNED: set = set()


def sidecar_outside_palace(current: str) -> str:
    """Where releases before #488 kept the sidecar now at ``current`` (``<palace>/<name>``): beside the palace
    dir, ``<parent of palace>/<name>``."""
    return os.path.join(os.path.dirname(os.path.dirname(current)), os.path.basename(current))


def warn_sidecar_outside_palace(current: str, log: logging.Logger) -> str:
    """Name a sidecar file still at its pre-#488 place, beside the palace dir, once a process. Returns that path.

    The file there is never read, merged or moved: sibling palaces shared it, so which palace's entries it holds
    is not knowable here, and merging graph state from two places could overwrite newer data. When the palace dir
    holds its own file too, that one wins.
    """
    outside = sidecar_outside_palace(current)
    if outside == current or not os.path.exists(outside):
        return outside
    key = (current, outside)
    if key in _SIDECAR_OUTSIDE_WARNED:
        return outside
    _SIDECAR_OUTSIDE_WARNED.add(key)
    if os.path.exists(current):
        log.warning(
            "'%s' (where releases before #488 kept it, beside the palace dir) is ignored: this palace reads "
            "'%s'. Nothing is merged. Sibling palaces shared the old file; remove it once none of them needs it.",
            outside,
            current,
        )
    else:
        log.warning(
            "'%s' (where releases before #488 kept it, beside the palace dir) is ignored: this palace now reads "
            "'%s', which does not exist yet. If the old file belongs to this palace alone, move it there; if "
            "sibling palaces shared it, copy it to each. Nothing is merged or moved automatically.",
            outside,
            current,
        )
    return outside


_EMBEDDINGGEMMA2_DIMENSIONS = frozenset({768, 512, 256, 128})
# Upper bound for embeddinggemma2_batch_size: larger values are almost
# certainly a typo and would allocate far beyond any GPU's memory.
_EMBEDDINGGEMMA2_MAX_BATCH_SIZE = 1024
_BATCH_SIZE_WARNED: set = set()
_EMBEDDINGGEMMA2_MODALITIES = frozenset({"text", "text+vision", "text+audio", "all"})
DEFAULT_MILVUS_CONSISTENCY_LEVEL = "Strong"
_MILVUS_CONSISTENCY_LEVELS = {
    "strong": "Strong",
    "session": "Session",
    "bounded": "Bounded",
    "eventually": "Eventually",
}

# How many timestamped palace backups to retain before the oldest are
# pruned. Applies to the accumulating backups written by ``mempalace
# migrate`` and ``mempalace repair max-seq-id`` — see
# ``MempalaceConfig.max_backups``.
DEFAULT_MAX_BACKUPS = 10

# Weights for the hybrid re-rank blend (vector embedding-similarity vs BM25
# lexical) in ``searcher._hybrid_rank``. These were the function's hardcoded
# defaults; surfaced as config so users can retune the blend without patching
# site-packages (#2298).
DEFAULT_HYBRID_VECTOR_WEIGHT = 0.6
DEFAULT_HYBRID_BM25_WEIGHT = 0.4


def normalize_milvus_consistency_level(value) -> str:
    raw = str(value).strip() if value else DEFAULT_MILVUS_CONSISTENCY_LEVEL
    normalized = _MILVUS_CONSISTENCY_LEVELS.get(raw.lower())
    if normalized:
        return normalized
    allowed = ", ".join(_MILVUS_CONSISTENCY_LEVELS.values())
    raise ValueError(f"milvus_consistency_level must be one of: {allowed}")


def sqlite_read_uri(db_path: str) -> str:
    """Return a read-only ``file:`` URI for ``sqlite3.connect(..., uri=True)``.

    A bare ``f"file:{db_path}?mode=ro"`` mis-parses paths containing spaces or
    other URI-reserved characters — common in real home directories (a Windows
    user folder like ``First Last``, many macOS paths). ``pathname2url``
    percent-encodes the path and normalizes separators so the database opens on
    every platform.
    """
    from urllib.request import pathname2url

    db_path = os.fspath(db_path)
    return f"file:{pathname2url(db_path)}?mode=ro"


def _is_wal_without_sidecars(db_path: str) -> bool:
    """True for a WAL database whose ``-wal``/``-shm`` sidecars are both absent.

    Byte 18 of the SQLite header is the file format write version: 1 for a
    rollback journal, 2 for WAL. Reading it costs one open and answers the
    question a connection cannot answer without already being usable.
    """
    if os.path.exists(f"{db_path}-shm") or os.path.exists(f"{db_path}-wal"):
        return False
    try:
        with open(db_path, "rb") as handle:
            header = handle.read(19)
    except OSError:
        # Unreadable for another reason; let the normal open report it.
        return False
    return len(header) == 19 and header[:16] == b"SQLite format 3\x00" and header[18] == 2


def connect_sqlite_read(
    db_path: str, *, timeout: "float | None" = None, check_same_thread: bool = True
):
    """Open ``db_path`` for reading, and keep reading when ``mode=ro`` cannot.

    A WAL database whose ``-wal`` and ``-shm`` sidecars are absent cannot be
    read through a read-only connection on every SQLite build: Apple's system
    library, which CPython links on macOS, accepts the connect and then fails
    the first statement with ``SQLITE_CANTOPEN``, because a read-only
    connection may not create the shared-memory index that WAL needs. The
    sidecars are absent exactly when nothing holds the palace open, which is
    the ordinary state before this process opens chroma, so a healthy palace
    came back as unreadable and the integrity gate refused every tool (#2489).

    Only that case takes a normal open, which creates the sidecars the
    read-only connection may not and takes SQLite's usual locks. ``immutable=1``
    would also open, but it disables locking and can read a torn page set from
    under a live writer, so it is not a substitute. Everything else keeps the
    read-only connection it had.
    """
    import sqlite3

    kwargs = {} if timeout is None else {"timeout": timeout}
    if not check_same_thread:
        kwargs["check_same_thread"] = False
    if _is_wal_without_sidecars(db_path):
        return sqlite3.connect(os.fspath(db_path), **kwargs)
    return sqlite3.connect(sqlite_read_uri(db_path), uri=True, **kwargs)


@lru_cache(maxsize=1)
def get_configured_collection_name() -> str:
    """Return the configured drawer collection name without repeated config-file reads.

    A config object without the attribute (a test's stand-in, an older config shim) means the default name.
    """
    return getattr(MempalaceConfig(), "collection_name", None) or DEFAULT_COLLECTION_NAME


# Single source of truth for chunking defaults. ``mempalace.miner``
# imports these so the legacy module-level ``CHUNK_SIZE`` /
# ``CHUNK_OVERLAP`` / ``MIN_CHUNK_SIZE`` constants stay in sync with
# ``MempalaceConfig.chunk_*``. Putting them here (not in miner.py) keeps
# the config layer self-contained and avoids circular imports.
DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 100
DEFAULT_MIN_CHUNK_SIZE = 50

DEFAULT_TOPIC_WINGS = [
    "emotions",
    "consciousness",
    "memory",
    "technical",
    "identity",
    "family",
    "creative",
]

DEFAULT_HALL_KEYWORDS = {
    "emotions": [
        "scared",
        "afraid",
        "worried",
        "happy",
        "sad",
        "love",
        "hate",
        "feel",
        "cry",
        "tears",
    ],
    "consciousness": [
        "consciousness",
        "conscious",
        "aware",
        "real",
        "genuine",
        "soul",
        "exist",
        "alive",
    ],
    "memory": ["memory", "remember", "forget", "recall", "archive", "palace", "store"],
    "technical": [
        "code",
        "python",
        "script",
        "bug",
        "error",
        "function",
        "api",
        "database",
        "server",
    ],
    "identity": ["identity", "name", "who am i", "persona", "self"],
    "family": [
        "family",
        "kids",
        "children",
        "daughter",
        "son",
        "parent",
        "mother",
        "father",
    ],
    "creative": [
        "game",
        "gameplay",
        "player",
        "app",
        "design",
        "art",
        "music",
        "story",
    ],
}


def _normalize_backend_name(raw):
    backend = str(raw).strip().lower()
    aliases = {
        "chromadb": "chroma",
        "pg": "postgres",
        "postgresql": "postgres",
    }
    return aliases.get(backend, backend)


def _write_target(path: Path) -> Path:
    """The file a write should replace, following a symlink to it.

    A config kept in a dotfiles checkout is reached through a link, and the
    setters wrote through it. Replacing the link itself would leave the real
    file holding what it held and send this setting, and every later one,
    somewhere the user is not looking, so the temporary file, the rename and
    the quarantine all happen at the target instead. ``realpath`` follows the
    whole chain rather than one link, which is the file the reader would have
    got.

    A link this call cannot ``lstat`` is not reported as "not a link": that
    reading would send the write through ``os.replace`` and put a regular file
    where the link was. The error is raised instead, since the caller has to
    write somewhere and there is no safe guess about where.
    """
    try:
        is_link = stat.S_ISLNK(os.lstat(str(path)).st_mode)
    except FileNotFoundError:
        return path
    if is_link:
        return Path(os.path.realpath(str(path)))
    return path


def _fsync_directory(directory: Path) -> None:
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


def _keep_unreadable_file(path: Path):
    """Move a file whose contents did not parse aside, keeping its bytes.

    Renaming needs write permission on the directory rather than on the file,
    and the caller is left with a free name to write. ``FileNotFoundError``
    from the rename is the one outcome that establishes there was nothing to
    keep; every other failure leaves the file where it is and is raised,
    because a file that could not be moved is not one to write over.

    A file this process could not read at all never reaches here: that state
    declines the write outright rather than renaming anything.

    Returns the path the old file now lives at, or ``None`` when there was
    nothing there.
    """
    path = _write_target(path)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    fd, target = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f"{path.name}.unreadable-{stamp}-",
    )
    os.close(fd)
    try:
        os.replace(str(path), target)
    except FileNotFoundError:
        _unlink_quietly(target)
        return None
    except OSError:
        _unlink_quietly(target)
        raise
    return target


def _make_config_dir(directory: Path) -> None:
    """Create the config directory, restricted to the owner when this call makes it.

    ``mkdir(mode=...)`` is masked by the umask, so the mode is set afterwards,
    and only on a directory this call created: the config written here holds
    the user's ``people_map``, while a directory that was already there has
    whatever the user gave it and is not this function's to change. That is
    narrower than ``init()``, which sets the mode on an existing directory too.

    Raises whatever stopped it, which is what ``develop`` did: three setters
    and ``save_people_map`` created the directory outside any ``try``, so a
    directory they could not make came out as ``PermissionError``. Only
    ``set_hook_setting`` did not create it at all and returned instead, which
    is what ``tool_hook_settings`` relies on, and that one still returns: it
    reaches this through the writer, where the error becomes a message.
    """
    existed = directory.is_dir()
    directory.mkdir(parents=True, exist_ok=True)
    if not existed:
        try:
            directory.chmod(0o700)
        except (OSError, NotImplementedError):
            pass  # Windows has no Unix permission bits; init() tolerates this too.


def _unlink_quietly(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _write_json_in_place(path: Path, payload) -> None:
    """Write without the rename, for a directory that refuses a new name.

    This is what the setters did before this module wrote atomically. It is
    kept for the one case where the atomic write cannot run at all, since a
    setting that is lost outright is worse than one written without
    crash-safety.
    """
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError):
        pass


def _atomic_write_json(path: Path, payload) -> None:
    """Serialize ``payload`` into ``path`` through a temporary file.

    The rename is what publishes the new contents, so an interrupted write
    leaves the previous file exactly where it was rather than emptied or half
    serialized, and the directory is synced afterwards so the rename itself
    survives a crash, the way ``EntityRegistry.save`` does.

    The temporary file carries this process's pid, so two processes writing
    the same config never share one. A run killed between the write and the
    rename leaves that file behind, and nothing here removes it. It is opened
    ``O_NOFOLLOW``, so a symlink dropped at that name is not written through,
    and anything else in the way of that name sends the write to a name the
    directory picks rather than to a write without the rename.

    A directory that will not take a name it chose itself is the one case that
    falls back to writing in place: a read-only config directory whose config
    is still writable is what reaches it, and the setters wrote into it
    without complaint before this.
    """
    path = _write_target(path)
    tmp = str(path.with_name(f"{path.name}.tmp-{os.getpid()}"))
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
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            # The message follows the write rather than announcing it: a
            # directory that refuses the temporary file often refuses the
            # write too, and saying the file was written in place before
            # finding that out is how the caller's failure message ends up
            # contradicted.
            _write_json_in_place(path, payload)
            print(
                f"  ! {path.parent} would not take a temporary file, so {path.name} was "
                "written in place and an interrupted write can truncate it",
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
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        _unlink_quietly(tmp)
        raise
    try:
        os.replace(tmp, str(path))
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
        # The temporary file holds this write, complete and fsynced. Removing
        # it before writing in place would trade a finished copy for a write
        # that truncates first, so it is removed after that write returns, and
        # named if it could not be.
        try:
            _write_json_in_place(path, payload)
        except BaseException:
            # That write truncates before it serializes, so what was there is
            # gone whether or not this one finished.
            print(
                f"  ! {path.name} was not written and may have been truncated; "
                f"{tmp} holds what this call was asked to save",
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
            f"  ! {path.parent} would not take the rename, so {path.name} was "
            "written in place and an interrupted write can truncate it",
            file=sys.stderr,
        )
        return
    _fsync_directory(path.parent)


def _json_type_name(value) -> str:
    """Name a decoded JSON value by its JSON type, for messages."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


# (path, problem) pairs already reported by this process. MempalaceConfig is
# built many times per process (CLI, MCP, hooks, search), and one unusable
# file should be one line on stderr, not one per construction.
_WARNED_UNUSABLE_CONFIGS: set = set()


def _warn_unusable_config_once(config_file: Path, problem: str) -> None:
    """Say on stderr that ``config_file`` is being ignored, once per process."""
    key = (str(config_file), problem)
    if key in _WARNED_UNUSABLE_CONFIGS:
        return
    _WARNED_UNUSABLE_CONFIGS.add(key)
    print(
        f"  ! {config_file} {problem}; ignoring it and using default settings. "
        "Fix or remove it; the next settings write keeps it aside and starts a new one.",
        file=sys.stderr,
    )


class MempalaceConfig:
    """Configuration manager for MemPalace.

    Load order: env vars > config file > defaults.
    """

    def __init__(self, config_dir=None, palace_path=None):
        """Initialize config.

        Args:
            config_dir: Override config directory (useful for testing).
                        Defaults to the XDG-aware base directory — see
                        _default_config_dir() for the resolution order.
            palace_path: Explicit palace data directory. This is primarily
                         used by CLI operations that received ``--palace``;
                         it takes precedence over environment and file config.
        """
        self._config_dir = Path(config_dir).expanduser() if config_dir else _default_config_dir()
        self._config_file = self._config_dir / "config.json"
        self._people_map_file = self._config_dir / "people_map.json"
        self._palace_path_override = (
            os.path.abspath(os.path.expanduser(str(palace_path)))
            if palace_path is not None
            else None
        )
        self._file_config = {}
        # What this process established about the file on disk, which decides
        # what the first setter is allowed to do with it. The defaults below
        # apply either way, as they always did, but they stop being written
        # over a file nobody read.
        #   "absent"   nothing resolved under that name
        #   "read"     this is its content
        #   "unparsed" it was read and is not a JSON object: a truncated write
        #              or a hand-edit that lost a brace lands here, and the
        #              first setter renames it aside before writing
        #   "unread"   it is there and could not be read at all, a permission
        #              bit or a directory at that name, and the first setter
        #              declines rather than writing defaults into it
        self._file_config_state = "absent"
        self._file_config_error = None
        # Why an "unparsed" file was set aside, for the warnings below.
        self._file_config_problem = None
        try:
            raw = self._config_file.read_bytes()
        except FileNotFoundError:
            raw = None
        except OSError as exc:
            # Present, or unreachable: not proven absent, so not ours to lose.
            # A permission bit, a directory at that name, a symlink loop and a
            # share that stopped answering all arrive here, and the setter's
            # message names which one rather than guessing at permissions.
            raw = None
            self._file_config_state = "unread"
            self._file_config_error = exc
        if raw is not None:
            try:
                # ``utf-8-sig`` rather than ``utf-8``: a BOM is what a
                # Windows editor leaves on an otherwise valid config, and
                # ``json.loads`` on bytes accepts one, so decoding by hand has
                # to accept it too.
                loaded = json.loads(raw.decode("utf-8-sig"))
            except ValueError:
                # JSONDecodeError and UnicodeDecodeError are both ValueErrors:
                # text that is not JSON, and bytes that are not UTF-8.
                self._file_config_state = "unparsed"
                self._file_config_problem = "does not parse"
            else:
                if isinstance(loaded, dict):
                    self._file_config = loaded
                    self._file_config_state = "read"
                else:
                    # Valid JSON whose top level is not an object (``null``,
                    # ``[]``, ``"x"``, ``42``, ``true``). Every setting reads
                    # it through ``.get()``, so it is treated exactly like a
                    # file that does not parse: defaults now, kept aside by
                    # the first setter (#2234).
                    self._file_config_state = "unparsed"
                    self._file_config_problem = (
                        f"is a JSON {_json_type_name(loaded)}, not an object"
                    )
            if self._file_config_state == "unparsed":
                _warn_unusable_config_once(self._config_file, self._file_config_problem)

    @property
    def search_config_fingerprint(self) -> str:
        """Stable digest of the effective search configuration for this process.

        A long-running Hub keeps this configuration snapshot and may also keep
        a collection opened from it.  CLI search forwarding compares this
        digest with a freshly loaded config so a changed ``config.json`` falls
        back to the direct path instead of querying stale Hub state.

        Hash only resolved settings that affect the currently selected search
        backend.  This detects relevant file edits and Hub-start environment
        overrides without treating hook/UI settings or inactive-backend values
        as stale search state.  The digest keeps secrets out of the registry.
        """
        try:
            # Match the backend selection used by palace.get_collection(),
            # including artifact auto-detection for an existing palace.
            from .palace import resolve_backend_name

            backend = resolve_backend_name(self.palace_path)
            backend_resolution_error = None
        except Exception as exc:  # noqa: BLE001 - fingerprint must remain total
            # A mismatched or otherwise invalid palace still needs a stable
            # digest so the Hub gate can fall back to the direct path, where
            # normal backend opening reports the actionable error.
            backend = self.backend
            backend_resolution_error = f"{type(exc).__name__}: {exc}"
        from .embedding import UnknownEmbeddingModelError

        embedding_model_error = None
        try:
            embedding_model = self.embedding_model
        except UnknownEmbeddingModelError as exc:
            # Same contract as the backend: stay total and let the direct path
            # report the misspelled model.
            embedding_model = self._configured_embedding_model()
            embedding_model_error = f"{type(exc).__name__}: {exc}"
        effective = {
            "backend": backend,
            "collection_name": self.collection_name,
            "embedding_model": embedding_model,
            "lang_explicit": self.lang_explicit,
        }
        if backend_resolution_error is not None:
            effective["backend_resolution_error"] = backend_resolution_error
        if embedding_model_error is not None:
            effective["embedding_model_error"] = embedding_model_error
        if embedding_model == "openai-compat":
            effective.update(
                embedding_api_key=self.embedding_api_key,
                embedding_api_model=self.embedding_api_model,
                embedding_api_url=self.embedding_api_url,
            )
        elif embedding_model == "embeddinggemma2":
            effective.update(
                embeddinggemma2_dimension=self.embeddinggemma2_dimension,
                embeddinggemma2_modalities=self.embeddinggemma2_modalities,
                embeddinggemma2_revision=self.embeddinggemma2_revision,
                embedding_device=self.embedding_device,
                embedding_threads=self.embedding_threads,
            )
        else:
            effective.update(
                embedding_device=self.embedding_device,
                embedding_threads=self.embedding_threads,
            )
        try:
            if backend == "qdrant":
                effective.update(
                    qdrant_api_key=self.qdrant_api_key,
                    qdrant_namespace=self.qdrant_namespace,
                    qdrant_timeout=self.qdrant_timeout,
                    qdrant_url=self.qdrant_url,
                )
            elif backend == "milvus":
                effective.update(
                    milvus_consistency_level=self.milvus_consistency_level,
                    milvus_db_name=self.milvus_db_name,
                    milvus_namespace=self.milvus_namespace,
                    milvus_token=self.milvus_token,
                    milvus_uri=self.milvus_uri,
                )
            elif backend == "pgvector":
                effective.update(
                    pgvector_dsn=self.pgvector_dsn,
                    pgvector_namespace=self.pgvector_namespace,
                )
        except (TypeError, ValueError) as exc:
            # Invalid active-backend settings still need a stable digest. The
            # backend will report their validation error if search reaches it;
            # fingerprinting must never turn an unrelated config edit into a
            # CLI crash before the direct-path fallback can be selected.
            effective["backend_config_error"] = f"{type(exc).__name__}: {exc}"
        payload = json.dumps(
            effective, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def _persist_file_config(self):
        """Write ``_file_config`` to ``config.json``, keeping what it replaces.

        A file this process never read is renamed aside first, so a setter
        called on defaults cannot be the last word on settings nobody could
        read. The write itself goes through a temporary file, because
        truncating the config and serializing into it afterwards is what
        produced the unreadable files in the first place.
        """
        if self._file_config_state == "unread":
            # The file is there and this process could not open it. Its
            # contents are still whatever they are; the settings in memory are
            # this session's defaults, and writing them here is how a
            # permission bit or an absent volume turns into a lost config.
            print(
                f"  ! Not writing {self._config_file}: it exists and could not be read "
                f"({self._file_config_error}), so it is not overwritten. Move it aside "
                "or fix what is in its way.",
                file=sys.stderr,
            )
            return
        try:
            _make_config_dir(self._config_dir)
        except OSError as exc:
            print(
                f"  ! Could not create {self._config_dir} ({exc}), so "
                f"{self._config_file.name} was not written",
                file=sys.stderr,
            )
            return
        if self._file_config_state == "unparsed":
            try:
                kept = _keep_unreadable_file(self._config_file)
            except OSError as exc:
                print(
                    f"  ! Not writing {self._config_file}: it {self._file_config_problem} "
                    f"and could not be moved aside ({exc})",
                    file=sys.stderr,
                )
                return
            self._file_config_state = "read"
            if kept is not None:
                print(
                    f"  ! {self._config_file} {self._file_config_problem}; kept it as {kept} "
                    "and started a new one",
                    file=sys.stderr,
                )
        try:
            _atomic_write_json(self._config_file, self._file_config)
        except OSError as exc:
            print(f"  ! Could not write {self._config_file}: {exc}", file=sys.stderr)

    @property
    def daemon_url(self):
        """Optional palace-daemon URL. When set, mempalace's CLI and MCP
        server route through palace-daemon's /mcp proxy instead of opening
        a local chromadb client.

        Resolution mirrors palace_path: env (``PALACE_DAEMON_URL``) wins,
        ``config.json`` key ``"daemon_url"`` as fallback, ``None`` means
        run locally (current default).

        See techempower-org/mempalace#49 — the env-only signal silently
        failed when Claude Code's MCP spawn context didn't propagate the
        env var, routing writes to a local palace while status read green.
        Config-file fallback closes that gap for our multi-host deployment.
        """
        env_val = os.environ.get("PALACE_DAEMON_URL", "").strip()
        if env_val:
            return env_val.rstrip("/")
        cfg_val = (self._file_config.get("daemon_url") or "").strip()
        return cfg_val.rstrip("/") if cfg_val else None

    @property
    def daemon_strict(self) -> bool:
        """True when daemon-strict routing is active.

        Defaults True when ``daemon_url`` is set (env or config). Disable
        explicitly via ``PALACE_DAEMON_STRICT=0`` env or ``"daemon_strict":
        false`` in config.json — useful for test suites and offline
        development where the daemon isn't reachable.
        """
        if not self.daemon_url:
            return False
        env_val = os.environ.get("PALACE_DAEMON_STRICT")
        if env_val is not None:
            return env_val.strip() != "0"
        cfg_val = self._file_config.get("daemon_strict")
        if cfg_val is False:
            return False
        return True

    @property
    def auto_wake(self):
        """Opt-in wake-on-demand for a sleeping palace host.

        The daemon host may be a suspend-to-RAM machine where
        "unreachable" routinely means "asleep", not "down". When
        configured, connection-level failures in the CLI run the wake
        command (a Wake-on-LAN sender or similar), wait for the daemon's
        ``/health``, and retry once. See :mod:`mempalace.auto_wake`.

        ``config.json`` accepts a command string::

            {"auto_wake": "wakeonlan aa:bb:cc:dd:ee:ff"}

        or an object with tuning knobs::

            {"auto_wake": {"command": "wakeonlan aa:bb:cc:dd:ee:ff",
                           "timeout_seconds": 45,
                           "poll_interval_seconds": 2}}

        Returns a normalized dict (``command``, ``timeout_seconds``,
        ``poll_interval_seconds``) or ``None`` when disabled. The env
        escape hatch ``PALACE_AUTO_WAKE=0`` force-disables without
        editing config — useful for scripts that prefer fail-fast.
        Garbage values fall back to defaults; a missing/empty command
        disables (fail-open to "off": a typo must never make the CLI
        run an unexpected shell command).
        """
        env_val = os.environ.get("PALACE_AUTO_WAKE")
        if env_val is not None and env_val.strip().lower() in ("0", "false", "no"):
            return None
        raw = self._file_config.get("auto_wake")
        if isinstance(raw, str):
            raw = {"command": raw}
        if not isinstance(raw, dict):
            return None
        command = raw.get("command")
        if not isinstance(command, str) or not command.strip():
            return None

        def _bounded(key, default, lo, hi):
            try:
                val = float(raw.get(key, default))
            except (TypeError, ValueError):
                return default
            return min(max(val, lo), hi)

        return {
            "command": command.strip(),
            "timeout_seconds": _bounded("timeout_seconds", 45.0, 5.0, 300.0),
            "poll_interval_seconds": _bounded("poll_interval_seconds", 2.0, 0.5, 30.0),
        }

    @property
    def config_dir(self):
        """Active config directory (XDG-aware).

        Public accessor for the resolved config-dir path so callers outside
        ``config.py`` can derive sibling locations (write-ahead-log dir,
        cache dir, etc.) without reaching into ``_config_dir``.
        """
        return self._config_dir

    @property
    def palace_path(self):
        """Path to the memory palace data directory.

        Defaults to a "palace" sub-directory inside the active config
        directory, so the palace follows the config wherever XDG places it.
        """
        if self._palace_path_override is not None:
            return self._palace_path_override
        # Precedence: MEMPALACE_PALACE_PATH (documented, primary) >
        # MEMPALACE_PALACE (short alias accepted per #2366) > MEMPAL_PALACE_PATH (legacy).
        env_val = (
            os.environ.get("MEMPALACE_PALACE_PATH")
            or os.environ.get("MEMPALACE_PALACE")
            or os.environ.get("MEMPAL_PALACE_PATH")
        )
        if env_val:
            # Normalize: expand ~ and collapse .. to match the CLI --palace
            # code path (mcp_server.py:62) and prevent surprise redirection
            # when the env var contains unresolved components.
            return os.path.abspath(os.path.expanduser(env_val))
        return os.path.expanduser(
            self._file_config.get("palace_path", str(self._config_dir / "palace"))
        )

    @property
    def tunnel_file(self):
        """Path to the tunnel file, inside palace_path.

        It used to sit beside the palace dir, so sibling palaces (``~/palaces/a``
        and ``~/palaces/b``) read and wrote one file (#488). A file still there
        is named in a warning, never read: see ``warn_sidecar_outside_palace``.
        """
        return os.path.join(self.palace_path, "tunnels.json")

    @property
    def hallway_file(self):
        """Path to the hallway file, inside palace_path.

        Mirrors ``tunnel_file`` so within-wing hallway state is scoped to the
        configured palace. It is not stored in ChromaDB, and the palace dir
        swaps (migrate, an in-place repair rebuild) carry it across
        (``PALACE_SIDECAR_FILES``). Before it was palace-scoped the path was
        hardcoded under ``~/.mempalace/hallways.json`` (see
        ``hallways._legacy_hallway_file``), and until #488 it sat beside the
        palace dir, where sibling palaces shared it.
        """
        return os.path.join(self.palace_path, "hallways.json")

    @property
    def collection_name(self):
        """Storage collection name."""
        env_val = os.environ.get("MEMPALACE_COLLECTION_NAME")
        if env_val:
            return env_val
        return self._file_config.get("collection_name", DEFAULT_COLLECTION_NAME)

    @property
    def backend(self):
        """Storage backend name.

        Chroma remains the default. PostgreSQL must be explicitly enabled with
        MEMPALACE_BACKEND=postgres or config.json {"backend": "postgres"}.
        """
        return self.backend_override or DEFAULT_BACKEND

    @property
    def backend_override(self):
        """Explicit backend selection from env/config, or None for auto/default resolution."""
        # Resolution order matches resolve_backend_name (upstream RFC 001):
        # config.json beats MEMPALACE_BACKEND.
        raw = self._file_config.get("backend") or os.environ.get("MEMPALACE_BACKEND")
        if raw:
            return _normalize_backend_name(raw)
        return None

    @property
    def cross_encoder_rerank(self) -> bool:
        """Whether the optional cross-encoder rerank stage is enabled.

        Off by default — preserves the zero-model-at-query-time default
        (per JP's no-model-at-query-time rule from techempower-org/mempalace#179).
        Opt in via ``MEMPALACE_RERANK_CROSS_ENCODER=1`` env or
        ``"cross_encoder_rerank": true`` in config.json. Env wins.

        See ``mempalace.cross_encoder_rerank`` for the rerank stage
        itself and the related model / top-N knobs.
        """
        from . import cross_encoder_rerank as _cer

        return _cer.is_enabled(self._file_config)

    @property
    def cross_encoder_model(self) -> str:
        """Cross-encoder model name. Used only when ``cross_encoder_rerank``
        is enabled. Defaults to ``cross-encoder/ms-marco-MiniLM-L-6-v2`` —
        22M parameters, CPU-friendly, captures most of the rerank value
        per the True Memory comparison (`docs/research/2026-05-24-true-memory-comparison.md`).
        Override via ``MEMPALACE_RERANK_CROSS_ENCODER_MODEL`` env or
        ``"cross_encoder_model"`` in config.json.
        """
        from . import cross_encoder_rerank as _cer

        return _cer.get_model_name(self._file_config)

    @property
    def cross_encoder_top_n(self) -> int:
        """How many top hits to rerank. Defaults to 25.

        Override via ``MEMPALACE_RERANK_TOP_N`` env or
        ``"cross_encoder_top_n"`` in config.json. Latency scales linearly
        with this value; the rerank only reorders, so it's a quality/cost
        knob, not a recall floor.
        """
        from . import cross_encoder_rerank as _cer

        return _cer.get_top_n(self._file_config)

    @property
    def calibration_path(self):
        """Optional path to a fitted confidence calibrator JSON.

        When set, ``search_memories`` loads the calibrator and surfaces a
        ``confidence`` field (calibrated P(relevant)) on each vector hit.
        When unset or the file is missing, no ``confidence`` field is
        emitted — the system never fakes a calibrated score.

        Resolution mirrors ``palace_path``: env (``MEMPALACE_CALIBRATION_PATH``)
        wins, ``config.json`` key ``"calibration_path"`` as fallback,
        ``None`` means no calibration (current default).
        """
        env_val = os.environ.get("MEMPALACE_CALIBRATION_PATH", "").strip()
        if env_val:
            return os.path.abspath(os.path.expanduser(env_val))
        cfg_val = self._file_config.get("calibration_path")
        cfg_str = str(cfg_val).strip() if cfg_val is not None else ""
        return os.path.abspath(os.path.expanduser(cfg_str)) if cfg_str else None

    @property
    def postgres_dsn(self):
        """PostgreSQL DSN for the optional PostgreSQL backend."""
        env_val = os.environ.get("MEMPALACE_POSTGRES_DSN") or os.environ.get("MEMPALACE_PG_DSN")
        if env_val:
            return env_val
        return self._file_config.get("postgres_dsn") or self._file_config.get("pg_dsn")

    @property
    def kg_backend(self) -> str:
        """Knowledge-graph backend name. SQLite stays the default.

        Apache AGE is opt-in via ``MEMPALACE_KG_BACKEND=age`` or
        ``config.json {"kg_backend": "age"}``. When set to ``age`` the
        AGE backend uses ``postgres_dsn`` for its connection (AGE runs
        in the same Postgres database as the storage backend can).

        Lowercased before returning; falls back to ``"sqlite"`` on empty.
        """
        env = os.environ.get("MEMPALACE_KG_BACKEND", "").strip().lower()
        if env:
            return env
        raw = self._file_config.get("kg_backend", "sqlite")
        return str(raw).strip().lower() or "sqlite"

    @property
    def hallway_backend(self) -> str:
        """Hallway store backend. The JSON file stays the default.

        Postgres is opt-in via ``MEMPALACE_HALLWAY_BACKEND=postgres`` or
        ``config.json {"hallway_backend": "postgres"}``, and uses
        ``postgres_dsn`` for its connection.

        The default is deliberately unchanged even on a postgres palace: the
        hallway file is ~1 GB on the production host and the cutover is a
        deliberate step taken after the migration has been verified against
        real data, not a side effect of selecting a storage backend. A
        chroma/sqlite install never needs postgres for hallways at all.

        Lowercased before returning; falls back to ``"json"`` on empty.
        """
        env = os.environ.get("MEMPALACE_HALLWAY_BACKEND", "").strip().lower()
        if env:
            return env
        raw = self._file_config.get("hallway_backend", "json")
        return str(raw).strip().lower() or "json"

    @property
    def auto_query_enabled(self) -> bool:
        """Whether the auto-query classifier is active.

        Env ``AUTO_QUERY_ENABLED`` > config ``auto_query.enabled`` > False.
        """
        env_val = os.environ.get("AUTO_QUERY_ENABLED", "").strip().lower()
        if env_val:
            return env_val in ("1", "true", "yes")
        aq = self._file_config.get("auto_query", {})
        return bool(aq.get("enabled", False))

    @property
    def auto_query_mode(self) -> str:
        """Auto-query mode: off, dry-run, conservative, balanced, aggressive.

        Env ``AUTO_QUERY_MODE`` > config ``auto_query.mode`` > ``"off"``.
        """
        env_val = os.environ.get("AUTO_QUERY_MODE", "").strip().lower()
        if env_val:
            return env_val
        aq = self._file_config.get("auto_query", {})
        return str(aq.get("mode", "off")).strip().lower()

    @property
    def auto_query_depth_cache_ttl(self) -> int:
        """TTL (seconds) for the depth-refresh injection cache; 0 disables.

        Env ``AUTO_QUERY_DEPTH_CACHE_TTL`` > config ``auto_query.depth_cache_ttl``
        > 900. The depth query is deterministic per wing, so serving repeat
        fires from cache trades sub-second staleness bounds for skipping a
        ~1s daemon round-trip on every 10th turn.
        """
        env_val = os.environ.get("AUTO_QUERY_DEPTH_CACHE_TTL", "").strip()
        if env_val:
            coerced = self._try_coerce_int(env_val, minimum=0)
            if coerced is not None:
                return coerced
        aq = self._file_config.get("auto_query", {})
        coerced = self._try_coerce_int(aq.get("depth_cache_ttl"), minimum=0)
        return coerced if coerced is not None else 900

    @property
    def auto_query_min_similarity(self) -> float:
        """Confidence floor for auto-query injection (hybrid similarity).

        Env ``AUTO_QUERY_MIN_SIMILARITY`` > config ``auto_query.min_similarity``
        > 0.50. Fleet measurement (2026-09-03): relevant hits scored ~0.50–0.55,
        uniformly irrelevant hits 0.44–0.47 with a 0.026 spread. Below the
        floor the hook injects nothing — an honest "no hits" beats five bad
        ones. Set to 0 to disable.
        """
        raw = os.environ.get("AUTO_QUERY_MIN_SIMILARITY")
        if raw is None:
            aq = self._file_config.get("auto_query", {})
            raw = aq.get("min_similarity", 0.50) if isinstance(aq, dict) else 0.50
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 0.50

    @property
    def auto_query_min_bm25(self) -> float:
        """Floor for BM25-only candidates (no vector similarity) in auto-query.

        Env ``AUTO_QUERY_MIN_BM25`` > config ``auto_query.min_bm25`` > 1.5.
        """
        raw = os.environ.get("AUTO_QUERY_MIN_BM25")
        if raw is None:
            aq = self._file_config.get("auto_query", {})
            raw = aq.get("min_bm25", 1.5) if isinstance(aq, dict) else 1.5
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 1.5

    @property
    def auto_query_max_per_turn(self) -> int:
        """Max auto-query invocations per turn.

        Env ``AUTO_QUERY_MAX_PER_TURN`` > config ``auto_query.max_per_turn`` > 1.
        """
        env_val = os.environ.get("AUTO_QUERY_MAX_PER_TURN", "").strip()
        if env_val:
            coerced = self._try_coerce_int(env_val, minimum=0)
            if coerced is not None:
                return coerced
        aq = self._file_config.get("auto_query", {})
        coerced = self._try_coerce_int(aq.get("max_per_turn"), minimum=0)
        return coerced if coerced is not None else 1

    @property
    def auto_query_max_per_minute(self) -> int:
        """Max auto-query invocations per minute (rate limit).

        Env ``AUTO_QUERY_MAX_PER_MINUTE`` > config ``auto_query.max_per_minute`` > 6.
        """
        env_val = os.environ.get("AUTO_QUERY_MAX_PER_MINUTE", "").strip()
        if env_val:
            coerced = self._try_coerce_int(env_val, minimum=1)
            if coerced is not None:
                return coerced
        aq = self._file_config.get("auto_query", {})
        coerced = self._try_coerce_int(aq.get("max_per_minute"), minimum=1)
        return coerced if coerced is not None else 6

    @property
    def compact_recovery_max_chars(self) -> int:
        """Ceiling on the palace text re-injected after a context compaction.

        Env ``COMPACT_RECOVERY_MAX_CHARS`` > config
        ``compact_recovery.max_chars`` > 4000 (~1000 tokens). Wake-up L1 is
        capped at ~800 tokens by construction; this is the backstop so a
        recovery can never become the next context problem (#449).
        """
        env_val = os.environ.get("COMPACT_RECOVERY_MAX_CHARS", "").strip()
        if env_val:
            coerced = self._try_coerce_int(env_val, minimum=200)
            if coerced is not None:
                return coerced
        cr = self._file_config.get("compact_recovery", {})
        if not isinstance(cr, dict):
            cr = {}
        coerced = self._try_coerce_int(cr.get("max_chars"), minimum=200)
        return coerced if coerced is not None else 4000

    @property
    def wing_aliases(self) -> dict:
        """Mapping of directory basenames to canonical palace wing names.

        Useful when a project directory name differs from its palace wing
        (e.g., ``familiar.realm.watch`` → ``familiar_realm_watch``).

        Config ``wing_aliases`` > empty dict.
        """
        return self._file_config.get("wing_aliases", {})

    def resolve_wing(self, directory_name: str) -> str:
        """Resolve a project directory name to its canonical palace wing.

        Checks ``wing_aliases`` first, then falls back to the default
        normalization (lowercase, dots/dashes/spaces → underscores).
        """
        aliases = self.wing_aliases
        if directory_name in aliases:
            return aliases[directory_name]
        return directory_name.lower().replace(".", "_").replace("-", "_").replace(" ", "_")

    @property
    def room_aliases(self) -> dict:
        """Mapping of detected/input room names to canonical palace room names.

        Useful for overriding auto-detected room names or unifying variants
        (e.g., ``ui`` → ``frontend``, ``api`` → ``backend``).

        Config ``room_aliases`` > empty dict.
        """
        return self._file_config.get("room_aliases", {})

    def resolve_room(self, room_name: str) -> str:
        """Resolve a room name to its canonical palace room.

        Checks ``room_aliases`` first, then falls back to the default
        normalization (lowercase, dashes/spaces → underscores).
        """
        aliases = self.room_aliases
        if room_name in aliases:
            return aliases[room_name]
        normalized = room_name.lower()
        if normalized in aliases:
            return aliases[normalized]
        return normalized.replace("-", "_").replace(" ", "_")

    @property
    def qdrant_url(self):
        """Qdrant endpoint for the opt-in ``qdrant`` backend.

        Defaults to localhost so selecting Qdrant never silently sends memory
        to a remote service. Users can point at a LAN or cloud endpoint via
        config or ``MEMPALACE_QDRANT_URL`` when they deliberately choose that.
        """
        env_val = os.environ.get("MEMPALACE_QDRANT_URL")
        if env_val:
            return env_val.strip()
        return str(self._file_config.get("qdrant_url", "http://localhost:6333")).strip()

    @property
    def qdrant_api_key(self):
        """API key for the opt-in ``qdrant`` backend, if configured."""
        env_val = os.environ.get("MEMPALACE_QDRANT_API_KEY")
        if env_val:
            return env_val
        value = self._file_config.get("qdrant_api_key")
        return str(value) if value else None

    @property
    def qdrant_namespace(self):
        """Optional Qdrant collection namespace/prefix."""
        env_val = os.environ.get("MEMPALACE_QDRANT_NAMESPACE")
        if env_val:
            return env_val.strip()
        value = self._file_config.get("qdrant_namespace")
        return str(value).strip() if value else None

    @property
    def qdrant_timeout(self):
        """Qdrant HTTP timeout in seconds."""
        env_val = os.environ.get("MEMPALACE_QDRANT_TIMEOUT")
        raw = env_val if env_val is not None else self._file_config.get("qdrant_timeout", 10.0)
        try:
            timeout = float(raw)
        except (TypeError, ValueError):
            timeout = 10.0
        return timeout if timeout > 0 else 10.0

    @property
    def milvus_uri(self):
        """Milvus endpoint for the opt-in ``milvus`` backend.

        Defaults to ``None`` so selecting Milvus uses per-palace Milvus Lite at
        ``<palace>/milvus.db``. Set this only to deliberately use a shared
        Milvus server, Zilliz Cloud, or a custom local Lite file.
        """
        env_val = os.environ.get("MEMPALACE_MILVUS_URI")
        if env_val:
            return env_val.strip()
        value = self._file_config.get("milvus_uri")
        return str(value).strip() if value else None

    @property
    def milvus_token(self):
        """Token for the opt-in ``milvus`` backend, if configured."""
        env_val = os.environ.get("MEMPALACE_MILVUS_TOKEN")
        if env_val:
            return env_val
        value = self._file_config.get("milvus_token")
        return str(value) if value else None

    @property
    def milvus_db_name(self):
        """Optional Milvus database name for the opt-in ``milvus`` backend."""
        env_val = os.environ.get("MEMPALACE_MILVUS_DB_NAME")
        if env_val:
            return env_val.strip()
        value = self._file_config.get("milvus_db_name")
        return str(value).strip() if value else None

    @property
    def milvus_namespace(self):
        """Optional Milvus collection namespace/prefix."""
        env_val = os.environ.get("MEMPALACE_MILVUS_NAMESPACE")
        if env_val:
            return env_val.strip()
        value = self._file_config.get("milvus_namespace")
        return str(value).strip() if value else None

    @property
    def milvus_consistency_level(self):
        """Milvus read consistency level for the opt-in ``milvus`` backend."""
        env_val = os.environ.get("MEMPALACE_MILVUS_CONSISTENCY_LEVEL")
        if env_val:
            return normalize_milvus_consistency_level(env_val)
        value = self._file_config.get("milvus_consistency_level")
        return normalize_milvus_consistency_level(value)

    @property
    def pgvector_dsn(self):
        """Postgres DSN for the opt-in ``pgvector`` backend.

        Defaults to a localhost DSN so selecting pgvector never silently sends
        memory to a remote database. Point at a LAN or cloud Postgres via config
        or ``MEMPALACE_PGVECTOR_DSN`` only when deliberately chosen.
        """
        env_val = os.environ.get("MEMPALACE_PGVECTOR_DSN")
        if env_val:
            return env_val.strip()
        return str(
            self._file_config.get("pgvector_dsn", "postgresql://localhost:5432/mempalace")
        ).strip()

    @property
    def pgvector_namespace(self):
        """Optional pgvector table namespace/prefix for multi-tenant isolation."""
        env_val = os.environ.get("MEMPALACE_PGVECTOR_NAMESPACE")
        if env_val:
            return env_val.strip()
        value = self._file_config.get("pgvector_namespace")
        return str(value).strip() if value else None

    @property
    def pgvector_shared_namespace(self):
        """Optional shared table namespace for a pgvector palace spanning hosts.

        By default the pgvector backend derives each table name from a hash of
        the palace's *local* path, so several machines pointed at one Postgres
        silently write to separate tables instead of sharing memory. Set this to
        any name the whole fleet agrees on (letters, digits and ``_ - . / :``
        or spaces) and every node resolves the same tables.

        Leave unset — the default — for single-machine palaces; table naming is
        then exactly as before and no migration is needed. It is orthogonal to
        ``pgvector_namespace``, which stays the tenant-isolation dimension.
        """
        env_val = os.environ.get("MEMPALACE_PGVECTOR_SHARED_NAMESPACE")
        if env_val:
            return env_val.strip()
        value = self._file_config.get("pgvector_shared_namespace")
        return str(value).strip() if value else None

    @property
    def people_map(self):
        """Mapping of name variants to canonical names."""
        if self._people_map_file.exists():
            try:
                with open(self._people_map_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                pass
        return self._file_config.get("people_map", {})

    @property
    def hooks_auto_save(self):
        """Whether the stop/precompact hooks should block for auto-save.

        When False, hooks pass through without blocking — equivalent to
        disabling auto-save while keeping hook scripts installed.
        """
        env_val = os.environ.get("MEMPALACE_HOOKS_AUTO_SAVE")
        if env_val is not None:
            return env_val.lower() not in ("false", "0", "no")
        hooks = self._file_config.get("hooks", {})
        return hooks.get("auto_save", True)

    @property
    def topic_wings(self):
        """List of topic wing names."""
        return self._file_config.get("topic_wings", DEFAULT_TOPIC_WINGS)

    @property
    def sensitive_markers(self):
        """Regular expressions that mark a conversation chunk as sensitive (``mempalace.sensitive``),
        added to its defaults. Site-specific names go here rather than in code."""
        markers = self._file_config.get("sensitive_markers", [])
        return list(markers) if isinstance(markers, list) else []

    @property
    def hall_keywords(self):
        """Mapping of hall names to keyword lists."""
        return self._file_config.get("hall_keywords", DEFAULT_HALL_KEYWORDS)

    @staticmethod
    def _try_coerce_int(value, minimum=None):
        """Coerce a raw config value to int, or ``None`` if it cannot be a
        valid setting.

        bool, empty/garbage string, non-numeric, and below-``minimum``
        values all return ``None``. Shared by ``_coerce_config_int``
        (which substitutes a documented default) and
        ``min_chunk_size_explicit`` (which must distinguish "unusable"
        from "explicitly set" without crashing the convo path).
        """
        if isinstance(value, bool):
            return None
        try:
            if isinstance(value, str):
                value = value.strip()
                if not value:
                    return None
            value = int(value)
        except (TypeError, ValueError, OverflowError):
            # OverflowError: JSON ``1e1000`` parses to float('inf'), and
            # ``int(inf)`` raises it — still just garbage config, not a crash.
            return None
        if minimum is not None and value < minimum:
            return None
        return value

    def _coerce_config_int(self, key: str, default: int, minimum=None) -> int:
        """Read an int config value, falling back to ``default`` on bad input.

        Hand-edited ``config.json`` is the most common source of garbage:
        a string, a bool, a negative number, or a JSON null. None of those
        should crash mining or hang ``chunk_text()`` — fall back silently
        to the documented default rather than letting a typo break ingest.
        """
        coerced = self._try_coerce_int(self._file_config.get(key, default), minimum)
        return default if coerced is None else coerced

    def _validated_chunk_config(self):
        """Return ``(chunk_size, chunk_overlap, min_chunk_size)`` post-validation.

        Enforces the invariants the miner relies on:
          * ``chunk_size >= 1``
          * ``0 <= chunk_overlap <= chunk_size // 2``. A larger overlap can
            loop the miner forever on short-line content (#2056)
          * ``min_chunk_size <= chunk_size`` — otherwise no chunk is ever
            large enough to file, and ingest silently produces 0 drawers

        Repairs (rather than raises) on violation so a single bad
        config.json key doesn't take ingest down.
        """
        chunk_size = self._coerce_config_int("chunk_size", DEFAULT_CHUNK_SIZE, minimum=1)
        chunk_overlap = self._coerce_config_int("chunk_overlap", DEFAULT_CHUNK_OVERLAP, minimum=0)
        min_chunk_size = self._coerce_config_int(
            "min_chunk_size", DEFAULT_MIN_CHUNK_SIZE, minimum=0
        )

        if chunk_overlap > chunk_size // 2:
            # Overlap past half the chunk size can hang miner.chunk_text's
            # windowing loop on short-line content (#2056): a boundary pull can
            # shrink a chunk below chunk_overlap, so
            # ``start = end - chunk_overlap`` stops advancing. Repair to the
            # default when it is still at most half, else clamp to the largest
            # safe overlap.
            chunk_overlap = min(DEFAULT_CHUNK_OVERLAP, chunk_size // 2)

        if min_chunk_size > chunk_size:
            min_chunk_size = (
                DEFAULT_MIN_CHUNK_SIZE if DEFAULT_MIN_CHUNK_SIZE <= chunk_size else chunk_size
            )

        return chunk_size, chunk_overlap, min_chunk_size

    @property
    def chunk_size(self) -> int:
        """Characters per drawer chunk (validated, ``>= 1``)."""
        return self._validated_chunk_config()[0]

    @property
    def chunk_overlap(self) -> int:
        """Overlap between adjacent chunks (validated, ``<= chunk_size // 2``)."""
        return self._validated_chunk_config()[1]

    @property
    def min_chunk_size(self) -> int:
        """Minimum chunk size — skip smaller chunks (validated, ``<= chunk_size``)."""
        return self._validated_chunk_config()[2]

    @property
    def min_chunk_size_explicit(self):
        """Validated ``min_chunk_size`` iff the user explicitly set it.

        Returns the coerced int when ``config.json`` defines a usable
        ``min_chunk_size`` (``>= 0`` and ``<= chunk_size``); ``None`` when
        the key is absent/null or the value is unusable. ``convo_miner``
        relies on the ``None`` sentinel to keep its lower 30-char floor
        (more permissive than the 50-char project default, so short
        exchanges are not dropped) for untuned users while still honoring
        an explicit override —
        replacing the raw, unvalidated ``_file_config`` reach that crashed
        convo ingest on a bad key (#1024 review).
        """
        raw = self._file_config.get("min_chunk_size")
        if raw is None:
            return None
        coerced = self._try_coerce_int(raw, minimum=0)
        if coerced is None or coerced > self.chunk_size:
            return None
        return coerced

    @property
    def entity_languages(self):
        """Languages whose entity-detection patterns should be applied.

        Reads from env var ``MEMPALACE_ENTITY_LANGUAGES`` (comma-separated)
        first, then the ``entity_languages`` field in ``config.json``,
        defaulting to ``["en"]``.
        """
        env_val = os.environ.get("MEMPALACE_ENTITY_LANGUAGES") or os.environ.get(
            "MEMPAL_ENTITY_LANGUAGES"
        )
        if env_val:
            return [s.strip() for s in env_val.split(",") if s.strip()] or ["en"]
        cfg = self._file_config.get("entity_languages")
        if isinstance(cfg, list) and cfg:
            return [str(s) for s in cfg]
        return ["en"]

    def set_entity_languages(self, languages):
        """Persist the entity-detection language list to ``config.json``."""
        normalized = [s.strip() for s in languages if s and s.strip()]
        if not normalized:
            normalized = ["en"]
        self._file_config["entity_languages"] = normalized
        # ``develop`` created the directory here, outside any ``try``, so this
        # setter raised when it could not be made. ``set_hook_setting`` did not
        # create it at all and returned instead, and that difference is kept:
        # ``tool_hook_settings`` does not wrap its call.
        _make_config_dir(self._config_dir)
        self._persist_file_config()
        return normalized

    @property
    def embedding_device(self):
        """Hardware device for the ONNX embedding model.

        Values: ``"auto"`` (default), ``"cpu"``, ``"cuda"``, ``"coreml"``,
        ``"dml"``; ``embeddinggemma2`` (PyTorch) takes ``"auto"``, ``"cpu"``,
        ``"cuda"`` and ``"mps"`` (see :mod:`mempalace.embedding`). Read from env ``MEMPALACE_EMBEDDING_DEVICE`` first, then
        ``embedding_device`` in ``config.json``, then ``"auto"``.

        ``auto`` resolves to the first available accelerator at runtime via
        :mod:`mempalace.embedding`; requesting an unavailable accelerator
        logs a warning and falls back to CPU.
        """
        env_val = os.environ.get("MEMPALACE_EMBEDDING_DEVICE")
        if env_val:
            return env_val.strip().lower()
        return str(self._file_config.get("embedding_device", "auto")).strip().lower()

    @property
    def embedding_model(self):
        """Embedding model identifier.

        Values: ``"minilm"`` (ChromaDB's all-MiniLM-L6-v2 — English-only),
        ``"embeddinggemma"`` (multilingual, 100+ languages, default for
        new installs since onboarding writes the choice), ``"adaptmem_ft"``
        (a local fine-tuned SentenceTransformer checkpoint — see
        :attr:`adaptmem_path`), ``"embeddinggemma2"`` (Google EmbeddingGemma 2),
        or ``"openai-compat"`` (embeddings served by an OpenAI-compatible
        ``/v1/embeddings`` endpoint — see ``embedding_api_url`` /
        ``embedding_api_model`` / ``embedding_api_key``). Read from env
        ``MEMPALACE_EMBEDDING_MODEL`` first, then ``embedding_model`` in
        ``config.json``, then ``"minilm"`` as a back-compat fallback for
        palaces created before onboarding asked the question.

        Switching models on an existing palace requires re-embedding
        (different vector space) — ChromaDB rejects reads when the persisted
        EF name doesn't match. Run ``mempalace repair rebuild-index`` after
        changing this value.

        The value is resolved to the embedder that will actually be built
        (:func:`mempalace.embedding._resolve_embedding_model`): an
        unrecognized name (including ``""`` and a JSON ``null``) is logged
        once with the configured value and reads as ``"minilm"``, so the
        identity a palace records and checks is the model that embeds it. A
        near miss of a supported name (``"embeddinggemm2"``, ``"openai"``)
        raises :class:`~mempalace.embedding.UnknownEmbeddingModelError`.
        """
        from .embedding import _resolve_embedding_model

        return _resolve_embedding_model(self._configured_embedding_model())

    def _configured_embedding_model(self) -> "str | None":
        """``embedding_model`` as configured (env first), stripped and lowercased.

        A JSON ``null`` in config.json stays ``None`` (not the string
        ``"none"``) so the fallback warning can show it as ``null``.
        """
        env_val = os.environ.get("MEMPALACE_EMBEDDING_MODEL")
        if env_val:
            return env_val.strip().lower()
        value = self._file_config.get("embedding_model", "minilm")
        return None if value is None else str(value).strip().lower()

    @property
    def embedding_threads(self) -> int:
        """Cap on the embedder's ONNX Runtime intra-op thread pool (#1068).

        ChromaDB's ONNX embedder builds its ``InferenceSession`` with no thread
        cap, so the intra-op pool defaults to the physical core count and a
        background ``mine`` pins every core — stacked Stop-hook fires turn into
        thermal events. ``OMP_NUM_THREADS`` is inert here (ORT owns its own
        pool), so the cap is applied via ``SessionOptions`` in
        :mod:`mempalace.embedding`.

        Read from env ``MEMPALACE_EMBEDDING_THREADS`` first, then
        ``embedding_threads`` in ``config.json``. Semantics:

        - unset / ``"auto"`` → half the logical CPUs (min 1), so a background
          mine leaves the machine usable out of the box.
        - a positive integer → exactly that many intra-op threads.
        - ``0`` or negative → uncapped: ORT's default (physical core count),
          for users who want maximum indexing throughput.
        """
        raw = os.environ.get("MEMPALACE_EMBEDDING_THREADS")
        if raw is None:
            raw = self._file_config.get("embedding_threads")
        if raw is None or str(raw).strip().lower() in ("", "auto"):
            return max(1, (os.cpu_count() or 2) // 2)
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            return max(1, (os.cpu_count() or 2) // 2)
        return val if val > 0 else 0

    @property
    def embeddinggemma_batch_size(self) -> int:
        """Documents per ``session.run()`` for the EmbeddingGemma ONNX model (#2330).

        The sub-batching added for #1770 bounds a run by document COUNT, not
        allocation: attention buffers scale with ``batch * padded_len ** 2``, so
        a batch of long documents can still exceed available memory at the
        module default (``mempalace.embedding._EMBEDDINGGEMMA_BATCH_SIZE``, 32).
        Read from env ``MEMPALACE_EMBEDDINGGEMMA_BATCH_SIZE`` first, then
        ``embeddinggemma_batch_size`` in ``config.json``, then the module
        default. Unset, non-numeric, or non-positive values fall back to the
        default rather than raising; ``EmbeddinggemmaONNX.__init__`` still
        raises on an explicitly-passed non-positive ``batch_size``.
        """
        from .embedding import _EMBEDDINGGEMMA_BATCH_SIZE

        raw = os.environ.get("MEMPALACE_EMBEDDINGGEMMA_BATCH_SIZE")
        if raw is None:
            raw = self._file_config.get("embeddinggemma_batch_size")
        if raw is None:
            return _EMBEDDINGGEMMA_BATCH_SIZE
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            return _EMBEDDINGGEMMA_BATCH_SIZE
        return val if val > 0 else _EMBEDDINGGEMMA_BATCH_SIZE

    @property
    def embeddinggemma2_batch_size(self) -> "int | None":
        """Documents per encode() call for EmbeddingGemma 2, or None for the default.

        The default depends on the device the model runs on (32 on CUDA, 4 on
        CPU and MPS; ``mempalace.embeddinggemma2``). Read from env
        ``MEMPALACE_EMBEDDINGGEMMA2_BATCH_SIZE`` first, then
        ``embeddinggemma2_batch_size`` in ``config.json``; a set value wins on
        every device. Separate from ``embeddinggemma_batch_size``, which sizes
        ONNX runs of the first EmbeddingGemma model. A value that is not an
        integer from 1 to 1024 logs one warning per process and value and
        means the per-device default.
        """
        source = "MEMPALACE_EMBEDDINGGEMMA2_BATCH_SIZE"
        raw = os.environ.get(source)
        if raw is None:
            source = "embeddinggemma2_batch_size"
            raw = self._file_config.get(source)
        if raw is None:
            return None
        val = None
        if not isinstance(raw, (bool, float)):
            try:
                val = int(str(raw).strip())
            except (TypeError, ValueError):
                val = None
        if val is not None and 1 <= val <= _EMBEDDINGGEMMA2_MAX_BATCH_SIZE:
            return val
        key = (source, repr(raw))
        if key not in _BATCH_SIZE_WARNED:
            _BATCH_SIZE_WARNED.add(key)
            logger.warning(
                "%s=%r is not an integer from 1 to %d; EmbeddingGemma 2 uses the "
                "per-device default batch size (32 on CUDA, 4 on CPU/MPS).",
                source,
                raw,
                _EMBEDDINGGEMMA2_MAX_BATCH_SIZE,
            )
        return None

    @property
    def embeddinggemma2_dimension(self) -> int:
        """EmbeddingGemma 2 output dimension (768, 512, 256, or 128).

        Read from ``MEMPALACE_EMBEDDINGGEMMA2_DIMENSION`` first, then
        ``embeddinggemma2_dimension`` in ``config.json``, then 768. Invalid
        values raise ``ValueError`` so the selected model cannot silently use
        a dimension different from the configured vector space.
        """
        raw = os.environ.get("MEMPALACE_EMBEDDINGGEMMA2_DIMENSION")
        if raw is None:
            raw = self._file_config.get("embeddinggemma2_dimension", 768)
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "embeddinggemma2_dimension must be one of 768, 512, 256, or 128"
            ) from exc
        if value not in _EMBEDDINGGEMMA2_DIMENSIONS:
            raise ValueError("embeddinggemma2_dimension must be one of 768, 512, 256, or 128")
        return value

    @property
    def embeddinggemma2_modalities(self) -> str:
        """Enabled modalities: text, text+vision, text+audio, or all.

        Read from ``MEMPALACE_EMBEDDINGGEMMA2_MODALITIES`` first, then
        ``embeddinggemma2_modalities`` in ``config.json``, then ``"text"``.
        Values are normalized to lowercase and invalid values raise
        ``ValueError``.
        """
        raw = os.environ.get("MEMPALACE_EMBEDDINGGEMMA2_MODALITIES")
        if raw is None:
            raw = self._file_config.get("embeddinggemma2_modalities", "text")
        value = str(raw).strip().lower()
        if value not in _EMBEDDINGGEMMA2_MODALITIES:
            allowed = ", ".join(sorted(_EMBEDDINGGEMMA2_MODALITIES))
            raise ValueError(f"embeddinggemma2_modalities must be one of: {allowed}")
        return value

    @property
    def embeddinggemma2_revision(self) -> str:
        """Immutable Hugging Face commit pinned for reproducible model loading.

        Read from ``MEMPALACE_EMBEDDINGGEMMA2_REVISION`` first, then
        ``embeddinggemma2_revision`` in ``config.json``, then the pinned
        default. Only a full 40-character hexadecimal commit is accepted;
        branch names and tags are mutable and rejected.
        """
        raw = os.environ.get("MEMPALACE_EMBEDDINGGEMMA2_REVISION")
        if raw is None:
            raw = self._file_config.get(
                "embeddinggemma2_revision", DEFAULT_EMBEDDINGGEMMA2_REVISION
            )
        value = str(raw).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError("embeddinggemma2_revision must be a 40-character hexadecimal commit")
        return value

    @property
    def hybrid_rank_vector_weight(self) -> float:
        """Weight of the vector (embedding-similarity) signal in the hybrid
        re-rank (``searcher._hybrid_rank``).

        Read from env ``MEMPALACE_HYBRID_VECTOR_WEIGHT`` first, then
        ``hybrid_rank_vector_weight`` in ``config.json``, then the built-in
        default (``0.6``). Unset, non-numeric, infinite, or negative values
        fall back to the default rather than raising — a hand-edited
        ``config.json`` shouldn't take retrieval down. The default reproduces
        the previously-hardcoded weight, so leaving it unset is a
        byte-identical blend (#2298).
        """
        return self._resolve_float_setting(
            "MEMPALACE_HYBRID_VECTOR_WEIGHT",
            "hybrid_rank_vector_weight",
            DEFAULT_HYBRID_VECTOR_WEIGHT,
        )

    @property
    def hybrid_rank_bm25_weight(self) -> float:
        """Weight of the BM25 (lexical) signal in the hybrid re-rank
        (``searcher._hybrid_rank``).

        Read from env ``MEMPALACE_HYBRID_BM25_WEIGHT`` first, then
        ``hybrid_rank_bm25_weight`` in ``config.json``, then the built-in
        default (``0.4``). Unset, non-numeric, infinite, or negative values
        fall back to the default rather than raising (#2298).
        """
        return self._resolve_float_setting(
            "MEMPALACE_HYBRID_BM25_WEIGHT",
            "hybrid_rank_bm25_weight",
            DEFAULT_HYBRID_BM25_WEIGHT,
        )

    def set_embedding_model(self, model: str) -> None:
        """Persist the embedding-model choice to ``config.json``.

        Onboarding calls this once on first run. Accepts ``"minilm"``,
        ``"embeddinggemma"``, ``"embeddinggemma2"``, or ``"openai-compat"``;
        other values are normalized to lowercase and persisted
        (:attr:`embedding_model` then reads unrecognized values as minilm,
        with a warning, and refuses near misses of supported names).
        """
        self._file_config["embedding_model"] = str(model).strip().lower()
        # ``develop`` created the directory here, outside any ``try``, so this
        # setter raised when it could not be made. ``set_hook_setting`` did not
        # create it at all and returned instead, and that difference is kept:
        # ``tool_hook_settings`` does not wrap its call.
        _make_config_dir(self._config_dir)
        self._persist_file_config()

    def set_backend(self, backend: str) -> None:
        """Persist the storage backend choice to ``config.json``."""
        backend = str(backend).strip().lower()
        from .backends import get_backend_class

        get_backend_class(backend)
        self._file_config["backend"] = backend
        # ``develop`` created the directory here, outside any ``try``, so this
        # setter raised when it could not be made. ``set_hook_setting`` did not
        # create it at all and returned instead, and that difference is kept:
        # ``tool_hook_settings`` does not wrap its call.
        _make_config_dir(self._config_dir)
        self._persist_file_config()

    def _resolve_str_setting(self, env_var: str, config_key: str):
        """Resolve a string setting: env var > ``config.json`` > ``None``.

        Whitespace-only values are treated as unset, so a blank env var or a
        hand-edited empty config key doesn't mask the value below it. Unlike
        ``embedding_model`` the result is not lower-cased — URLs, model ids,
        and API keys are case-sensitive.
        """
        env_val = os.environ.get(env_var)
        if env_val and env_val.strip():
            return env_val.strip()
        cfg_val = self._file_config.get(config_key)
        if isinstance(cfg_val, str) and cfg_val.strip():
            return cfg_val.strip()
        return None

    def _resolve_float_setting(self, env_var: str, config_key: str, default: float) -> float:
        """Resolve a float setting: env var > ``config.json`` > ``default``.

        Whitespace-only values are treated as unset, so a blank env var or a
        hand-edited empty config key doesn't mask the value below it. A set
        value that is not a finite, non-negative number falls back to
        ``default`` rather than raising — a stray type or non-numeric string
        in ``config.json`` shouldn't take retrieval down (mirrors
        ``embedding_threads`` / ``embeddinggemma_batch_size``).
        """
        raw = os.environ.get(env_var)
        if raw is None or not str(raw).strip():
            raw = self._file_config.get(config_key)
        if raw is None:
            return default
        try:
            val = float(str(raw).strip())
        except (TypeError, ValueError):
            return default
        if not math.isfinite(val) or val < 0:
            return default
        return val

    @property
    def embedding_api_url(self):
        """Base URL of the OpenAI-compatible ``/v1/embeddings`` endpoint.

        Used only when ``embedding_model == "openai-compat"``. Resolved from
        env ``MEMPALACE_EMBEDDING_API_URL`` first, then ``embedding_api_url``
        in ``config.json``; ``None`` when unset. Accepts a bare host, a
        ``…/v1`` base, or a full endpoint URL.
        """
        return self._resolve_str_setting("MEMPALACE_EMBEDDING_API_URL", "embedding_api_url")

    @property
    def embedding_api_model(self):
        """Server-side model id for the ``openai-compat`` embeddings endpoint.

        Resolved from env ``MEMPALACE_EMBEDDING_API_MODEL`` first, then
        ``embedding_api_model`` in ``config.json``; ``None`` when unset.
        """
        return self._resolve_str_setting("MEMPALACE_EMBEDDING_API_MODEL", "embedding_api_model")

    @property
    def embedding_api_key(self):
        """Optional bearer token / API key for the embeddings endpoint.

        Resolved from env ``MEMPALACE_EMBEDDING_API_KEY`` first, then
        ``embedding_api_key`` in ``config.json``; ``None`` when unset (for
        local endpoints that need no auth).
        """
        return self._resolve_str_setting("MEMPALACE_EMBEDDING_API_KEY", "embedding_api_key")

    @property
    def adaptmem_path(self):
        """Filesystem path to the AdaptMem fine-tuned encoder checkpoint.

        Only consulted when ``embedding_model == "adaptmem_ft"``. Read from env
        ``MEMPALACE_ADAPTMEM_PATH`` first, then ``adaptmem_path`` in
        ``config.json``; ``None`` when neither is set (the encoder then raises a
        clear error telling the user to set the path).

        The checkpoint is a SentenceTransformer-shaped directory produced by
        techempower-org/adaptmem. Switching an existing palace to this model is
        a different vector space — run ``mempalace repair rebuild-index``.
        """
        env_val = os.environ.get("MEMPALACE_ADAPTMEM_PATH")
        if env_val and env_val.strip():
            return env_val.strip()
        file_val = self._file_config.get("adaptmem_path")
        if file_val and str(file_val).strip():
            return str(file_val).strip()
        return None

    @property
    def topic_tunnel_min_count(self):
        """Minimum number of overlapping confirmed topics required to create
        a cross-wing tunnel between two wings.

        Default is ``1`` — any single shared topic produces a tunnel. Bump
        to ``2+`` if your projects share lots of common-tech labels (Python,
        Docker, Git) and you want only meaningfully overlapping wings to
        link. Reads ``MEMPALACE_TOPIC_TUNNEL_MIN_COUNT`` env first, then the
        config-file value, then ``1``.
        """
        env_val = os.environ.get("MEMPALACE_TOPIC_TUNNEL_MIN_COUNT")
        if env_val:
            try:
                parsed = int(env_val)
                if parsed >= 1:
                    return parsed
            except ValueError:
                pass
        cfg_val = self._file_config.get("topic_tunnel_min_count")
        try:
            parsed = int(cfg_val) if cfg_val is not None else 1
        except (TypeError, ValueError):
            parsed = 1
        return max(1, parsed)

    @property
    def hallway_min_count(self):
        """Minimum co-occurrence count required to materialize a within-wing
        hallway between two entities.

        Mirrors :attr:`topic_tunnel_min_count` (same env > file > default
        resolution and ``>=1`` floor), but for the within-wing hallway
        primitive (``mempalace.hallways.compute_hallways_for_wing``) rather
        than the cross-wing topic tunnels. Default is ``2`` — a single
        co-occurrence is noise (two entities named together once in one drawer
        is not a real link); two or more is a real signal. Bump to ``3+`` if
        your corpus has loosely-associated entity pairs you don't want linked.
        Reads ``MEMPALACE_KG_HALLWAY_MIN_COUNT`` env first, then the
        ``hallway_min_count`` config-file value, then ``2``. Clamped to ``>=1``.
        """
        env_val = os.environ.get("MEMPALACE_KG_HALLWAY_MIN_COUNT")
        if env_val:
            try:
                parsed = int(env_val)
                if parsed >= 1:
                    return parsed
            except ValueError:
                pass
        cfg_val = self._file_config.get("hallway_min_count")
        try:
            parsed = int(cfg_val) if cfg_val is not None else 2
        except (TypeError, ValueError):
            parsed = 2
        return max(1, parsed)

    @property
    def max_backups(self) -> int:
        """Number of timestamped palace backups to retain before pruning.

        Applies to the accumulating, timestamped backups created by
        ``mempalace migrate`` (``<palace>.pre-migrate.<timestamp>``) and
        ``mempalace repair max-seq-id``
        (``chroma.sqlite3.max-seq-id-backup-<timestamp>``). Each of those
        commands writes a fresh full-size copy every run and historically
        never deleted the old ones, so on a machine that mines or repairs on
        a schedule the backup set could silently grow until it filled the
        disk. After each backup is written, copies beyond this count (oldest
        first) are removed.

        Reads ``MEMPALACE_MAX_BACKUPS`` env first, then ``max_backups`` in
        ``config.json``, then the default of ``10``. A value of ``0`` disables
        pruning and keeps every backup (use when an external retention policy
        manages cleanup). Negative or non-numeric values fall back to the
        default rather than crashing migrate/repair.
        """
        env_val = os.environ.get("MEMPALACE_MAX_BACKUPS")
        if env_val is not None:
            coerced = self._try_coerce_int(env_val, minimum=0)
            if coerced is not None:
                return coerced
        coerced = self._try_coerce_int(
            self._file_config.get("max_backups", DEFAULT_MAX_BACKUPS), minimum=0
        )
        return DEFAULT_MAX_BACKUPS if coerced is None else coerced

    @property
    def lang_explicit(self):
        """Primary language code when explicitly configured, else ``None``.

        Resolution order: ``MEMPALACE_LANG`` / ``MEMPAL_LANG`` env var, then
        ``config.json["lang"]``. Returns ``None`` if neither is set. Use this
        when a caller needs to know whether the user has opted in to locale
        behaviour (e.g. to avoid silently changing search scoring for palaces
        that have never set a language).
        """
        env_val = os.environ.get("MEMPALACE_LANG") or os.environ.get("MEMPAL_LANG")
        if env_val and env_val.strip():
            return env_val.strip()
        cfg = self._file_config.get("lang")
        if isinstance(cfg, str) and cfg.strip():
            return cfg.strip()
        return None

    @property
    def lang(self):
        """Primary language code for localized output and display.

        Resolution order: ``lang_explicit`` (env or config.json), first entry
        of ``entity_languages``, then ``"en"``. Always returns a non-empty
        string so callers that need a language for display purposes never
        have to handle ``None``. Code paths that must not silently change
        behaviour for unconfigured palaces should read ``lang_explicit``
        instead.
        """
        explicit = self.lang_explicit
        if explicit:
            return explicit
        entity_langs = self.entity_languages
        if entity_langs:
            return entity_langs[0]
        return "en"

    @property
    def hook_silent_save(self):
        """Whether the stop hook saves directly (True) or blocks for MCP calls (False)."""
        return self._file_config.get("hooks", {}).get("silent_save", True)

    @property
    def hook_desktop_toast(self):
        """Whether the stop hook shows a desktop notification via notify-send."""
        return self._file_config.get("hooks", {}).get("desktop_toast", False)

    def resolve_write_routing(self, scope: str) -> ResolvedWriteRoutingPolicy:
        """Resolve the configured write policy for ``hooks`` or ``cli``.

        Precedence is:

        1. scope-specific environment variable;
        2. global environment variable;
        3. legacy hook environment variable;
        4. scope-specific config value;
        5. global config value;
        6. legacy hook config value;
        7. ``direct``.

        This foundation does not change current hook or CLI behavior. The
        policy-aware consumers are introduced by follow-up PRs.
        """

        normalized_scope = str(scope).strip().lower()
        env_names = {
            "hooks": "MEMPALACE_HOOK_WRITE_ROUTING",
            "cli": "MEMPALACE_CLI_WRITE_ROUTING",
        }

        if normalized_scope not in env_names:
            raise WriteRoutingError("write routing scope must be 'hooks' or 'cli'")

        routing_config = self._file_config.get("write_routing", {})
        if routing_config is None:
            routing_config = {}

        if not isinstance(routing_config, dict):
            raise WriteRoutingError("config write_routing must be an object")

        candidates = [
            RoutingPolicyCandidate(
                env_names[normalized_scope],
                os.environ.get(env_names[normalized_scope]),
            ),
            RoutingPolicyCandidate(
                "MEMPALACE_WRITE_ROUTING",
                os.environ.get("MEMPALACE_WRITE_ROUTING"),
            ),
        ]

        if normalized_scope == "hooks":
            candidates.append(
                RoutingPolicyCandidate(
                    "MEMPALACE_HOOKS_DAEMON (legacy)",
                    os.environ.get("MEMPALACE_HOOKS_DAEMON"),
                    legacy_boolean=True,
                )
            )

        candidates.extend(
            [
                RoutingPolicyCandidate(
                    f"config write_routing.{normalized_scope}",
                    routing_config.get(normalized_scope),
                ),
                RoutingPolicyCandidate(
                    "config write_routing.default",
                    routing_config.get("default"),
                ),
            ]
        )

        if normalized_scope == "hooks":
            hooks_config = self._file_config.get("hooks", {})
            if hooks_config is None:
                hooks_config = {}

            if not isinstance(hooks_config, dict):
                raise WriteRoutingError("config hooks must be an object")

            candidates.append(
                RoutingPolicyCandidate(
                    "config hooks.daemon (legacy)",
                    hooks_config.get("daemon"),
                    legacy_boolean=True,
                )
            )

        return resolve_write_routing_policy(candidates)

    @property
    def hook_write_routing(self) -> WriteRoutingPolicy:
        """Resolved future routing policy for hook-triggered writes."""

        return self.resolve_write_routing("hooks").policy

    @property
    def cli_write_routing(self) -> WriteRoutingPolicy:
        """Resolved future routing policy for routine CLI writes."""

        return self.resolve_write_routing("cli").policy

    @property
    def hook_verbatim_mode(self):
        """Skip truncation/noise-stripping in transcript ingest.

        When True, ``normalize()`` preserves Claude Code system tags, hook
        chrome, full Bash commands, full Bash output, full Grep/Glob match
        lists, full Read/Edit/Write results, and uncapped tool inputs.
        Default False — existing behavior is unchanged for upstream-shape
        installs and for users who haven't opted in.
        """
        return self._file_config.get("hooks", {}).get("verbatim_mode", False)

    @property
    def hook_use_daemon(self):
        """Whether hooks should submit save/mine work to the opt-in daemon."""
        env_val = os.environ.get("MEMPALACE_HOOKS_DAEMON")
        if env_val is not None:
            return env_val.lower() in ("true", "1", "yes", "on")
        value = self._file_config.get("hooks", {}).get("daemon", False)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() in ("true", "1", "yes", "on")
        return value == 1

    def set_hook_setting(self, key: str, value: bool):
        """Update a hook setting and write config to disk."""
        if "hooks" not in self._file_config:
            self._file_config["hooks"] = {}
        self._file_config["hooks"][key] = value
        self._persist_file_config()

    # NOTE: legacy raw-passthrough ``chunk_size`` / ``chunk_overlap`` /
    # ``min_chunk_size`` properties were removed in the upstream/develop
    # merge — they shadowed the validated, coercing versions defined
    # earlier (~L482) and caused ingest to receive raw string/bool/
    # negative values from hand-edited config.json. The validated
    # accessors above are now the single source of truth (upstream PR
    # #1024 + #1519). Do not re-add the raw-passthrough form.

    def init(self):
        """Create config directory and write default config.json if it doesn't exist."""
        self._config_dir.mkdir(parents=True, exist_ok=True)
        # Restrict directory permissions to owner only (Unix)
        try:
            self._config_dir.chmod(0o700)
        except (OSError, NotImplementedError):
            pass  # Windows doesn't support Unix permissions
        if not self._config_file.exists():
            # Chunking parameters (chunk_size, chunk_overlap, min_chunk_size)
            # are intentionally NOT written here — convo_miner.py distinguishes
            # "user has tuned this" from "user is on defaults" by checking
            # ``_file_config.get("min_chunk_size") is None``. Writing the
            # miner.py defaults (50) into config.json breaks that detection
            # and silently overrides convo_miner's stricter 30-char floor,
            # dropping legitimate short conversation exchanges. Module-level
            # defaults already apply correctly when these keys are absent.
            # "backend" is intentionally NOT seeded: an absent key means
            # "resolve normally" (env, detected artifacts, chroma default),
            # and writing the default would make config.json silently win
            # over MEMPALACE_BACKEND under the RFC 001 resolution order.
            default_config = {
                "palace_path": self.palace_path,
                "collection_name": DEFAULT_COLLECTION_NAME,
                "topic_wings": DEFAULT_TOPIC_WINGS,
                "hall_keywords": DEFAULT_HALL_KEYWORDS,
            }
            with open(self._config_file, "w", encoding="utf-8") as f:
                json.dump(default_config, f, indent=2)
            # Restrict config file to owner read/write only
            try:
                self._config_file.chmod(0o600)
            except (OSError, NotImplementedError):
                pass
        return self._config_file

    def save_people_map(self, people_map):
        """Write people_map.json to config directory.

        Args:
            people_map: Dict mapping name variants to canonical names.
        """
        _make_config_dir(self._config_dir)
        _atomic_write_json(self._people_map_file, people_map)
        return self._people_map_file
