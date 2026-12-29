"""Paced, capped KG triple extraction through an OpenAI-compatible gateway.

Opt-in. Nothing here runs unless an operator installs and starts it with a full config. It sends
drawer text to the configured endpoint, which may be a hosted model, so it is for operators who
have chosen that trade. The default extraction path stays the local worker
(``kg_triple_worker``), and that path is unchanged apart from the optional ``extractor`` edge
property, which is omitted when None.

What it does: it drains ``mempalace_kg_extraction_queue``, but only rows queued at or after a
configured cutoff, newest first, so an old backlog is never claimed. Each drawer gets one chat
call, using the write-through prompt with the predicate rule closed to the canonical
vocabulary. Its triples go to AGE with the same mapping, ``valid_from`` and ``drawer:<id>``
context as the local worker, plus ``extractor=<tag>``.

The guards. Each is checked before every call, retries included:

  1. kill switch: the stop file exists, so release the claimed rows and exit 0;
  2. deadline: exit 0;
  3. total cap: spent + reserved + this call's worst case > the cap, so exit 0;
  4. day cap: the same per calendar day in ``DAY_TZ``, so release and sleep to the next day. A
     call counts on the day it is confirmed, right before its HTTP request starts; the request
     may reach the gateway after a local midnight that falls during connection setup. So at most
     ``CONCURRENCY`` calls, each at most its worst case, can land on the gateway's next day while
     booked on the day before. The day cap paces spend; the total cap and the gateway's own key
     budget are the money limits, and neither depends on the day;
  5. pacer: at most ``RATE_PER_MIN`` call starts in any trailing 60 s (ceiling 50), at most
     ``CONCURRENCY`` calls in flight (ceiling 2).

The spend ledger (SQLite) reserves each call's worst case before it is sent. The worst case is
every prompt byte as one input token plus ``max_tokens`` out, at the configured price. When the
response comes back, the call settles at the price applied to the response's ``usage``. A
timeout, a transport error, a 5xx or a missing ``usage`` settles at the reservation, because the
call may have been billed. The caps therefore hold with calls in flight and across restarts, within two
bounds: usage a gateway bills but does not report in the fields checked is not seen, and a call counts on the
day it was confirmed (see docs/kg-gateway-runner.md). The gateway key's own budget stays the outer cap.

A reply that does not parse as a JSON array is retried once. A second failure marks the row done
with ``error='gw:parse_failed'`` and writes no triples. Excluded drawers are never sent; they are
marked ``error='gw:excluded:<reason>'``. The exclusions are skip wings, a ``secret`` judgement,
a private source path, a secret-pattern hit, and text that redaction would change.

The key is read from a file that only its owner can read. It goes into the Authorization header
and nowhere else: never into argv, logs, the ledger, or error text. Logs carry drawer
fingerprints, counts and money, never drawer text or triples.

Exit status: 0 for a deliberate stop (kill switch, deadline, total cap), 1 for repeated
transient failures (systemd may restart), 2 for bad config, 3 for an auth or request failure
from the gateway (do not restart).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import re
import socket
import sqlite3
import stat
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from .kg_llm_extractor import (
    _DOCUMENT_PLACEHOLDER,
    MAX_TRIPLES,
    PROMPT_TEMPLATE,
    Triple,
    _parse_json_blob,
    _truncate,
    _validate,
    is_triple_reply,
)

logger = logging.getLogger("mempalace.kg_gateway_runner")

ENV_PREFIX = "MEMPALACE_KG_GW_"
MAX_RATE_PER_MIN = 50  # hard ceiling; config above it is refused
MAX_CONCURRENCY = 2  # hard ceiling; config above it is refused
MAX_TOKENS = 1024
PACER_WINDOW_S = 60.0
BACKOFF_429_S = 60.0
BACKOFF_TRANSIENT_S = 30.0
MAX_CONSECUTIVE_TRANSIENT = 5
MAX_CONSECUTIVE_REJECTED = 3
TOKEN_OVERHEAD = 64  # chat framing tokens on top of the prompt bytes, for the worst case
ERROR_PREFIX = "gw:"
# Attempts at one drawer whose triple writes fail (a transient database error). Each failed attempt
# takes back the edges it wrote and holds the row for the claim lease; the last completes it as
# ``gw:write_failed`` (not remembered, so a re-queue extracts again).
MAX_WRITE_ATTEMPTS = 3

EXIT_STOP, EXIT_TRANSIENT, EXIT_CONFIG, EXIT_FATAL = 0, 1, 2, 3


# ── prompt ────────────────────────────────────────────────────────────

OLD_PREDICATE_RULE = "- predicate is a lowercase verb phrase (works_on, depends_on, created_by, migrated_from, etc.)\n"


def vocab_prompt_template() -> str:
    """The write-through prompt with the predicate rule closed to the canonical relations."""
    from .kg_canonical_vocab import CANONICAL_RELATIONS

    names = [c.name for c in CANONICAL_RELATIONS]
    new_rule = (
        "- predicate MUST be exactly one of these names: "
        + ", ".join(names)
        + ". Use the closest one; if none fits, leave that fact out.\n"
    )
    if PROMPT_TEMPLATE.count(OLD_PREDICATE_RULE) != 1:
        raise RuntimeError("the write-through prompt's predicate rule moved; update the runner")
    return PROMPT_TEMPLATE.replace(OLD_PREDICATE_RULE, new_rule)


def build_messages(template: str, document: str) -> List[dict]:
    return [
        {"role": "user", "content": template.replace(_DOCUMENT_PLACEHOLDER, _truncate(document))}
    ]


def extractor_tag(model: str, template: str) -> str:
    return f"{model}/vocab-{hashlib.sha256(template.encode()).hexdigest()[:8]}"


def fingerprint(drawer_id: str) -> str:
    return hashlib.sha256(drawer_id.encode()).hexdigest()[:12]


def parse_reply(content: str) -> Tuple[bool, List[Triple]]:
    """(parsed, triples). Parsed means a JSON array (or a ``{"triples": [...]}`` style object) was
    found (``is_triple_reply``); a ``[]`` given as the answer is a success with no triples."""
    raw = (content or "").strip()
    if not is_triple_reply(raw):
        return False, []
    try:
        strict_obj: Any = json.loads(raw)
    except ValueError:
        strict_obj = None
    triples: List[Triple] = []
    items = _parse_json_blob(raw)
    if isinstance(strict_obj, dict) and all(
        isinstance(strict_obj.get(k), str) for k in ("subject", "predicate", "object")
    ):
        items = [strict_obj]  # the shared parser keeps only three fields of a lone object
    for item in items:
        t = _validate(item)
        if t is not None:
            triples.append(t)
        if len(triples) >= MAX_TRIPLES:
            break
    return True, triples


# ── config ────────────────────────────────────────────────────────────


class ConfigError(Exception):
    pass


def _parse_ts(value: str, name: str) -> datetime:
    try:
        ts = datetime.fromisoformat(value)
    except ValueError as e:
        raise ConfigError(f"{name} is not an ISO-8601 time") from e
    if ts.tzinfo is None:
        raise ConfigError(f"{name} needs a UTC offset")
    return ts


@dataclass
class Config:
    endpoint: str
    model: str
    key_file: Path
    price_in_per_mtok: float
    price_out_per_mtok: float
    day_cap_usd: float
    total_cap_usd: float
    deadline: datetime
    queued_since: datetime
    state_dir: Path
    stop_file: Path
    day_tz: str = "UTC"
    rate_per_min: int = MAX_RATE_PER_MIN
    concurrency: int = MAX_CONCURRENCY
    skip_wings: frozenset = frozenset()
    private_path_prefixes: Tuple[str, ...] = ()
    disable_thinking: bool = True
    allow_plaintext: bool = False
    poll_interval_s: float = 30.0
    timeout_s: float = 120.0
    claim_lease_s: int = 900

    def __post_init__(self) -> None:
        if not (0 < self.rate_per_min <= MAX_RATE_PER_MIN):
            raise ConfigError(f"RATE_PER_MIN must be 1..{MAX_RATE_PER_MIN}")
        if not (0 < self.concurrency <= MAX_CONCURRENCY):
            raise ConfigError(f"CONCURRENCY must be 1..{MAX_CONCURRENCY}")
        for name in ("price_in_per_mtok", "price_out_per_mtok", "day_cap_usd", "total_cap_usd"):
            v = getattr(self, name)
            # ``float()`` accepts inf and nan; either would switch a spend guard off.
            if not (isinstance(v, (int, float)) and math.isfinite(v) and v > 0):
                raise ConfigError(f"{name.upper()} must be a finite number > 0")
        if not self.skip_wings:
            raise ConfigError("SKIP_WINGS / SKIP_WINGS_FILE name no wings (exclusions fail closed)")
        check_endpoint(self.endpoint, self.allow_plaintext)
        if self.day_cap_usd > self.total_cap_usd:
            raise ConfigError("DAY_CAP_USD is above TOTAL_CAP_USD")
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo(self.day_tz)
        except Exception as e:  # noqa: BLE001
            raise ConfigError("DAY_TZ is not a known time zone") from e

    @classmethod
    def from_env(cls, env: Optional[Dict[str, str]] = None) -> "Config":
        env = dict(os.environ if env is None else env)

        def get(name: str, required: bool = True, default: Optional[str] = None) -> Optional[str]:
            v = env.get(ENV_PREFIX + name)
            if v is None or v.strip() == "":
                if required:
                    raise ConfigError(f"{ENV_PREFIX}{name} is required (no default)")
                return default
            return v.strip()

        def num(name: str) -> float:
            try:
                return float(get(name))  # type: ignore[arg-type]
            except ValueError as e:
                raise ConfigError(f"{ENV_PREFIX}{name} is not a number") from e

        def whole(name: str) -> int:
            # int() of inf or nan raises outside num() (CodeRabbit on #722): a config error like any other
            v = num(name)
            if not math.isfinite(v):
                raise ConfigError(f"{ENV_PREFIX}{name} must be a finite number")
            return int(v)

        state_dir, stop_file = state_paths(env)
        # Private wings are deployment config, never built in. At least one source is required, and a
        # named file must exist: exclusions fail closed.
        skip_list = get("SKIP_WINGS", False)
        skip_file = get("SKIP_WINGS_FILE", False)
        if not skip_list and not skip_file:
            raise ConfigError(
                f"{ENV_PREFIX}SKIP_WINGS or {ENV_PREFIX}SKIP_WINGS_FILE is required (no default)"
            )
        skip = {w.strip() for w in (skip_list or "").split(",") if w.strip()}
        if skip_file:
            if not Path(skip_file).is_file():
                raise ConfigError(f"{ENV_PREFIX}SKIP_WINGS_FILE does not exist")
            for line in Path(skip_file).read_text().splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    skip.add(line)
        prefixes = _private_prefixes(get("PRIVATE_PATH_PREFIXES", False, "") or "")
        return cls(
            endpoint=get("ENDPOINT"),  # type: ignore[arg-type]
            model=get("MODEL"),  # type: ignore[arg-type]
            key_file=Path(get("KEY_FILE")),  # type: ignore[arg-type]
            price_in_per_mtok=num("PRICE_IN_PER_MTOK"),
            price_out_per_mtok=num("PRICE_OUT_PER_MTOK"),
            day_cap_usd=num("DAY_CAP_USD"),
            total_cap_usd=num("TOTAL_CAP_USD"),
            deadline=_parse_ts(get("DEADLINE"), "DEADLINE"),  # type: ignore[arg-type]
            queued_since=_parse_ts(get("QUEUED_SINCE"), "QUEUED_SINCE"),  # type: ignore[arg-type]
            state_dir=state_dir,
            stop_file=stop_file,
            day_tz=get("DAY_TZ", False, "UTC"),  # type: ignore[arg-type]
            rate_per_min=whole("RATE_PER_MIN") if get("RATE_PER_MIN", False) else MAX_RATE_PER_MIN,
            concurrency=whole("CONCURRENCY") if get("CONCURRENCY", False) else MAX_CONCURRENCY,
            skip_wings=frozenset(skip),
            private_path_prefixes=prefixes,
            disable_thinking=(get("DISABLE_THINKING", False, "1") not in ("0", "false", "no")),
            allow_plaintext=(get("ALLOW_PLAINTEXT", False, "0") == "1"),
        )


def _private_prefixes(spec: str) -> Tuple[str, ...]:
    """Each prefix as given (``~`` expanded, normalised) and resolved through symlinks: the miner
    stores resolved paths, so a symlinked or ``..`` prefix must still match them. The link is resolved
    before ``..`` is applied, as the kernel does: normalising first would drop ``link/..`` and name a
    directory the link does not lead to (CodeRabbit on #722)."""
    out: List[str] = []
    for p in spec.split(":"):
        if not p.strip():
            continue
        given = os.path.expanduser(p.strip())
        for form in (os.path.normpath(given), os.path.realpath(given)):
            if form not in out:
                out.append(form)
    return tuple(out)


def state_paths(env: Optional[Dict[str, str]] = None) -> Tuple[Path, Path]:
    """``(state_dir, stop_file)`` from the environment: STOP_FILE, else STATE_DIR/STOP, else the
    XDG default. The runner and ``--may-start`` (the unit's ExecCondition) share this one rule."""
    env = dict(os.environ if env is None else env)
    state_root = env.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    sd = (env.get(ENV_PREFIX + "STATE_DIR") or "").strip()
    state_dir = Path(sd or os.path.join(state_root, "mempalace/kg-gateway"))
    sf = (env.get(ENV_PREFIX + "STOP_FILE") or "").strip()
    return state_dir, Path(sf) if sf else state_dir / "STOP"


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def check_endpoint(endpoint: str, allow_plaintext: bool) -> None:
    """The key and drawer text go only over HTTPS, or plain HTTP to a loopback host. Plain HTTP
    to any other host needs ALLOW_PLAINTEXT=1, an explicit operator choice that is logged at start."""
    from urllib.parse import urlsplit

    u = urlsplit(endpoint)
    if u.scheme == "https" and u.hostname:
        return
    if u.scheme != "http" or not u.hostname:
        raise ConfigError("ENDPOINT must be an http(s) URL")
    if u.hostname in _LOOPBACK_HOSTS or allow_plaintext:
        return
    raise ConfigError(
        f"ENDPOINT is plain HTTP to a non-loopback host; use HTTPS or set {ENV_PREFIX}ALLOW_PLAINTEXT=1"
    )


def read_key(path: Path) -> str:
    """The key, from a regular file owned by this user and unreadable by group and others."""
    try:
        st = os.stat(path)
    except OSError as e:
        raise ConfigError("key file is not readable") from e
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError("key file is not a regular file")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise ConfigError("key file is not owned by this user")
    if st.st_mode & 0o077:
        raise ConfigError("key file is readable by group or others (want 0600 or 0400)")
    key = path.read_text().strip()
    if not key:
        raise ConfigError("key file is empty")
    return key


# ── ledger ────────────────────────────────────────────────────────────


class StopRun(Exception):
    """A deliberate stop (kill switch, deadline, total cap): release and exit 0."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class DayCapped(Exception):
    def __init__(self, until: datetime):
        super().__init__("day_cap")
        self.until = until


class Fatal(Exception):
    """The gateway refused the request or the key: release and exit 3."""

    def __init__(self, reason: str, code: int = EXIT_FATAL):
        super().__init__(reason)
        self.reason = reason
        self.code = code


class Rejected(Exception):
    """The gateway refused this one request (a 4xx that is not auth or budget): skip the drawer."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class ExcludedBeforeSend(Exception):
    """The drawer failed the exclusions (or its text changed) when checked again right before a send."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Transient(Exception):
    def __init__(self, reason: str, backoff_s: float):
        super().__init__(reason)
        self.reason = reason
        self.backoff_s = backoff_s


_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    started_at REAL NOT NULL,
    day TEXT NOT NULL,
    reserved REAL NOT NULL,
    cost REAL,
    outcome TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    drawer_fp TEXT,
    sent INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS calls_day ON calls(day);
CREATE INDEX IF NOT EXISTS calls_started ON calls(started_at);
CREATE TABLE IF NOT EXISTS drawers (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    drawer_fp TEXT NOT NULL,
    outcome TEXT NOT NULL,
    triples INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS drawers_at ON drawers(at);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS seen (
    id_sha TEXT PRIMARY KEY,
    text_sha TEXT NOT NULL,
    triples INTEGER NOT NULL,
    at REAL NOT NULL,
    tag TEXT NOT NULL DEFAULT '',
    edges TEXT
);
"""

# ``seen.edges`` of a text the model gave no readable reply for: it wrote no edges, so any may be there
ANY_EDGES = "any"


class Ledger:
    """Spend and outcome ledger. Money is the reservation until a call settles."""

    def __init__(self, path: Path, day_tz: str):
        from zoneinfo import ZoneInfo

        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        self.tz = ZoneInfo(day_tz)
        self.db = sqlite3.connect(str(path), isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_LEDGER_SCHEMA)
        # a ledger from before ``sent`` (r3 #1): its rows count as sends. A row the earlier runner left
        # neither sent nor settled (killed mid-call) counts too, the safe direction: it only slows the pacer
        # for one window. Stop every earlier runner on this ledger before upgrading (r4): a running one
        # keeps its own code. Two first opens may race to add the column (r4); the loser finds it there.
        if "sent" not in {r[1] for r in self.db.execute("PRAGMA table_info(calls)")}:
            try:
                self.db.execute("ALTER TABLE calls ADD COLUMN sent INTEGER NOT NULL DEFAULT 1")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        # a ledger from before ``edges``: NULL, which no drawer's edges match, so each text is sent once more
        if "edges" not in {r[1] for r in self.db.execute("PRAGMA table_info(seen)")}:
            try:
                self.db.execute("ALTER TABLE seen ADD COLUMN edges TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise

    def day_of(self, ts: float) -> str:
        return datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d")

    def next_day_start(self, ts: float) -> datetime:
        local = datetime.fromtimestamp(ts, self.tz)
        nxt = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return nxt.replace(tzinfo=self.tz)

    def spent_total(self) -> float:
        return float(
            self.db.execute(
                "SELECT COALESCE(SUM(COALESCE(cost, reserved)), 0) FROM calls"
            ).fetchone()[0]
        )

    def spent_day(self, day: str) -> float:
        return float(
            self.db.execute(
                "SELECT COALESCE(SUM(COALESCE(cost, reserved)), 0) FROM calls WHERE day = ?", (day,)
            ).fetchone()[0]
        )

    def starts_since(self, ts: float, sent_only: bool = False) -> List[float]:
        """Starts in the window: every reservation (admission, conservative), or only confirmed sends."""
        q = "SELECT started_at FROM calls WHERE started_at > ?" + (
            " AND sent = 1" if sent_only else ""
        )
        return [r[0] for r in self.db.execute(q, (ts,))]

    def mark_sent(self, call_id: int, ts: float) -> None:
        """The call's start is when it is sent, not when it was admitted (r2 #3), and it now counts as a
        send at other calls' confirmation (r3 #1)."""
        self.db.execute("UPDATE calls SET started_at = ?, sent = 1 WHERE id = ?", (ts, call_id))

    def call_day(self, call_id: int) -> Optional[str]:
        """The day a call's reservation is booked on (None when the row is gone)."""
        row = self.db.execute("SELECT day FROM calls WHERE id = ?", (call_id,)).fetchone()
        return row[0] if row else None

    def drop_unsent(self, call_id: int) -> None:
        """A call that lost its pacer slot before the send: nothing went out, so no row (and no start) stays.
        Only a reservation never marked sent and never settled is removed (r3 #2)."""
        self.db.execute("DELETE FROM calls WHERE id = ? AND cost IS NULL AND sent = 0", (call_id,))

    def reserve(self, ts: float, amount: float, drawer_fp: str) -> int:
        cur = self.db.execute(
            "INSERT INTO calls (started_at, day, reserved, drawer_fp, sent) VALUES (?, ?, ?, ?, 0)",
            (ts, self.day_of(ts), amount, drawer_fp),
        )
        return int(cur.lastrowid)

    def settle(
        self, call_id: int, cost: Optional[float], outcome: str, pin: int = 0, pout: int = 0
    ) -> None:
        """``cost=None`` keeps the reservation as the cost (the call may have been billed)."""
        self.db.execute(
            "UPDATE calls SET cost = COALESCE(?, reserved), outcome = ?, prompt_tokens = ?, "
            "completion_tokens = ? WHERE id = ?",
            (cost, outcome, pin, pout, call_id),
        )

    def record_drawer(self, ts: float, drawer_fp: str, outcome: str, triples: int = 0) -> None:
        self.db.execute(
            "INSERT INTO drawers (at, drawer_fp, outcome, triples) VALUES (?, ?, ?, ?)",
            (ts, drawer_fp, outcome, triples),
        )

    def seen_unchanged(self, id_sha: str, text_sha: str, tag: str) -> Optional[Tuple[int, str]]:
        """(triple count, mark of the edges left) from the last extraction of this exact text under this
        extractor tag (model and prompt), or None. A new tag extracts again, and so does a record with no
        mark: whether its edges are still the drawer's cannot be told."""
        row = self.db.execute(
            "SELECT text_sha, triples, tag, edges FROM seen WHERE id_sha = ?", (id_sha,)
        ).fetchone()
        if not row or row[0] != text_sha or row[2] != tag or row[3] is None:
            return None
        return int(row[1]), row[3]

    def remember(
        self, id_sha: str, text_sha: str, triples: int, ts: float, tag: str, edges: Optional[str]
    ) -> None:
        self.db.execute(
            "INSERT INTO seen (id_sha, text_sha, triples, at, tag, edges) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id_sha) DO UPDATE SET text_sha = excluded.text_sha, triples = excluded.triples, "
            "at = excluded.at, tag = excluded.tag, edges = excluded.edges",
            (id_sha, text_sha, triples, ts, tag, edges),
        )

    def forget_written(self, tag: str) -> int:
        """After a committed rollback of ``tag``: drop every record made under it (zero-triple and
        parse-failure records too: a drawer's record holds only its latest text, so its earlier
        edges cannot be told apart), and any re-queued drawer is extracted again."""
        cur = self.db.execute("DELETE FROM seen WHERE tag = ?", (tag,))
        return int(cur.rowcount)

    def set_meta(self, k: str, v: str) -> None:
        self.db.execute(
            "INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (k, v),
        )

    def bump_meta(self, k: str, n: int) -> None:
        self.set_meta(k, str(int(self.get_meta(k) or 0) + n))

    def get_meta(self, k: str) -> Optional[str]:
        row = self.db.execute("SELECT v FROM meta WHERE k = ?", (k,)).fetchone()
        return row[0] if row else None

    def summary(self, now: float) -> dict:
        day = self.day_of(now)
        calls = dict(
            self.db.execute("SELECT COALESCE(outcome, 'in_flight'), COUNT(*) FROM calls GROUP BY 1")
        )
        drawers = dict(self.db.execute("SELECT outcome, COUNT(*) FROM drawers GROUP BY 1"))
        triples = self.db.execute("SELECT COALESCE(SUM(triples), 0) FROM drawers").fetchone()[0]
        last_write = self.db.execute("SELECT MAX(at) FROM drawers WHERE triples > 0").fetchone()[0]
        parsed = calls.get("ok", 0)
        replies = parsed + calls.get("parse_failed", 0)
        return {
            "day": day,
            "spend_day_usd": round(self.spent_day(day), 4),
            "spend_total_usd": round(self.spent_total(), 4),
            "calls": calls,
            "drawers": drawers,
            "triples_written": int(triples),
            "parse_rate": round(parsed / replies, 4) if replies else None,
            "last_write_at": last_write,
            "dropped_noncanonical": int(self.get_meta("dropped_noncanonical") or 0),
            "dropped_by_mapper": int(self.get_meta("dropped_by_mapper") or 0),
            "stop_reason": self.get_meta("stop_reason"),
            "stop_at": self.get_meta("stop_at"),
        }


# ── gate: kill switch, deadline, caps, pacer ──────────────────────────


@dataclass
class Clock:
    now: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


class Gate:
    """Checks every guard and reserves the call's worst case in one step (no await in between)."""

    def __init__(self, cfg: Config, ledger: Ledger, clock: Clock):
        self.cfg, self.ledger, self.clock = cfg, ledger, clock
        # One latch for every worker (xreview r2 on #813): the first Fatal any worker raises. Checked
        # before every admission and every confirmation, so once it is set no call is admitted or sent.
        self.fatal: Optional["Fatal"] = None

    def latch(self, e: "Fatal") -> "Fatal":
        """Set the latch and return ``e`` for raising. The first Fatal wins, except that one the unit
        must not restart after (any code but EXIT_TRANSIENT) replaces a restartable one (CR 5055280018
        on #813): a stop that stays down is never masked by one that restarts."""
        if self.fatal is None or (self.fatal.code == EXIT_TRANSIENT and e.code != EXIT_TRANSIENT):
            self.fatal = e
        return e

    def worst_case(self, prompt: str) -> float:
        pin = len(prompt.encode("utf-8")) + TOKEN_OVERHEAD
        return (pin * self.cfg.price_in_per_mtok + MAX_TOKENS * self.cfg.price_out_per_mtok) / 1e6

    def check_stop(self) -> None:
        """The latch, then guards 1 and 2. Also used between drawers and while sleeping."""
        if self.fatal is not None:
            raise Fatal(self.fatal.reason, self.fatal.code)
        if self.cfg.stop_file.exists():
            raise StopRun("kill_switch")
        if self.clock.now() >= self.cfg.deadline.timestamp():
            raise StopRun("deadline")

    def try_admit(self, prompt: str, drawer_fp: str) -> Tuple[Optional[int], float, float]:
        """(call_id, reserved, wait_s). call_id None means wait ``wait_s`` then try again."""
        self.check_stop()
        now = self.clock.now()
        worst = self.worst_case(prompt)
        if self.ledger.spent_total() + worst > self.cfg.total_cap_usd:
            raise StopRun("total_cap")
        if self.ledger.spent_day(self.ledger.day_of(now)) + worst > self.cfg.day_cap_usd:
            raise DayCapped(self.ledger.next_day_start(now))
        starts = sorted(self.ledger.starts_since(now - PACER_WINDOW_S))
        if len(starts) >= self.cfg.rate_per_min:
            oldest = starts[len(starts) - self.cfg.rate_per_min]
            return None, worst, max(0.05, oldest + PACER_WINDOW_S - now + 0.01)
        return self.ledger.reserve(now, worst, drawer_fp), worst, 0.0

    async def admit(self, prompt: str, drawer_fp: str) -> Tuple[int, float]:
        while True:
            call_id, worst, wait_s = self.try_admit(prompt, drawer_fp)
            if call_id is not None:
                return call_id, worst
            await self.clock.sleep(wait_s)

    def confirm_start(self, call_id: int) -> bool:
        """Right before the send, with no await between this and the request's start (r2 #3; the
        request's own connection setup may still cross a local midnight, see guard 4): the kill switch and the
        deadline again, and the pacer counted on confirmed sends only (r3 #1: counting other calls'
        unsent reservations let two slow rechecks drop each other forever), and the day: a call admitted
        before local midnight and confirmed after it is booked on the old day, which today's cap would
        never count (r4 #1). True marks the call sent at now; False removes the unsent call so it is
        admitted again (against today's cap)."""
        self.check_stop()
        now = self.clock.now()
        if self.ledger.call_day(call_id) != self.ledger.day_of(now) or (
            len(self.ledger.starts_since(now - PACER_WINDOW_S, sent_only=True))
            >= self.cfg.rate_per_min
        ):
            self.ledger.drop_unsent(call_id)
            return False
        self.ledger.mark_sent(call_id, now)
        return True


# ── gateway client ────────────────────────────────────────────────────


class _Secret:
    __slots__ = ("_v",)

    def __init__(self, v: str):
        self._v = v

    def __repr__(self) -> str:
        return "<secret>"

    __str__ = __repr__

    def reveal(self) -> str:
        return self._v


def _is_budget_error(body: Any) -> bool:
    """True when the gateway says the key's budget is spent. Read, never recorded: the remote
    error fields are free text, so only fixed local labels reach logs and the ledger."""
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return False
    return any("budget" in str(err.get(k) or "").lower() for k in ("type", "code"))


def _transport_label(body: Any) -> str:
    """The local exception class the client recorded for a transport failure (never remote text)."""
    err = body.get("error") if isinstance(body, dict) else None
    name = str(err.get("type") or "") if isinstance(err, dict) else ""
    return name if name.isidentifier() and len(name) <= 40 else "error"


@dataclass
class Reply:
    parsed: bool
    triples: List[Triple]
    prompt_tokens: int
    completion_tokens: int


class GatewayClient:
    """One chat call. Never logs headers, bodies or error text; status and error class only."""

    def __init__(self, cfg: Config, key: str, http: Any = None):
        self.cfg = cfg
        self._key = _Secret(key)
        self._http = http
        url = cfg.endpoint.rstrip("/")
        if not url.endswith("/chat/completions"):
            url = url + ("/chat/completions" if url.endswith("/v1") else "/v1/chat/completions")
        self.url = url

    async def _client(self):
        if self._http is None:
            import httpx

            self._http = httpx.AsyncClient(timeout=self.cfg.timeout_s)
        return self._http

    async def aclose(self) -> None:
        close = getattr(self._http, "aclose", None)
        if close:
            await close()

    async def chat(self, messages: List[dict]) -> Tuple[int, Any]:
        body: dict = {"model": self.cfg.model, "max_tokens": MAX_TOKENS, "messages": messages}
        if self.cfg.disable_thinking:
            body["thinking"] = {"type": "disabled"}
        client = await self._client()
        try:
            resp = await client.post(
                self.url,
                json=body,
                headers={"Authorization": "Bearer " + self._key.reveal()},
                timeout=self.cfg.timeout_s,
            )
        except Exception as e:  # noqa: BLE001  — transport error or timeout; class name only
            return -1, {"error": {"type": type(e).__name__}}
        try:
            payload = resp.json()
        except Exception:  # noqa: BLE001
            payload = {}
        return int(getattr(resp, "status_code", 0)), payload


# ── write planning (canonical predicates only) ─────────────────────────


def plan_write(
    t: Triple, drawer_id: str, valid_from: Optional[str], tag: str
) -> Tuple[str, Optional[dict]]:
    """(outcome, add_triple kwargs). Outcomes: ``write``; ``dropped`` (the mapper calls it a code token or
    junk); ``noncanonical`` (it maps only to the ``other`` bucket). Only the 39 canonical relations are
    written, with the raw predicate kept as ``raw_relation_type`` when it differs."""
    from . import kg_triple_worker as kw
    from .kg_canonical_vocab import CANONICAL_RELATIONS

    mapped = kw.map_for_write(t.predicate)
    if mapped.dropped:
        return "dropped", None
    rel = mapped.relation_type or t.predicate
    if rel not in {c.name for c in CANONICAL_RELATIONS}:
        return "noncanonical", None
    ctx = f"drawer:{drawer_id}"
    planned = {
        "subject": t.subject,
        "predicate": rel,
        "object_": t.object,
        "source": ctx,
        # The model's date only when it is a valid one; else the drawer's authored time.
        "valid_from": clean_temporal(t.valid_from) or clean_temporal(valid_from, lenient=True),
        "confidence": kw.DEFAULT_TRIPLE_CONFIDENCE,
        "raw_relation_type": mapped.raw_relation_type,
        "context": ctx,
        "extractor": tag,
    }
    return "write", planned


# ── queue store (postgres) ────────────────────────────────────────────


@dataclass
class Claimed:
    drawer_id: str
    wing: Optional[str]
    # the queue row's error as claimed: a held row carries its write-retry count here, and a
    # re-queue (a re-mine) clears it, so the count is this queue generation's
    error: Optional[str] = None


@dataclass
class Unsettled:
    """An attempt whose commit raised and whose row could not be read back, so whether it landed is
    unknown. Either way nothing needs undoing (the edges and the completion commit together, or
    neither does); the runner claims nothing until the row reads again and the attempt is settled,
    and a restart needs no record of it."""

    row: Claimed
    fp: str
    id_sha: str
    text_sha: str
    written: int
    edges: Optional[str] = None  # the mark of the edges it left, when known
    # the key in Runner.unsettled: one per attempt, never the drawer
    attempt: str = field(default_factory=lambda: uuid.uuid4().hex)


class WriteFailed(Exception):
    """An attempt's transaction failed before its commit and was rolled back: nothing was written.
    Carries the exception class name only (a message can carry triple text)."""


def retry_count(error: Optional[str]) -> int:
    """Write attempts so far, from a held queue row's error ``gw:write_retry:<n>``. A row without
    that error is a new queue generation: 0. A bare ``gw:write_retry`` counts as one, and the
    ``:<n>:<standing>`` form an earlier build wrote counts its ``n``."""
    prefix = ERROR_PREFIX + "write_retry"
    if not error or not error.startswith(prefix):
        return 0
    m = re.fullmatch(r":(\d+)(?::\d+)?", error[len(prefix) :])
    return int(m.group(1)) if m else 1


_COMPLETE_SQL = (
    "UPDATE mempalace_kg_extraction_queue SET completed_at = NOW(), triples_extracted = %s, error = %s "
    "WHERE drawer_id = %s AND worker_id = %s AND completed_at IS NULL RETURNING drawer_id"
)


_CLAIM_SQL = """
    UPDATE mempalace_kg_extraction_queue q
    SET started_at = NOW(), worker_id = %s
    FROM (
        SELECT drawer_id FROM mempalace_kg_extraction_queue
        WHERE completed_at IS NULL
          AND (started_at IS NULL OR started_at < NOW() - make_interval(secs => %s))
          AND queued_at >= %s
          AND (wing IS NULL OR NOT (wing = ANY(%s)))
          AND (error IS NULL OR error LIKE 'gw:%%')
        ORDER BY queued_at DESC
        LIMIT %s
        FOR UPDATE SKIP LOCKED
    ) sub
    WHERE q.drawer_id = sub.drawer_id
    RETURNING q.drawer_id, q.wing, q.error
"""

_PENDING_SQL = """
    SELECT COUNT(*) FROM mempalace_kg_extraction_queue
    WHERE completed_at IS NULL AND queued_at >= %s AND (wing IS NULL OR NOT (wing = ANY(%s)))
      AND (error IS NULL OR error LIKE 'gw:%%')
"""
# A row with another worker's error is not this runner's: the local worker's retry
# (kg_triple_worker._mark_error) sets its error and queued_at = NOW() on a row it failed, which would
# make an old backlog row look newer than the cutoff (CodeRabbit review 6508056446 on #813). A
# re-mine clears the error, so a re-mined row is claimed again.


class RolledBackDuringRun(Exception):
    """The completing transaction's fence refused it: a rollback of the tag committed since this run read
    its stamp, or holds the tag's lock now, or no stamp was read. The transaction was rolled back:
    nothing of it was written (xreview r2 on #813)."""


_SKIP_SQL = (
    "UPDATE mempalace_kg_extraction_queue SET completed_at = NOW(), triples_extracted = %s, error = %s "
    "WHERE drawer_id = %s AND worker_id = %s AND completed_at IS NULL AND error IS DISTINCT FROM %s "
    "RETURNING drawer_id"
)


class EdgesReplaced(Exception):
    """The drawer's edges are not the ones this ledger's record of its text left: another writer has replaced or
    deleted them since. Nothing was written; the text is extracted again."""


class _CommitUnknown(Exception):
    """The commit itself raised: the transaction may or may not have landed. ``edges``: the mark of the edges
    it leaves if it did."""

    def __init__(self, reason: str, edges: str):
        super().__init__(reason)
        self.edges = edges


async def _quiet_rollback(conn: Any) -> None:
    try:
        await conn.rollback()
    except Exception:  # noqa: BLE001 — a broken connection's transaction is gone anyway
        pass


class PgStore:
    """Queue claims and marks, drawer reads, and AGE writes, on the worker's pool and write path."""

    def __init__(self, dsn: str, cfg: Config, worker_id: str, pool: Any = None, kg: Any = None):
        from . import kg_triple_worker as kw

        self.kw = kw
        self.dsn = dsn
        self.cfg = cfg
        self.worker_id = worker_id
        self._tag_conn: Any = None
        # (tag, stamp): the tag's rollback stamp as this run read it at its start (None: no rollback had
        # run); every completion that relies on earlier edges or writes new ones is fenced on it
        self._fence: Optional[Tuple[str, Optional[str]]] = None
        self.pool = pool or kw._SyncConnPool(dsn, min_size=1, max_size=cfg.concurrency + 2)
        self.kg = kg or kw._KGHandle(pool=self.pool, log_safe=True)

    async def open(self) -> None:
        opener = getattr(self.pool, "open", None)
        if opener:
            r = opener()
            if asyncio.iscoroutine(r):
                await r
        await self.kw.ensure_context_index(self.pool)

    async def close(self) -> None:
        if self._tag_conn is not None:
            conn, self._tag_conn = self._tag_conn, None
            await asyncio.to_thread(conn.close)  # a session lock goes with its session
        closer = getattr(self.pool, "aclose", None)
        if closer:
            await closer()

    async def hold_tag(self, tag: str) -> bool:
        """Take the extractor tag's advisory lock, shared, on a connection of its own, held while that
        connection lives (xreview r1 on #813). Every runner on the tag takes it at its start, whatever its
        host or state dir; a rollback commit takes it exclusive, so it is refused while the lock is
        held. If this connection alone is lost, the lock goes with it: each completing transaction is
        fenced on its own (``_check_fence``, xreview r2). False: a rollback holds it now."""
        import psycopg

        def take():
            conn = psycopg.connect(self.dsn, autocommit=True)
            try:
                got = conn.execute(
                    "SELECT pg_try_advisory_lock_shared(%s)", (tag_lock_key(tag),)
                ).fetchone()[0]
            except BaseException:
                conn.close()
                raise
            if not got:
                conn.close()
                return None
            return conn

        conn = await asyncio.to_thread(take)
        if conn is None:
            return False
        self._tag_conn = conn
        return True

    async def rollback_stamp(self, tag: str) -> Optional[str]:
        """The database's time of the last committed rollback of ``tag`` (as text), or None: none ran, or
        the table a rollback creates is absent."""
        row = await self._exec("SELECT to_regclass(%s) IS NOT NULL", (ROLLBACKS_TABLE,), "one")
        if not row or not row[0]:
            return None
        row = await self._exec(
            f"SELECT rolled_back_at::text FROM {ROLLBACKS_TABLE} WHERE tag = %s", (tag,), "one"
        )
        return row[0] if row else None

    def set_fence(self, tag: str, stamp: Optional[str]) -> None:
        """The stamp this run read for ``tag`` at its start, after its tag lock was held."""
        self._fence = (tag, stamp)

    async def _check_fence(self, cur: Any) -> None:
        """Inside the completing transaction, before any of its writes (xreview r2 on #813): the tag's
        lock, shared, for this transaction (a rollback holds it exclusive for its own), then the tag's
        stamp, which must still be the one this run read. Held to the commit, the lock orders the two:
        a rollback either committed before this check (its stamp is seen and the transaction refused)
        or cannot start until this one ends. It does not rely on the run's own lock connection, which
        may have been lost. Raises RolledBackDuringRun; the caller rolls the transaction back."""
        if self._fence is None:
            raise RolledBackDuringRun("no rollback stamp read for this run")
        tag, seen = self._fence
        await cur.execute("SELECT pg_try_advisory_xact_lock_shared(%s)", (tag_lock_key(tag),))
        got = await cur.fetchone()
        if not got or got[0] is not True:
            raise RolledBackDuringRun("a rollback of the tag holds its lock")
        await cur.execute("SELECT to_regclass(%s) IS NOT NULL", (ROLLBACKS_TABLE,))
        exists = await cur.fetchone()
        if not exists or exists[0] is not True:
            if seen is not None:
                raise RolledBackDuringRun("the rollback stamps this run read are gone")
            return
        await cur.execute(
            f"SELECT rolled_back_at = %s::timestamptz FROM {ROLLBACKS_TABLE} WHERE tag = %s",
            (seen, tag),
        )
        row = await cur.fetchone()
        if row is None:
            if seen is not None:
                raise RolledBackDuringRun("the rollback stamp this run read is gone")
            return
        if row[0] is not True:  # a later stamp, or one where this run read none (NULL)
            raise RolledBackDuringRun("a rollback of the tag committed during this run")

    async def skip_unchanged(self, drawer_id: str, triples: int, edges: str) -> bool:
        """Complete a re-queued row whose text this ledger extracted before, without a call, in one
        fenced transaction: refused (RolledBackDuringRun) after a rollback this run did not see, and
        not completed when the row is not this worker's claim or is marked rolled back. True: done.
        Raises EdgesReplaced when the drawer's edges are not those of the mark ``edges``: this ledger
        does not see what another runner, the local worker or a blank text did to them."""
        async with self.pool.conn() as conn:
            try:
                async with conn.cursor() as cur:
                    await self._check_fence(cur)
                    if edges not in (
                        ANY_EDGES,
                        await self.kw.drawer_edges_mark(cur, drawer_id),
                    ):
                        raise EdgesReplaced
                    await cur.execute(
                        _SKIP_SQL,
                        (
                            triples,
                            ERROR_PREFIX + "skipped_unchanged",
                            drawer_id,
                            self.worker_id,
                            ERROR_PREFIX + ROLLED_BACK,
                        ),
                    )
                    row = await cur.fetchone()
            except BaseException:
                await _quiet_rollback(conn)
                raise
            if row is None:
                await conn.rollback()
                return False
            await conn.commit()
            return True

    async def _exec(self, sql: str, params: tuple, fetch: str = "") -> Any:
        async with self.pool.conn() as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql, params)
                rows = (
                    await cur.fetchall()
                    if fetch == "all"
                    else (await cur.fetchone() if fetch == "one" else None)
                )
            await conn.commit()
        return rows

    async def claim(self, limit: int) -> List[Claimed]:
        rows = await self._exec(
            _CLAIM_SQL,
            (
                self.worker_id,
                self.cfg.claim_lease_s,
                self.cfg.queued_since,
                sorted(self.cfg.skip_wings),
                limit,
            ),
            "all",
        )
        return [Claimed(r[0], r[1], r[2] if len(r) > 2 else None) for r in rows]

    async def fetch(self, drawer_id: str) -> Tuple[Optional[str], dict, Optional[str]]:
        row = await self._exec(
            "SELECT document, metadata, wing FROM mempalace_drawers WHERE id = %s LIMIT 1",
            (drawer_id,),
            "one",
        )
        if not row:
            return None, {}, None
        meta = row[1]
        if isinstance(meta, str):
            try:
                meta = json.loads(meta) if meta else {}
            except ValueError:
                meta = {}
        return row[0], meta if isinstance(meta, dict) else {}, row[2]

    async def mark_done(self, drawer_id: str, triples: int, error: Optional[str]) -> bool:
        """True when this claim was still ours and is now complete; False when a re-mine re-queued
        the row (the upsert clears ``worker_id``) or another worker owns it."""
        row = await self._exec(_COMPLETE_SQL, (triples, error, drawer_id, self.worker_id), "one")
        return row is not None

    async def mark_empty(self, drawer_id: str, error: str) -> bool:
        """:meth:`mark_done` for a drawer whose text is now blank: the edges extracted from its earlier text go in
        the same transaction, and stay when the claim was no longer ours."""
        async with self.pool.conn() as conn:
            try:
                async with conn.cursor() as cur:
                    await self.kw.delete_drawer_edges(cur, drawer_id)
                    await cur.execute(_COMPLETE_SQL, (0, error, drawer_id, self.worker_id))
                    row = await cur.fetchone()
            except BaseException:
                await _quiet_rollback(conn)
                raise
            if row is None:
                await conn.rollback()
                return False
            await conn.commit()
            return True

    async def still_claimed(self, drawer_id: str) -> bool:
        row = await self._exec(
            "SELECT 1 FROM mempalace_kg_extraction_queue "
            "WHERE drawer_id = %s AND worker_id = %s AND completed_at IS NULL",
            (drawer_id, self.worker_id),
            "one",
        )
        return row is not None

    async def claim_state(self, drawer_id: str) -> str:
        """The row as it is now, for a completion whose outcome is unknown: ``done`` (completed under
        this claim: mark_done keeps worker_id), ``ours`` (still claimed and unfinished) or ``lost``
        (re-queued, another worker's, or gone). Raises when the row cannot be read."""
        row = await self._exec(
            "SELECT completed_at IS NOT NULL, worker_id FROM mempalace_kg_extraction_queue "
            "WHERE drawer_id = %s",
            (drawer_id,),
            "one",
        )
        if row is None or row[1] != self.worker_id:
            return "lost"
        return "done" if row[0] else "ours"

    async def release(self, drawer_id: str) -> None:
        await self._exec(
            "UPDATE mempalace_kg_extraction_queue SET started_at = NULL, worker_id = NULL "
            "WHERE drawer_id = %s AND worker_id = %s AND completed_at IS NULL",
            (drawer_id, self.worker_id),
        )

    def plan(
        self, t: Triple, drawer_id: str, valid_from: Optional[str], tag: str
    ) -> Tuple[str, Optional[str]]:
        """The ``plan_write`` outcome, and for ``write`` the statement that writes the edge (the
        worker's own, unsent). Raises ValueError on a value the literal check refuses."""
        outcome, kwargs = plan_write(t, drawer_id, valid_from, tag)
        if kwargs is None:
            return outcome, None
        k = dict(kwargs)
        return outcome, self.kg.add_triple_sql(
            k.pop("subject"), k.pop("predicate"), k.pop("object_"), **k
        )

    async def commit_attempt(
        self, drawer_id: str, items: Sequence[str], triples: int
    ) -> Optional[str]:
        """One transaction: the rollback fence, the delete of the edges extracted from the drawer's earlier
        text (whichever worker wrote them), every write, then the completion, conditional on this
        worker's claim. Committed (the edges and the completion): the mark of the drawer's edges now
        (``drawer_edges_mark``). None: the claim was not ours;
        rolled back, nothing written. RolledBackDuringRun: the fence refused it; rolled back, nothing
        written. WriteFailed: a statement failed; rolled back, nothing written (a transient failure
        retries the whole transaction first). Any other exception comes from the commit itself:
        whether it landed is unknown, and the row must be read."""
        psycopg = self.kw._load_psycopg2()
        transient = (psycopg.OperationalError, psycopg.InterfaceError)
        tries = max(1, self.kw._ADD_TRIPLE_MAX_ATTEMPTS)
        backoffs = self.kw._ADD_TRIPLE_RETRY_BACKOFFS_S
        for i in range(tries):
            try:
                async with self.pool.conn() as conn:
                    try:
                        async with conn.cursor() as cur:
                            await self._check_fence(cur)
                            await self.kw.delete_drawer_edges(cur, drawer_id)
                            for sql in items:
                                await cur.execute(sql)
                            await cur.execute(
                                _COMPLETE_SQL, (triples, None, drawer_id, self.worker_id)
                            )
                            row = await cur.fetchone()
                            if row is not None:
                                edges = await self.kw.drawer_edges_mark(cur, drawer_id)
                    except BaseException:
                        await _quiet_rollback(conn)
                        raise
                    if row is None:
                        await conn.rollback()
                        return None
                    try:
                        await conn.commit()
                    except Exception as e:  # noqa: BLE001 — the outcome is unknown
                        raise _CommitUnknown(type(e).__name__, edges) from None
                    return edges
            except (_CommitUnknown, RolledBackDuringRun):
                raise
            except transient as e:
                if i == tries - 1:
                    raise WriteFailed(type(e).__name__) from None
                await asyncio.sleep(backoffs[min(i, len(backoffs) - 1)])
            except Exception as e:  # noqa: BLE001 — class name only
                raise WriteFailed(type(e).__name__) from None
        raise WriteFailed("no attempt ran")  # pragma: no cover — tries is at least 1

    async def hold_for_retry(self, drawer_id: str, error: str) -> bool:
        """Keep the claim and leave the row unfinished, with a reason; the claim lease (not this call)
        sets when it is claimed again. False when the claim was no longer ours."""
        row = await self._exec(
            "UPDATE mempalace_kg_extraction_queue SET error = %s "
            "WHERE drawer_id = %s AND worker_id = %s AND completed_at IS NULL RETURNING drawer_id",
            (error, drawer_id, self.worker_id),
            "one",
        )
        return row is not None

    async def pending(self) -> int:
        row = await self._exec(
            _PENDING_SQL, (self.cfg.queued_since, sorted(self.cfg.skip_wings)), "one"
        )
        return int(row[0])


# ── exclusions ────────────────────────────────────────────────────────


def _strong_hits(text: str, passes: Sequence) -> int:
    n = 0
    if not text:
        return 0
    for p in passes:
        if not (isinstance(p, tuple) and hasattr(p[0], "finditer")):
            continue
        for m in p[0].finditer(text):
            if m.group("_mprkeep") is None:
                n += 1
    return n


def exclusion(doc: str, meta: dict, wing: Optional[str], cfg: Config) -> Optional[str]:
    """Why a drawer is not sent, or None. A reason name only, never a value. Raises
    ``SecretPatternsUnavailable`` when the secret patterns cannot load (fail closed)."""
    from . import redact as R

    if wing and wing in cfg.skip_wings:
        return "skip_wing"
    if str(meta.get("wing") or "") in cfg.skip_wings:
        return "skip_wing"
    if str(meta.get("judged_class") or "") == "secret":
        return "judged_secret"
    src = str(meta.get("source_file") or "")
    if src:
        expanded = os.path.expanduser(src)  # resolved before ".." is applied, as for the prefixes
        forms = {os.path.normpath(expanded), os.path.realpath(expanded)}
        for prefix in cfg.private_path_prefixes:
            root = prefix.rstrip("/") or "/"
            for form in forms:
                if form == root or form.startswith(root.rstrip("/") + "/"):
                    return "private_path"
    passes = R.patterns()
    if _strong_hits(doc, passes) or _strong_hits(
        json.dumps(meta, ensure_ascii=False, default=str), passes
    ):
        return "secrets_strong_pass"
    if R.redact(doc) != doc:
        return "redact_changes_text"
    return None


# ── runner ────────────────────────────────────────────────────────────


@dataclass
class RunStats:
    drawers: Dict[str, int] = field(default_factory=dict)
    triples: int = 0
    dropped: int = 0
    dropped_noncanonical: int = 0

    def bump(self, outcome: str, n: int = 1) -> None:
        self.drawers[outcome] = self.drawers.get(outcome, 0) + n


def _count(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _usage_tokens(usage: Any) -> Optional[Tuple[int, int]]:
    """``(prompt, completion)`` when both are non-negative integers and the rest of the usage
    agrees with them, else None (keep the reservation).

    The two counts are priced as the whole bill, so anything showing billed tokens outside them
    keeps the hold (xreview r1 #1): a ``total_tokens`` other than their sum, reasoning tokens over
    the completion count that includes them, cached tokens over the prompt count that includes
    them, any of those present but not a count (null included), or any cache write."""
    if not isinstance(usage, dict):
        return None
    pin, pout = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not (_count(pin) and _count(pout)):
        return None
    if "total_tokens" in usage:
        total = usage["total_tokens"]
        if not _count(total) or total != pin + pout:
            return None
    for key, part, bound in (
        ("completion_tokens_details", "reasoning_tokens", pout),
        ("prompt_tokens_details", "cached_tokens", pin),
    ):
        details = usage.get(key)
        if details is None:
            continue
        if not isinstance(details, dict):
            return None
        if part in details and (not _count(details[part]) or details[part] > bound):
            return None
    # Cache writes are billed above the input price (r2 #2): any shown, or shown but not a count, keeps
    # the hold. Palace requests carry no cache_control, so a live call shows none.
    writes = [usage.get("cache_creation_input_tokens", 0)]
    if isinstance(usage.get("prompt_tokens_details"), dict):
        writes.append(usage["prompt_tokens_details"].get("cache_creation_tokens", 0))
    if any(not _count(w) or w > 0 for w in writes):
        return None
    return pin, pout


_FRACTION = re.compile(r"\.(\d+)")


def clean_temporal(value: Any, lenient: bool = False) -> Optional[str]:
    """A ``valid_from`` the graph's temporal contract accepts (``YYYY-MM-DD`` or
    ``YYYY-MM-DDTHH:MM:SSZ``), else None. ``lenient`` (the drawer's own authored time) also accepts
    any ISO-8601 time: an aware one is normalised to UTC seconds, a naive one to its date."""
    from .config import sanitize_iso_temporal

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return sanitize_iso_temporal(value, "valid_from") or None
    except ValueError:
        pass
    if not lenient:
        return None
    try:
        # Python 3.10's fromisoformat takes only 3- or 6-digit fractions: pad or cut to 6.
        iso = _FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], value.strip())
        ts = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        return ts.date().isoformat()
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Runner:
    def __init__(
        self,
        cfg: Config,
        store: Any,
        client: GatewayClient,
        ledger: Ledger,
        clock: Optional[Clock] = None,
    ):
        self.cfg, self.store, self.client, self.ledger = cfg, store, client, ledger
        self.clock = clock or Clock()
        self.gate = Gate(cfg, ledger, self.clock)
        self.template = vocab_prompt_template()
        self.tag = extractor_tag(cfg.model, self.template)
        self.stats = RunStats()
        self.consecutive_transient = 0
        self.consecutive_rejected = 0
        # attempts whose commit is unknown, by attempt (never by drawer); none: claims go on
        self.unsettled: Dict[str, Unsettled] = {}

    async def call(
        self,
        messages: List[dict],
        fp: str,
        recheck: Optional[Callable[[], Awaitable[Optional[str]]]] = None,
    ) -> Reply:
        """One guarded call: admit (guards + reservation), check the drawer again when the caller passes
        ``recheck`` (``process`` always does; without it the call sends the text it was given), send, settle.

        ``recheck`` runs after the admission (the pacer wait included) and right before the send, so a
        drawer judged secret, moved to a skip wing or private path, or edited while it waited is not sent
        from the text fetched earlier. It returns a reason or None; a reason, or a failure, releases the
        reservation (nothing went out)."""
        prompt = messages[0]["content"]
        while True:
            call_id, worst = await self.gate.admit(prompt, fp)
            if recheck is not None:
                try:
                    why = await recheck()
                except BaseException:
                    self.ledger.settle(call_id, 0.0, "not_sent")
                    raise
                if why:
                    self.ledger.settle(call_id, 0.0, "excluded_before_send")
                    raise ExcludedBeforeSend(why)
            # no await from here to the send: the stop, the deadline and the pacer hold for the send itself
            try:
                if self.gate.confirm_start(call_id):
                    break
            except (StopRun, Fatal):  # Fatal: another worker's, from the latch
                self.ledger.settle(call_id, 0.0, "not_sent")
                raise
        status, payload = await self.client.chat(messages)
        if status == 200:
            usage = payload.get("usage") if isinstance(payload, dict) else None
            choices = payload.get("choices") if isinstance(payload, dict) else None
            content = ""
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                msg = choices[0].get("message")
                if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                    content = msg["content"]  # anything else is an empty reply: the parse retry
            pin = pout = 0
            cost: Optional[float] = None
            tokens = _usage_tokens(usage)
            if tokens is not None:  # else keep the reservation: the call may have been billed
                pin, pout = tokens
                cost = (pin * self.cfg.price_in_per_mtok + pout * self.cfg.price_out_per_mtok) / 1e6
            if cost is not None and cost > worst * (1 + 1e-9):
                # The caps hold only while a call costs at most its reservation. A gateway that bills more
                # (its own prompt, max_tokens ignored) is recorded at the real cost and stops the runner:
                # the caps can be passed by at most what the calls then in flight cost (xreview r1 on #813).
                # Latched before the settle, so a settle that fails cannot lose the stop (CR 5055280023).
                fatal = self.gate.latch(
                    Fatal(
                        f"usage above the reservation (${cost:.6f} > ${worst:.6f}): the gateway billed "
                        "more than the request allows"
                    )
                )
                self.ledger.settle(call_id, cost, "over_reservation", pin, pout)
                raise fatal
            parsed, triples = parse_reply(content)
            self.ledger.settle(call_id, cost, "ok" if parsed else "parse_failed", pin, pout)
            self.consecutive_transient = self.consecutive_rejected = 0
            return Reply(parsed, triples, pin, pout)
        if status == 429:
            self.ledger.settle(call_id, 0.0, "http_429")
            raise Transient("http_429", BACKOFF_429_S)
        if 400 <= status < 500:
            stop: Optional[Fatal] = None
            if _is_budget_error(payload):
                stop = Fatal(f"http_{status} budget")
            elif status in (401, 403):
                stop = Fatal(f"http_{status}")
            else:
                self.consecutive_rejected += 1
                if self.consecutive_rejected >= MAX_CONSECUTIVE_REJECTED:
                    stop = Fatal(
                        f"{self.consecutive_rejected} rejected requests in a row (http_{status})"
                    )
            if stop is not None:
                self.gate.latch(stop)  # before the settle (CR 5055280023)
            self.ledger.settle(call_id, 0.0, f"http_{status}")
            if stop is not None:
                raise stop
            raise Rejected(f"http_{status}")
        # 5xx, transport errors and timeouts: the call may have been billed, keep the reservation.
        label = f"http_{status}" if status > 0 else f"transport_{_transport_label(payload)}"
        self.consecutive_transient += 1
        stop = None
        if self.consecutive_transient >= MAX_CONSECUTIVE_TRANSIENT:
            stop = self.gate.latch(
                Fatal(f"{self.consecutive_transient} transient failures in a row", EXIT_TRANSIENT)
            )
        self.ledger.settle(call_id, None, label)
        if stop is not None:
            raise stop
        raise Transient(f"http_{status}" if status > 0 else "transport", BACKOFF_TRANSIENT_S)

    def _done(self, fp: str, outcome: str, triples: int = 0) -> None:
        self.stats.bump(outcome)
        self.stats.triples += triples
        self.ledger.record_drawer(self.clock.now(), fp, outcome, triples)

    async def _skip(self, row: Claimed, fp: str, id_sha: str, text_sha: str) -> bool:
        """Finish a row re-queued (a re-mine) with a text this ledger has extracted, without a call. False:
        extract it."""
        prior = self.ledger.seen_unchanged(id_sha, text_sha, self.tag)
        # a row a rollback emptied is extracted again, whatever this ledger remembers (xreview r1 on #813)
        if prior is None or row.error == ERROR_PREFIX + ROLLED_BACK:
            return False
        # its triples are already in the graph, unless another writer replaced them since, or a rollback this
        # run did not see removed them: the store checks both (r2 on #813)
        try:
            skipped = await self.store.skip_unchanged(row.drawer_id, *prior)
        except RolledBackDuringRun as e:
            raise self._rolled_back(fp, e) from None
        except EdgesReplaced:
            logger.info("drawer %s: its edges were replaced since this text; extracting again", fp)
            return False
        self._done(fp, "skipped_unchanged" if skipped else "claim_lost")
        return True

    async def process(self, row: Claimed) -> None:
        from . import kg_triple_worker as kw

        fp = fingerprint(row.drawer_id)
        self.gate.check_stop()
        doc, meta, wing = await self.store.fetch(row.drawer_id)
        if doc is None:
            await self.store.mark_done(row.drawer_id, 0, ERROR_PREFIX + "empty_or_missing")
            self._done(fp, "empty")
            return
        why = exclusion(doc, meta, wing or row.wing, self.cfg)
        if why:
            await self.store.mark_done(row.drawer_id, 0, f"{ERROR_PREFIX}excluded:{why}")
            self._done(fp, f"excluded:{why}")
            logger.info("drawer %s excluded (%s)", fp, why)
            return
        # after the exclusion: an excluded drawer keeps its edges, whatever its text
        if not doc.strip():
            done = await self.store.mark_empty(row.drawer_id, ERROR_PREFIX + "empty_or_missing")
            self._done(fp, "empty" if done else "claim_lost")
            return
        id_sha = hashlib.sha256(row.drawer_id.encode()).hexdigest()
        text_sha = hashlib.sha256(doc.encode("utf-8", "surrogatepass")).hexdigest()
        if await self._skip(row, fp, id_sha, text_sha):
            return
        messages = build_messages(self.template, doc)

        async def recheck() -> Optional[str]:
            """The drawer as it is now: the same text, and still allowed (judged class, wings, source
            path, secret patterns). Runs right before each send, the parse retry's included."""
            doc_now, meta_now, wing_now = await self.store.fetch(row.drawer_id)
            if (
                doc_now is None
                or hashlib.sha256(doc_now.encode("utf-8", "surrogatepass")).hexdigest() != text_sha
            ):
                return "changed_before_send"
            return exclusion(doc_now, meta_now, wing_now or row.wing, self.cfg)

        try:
            reply = await self.call(messages, fp, recheck)
            if not reply.parsed:
                # retry once; the gate and the recheck run again first
                reply = await self.call(messages, fp, recheck)
        except Rejected as e:
            await self.store.mark_done(row.drawer_id, 0, ERROR_PREFIX + "rejected:" + e.reason)
            self._done(fp, "rejected:" + e.reason)
            return
        except ExcludedBeforeSend as e:
            await self.store.mark_done(row.drawer_id, 0, f"{ERROR_PREFIX}excluded:{e.reason}")
            self._done(fp, f"excluded:{e.reason}")
            logger.info("drawer %s excluded right before the send (%s)", fp, e.reason)
            return
        if not reply.parsed:
            if not await self.store.mark_done(row.drawer_id, 0, ERROR_PREFIX + "parse_failed"):
                # re-queued during the call: not remembered, so the new row is called again
                self._done(fp, "claim_lost")
                logger.info("drawer %s re-queued during the call; nothing remembered", fp)
                return
            self.ledger.remember(id_sha, text_sha, 0, self.clock.now(), self.tag, ANY_EDGES)
            self._done(fp, "parse_failed")
            logger.info("drawer %s parse failed twice; skipped, nothing written", fp)
            return
        valid_from = kw._derive_valid_from(meta)
        if not await self.store.still_claimed(row.drawer_id):
            # Re-queued (a re-mine) while the call was out: this text may be stale. Write nothing;
            # the new queue row is extracted on its own claim. The call's spend stands.
            self._done(fp, "claim_lost")
            logger.info("drawer %s re-queued during the call; nothing written", fp)
            return
        noncanon = dropped = invalid = 0
        items: List[Any] = []
        for t in reply.triples:
            try:
                outcome, item = self.store.plan(t, row.drawer_id, valid_from, self.tag)
            except ValueError:
                # the literal check refused a value before anything was sent: a retry cannot help
                invalid += 1
                continue
            if outcome == "write":
                items.append(item)
            elif outcome == "noncanonical":
                noncanon += 1
            else:
                dropped += 1
        written = len(items)
        self.stats.dropped += dropped + invalid
        self.stats.dropped_noncanonical += noncanon
        if noncanon:
            self.ledger.bump_meta("dropped_noncanonical", noncanon)
        if dropped:
            self.ledger.bump_meta("dropped_by_mapper", dropped)
        if invalid:
            self.ledger.bump_meta("dropped_invalid", invalid)
        u = Unsettled(row, fp, id_sha, text_sha, written)
        try:
            # every edge and the completion in one transaction, the completion only while the claim
            # is ours: a failed write or a lost claim leaves no edge of this attempt
            u.edges = await self.store.commit_attempt(row.drawer_id, items, written)
        except WriteFailed as e:
            logger.warning("drawer %s writes failed (%s); nothing written", fp, e)
            await self._write_failed(row, fp)
            return
        except RolledBackDuringRun as e:
            raise self._rolled_back(fp, e) from None
        except Exception as e:  # noqa: BLE001 — class name only
            u.edges = getattr(e, "edges", None)
            logger.warning("drawer %s commit unknown (%s); reading the row", fp, type(e).__name__)
            await self._settle_or_keep(u)
            return
        await self._settle(u, "lost" if u.edges is None else "done")

    def _rolled_back(self, fp: str, e: RolledBackDuringRun) -> "Fatal":
        """The fence refused a completion: this run's ledger may trust edges a rollback removed. Nothing
        of the attempt was written; the run stops (exit 3, the unit stays down) and the row is released.
        The next start reads the new stamp and forgets this ledger's records under the tag."""
        logger.warning("drawer %s not completed: %s; stopping", fp, e)
        return self.gate.latch(Fatal(f"rollback fence: {e}"))

    async def _release_batch(
        self, rows: Sequence[Claimed], results: Sequence[Any]
    ) -> Optional[BaseException]:
        """Release every row whose ``process`` raised (the guards fire before the row is marked), each
        tried even when one fails (xreview r4 on #813). Then the first release error is raised (a row
        may stay claimed until its lease lapses: the run stops); else the batch's pause, a StopRun or
        Fatal before any other, is returned (None: none). Whatever ends the run, a latched Fatal
        decides its exit and reason (``run``'s finally; xreview r3 and r5)."""
        pause: Optional[BaseException] = None
        release_error: Optional[Exception] = None
        for row, res in zip(rows, results):
            if isinstance(res, BaseException):
                try:
                    await self.store.release(row.drawer_id)
                except Exception as e:  # noqa: BLE001 — class name only
                    release_error = release_error or e
                    logger.warning(
                        "drawer %s release failed (%s)",
                        fingerprint(row.drawer_id),
                        type(e).__name__,
                    )
                if pause is None or isinstance(res, (StopRun, Fatal)):
                    pause = res
        if release_error is not None:
            raise release_error
        return pause

    async def _settle_or_keep(self, u: Unsettled) -> None:
        try:
            state = await self.store.claim_state(u.row.drawer_id)
        except Exception as e:  # noqa: BLE001 — class name only
            # Unreadable: keep the claim and claim nothing until the row reads again.
            self.unsettled[u.attempt] = u
            logger.warning(
                "drawer %s commit unknown (%s); claim kept until it reads again",
                u.fp,
                type(e).__name__,
            )
            return
        await self._settle(u, state, read_back=True)

    async def _settle(self, u: Unsettled, state: str, read_back: bool = False) -> None:
        """``done``: committed; the edges stand and the text is remembered. ``ours``: the commit did
        not land (nothing was written); the row is released, to be extracted again. ``lost``:
        re-queued or another worker's, and nothing is remembered: the new row extracts again. Lost when
        the commit answered, nothing of this attempt was written (the completion was conditional on the
        claim). Lost on a read-back after a commit that raised, the attempt is superseded and whether it
        committed is unknown: a re-mine may have cleared a completion that landed, so the queue's later
        state is no receipt for this attempt (xreview r1 on #813)."""
        self.unsettled.pop(u.attempt, None)
        if state == "done":
            self.ledger.remember(
                u.id_sha, u.text_sha, u.written, self.clock.now(), self.tag, u.edges
            )
            self._done(u.fp, "ok", u.written)
            return
        if state == "ours":
            await self.store.release(u.row.drawer_id)
            self._done(u.fp, "completion_failed")
            logger.info("drawer %s commit did not land; released, nothing written", u.fp)
            return
        self._done(u.fp, "claim_lost")
        if read_back:
            logger.info(
                "drawer %s superseded (re-queued) after a commit that raised; whether it committed is unknown",
                u.fp,
            )
            return
        logger.info("drawer %s claim lost before the commit; nothing written", u.fp)

    async def _settle_pending(self) -> None:
        """Settle each kept attempt whose row reads again; the others stay kept."""
        for u in list(self.unsettled.values()):
            try:
                state = await self.store.claim_state(u.row.drawer_id)
            except Exception:  # noqa: BLE001 — still unreadable; kept
                continue
            await self._settle(u, state, read_back=True)

    async def _write_failed(self, row: Claimed, fp: str) -> None:
        """The attempt's transaction failed and was rolled back (nothing stands). Hold the row for
        the claim lease, or on the last attempt complete it as ``write_failed``. Never remembered, so
        a re-queue extracts again. The attempt count rides on the queue row (``retry_count``), so a
        re-queue, which clears the row's error, starts the count again."""
        attempt = retry_count(row.error) + 1
        if attempt < MAX_WRITE_ATTEMPTS:
            held = await self.store.hold_for_retry(
                row.drawer_id, f"{ERROR_PREFIX}write_retry:{attempt}"
            )
            self._done(fp, "write_retry" if held else "claim_lost")
            logger.info("drawer %s writes failed (attempt %d); held for a retry", fp, attempt)
            return
        marked = await self.store.mark_done(row.drawer_id, 0, ERROR_PREFIX + "write_failed")
        self._done(fp, "write_failed" if marked else "claim_lost")
        logger.warning("drawer %s writes failed %d times; completed as write_failed", fp, attempt)

    async def _sleep_guarded(self, seconds: float, until_ts: Optional[float] = None) -> None:
        """Sleep in short steps so the kill switch and the deadline still stop the run."""
        end = until_ts if until_ts is not None else self.clock.now() + seconds
        while True:
            self.gate.check_stop()
            left = end - self.clock.now()
            if left <= 0:
                return
            await self.clock.sleep(min(30.0, left))

    async def _forget_rolled_back(self) -> None:
        """A rollback of this tag committed anywhere since this ledger last looked (its time is in the
        database): forget this ledger's records under the tag, once per rollback. Runs after the tag's
        lock is held, so no rollback runs beside this one (xreview r1 on #813)."""
        reader = getattr(self.store, "rollback_stamp", None)
        stamp = await reader(self.tag) if reader else None
        # the stamp this run's completions are fenced on, in the database (xreview r2 on #813)
        self.store.set_fence(self.tag, stamp)
        key = f"rollback_seen:{self.tag}"
        if stamp and stamp != self.ledger.get_meta(key):
            n = self.ledger.forget_written(self.tag)
            self.ledger.set_meta(key, stamp)
            logger.info(
                "a rollback of tag %s ran since this ledger's last run: %d records forgotten",
                self.tag,
                n,
            )

    async def run(self) -> int:
        self.gate.fatal = None  # the latch is per run
        # The previous stop is history now; --check reads this run's state.
        prev = self.ledger.get_meta("stop_reason")
        if prev and prev != "running":
            self.ledger.set_meta("last_stop_reason", prev)
            self.ledger.set_meta("last_stop_at", self.ledger.get_meta("stop_at") or "")
        self.ledger.set_meta("stop_reason", "running")
        self.ledger.set_meta("stop_at", "")
        self.ledger.set_meta(
            "run_started_at", datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
        if self.cfg.allow_plaintext and not self.cfg.endpoint.startswith("https"):
            logger.warning(
                "ALLOW_PLAINTEXT=1: the key and drawer text go to the gateway unencrypted"
            )
        logger.info(
            "start: tag=%s rate<=%d/min concurrency<=%d spent day=%.4f total=%.4f",
            self.tag,
            self.cfg.rate_per_min,
            self.cfg.concurrency,
            self.ledger.spent_day(self.ledger.day_of(self.clock.now())),
            self.ledger.spent_total(),
        )
        code = EXIT_STOP
        reason = "stopped"
        try:
            # Canonical predicates are part of the output contract (docs/specs/kg-triple-extraction.md).
            from .kg_canonical_writepass import mapping_enabled

            if not mapping_enabled():
                raise Fatal("PALACE_KG_CANONICAL_MAPPING must be on", EXIT_CONFIG)
            # A non-positive attempt limit makes the shared retry helper (the local worker's write
            # path, on the same setting) return without running its SQL: a write would count as done
            # with nothing sent. The runner's own transaction runs at least once, but refuses alike.
            from . import kg_triple_worker as kw

            if kw._ADD_TRIPLE_MAX_ATTEMPTS < 1:
                raise Fatal("PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS must be at least 1", EXIT_CONFIG)
            await self._forget_rolled_back()
            # Fail fast, before any claim, if the secret patterns cannot load here (fail closed).
            from . import redact as R

            try:
                R.patterns()
            except R.SecretPatternsUnavailable as e:
                raise Fatal(
                    f"secret patterns unavailable ({type(e).__name__})", EXIT_TRANSIENT
                ) from None
            while True:
                self.gate.check_stop()
                if self.unsettled:
                    await self._settle_pending()
                    if self.unsettled:
                        # Still unknown: claim nothing, so no second attempt at the drawer starts
                        # (a re-queue makes it claimable) before this one is settled.
                        await self._sleep_guarded(self.cfg.poll_interval_s)
                        continue
                if self.ledger.spent_total() >= self.cfg.total_cap_usd:
                    raise StopRun("total_cap")
                rows = await self.store.claim(self.cfg.concurrency)
                if not rows:
                    await self._sleep_guarded(self.cfg.poll_interval_s)
                    continue
                results = await asyncio.gather(
                    *(self.process(r) for r in rows), return_exceptions=True
                )
                pause = await self._release_batch(rows, results)
                if pause is None:
                    continue
                if isinstance(pause, (StopRun, Fatal)):
                    raise pause
                if isinstance(pause, DayCapped):
                    logger.info("day cap reached; sleeping until %s", pause.until.isoformat())
                    await self._sleep_guarded(0, pause.until.timestamp())
                    continue
                if isinstance(pause, Transient):
                    logger.warning("transient %s; backing off %.0fs", pause.reason, pause.backoff_s)
                    await self._sleep_guarded(pause.backoff_s)
                    continue
                from .redact import SecretPatternsUnavailable

                if isinstance(pause, SecretPatternsUnavailable):
                    raise Fatal("secret patterns unavailable", EXIT_TRANSIENT)
                raise Fatal(f"unexpected {type(pause).__name__}", EXIT_TRANSIENT)
        except StopRun as e:
            reason, code = e.reason, EXIT_STOP
        except Fatal as e:
            reason, code = e.reason, e.code
        except Exception as e:  # noqa: BLE001 — e.g. the database is down; class name only
            reason, code = f"error:{type(e).__name__}", EXIT_TRANSIENT
        finally:
            if self.gate.fatal is not None:
                # the latched Fatal decides the stop on every path, a cancellation's included
                # (xreview r5 on #813)
                reason, code = self.gate.fatal.reason, self.gate.fatal.code
            try:
                self.ledger.set_meta("stop_reason", reason)
                self.ledger.set_meta(
                    "stop_at", datetime.now(timezone.utc).isoformat(timespec="seconds")
                )
            except Exception as e:  # noqa: BLE001 — best effort: the exit code stands (r5 on #813)
                logger.warning("stop reason not recorded (%s)", type(e).__name__)
            logger.info(
                "stop: %s (exit %d) drawers=%s triples=%d dropped_noncanonical=%d dropped=%d",
                reason,
                code,
                self.stats.drawers,
                self.stats.triples,
                self.stats.dropped_noncanonical,
                self.stats.dropped,
            )
        return code


# ── rollback ──────────────────────────────────────────────────────────


ROLLED_BACK = "rolled_back"
# One row per extractor tag: the time of its last committed rollback, in the queue table's schema
ROLLBACKS_TABLE = "mempalace_kg_gateway_rollbacks"


class TagBusy(Exception):
    """A runner on this extractor tag holds its advisory lock (any host, any state dir)."""


def tag_lock_key(tag: str) -> int:
    """The advisory lock key for an extractor tag: a signed 64-bit integer from its hash."""
    digest = hashlib.sha256(f"mempalace-kg-gateway:{tag}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def rollback_cypher(tag: str, commit: bool) -> str:
    """Count (or delete) exactly the edges written under ``tag``, and the drawers they came from: a
    committed one returns one row per deleted edge (its source), so the rows count the edges and their
    distinct sources the drawers (xreview r2 on #813)."""
    from .knowledge_graph_age import _cypher_literal

    lit = _cypher_literal(tag)
    if commit:
        return (
            f"MATCH ()-[r:RELATION]->() WHERE r.extractor = {lit} "
            "WITH r, r.source AS src DELETE r RETURN src"
        )
    return f"MATCH ()-[r:RELATION]->() WHERE r.extractor = {lit} RETURN count(r), count(DISTINCT r.source)"


def _drawer_of(source: Any) -> Optional[str]:
    """``drawer:<id>`` (an edge's source, as agtype text) to ``<id>``."""
    try:
        value = json.loads(str(source))
    except ValueError:
        return None
    if isinstance(value, str) and value.startswith("drawer:") and len(value) > len("drawer:"):
        return value[len("drawer:") :]
    return None


def rollback(dsn: str, tag: str, commit: bool) -> dict:
    """Edges tagged ``tag``: counted (default), or deleted with ``commit``. Entities stay, since
    other edges may share them.

    A commit is database-wide (xreview r1 on #813): it takes the tag's advisory lock exclusive, so it is
    refused (``TagBusy``) while any runner on the tag holds it, on any host and with any state dir, or
    while a runner's completing transaction holds it. A runner that lost its lock connection is not
    seen here; its next completion is refused by its fence (xreview r2). In one
    transaction it deletes the edges, re-queues the drawers they came from with error
    ``gw:rolled_back`` (which no ledger skips as unchanged), and records the time per tag in
    ``mempalace_kg_gateway_rollbacks`` (strictly increasing per tag: never at or before the last), so a runner whose ledger this command never touched forgets its
    records under the tag when it starts."""
    import psycopg
    from psycopg import sql as psql

    from .kg_triple_worker import _AGE_DQ_CLOSE, _AGE_DQ_OPEN, AGE_GRAPH_NAME

    query = (
        f"SELECT * FROM cypher('{AGE_GRAPH_NAME}', {_AGE_DQ_OPEN}{rollback_cypher(tag, commit)}{_AGE_DQ_CLOSE}) "
        + ("AS (src agtype)" if commit else "AS (n agtype, d agtype)")
    )
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor()
        if commit:
            cur.execute("SELECT pg_try_advisory_lock(%s)", (tag_lock_key(tag),))
            if not cur.fetchone()[0]:
                raise TagBusy(
                    f"a runner on extractor tag {tag} is running (it holds the tag's lock)"
                )
        # the queue table's schema, under the session's own search_path (before AGE's goes first)
        cur.execute(
            "SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.oid = to_regclass('mempalace_kg_extraction_queue')"
        )
        found = cur.fetchone()
        schema = found[0] if found else "public"
        cur.execute("LOAD 'age'")
        cur.execute('SET search_path = ag_catalog, "$user", public')
        with conn.transaction(force_rollback=not commit):
            if not commit:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(query)
                row = cur.fetchone()
                n, d = (int(str(row[0])), int(str(row[1]))) if row else (0, 0)
                return {"tag": tag, "edges": n, "drawers": d, "deleted": False}
            cur.execute(query)
            sources = [r[0] for r in cur.fetchall()]  # one per deleted edge
            drawers = sorted({x for x in map(_drawer_of, sources) if x})
            queue = psql.Identifier(schema, "mempalace_kg_extraction_queue")
            stamps = psql.Identifier(schema, ROLLBACKS_TABLE)
            requeued = 0
            if found and drawers:
                cur.execute(
                    psql.SQL(
                        "UPDATE {} SET completed_at = NULL, started_at = NULL, worker_id = NULL, "
                        "error = %s WHERE drawer_id = ANY(%s)"
                    ).format(queue),
                    (ERROR_PREFIX + ROLLED_BACK, drawers),
                )
                requeued = cur.rowcount
            cur.execute(
                psql.SQL(
                    "CREATE TABLE IF NOT EXISTS {} (tag TEXT PRIMARY KEY, rolled_back_at TIMESTAMPTZ NOT NULL)"
                ).format(stamps)
            )
            cur.execute(
                # strictly increasing per tag, so a run's fence never mistakes a later rollback for
                # the one it read, even if the clock reads earlier (xreview r3 on #813)
                psql.SQL(
                    "INSERT INTO {} AS s (tag, rolled_back_at) VALUES (%s, clock_timestamp()) "
                    "ON CONFLICT (tag) DO UPDATE SET rolled_back_at = GREATEST("
                    "EXCLUDED.rolled_back_at, s.rolled_back_at + interval '1 microsecond')"
                ).format(stamps),
                (tag,),
            )
    return {
        "tag": tag,
        "edges": len(sources),
        "drawers": len(drawers),
        "requeued": requeued,
        "deleted": True,
    }


# ── one writer per ledger ─────────────────────────────────────────────


class LedgerBusy(Exception):
    pass


class LedgerLock:
    """An exclusive, non-blocking lock beside the ledger, held for the writer's whole life. A
    second runner on the same ledger is refused (its admissions would race this one's), and so
    is ``--rollback-edges --commit`` while a runner holds it: a STOP file alone does not stop a
    write already admitted, the lock is released only when the process has exited."""

    def __init__(self, state_dir: Path):
        self.path = state_dir / "runner.lock"
        self._fd: Optional[int] = None

    def acquire(self) -> "LedgerLock":
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise LedgerBusy("another runner holds this ledger") from None
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # closing the descriptor drops the flock
            self._fd = None

    def held_elsewhere(self) -> bool:
        try:
            self.acquire()
        except LedgerBusy:
            return True
        self.release()
        return False


# ── CLI ───────────────────────────────────────────────────────────────


def check_line(summary: dict, pending: Optional[int], cfg: Config) -> Tuple[str, int]:
    """One line for a daily check, and its status: 0 ok, 1 warn, 2 stopped by a failure."""
    pr = summary["parse_rate"]
    lw = summary["last_write_at"]
    last = datetime.fromtimestamp(lw, timezone.utc).strftime("%Y-%m-%d %H:%MZ") if lw else "never"
    stop = summary["stop_reason"] or "-"
    line = (
        f"kg-gateway: spend today ${summary['spend_day_usd']:.2f}/{cfg.day_cap_usd:g} "
        f"total ${summary['spend_total_usd']:.2f}/{cfg.total_cap_usd:g} · parse "
        f"{'-' if pr is None else f'{pr * 100:.1f}%'} · pending {'?' if pending is None else pending} · "
        f"triples {summary['triples_written']} (noncanonical dropped {summary['dropped_noncanonical']}) · "
        f"last write {last} · stop {stop}"
    )
    if stop not in ("-", "running", "stopped", "kill_switch", "deadline", "total_cap"):
        return line, 2
    if pr is not None and pr < 0.9:
        return line, 1
    return line, 0


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mempalace-kg-gateway",
        description="Paced, capped KG extraction through an OpenAI-compatible gateway (opt-in). "
        f"All settings come from {ENV_PREFIX}* environment variables; the key only from a file.",
    )
    g = p.add_mutually_exclusive_group()
    g.add_argument(
        "--status", action="store_true", help="print the ledger summary as JSON and exit"
    )
    g.add_argument(
        "--check", action="store_true", help="print one check line; exit 0 ok, 1 warn, 2 stopped"
    )
    g.add_argument(
        "--rollback-edges", action="store_true", help="count this runner's edges (dry run)"
    )
    g.add_argument(
        "--may-start",
        action="store_true",
        help="exit 1 if the kill-switch file exists, else 0 (the unit's ExecCondition)",
    )
    p.add_argument("--commit", action="store_true", help="with --rollback-edges: delete them")
    p.add_argument("--log-level", default="INFO")
    return p


def cli_main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.may_start:
        # Same path rule as the runner, and no other config needed: a missing setting must fail
        # the start itself (exit 2), not skip it quietly here.
        return 1 if state_paths()[1].exists() else 0
    try:
        cfg = Config.from_env()
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return EXIT_CONFIG
    dsn = os.environ.get("MEMPALACE_POSTGRES_DSN")
    ledger = Ledger(cfg.state_dir / "ledger.sqlite3", cfg.day_tz)
    template = vocab_prompt_template()
    tag = extractor_tag(cfg.model, template)

    if args.status or args.check:
        summary = ledger.summary(time.time())
        pending = None
        if dsn:
            try:
                import psycopg

                with psycopg.connect(dsn) as conn:
                    cur = conn.cursor()
                    cur.execute(_PENDING_SQL, (cfg.queued_since, sorted(cfg.skip_wings)))
                    pending = int(cur.fetchone()[0])
            except Exception as e:  # noqa: BLE001
                logger.warning("pending count failed (%s)", type(e).__name__)
        if summary["stop_reason"] == "running" and not LedgerLock(cfg.state_dir).held_elsewhere():
            summary["stop_reason"] = "died"  # it says running, but no process holds the ledger
        if args.status:
            print(json.dumps(dict(summary, pending=pending, extractor=tag), indent=2))
            return 0
        line, code = check_line(summary, pending, cfg)
        print(line)
        return code

    if not dsn:
        print("config: MEMPALACE_POSTGRES_DSN is required", file=sys.stderr)
        return EXIT_CONFIG

    if args.rollback_edges:
        if not args.commit:
            print(json.dumps(rollback(dsn, tag, False)))
            return 0
        try:
            lock = LedgerLock(cfg.state_dir).acquire()
        except LedgerBusy:
            print(
                "rollback: a runner still holds the ledger; stop it and wait for it to exit",
                file=sys.stderr,
            )
            return EXIT_CONFIG
        try:
            pending = ledger.get_meta("rollback_pending")
            if pending and pending != tag:
                # Replacing it would clear only this tag's records and drop the mark, leaving the
                # other tag's skip records for edges that are gone.
                print(
                    f"rollback: an interrupted rollback for {pending} is unfinished: run it with "
                    "that model and prompt first",
                    file=sys.stderr,
                )
                return EXIT_CONFIG
            # Marked first: the graph delete and the ledger clear are two commits, and a stop
            # between them leaves skip records for edges that are gone. A runner refuses to start
            # while the mark stands; running this again finishes the job (it is idempotent).
            ledger.set_meta("rollback_pending", tag)
            try:
                result = rollback(dsn, tag, True)
            except TagBusy as e:
                ledger.set_meta("rollback_pending", "")  # nothing was deleted
                print(
                    f"rollback: {e}; stop it (on every host) and wait for it to exit",
                    file=sys.stderr,
                )
                return EXIT_CONFIG
            result["seen_cleared"] = ledger.forget_written(tag)
            ledger.set_meta("rollback_pending", "")
        finally:
            lock.release()
        print(json.dumps(result))
        return 0

    try:
        key = read_key(cfg.key_file)
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return EXIT_CONFIG

    try:
        lock = LedgerLock(cfg.state_dir).acquire()
    except LedgerBusy as e:
        print(f"config: {e}", file=sys.stderr)
        return EXIT_CONFIG

    # Read under the lock: a rollback sets the mark only while it holds this lock, so a mark it left
    # when it stopped is visible here, and none can appear while the runner holds it.
    if ledger.get_meta("rollback_pending"):
        lock.release()
        print(
            "config: an interrupted rollback (--rollback-edges --commit) for "
            f"{ledger.get_meta('rollback_pending')}: run it again before starting the runner",
            file=sys.stderr,
        )
        return EXIT_CONFIG

    runners: List[Runner] = []

    async def go() -> int:
        worker_id = f"gw:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        store = PgStore(dsn, cfg, worker_id)
        client = GatewayClient(cfg, key)
        await store.open()
        try:
            if not await store.hold_tag(tag):
                print(
                    f"config: a rollback of extractor tag {tag} is running; start the runner after it",
                    file=sys.stderr,
                )
                return EXIT_CONFIG
            runners.append(Runner(cfg, store, client, ledger))
            return await runners[0].run()
        finally:
            # each closed on its own; a close that fails never replaces the run's exit (r5 on #813)
            for close in (client.aclose, store.close):
                try:
                    await close()
                except Exception as e:  # noqa: BLE001 — class name only
                    logger.warning("close failed (%s)", type(e).__name__)

    try:
        return asyncio.run(go())
    except KeyboardInterrupt:
        # a Fatal latched before the interrupt keeps its code, so the unit stays down (r5 on #813)
        fatal = runners[0].gate.fatal if runners else None
        return fatal.code if fatal is not None else 130
    finally:
        lock.release()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(cli_main())
