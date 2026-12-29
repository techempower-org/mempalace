"""Tests for the paced, capped gateway KG runner (``mempalace.kg_gateway_runner``).

No network and no database: a fake queue store, a fake gateway and a fake clock whose sleep moves
time forward. The live write path is exercised by ``test_kg_gateway_runner_live.py`` against a
scratch AGE database.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, List, Optional

import pytest

from mempalace import kg_gateway_runner as G
from mempalace import kg_triple_worker as kw

SENTINEL_KEY = "sk-SENTINEL-not-a-real-key-7f3a9c"
SENTINEL_TEXT = "ZEBRA-QUOKKA-drawer-text-marker"
T0 = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc).timestamp()
GOOD = '[{"subject": "Alice", "predicate": "works_on", "object": "Palace"}]'


# ── fakes ─────────────────────────────────────────────────────────────


class FakeClock(G.Clock):
    def __init__(self, t: float = T0):
        self.t = t
        super().__init__(now=lambda: self.t, sleep=self._sleep)

    async def _sleep(self, s: float) -> None:
        self.t += max(s, 0.0)
        await asyncio.sleep(0)


class FakeResp:
    def __init__(self, status: int, payload: dict):
        self.status_code = status
        self._p = payload

    def json(self):
        return self._p


def ok(content: str = GOOD, pin: int = 500, pout: int = 200, usage: bool = True) -> FakeResp:
    p = {"choices": [{"message": {"content": content}}]}
    if usage:
        p["usage"] = {"prompt_tokens": pin, "completion_tokens": pout}
    return FakeResp(200, p)


class FakeHTTP:
    """Replies from ``script`` (a list consumed in order, then ``default``)."""

    def __init__(
        self,
        script: Optional[list] = None,
        default: Optional[Callable] = None,
        clock=None,
        hook=None,
    ):
        self.script = list(script or [])
        self.default = default or (lambda: ok())
        self.calls: List[dict] = []
        self.clock = clock
        self.hook = hook

    async def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "body": json,
                "headers": headers,
                "t": self.clock.t if self.clock else None,
            }
        )
        if self.hook:
            self.hook(len(self.calls))
        await asyncio.sleep(0)
        r = self.script.pop(0) if self.script else self.default()
        if isinstance(r, Exception):
            raise r
        return r


class FakeStore:
    def __init__(self, drawers: dict):
        # drawer_id -> (doc, meta, wing)
        self.drawers = dict(drawers)
        self.queue = list(drawers)  # newest first
        self.claimed: set = set()
        self.done: dict = {}
        self.released: List[str] = []
        self.writes: List[tuple] = []
        self.edges: dict = {}  # drawer_id -> the mark of its edges now
        # one-shot re-queues (a re-mine): the row loses its claim once and is claimable again
        self.lost_before_write: set = set()  # while the call was out
        self.lost_before_mark: set = set()  # between the check and the mark
        self.errors: dict = {}  # drawer_id -> the queue row's error as claimed (gw:rolled_back, holds)
        self.stamps: dict = {}  # tag -> the DB's last rollback time for it (any ledger, any host)
        # (tag, stamp) the runner read at its start: the skip and the attempt are fenced on it
        self.fence: Optional[tuple] = None

    def set_fence(self, tag, stamp):
        self.fence = (tag, stamp)

    def _fenced(self):
        """As the real store's fence, inside the completing transaction: the tag's stamp must still be
        the one this run read at its start (a fake run that never set one is not fenced)."""
        if self.fence is None:
            return
        tag, seen = self.fence
        if self.stamps.get(tag) != seen:
            raise G.RolledBackDuringRun("a rollback of the tag committed during this run")

    async def skip_unchanged(self, drawer_id, triples, edges):
        """The fenced skip: refused after a rollback; not completed while the row says rolled back; raises when
        the drawer's edges are not the ones marked ``edges``."""
        self._fenced()
        if edges not in (G.ANY_EDGES, self.edges.get(drawer_id, "")):
            raise G.EdgesReplaced
        if self.errors.get(drawer_id) == G.ERROR_PREFIX + "rolled_back":
            self.claimed.discard(drawer_id)
            return False
        return await self.mark_done(drawer_id, triples, G.ERROR_PREFIX + "skipped_unchanged")

    async def claim(self, limit: int):
        out = []
        for d in self.queue:
            if d in self.done or d in self.claimed:
                continue
            out.append(G.Claimed(d, self.drawers[d][2], self.errors.get(d)))
            self.claimed.add(d)
            if len(out) == limit:
                break
        return out

    async def fetch(self, drawer_id):
        doc, meta, wing = self.drawers[drawer_id]
        return doc, meta, wing

    async def rollback_stamp(self, tag):
        return self.stamps.get(tag)

    async def mark_done(self, drawer_id, triples, error):
        self.claimed.discard(drawer_id)
        if drawer_id in self.lost_before_mark:
            self.lost_before_mark.discard(drawer_id)
            return False
        self.done[drawer_id] = (triples, error)
        return True

    async def mark_empty(self, drawer_id, error):
        return await self.mark_done(drawer_id, 0, error)

    async def still_claimed(self, drawer_id):
        if drawer_id in self.lost_before_write:
            self.lost_before_write.discard(drawer_id)
            self.claimed.discard(drawer_id)
            return False
        return True

    async def release(self, drawer_id, worker_id=None):
        if drawer_id in self.claimed:
            self.claimed.discard(drawer_id)
            self.released.append(drawer_id)

    def plan(self, t, drawer_id, valid_from, tag):
        """The write planner's outcome and the write it would send (a tuple here)."""
        return "write", (drawer_id, t.subject, t.predicate, t.object, tag)

    async def stage(self, item):
        """One write inside the attempt's transaction; raises to fail it."""
        return item

    async def commit_attempt(self, drawer_id, items, triples):
        """As the real store: every write, then the completion conditional on the claim, in one
        transaction. A failed write or a lost claim rolls all of it back: nothing is written."""
        self._fenced()
        staged = []
        try:
            for item in items:
                staged.append(await self.stage(item))
        except Exception as e:  # noqa: BLE001
            raise G.WriteFailed(type(e).__name__) from None
        if not await self.mark_done(drawer_id, triples, None):
            return None
        self.writes.extend(staged)
        self.edges[drawer_id] = f"after {len(self.writes)} writes" if staged else ""
        return self.edges[drawer_id]


def drawer(i: int, doc: Optional[str] = None, meta: Optional[dict] = None, wing: str = "work"):
    return (
        f"d{i:04d}",
        (doc if doc is not None else f"Alice works on Palace, note {i}.", meta or {}, wing),
    )


def make_cfg(tmp_path: Path, **over) -> G.Config:
    base = dict(
        endpoint="https://gateway.invalid:4000",
        model="test-model",
        key_file=tmp_path / "key",
        price_in_per_mtok=0.50,
        price_out_per_mtok=2.50,
        day_cap_usd=15.0,
        total_cap_usd=300.0,
        deadline=datetime.fromtimestamp(T0, timezone.utc) + timedelta(days=10),
        queued_since=datetime.fromtimestamp(T0, timezone.utc) - timedelta(days=1),
        state_dir=tmp_path / "state",
        stop_file=tmp_path / "state" / "STOP",
        day_tz="America/Los_Angeles",
        poll_interval_s=30.0,
        skip_wings=frozenset({"vault_wing"}),
    )
    base.update(over)
    return G.Config(**base)


class Harness:
    def __init__(
        self, tmp_path, drawers, script=None, default=None, hook=None, clock=None, **cfg_over
    ):
        self.cfg = make_cfg(tmp_path, **cfg_over)
        self.clock = clock or FakeClock()
        self.ledger = G.Ledger(self.cfg.state_dir / "ledger.sqlite3", self.cfg.day_tz)
        self.store = FakeStore(dict(drawers))
        self.http = FakeHTTP(script, default, self.clock, hook)
        self.client = G.GatewayClient(self.cfg, SENTINEL_KEY, http=self.http)
        self.runner = G.Runner(self.cfg, self.store, self.client, self.ledger, self.clock)

    def run(self, until_empty: bool = True) -> int:
        """Run until stop; an empty queue sets the kill switch so the loop ends."""
        orig_claim = self.store.claim

        async def claim(limit):
            rows = await orig_claim(limit)
            if not rows and until_empty:
                self.cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
                self.cfg.stop_file.touch()
            return rows

        self.store.claim = claim
        return asyncio.run(self.runner.run())


@pytest.fixture(autouse=True)
def _no_secret_config(monkeypatch, tmp_path):
    # keep redact on its built-in patterns, independent of any local config
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    # canonical mapping on (the runner requires it), lexical mode: no embedding model in unit tests
    from mempalace import kg_canonical_writepass as W
    from mempalace.kg_canonical_vocab import CanonicalMapper

    monkeypatch.setenv("PALACE_KG_CANONICAL_MAPPING", "1")
    monkeypatch.setattr(W, "_mapper", CanonicalMapper(use_embeddings=False))
    yield


# ── config and key ────────────────────────────────────────────────────

REQUIRED = [
    "ENDPOINT",
    "MODEL",
    "KEY_FILE",
    "PRICE_IN_PER_MTOK",
    "PRICE_OUT_PER_MTOK",
    "DAY_CAP_USD",
    "TOTAL_CAP_USD",
    "DEADLINE",
    "QUEUED_SINCE",
]


def full_env(tmp_path) -> dict:
    return {
        "MEMPALACE_KG_GW_ENDPOINT": "https://gateway.invalid:4000",
        "MEMPALACE_KG_GW_MODEL": "m",
        "MEMPALACE_KG_GW_KEY_FILE": str(tmp_path / "key"),
        "MEMPALACE_KG_GW_PRICE_IN_PER_MTOK": "0.5",
        "MEMPALACE_KG_GW_PRICE_OUT_PER_MTOK": "2.5",
        "MEMPALACE_KG_GW_DAY_CAP_USD": "15",
        "MEMPALACE_KG_GW_TOTAL_CAP_USD": "300",
        "MEMPALACE_KG_GW_DEADLINE": "2027-01-06T12:00:00-08:00",
        "MEMPALACE_KG_GW_QUEUED_SINCE": "2026-12-16T15:00:00-08:00",
        "MEMPALACE_KG_GW_SKIP_WINGS": "vault_wing, diary",
        "XDG_STATE_HOME": str(tmp_path / "xdg"),
    }


@pytest.mark.parametrize("name", REQUIRED)
def test_every_limit_and_endpoint_is_required(tmp_path, name):
    env = full_env(tmp_path)
    del env["MEMPALACE_KG_GW_" + name]
    with pytest.raises(G.ConfigError, match=name):
        G.Config.from_env(env)


def test_full_env_parses_and_defaults_to_the_ceilings(tmp_path):
    cfg = G.Config.from_env(full_env(tmp_path))
    assert cfg.rate_per_min == 50 and cfg.concurrency == 2
    assert cfg.stop_file == tmp_path / "xdg" / "mempalace/kg-gateway" / "STOP"
    assert cfg.skip_wings == {"vault_wing", "diary"}


@pytest.mark.parametrize(
    "name,value",
    [
        ("RATE_PER_MIN", "51"),
        ("CONCURRENCY", "3"),
        ("DEADLINE", "2027-01-06T12:00"),
        ("DAY_CAP_USD", "400"),
        ("DAY_TZ", "Mars/Olympus"),
    ],
)
def test_config_above_the_ceilings_or_malformed_is_refused(tmp_path, name, value):
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_" + name] = value
    with pytest.raises(G.ConfigError):
        G.Config.from_env(env)


def test_skip_wings_file_adds_wings(tmp_path):
    f = tmp_path / "skip"
    f.write_text("# private\nhealth\n\nnotes  # inline\n")
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_SKIP_WINGS_FILE"] = str(f)
    assert G.Config.from_env(env).skip_wings == {"health", "notes", "vault_wing", "diary"}


def test_skip_wings_are_required_and_a_missing_file_fails_closed(tmp_path):
    env = full_env(tmp_path)
    del env["MEMPALACE_KG_GW_SKIP_WINGS"]
    with pytest.raises(G.ConfigError, match="SKIP_WINGS"):
        G.Config.from_env(env)
    env["MEMPALACE_KG_GW_SKIP_WINGS_FILE"] = str(tmp_path / "missing")
    with pytest.raises(G.ConfigError, match="does not exist"):
        G.Config.from_env(env)


def test_key_file_must_be_private(tmp_path):
    k = tmp_path / "key"
    k.write_text(SENTINEL_KEY + "\n")
    os.chmod(k, 0o644)
    with pytest.raises(G.ConfigError, match="group or others") as e:
        G.read_key(k)
    assert SENTINEL_KEY not in str(e.value)
    os.chmod(k, 0o600)
    assert G.read_key(k) == SENTINEL_KEY


def test_cli_has_no_way_to_pass_a_key_in_argv():
    opts = [a for action in G._build_parser()._actions for a in action.option_strings]
    assert not [o for o in opts if "key" in o.lower() or "token" in o.lower()]


# ── caps ──────────────────────────────────────────────────────────────


def test_total_cap_refuses_the_next_call(tmp_path):
    h = Harness(tmp_path, [drawer(i) for i in range(5)])
    h.ledger.reserve(T0 - 86400 * 2, 299.999, "seed")  # an earlier day, so only the total binds
    code = h.run()
    assert code == 0
    assert h.http.calls == []
    assert h.ledger.get_meta("stop_reason") == "total_cap"
    assert not h.store.done and not h.store.claimed


def test_total_cap_holds_with_two_calls_in_flight_and_no_usage(tmp_path):
    # replies without usage settle at the reservation (the worst case), so spend never passes the cap
    h = Harness(
        tmp_path,
        [drawer(i) for i in range(400)],
        default=lambda: ok(usage=False),
        total_cap_usd=0.05,
        day_cap_usd=0.05,
    )
    code = h.run(until_empty=False)
    assert code == 0 and h.ledger.get_meta("stop_reason") == "total_cap"
    assert 0 < h.ledger.spent_total() <= 0.05
    assert len(h.http.calls) >= 5


def test_day_cap_pauses_until_the_next_local_day_then_resumes(tmp_path):
    # T0 is 01:00 PST; a day cap that fits ~3 worst-case calls
    h = Harness(tmp_path, [drawer(i) for i in range(8)], day_cap_usd=0.005)
    code = h.run()
    assert code == 0
    days = {}
    for r in h.ledger.db.execute(
        "SELECT day, SUM(COALESCE(cost, reserved)) FROM calls GROUP BY day"
    ):
        days[r[0]] = r[1]
    assert len(days) >= 2, days
    assert all(v <= 0.005 + 1e-12 for v in days.values()), days
    # the first call after the pause starts at or after local midnight
    starts = [c["t"] for c in h.http.calls]
    first_day = h.ledger.day_of(starts[0])
    later = [t for t in starts if h.ledger.day_of(t) != first_day]
    nxt = h.ledger.next_day_start(starts[0]).timestamp()
    assert later and min(later) >= nxt
    assert len(h.store.done) == 8


def test_deadline_stops_before_any_call(tmp_path):
    h = Harness(tmp_path, [drawer(1)], deadline=datetime.fromtimestamp(T0 - 1, timezone.utc))
    assert h.run() == 0
    assert h.http.calls == [] and h.ledger.get_meta("stop_reason") == "deadline"


def test_deadline_passing_mid_run_stops_and_releases(tmp_path):
    clock = FakeClock()
    h = Harness(
        tmp_path,
        [drawer(i) for i in range(200)],
        clock=clock,
        deadline=datetime.fromtimestamp(T0 + 90, timezone.utc),
    )
    assert h.run(until_empty=False) == 0
    assert h.ledger.get_meta("stop_reason") == "deadline"
    assert all(c["t"] < T0 + 90 for c in h.http.calls)
    assert not h.store.claimed


# ── kill switch ───────────────────────────────────────────────────────


def test_kill_switch_present_at_start_makes_no_call(tmp_path):
    h = Harness(tmp_path, [drawer(1)])
    h.cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
    h.cfg.stop_file.touch()
    assert h.run() == 0
    assert h.http.calls == [] and h.ledger.get_meta("stop_reason") == "kill_switch"


def test_kill_switch_is_checked_before_the_retry(tmp_path):
    # the first reply does not parse; the stop file appears during that call; the retry never goes out
    def hook(n):
        if n == 1:
            h.cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
            h.cfg.stop_file.touch()

    h = Harness(tmp_path, [drawer(1)], script=[ok("not json at all")], hook=hook, concurrency=1)
    assert h.run(until_empty=False) == 0
    assert len(h.http.calls) == 1
    assert h.store.released == ["d0001"] and "d0001" not in h.store.done
    assert h.ledger.get_meta("stop_reason") == "kill_switch"


# ── pacer ─────────────────────────────────────────────────────────────


def test_pacer_never_exceeds_50_starts_in_any_60s(tmp_path):
    h = Harness(tmp_path, [drawer(i) for i in range(260)])
    assert h.run() == 0
    starts = sorted(c["t"] for c in h.http.calls)
    assert len(starts) == 260
    j = 0
    for i, t in enumerate(starts):
        while starts[j] <= t - 60.0:
            j += 1
        assert i - j + 1 <= 50, f"{i - j + 1} starts in the 60 s ending {t - T0:.2f}"
    # and it is not needlessly slow: 260 calls fit in a bit over 5 windows
    assert starts[-1] - starts[0] < 6 * 60


def test_pacer_honours_a_lower_rate_and_survives_restart(tmp_path):
    h = Harness(tmp_path, [drawer(i) for i in range(10)], rate_per_min=5)
    assert h.run() == 0
    starts = sorted(c["t"] for c in h.http.calls)
    for t in starts:
        assert sum(1 for s in starts if t - 60 < s <= t) <= 5
    # a fresh runner on the same ledger sees the earlier starts
    h.cfg.stop_file.unlink()
    gate = G.Gate(h.cfg, h.ledger, G.Clock(now=lambda: starts[-1] + 1))
    _cid, _w, wait = gate.try_admit("x", "fp")
    assert _cid is None and wait > 0


def test_concurrency_never_exceeds_two(tmp_path):
    inflight = {"now": 0, "max": 0}

    class SlowHTTP(FakeHTTP):
        async def post(self, *a, **k):
            inflight["now"] += 1
            inflight["max"] = max(inflight["max"], inflight["now"])
            for _ in range(3):
                await asyncio.sleep(0)
            inflight["now"] -= 1
            return ok()

    h = Harness(tmp_path, [drawer(i) for i in range(12)])
    h.client._http = SlowHTTP(clock=h.clock)
    assert h.run() == 0
    assert inflight["max"] == 2


# ── parse: retry once, then skip and count ────────────────────────────


def test_parse_failure_is_retried_once_then_succeeds(tmp_path):
    h = Harness(tmp_path, [drawer(1)], script=[ok("Sure! Here are facts: none"), ok(GOOD)])
    assert h.run() == 0
    assert len(h.http.calls) == 2
    assert h.store.done["d0001"] == (1, None)
    assert len(h.store.writes) == 1 and h.store.writes[0][4].startswith("test-model/vocab-")


def test_parse_failure_twice_skips_counts_and_writes_nothing(tmp_path):
    h = Harness(
        tmp_path,
        [drawer(1), drawer(2)],
        script=[ok("garbage"), ok("{not json"), ok(GOOD)],
        concurrency=1,
    )
    assert h.run() == 0
    assert h.store.done["d0001"] == (0, "gw:parse_failed")
    assert [w[0] for w in h.store.writes] == ["d0002"]
    s = h.ledger.summary(h.clock.t)
    assert s["calls"]["parse_failed"] == 2 and s["calls"]["ok"] == 1
    assert s["drawers"]["parse_failed"] == 1


def test_an_empty_array_is_a_parse_success_with_no_triples(tmp_path):
    h = Harness(tmp_path, [drawer(1)], script=[ok("[]")])
    assert h.run() == 0
    assert len(h.http.calls) == 1 and h.store.done["d0001"] == (0, None)


def test_parse_reply_shapes():
    assert G.parse_reply(GOOD)[0]
    assert G.parse_reply('{"triples": []}') == (True, [])
    assert G.parse_reply("Here:\n" + GOOD + "\nDone.")[0]
    assert G.parse_reply('{"subject": "A", "predicate": "uses", "object": "B"}')[0]
    assert not G.parse_reply("no facts")[0]
    assert not G.parse_reply('{"answer": "none"}')[0]
    assert not G.parse_reply("")[0]


# ── exclusions ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "doc,meta,wing,reason",
    [
        ("plain text about Alice", {}, "vault_wing", "skip_wing"),
        ("plain text about Alice", {"judged_class": "secret"}, "work", "judged_secret"),
        # with no text left as well: an excluded drawer keeps its edges, so it is not taken for an emptied one
        (" ", {"judged_class": "secret"}, "work", "judged_secret"),
        ("", {}, "vault_wing", "skip_wing"),
        ("plain text about Alice", {"source_file": "~/private/notes.md"}, "work", "private_path"),
        ("token ghp_" + "a1B2" * 9 + " in a note", {}, "work", "secrets_strong_pass"),
    ],
)
def test_excluded_drawers_are_never_sent(tmp_path, doc, meta, wing, reason):
    h = Harness(
        tmp_path,
        [("d0001", (doc, meta, wing))],
        private_path_prefixes=(os.path.expanduser("~/private"),),
    )
    assert h.run() == 0
    assert h.http.calls == []
    assert h.store.done["d0001"] == (0, f"gw:excluded:{reason}")


class _ChangingClock(FakeClock):
    """Runs ``on_sleep`` at the first sleep: the pacer wait of the second drawer (rate 1 per minute)."""

    def __init__(self, on_sleep):
        super().__init__()
        self.on_sleep = on_sleep

    async def _sleep(self, s: float) -> None:
        if self.on_sleep is not None:
            change, self.on_sleep = self.on_sleep, None
            change()
        await super()._sleep(s)


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda d: ("plain text about Bob", {"judged_class": "secret"}, "work"), "judged_secret"),
        (lambda d: ("plain text about Bob", {}, "vault_wing"), "skip_wing"),
        (lambda d: ("plain text about Bob", {"wing": "vault_wing"}, "work"), "skip_wing"),
        (
            lambda d: ("plain text about Bob", {"source_file": "~/private/b.md"}, "work"),
            "private_path",
        ),
        (lambda d: ("plain text about Bob, edited", {}, "work"), "changed_before_send"),
    ],
)
def test_a_drawer_changed_during_the_pacer_wait_is_not_sent(tmp_path, change, reason):
    """Review round 1 (3): the exclusions ran once, before the pacer wait; a drawer judged secret, moved to
    a skip wing or private path, or edited meanwhile was still sent from the cached text."""
    drawers = [
        ("d0002", ("plain text about Bob", {}, "work")),
        ("d0001", ("plain text about Alice", {}, "work")),
    ]

    def on_sleep():
        h.store.drawers["d0002"] = change(h.store.drawers["d0002"])

    h = Harness(
        tmp_path,
        drawers,
        clock=_ChangingClock(on_sleep),
        concurrency=1,
        rate_per_min=1,
        private_path_prefixes=(os.path.expanduser("~/private"),),
    )
    h.store.queue = ["d0001", "d0002"]
    assert h.run() == 0
    sent = [c["body"]["messages"][0]["content"] for c in h.http.calls]
    assert len(sent) == 1 and "Alice" in sent[0]
    assert h.store.done["d0002"] == (0, f"gw:excluded:{reason}")
    one_call = h.ledger.spent_total()
    rows = h.ledger.db.execute("SELECT cost, outcome FROM calls ORDER BY id").fetchall()
    assert rows[-1] == (
        0.0,
        "excluded_before_send",
    )  # the reservation is released: nothing was sent
    assert one_call == rows[0][0]


def test_a_drawer_judged_secret_before_the_parse_retry_is_not_sent_again(tmp_path):
    """Review round 1 (3): the retry re-sent the cached text without checking again."""

    def hook(n):
        if n == 1:
            doc, meta, wing = h.store.drawers["d0001"]
            h.store.drawers["d0001"] = (doc, {**meta, "judged_class": "secret"}, wing)

    h = Harness(tmp_path, [drawer(1)], script=[ok("not json at all")], hook=hook, concurrency=1)
    assert h.run() == 0
    assert len(h.http.calls) == 1
    assert h.store.done["d0001"] == (0, "gw:excluded:judged_secret")


def test_the_recheck_failing_releases_the_reservation(tmp_path, monkeypatch):
    from mempalace import redact as R

    calls = {"n": 0}
    real = G.exclusion

    def flaky(doc, meta, wing, cfg):
        calls["n"] += 1
        if calls["n"] == 2:  # the recheck right before the send
            raise R.SecretPatternsUnavailable("test")
        return real(doc, meta, wing, cfg)

    monkeypatch.setattr(G, "exclusion", flaky)
    h = Harness(tmp_path, [drawer(1)], concurrency=1)
    h.run()
    assert h.http.calls == []
    assert h.ledger.spent_total() == 0.0


def test_private_prefix_does_not_match_a_sibling_path(tmp_path):
    cfg = make_cfg(tmp_path, private_path_prefixes=("/home/u/private",))
    assert G.exclusion("t", {"source_file": "/home/u/private-notes/a.md"}, "work", cfg) is None
    assert G.exclusion("t", {"source_file": "/home/u/private/a.md"}, "work", cfg) == "private_path"


def test_secret_patterns_unavailable_stops_instead_of_sending(tmp_path, monkeypatch):
    from mempalace import redact as R

    def boom():
        raise R.SecretPatternsUnavailable("test")

    monkeypatch.setattr(R, "patterns", boom)
    h = Harness(tmp_path, [drawer(1)])
    assert h.run(until_empty=False) == 1
    assert (
        h.http.calls == [] and not h.store.claimed and not h.store.done
    )  # stopped before any claim
    assert h.ledger.get_meta("stop_reason").startswith("secret patterns unavailable")


def test_a_database_error_stops_with_exit_1_and_a_reason(tmp_path):
    h = Harness(tmp_path, [drawer(1)])

    async def broken(limit):
        raise ConnectionError("db down")

    h.store.claim = broken
    assert asyncio.run(h.runner.run()) == 1
    assert h.ledger.get_meta("stop_reason") == "error:ConnectionError"


# ── HTTP outcomes ─────────────────────────────────────────────────────


def test_429_releases_and_backs_off_without_counting_spend(tmp_path):
    h = Harness(
        tmp_path,
        [drawer(1)],
        script=[FakeResp(429, {"error": {"type": "rate_limit"}}), ok()],
        concurrency=1,
    )
    assert h.run() == 0
    assert h.store.released == ["d0001"] and h.store.done["d0001"] == (1, None)
    assert h.http.calls[1]["t"] - h.http.calls[0]["t"] >= G.BACKOFF_429_S
    assert (
        h.ledger.db.execute("SELECT cost FROM calls WHERE outcome='http_429'").fetchone()[0] == 0.0
    )


def test_401_stops_with_exit_3_and_releases(tmp_path):
    h = Harness(
        tmp_path,
        [drawer(1)],
        script=[FakeResp(401, {"error": {"type": "auth_error", "message": SENTINEL_KEY}})],
        concurrency=1,
    )
    assert h.run(until_empty=False) == 3
    assert h.store.released == ["d0001"] and h.ledger.get_meta("stop_reason").startswith("http_401")


def test_budget_exceeded_stops_with_exit_3(tmp_path):
    h = Harness(
        tmp_path, [drawer(1)], script=[FakeResp(400, {"error": {"type": "budget_exceeded"}})]
    )
    assert h.run(until_empty=False) == 3


def test_a_single_400_rejects_only_that_drawer(tmp_path):
    h = Harness(
        tmp_path,
        [drawer(1), drawer(2)],
        script=[FakeResp(400, {"error": {"type": "invalid_request"}}), ok()],
        concurrency=1,
    )
    assert h.run() == 0
    assert h.store.done["d0001"] == (0, "gw:rejected:http_400") and h.store.done["d0002"] == (
        1,
        None,
    )


def test_three_400s_in_a_row_stop_the_run(tmp_path):
    bad = lambda: FakeResp(400, {"error": {"type": "invalid_request"}})  # noqa: E731
    h = Harness(tmp_path, [drawer(i) for i in range(5)], default=bad, concurrency=1)
    assert h.run(until_empty=False) == 3


def test_repeated_5xx_and_timeouts_keep_the_reservation_and_exit_1(tmp_path):
    script = [
        FakeResp(502, {}),
        TimeoutError("read timed out"),
        FakeResp(503, {}),
        FakeResp(500, {}),
        ConnectionError("refused"),
    ]
    h = Harness(tmp_path, [drawer(1)], script=script, concurrency=1)
    assert h.run(until_empty=False) == 1
    costs = [r[0] for r in h.ledger.db.execute("SELECT cost - reserved FROM calls")]
    assert len(costs) == 5 and all(abs(c) < 1e-12 for c in costs)


# ── no key, no text, no triples in logs or files ──────────────────────


def test_key_and_text_never_reach_logs_ledger_or_argv(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    docs = [
        drawer(1, doc=SENTINEL_TEXT + " Alice works on Palace."),
        drawer(2, doc=SENTINEL_TEXT + " garbage case"),
        drawer(3, doc=SENTINEL_TEXT + " 401 case"),
    ]
    script = [
        ok('[{"subject": "%s", "predicate": "uses", "object": "Bob"}]' % SENTINEL_TEXT),
        ok("nope"),
        ok("nope"),
        TimeoutError(SENTINEL_KEY),
        FakeResp(401, {"error": {"type": "auth", "message": SENTINEL_KEY}}),
    ]
    h = Harness(tmp_path, docs, script=script, concurrency=1)
    h.run(until_empty=False)
    assert h.http.calls[0]["headers"]["Authorization"] == "Bearer " + SENTINEL_KEY  # it is used...
    blob = caplog.text
    for root, _d, files in os.walk(h.cfg.state_dir):
        for f in files:
            blob += Path(root, f).read_bytes().decode("utf-8", "replace")
    assert SENTINEL_KEY not in blob  # ...and nowhere else
    assert SENTINEL_TEXT not in blob
    assert SENTINEL_KEY not in " ".join(sys.argv)
    assert "<secret>" == repr(h.client._key)


# ── write tag, rollback, check line ───────────────────────────────────


def test_extractor_property_is_omitted_by_default_and_set_when_given():
    plain = kw._add_triple_cypher(
        "A", "uses", "B", source="drawer:x", valid_from=None, confidence=0.7
    )
    assert "extractor" not in plain
    tagged = kw._add_triple_cypher(
        "A",
        "uses",
        "B",
        source="drawer:x",
        valid_from=None,
        confidence=0.7,
        extractor="m/vocab-1234abcd",
    )
    assert "extractor: 'm/vocab-1234abcd'" in tagged


def test_extractor_tag_tracks_the_prompt():
    t = G.vocab_prompt_template()
    assert "predicate MUST be exactly one of these names" in t and G.OLD_PREDICATE_RULE not in t
    assert G.extractor_tag("m", t) != G.extractor_tag("m", t + " ")


def test_rollback_query_is_count_only_unless_committed():
    dry = G.rollback_cypher("m/vocab-1234abcd", commit=False)
    assert "DELETE" not in dry and "r.extractor = 'm/vocab-1234abcd'" in dry
    assert "DELETE r" in G.rollback_cypher("m/vocab-1234abcd", commit=True)
    with pytest.raises(ValueError):
        G.rollback_cypher("x$mp_age_q$y", commit=False)


def test_check_line(tmp_path):
    h = Harness(tmp_path, [drawer(1), drawer(2)], script=[ok(), ok("x"), ok("x")])
    h.run()
    line, code = G.check_line(h.ledger.summary(h.clock.t), 7, h.cfg)
    assert line.startswith("kg-gateway: spend today $0.00/15 total $0.00/300")
    assert "pending 7" in line and "stop kill_switch" in line and "parse 33.3%" in line
    assert code == 1  # parse rate below 90 %
    h.ledger.set_meta("stop_reason", "http_401 class=auth")
    assert G.check_line(h.ledger.summary(h.clock.t), 0, h.cfg)[1] == 2


# ── canonical contract (docs/specs/kg-triple-extraction.md) ───────────


def test_refuses_to_start_without_canonical_mapping(tmp_path, monkeypatch):
    monkeypatch.setenv("PALACE_KG_CANONICAL_MAPPING", "0")
    h = Harness(tmp_path, [drawer(1)])
    assert h.run(until_empty=False) == 2
    assert h.http.calls == [] and not h.store.done and not h.store.claimed
    assert h.ledger.get_meta("stop_reason") == "PALACE_KG_CANONICAL_MAPPING must be on"


class PlanStore(FakeStore):
    """Records what the real write planner would hand to ``add_triple`` (no database)."""

    def __init__(self, drawers):
        super().__init__(drawers)
        self.planned = []
        self.outcomes = []

    def plan(self, t, drawer_id, valid_from, tag):
        outcome, kwargs = G.plan_write(t, drawer_id, valid_from, tag)
        self.outcomes.append(outcome)
        if kwargs is not None:
            self.planned.append(kwargs)
        return outcome, (drawer_id, t.subject, t.predicate, t.object, tag)


def test_writes_conform_to_the_spec_and_the_canonical_vocabulary(tmp_path):
    from mempalace.kg_canonical_vocab import CANONICAL_RELATIONS

    names = {c.name for c in CANONICAL_RELATIONS}
    many = [{"subject": f"S{i}", "predicate": "uses", "object": f"O{i}"} for i in range(12)]
    mixed = [
        {"subject": "Alice", "predicate": "works_on", "object": "Palace"},  # canonical as is
        {"subject": "Bob", "predicate": "Depends On", "object": "Gateway"},  # normalized, raw kept
        {
            "subject": "Carol",
            "predicate": "zzqx_blorf",
            "object": "Thing",
        },  # maps to other: dropped
        {"subject": "Dave", "predicate": "0x1f2e", "object": "Code"},  # mapper drops a code token
        {"subject": "Erin", "predicate": "uses", "object": "erin"},  # subject == object: invalid
        {"subject": "it", "predicate": "uses", "object": "Tool"},  # stopword: invalid
        {"subject": "Fay", "predicate": "", "object": "Tool"},  # empty predicate: invalid
        {"subject": "Gil", "predicate": "created_by", "object": "Hal", "valid_from": "2026-04-02"},
        {"subject": "Ivy", "predicate": "created_by", "object": "Jo", "valid_from": "2026-04"},
        {"subject": "Kim", "predicate": "created_by", "object": "Lu", "valid_from": "unknown"},
    ]
    meta = {"filed_at": "2026-12-16T15:00:00-08:00"}
    h = Harness(
        tmp_path,
        [("d1", ("many facts", meta, "work")), ("d2", ("mixed facts", meta, "work"))],
        script=[ok(json.dumps(many)), ok(json.dumps(mixed))],
        concurrency=1,
    )
    h.store = PlanStore(h.store.drawers)
    h.runner.store = h.store
    assert h.run() == 0
    by = {}
    for k in h.store.planned:
        by.setdefault(k["context"], []).append(k)
    assert len(by["drawer:d1"]) == 10  # the spec's cap
    assert h.store.done["d1"] == (10, None)
    d2 = by["drawer:d2"]
    assert [(k["subject"], k["predicate"], k["raw_relation_type"]) for k in d2] == [
        ("Alice", "works_on", None),
        ("Bob", "depends_on", None),
        ("Gil", "created_by", None),
        ("Ivy", "created_by", None),
        ("Kim", "created_by", None),
    ]
    assert h.store.done["d2"] == (5, None)
    assert h.runner.stats.dropped_noncanonical == 1 and h.runner.stats.dropped == 1
    assert h.ledger.summary(h.clock.t)["dropped_noncanonical"] == 1
    tag = G.extractor_tag("test-model", G.vocab_prompt_template())
    for k in h.store.planned:
        assert k["predicate"] in names
        assert k["confidence"] == 0.7
        assert k["source"] == k["context"] and k["context"].startswith("drawer:")
        assert k["extractor"] == tag
        cypher = kw._add_triple_cypher(
            k["subject"],
            k["predicate"],
            k["object_"],
            source=k["source"],
            valid_from=k["valid_from"],
            confidence=k["confidence"],
            raw_relation_type=k["raw_relation_type"],
            context=k["context"],
            extractor=k["extractor"],
        )
        assert "CREATE (s)-[r:RELATION" in cypher and f"relation_type: '{k['predicate']}'" in cypher
    vf = {k["subject"]: k["valid_from"] for k in d2}
    authored = "2026-12-16T23:00:00Z"  # the drawer's filed_at, normalised to UTC seconds
    assert vf["Gil"] == "2026-04-02"  # a valid model date wins
    assert vf["Ivy"] == authored and vf["Kim"] == authored  # partial or junk: the drawer's time
    assert by["drawer:d1"][0]["valid_from"] == authored  # no model date: the drawer's time


def test_clean_temporal_follows_the_graph_contract():
    assert G.clean_temporal("2026-04-02") == "2026-04-02"
    assert G.clean_temporal("2026-04-02T10:00:00+00:00") == "2026-04-02T10:00:00Z"
    for bad in ("2026-04", "2026", "unknown", "", None, 5, "2026-02-30"):
        assert G.clean_temporal(bad) is None
    assert G.clean_temporal("2026-12-16T15:00:00.5-08:00", lenient=True) == "2026-12-16T23:00:00Z"
    # 1- and 9-digit fractions: Python 3.10's fromisoformat takes only 3 or 6 digits
    assert (
        G.clean_temporal("2026-12-16T15:00:00.123456789-08:00", lenient=True)
        == "2026-12-16T23:00:00Z"
    )
    assert G.clean_temporal("2026-12-16T15:00:00", lenient=True) == "2026-12-16"
    assert G.clean_temporal("last week", lenient=True) is None


def test_a_mapped_predicate_keeps_its_raw_form():
    outcome, kwargs = G.plan_write(
        G.Triple(subject="A", predicate="is_part_of", object="B"), "x", None, "tag"
    )
    assert outcome == "write"
    assert kwargs["predicate"] == "part_of" and kwargs["raw_relation_type"] == "is_part_of"


# ── re-queued drawers with unchanged text (spec open question 4) ──────


def test_unchanged_requeued_drawer_is_skipped_without_a_call(tmp_path):
    h = Harness(tmp_path, [drawer(1)])
    assert h.run() == 0 and len(h.http.calls) == 1 and h.store.done["d0001"] == (1, None)
    # the write-through re-queues it on a re-mine with the same text
    h.cfg.stop_file.unlink()
    h.store.done.clear()
    assert h.run() == 0
    assert len(h.http.calls) == 1  # no second call, no spend
    assert h.store.done["d0001"] == (1, "gw:skipped_unchanged")
    assert h.ledger.summary(h.clock.t)["drawers"]["skipped_unchanged"] == 1


def test_changed_text_is_extracted_again(tmp_path):
    h = Harness(tmp_path, [drawer(1)])
    assert h.run() == 0
    h.cfg.stop_file.unlink()
    h.store.done.clear()
    doc, meta, wing = h.store.drawers["d0001"]
    h.store.drawers["d0001"] = (doc + " And Bob uses Gateway.", meta, wing)
    assert h.run() == 0
    assert len(h.http.calls) == 2 and h.store.done["d0001"] == (1, None)


def test_a_parse_failure_is_remembered_so_the_same_text_is_not_paid_for_twice(tmp_path):
    h = Harness(tmp_path, [drawer(1)], script=[ok("x"), ok("x")])
    assert h.run() == 0 and len(h.http.calls) == 2
    h.cfg.stop_file.unlink()
    h.store.done.clear()
    assert h.run() == 0 and len(h.http.calls) == 2
    assert h.store.done["d0001"] == (0, "gw:skipped_unchanged")


# ── review hardening ──────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["PRICE_IN_PER_MTOK", "DAY_CAP_USD", "TOTAL_CAP_USD"])
@pytest.mark.parametrize("value", ["inf", "nan", "-1", "0"])
def test_money_settings_must_be_finite_and_positive(tmp_path, name, value):
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_" + name] = value
    with pytest.raises(G.ConfigError):
        G.Config.from_env(env)


def test_a_skip_wings_file_with_no_wings_fails_closed(tmp_path):
    f = tmp_path / "skip.txt"
    f.write_text("# only a comment\n\n")
    env = full_env(tmp_path)
    del env["MEMPALACE_KG_GW_SKIP_WINGS"]
    env["MEMPALACE_KG_GW_SKIP_WINGS_FILE"] = str(f)
    with pytest.raises(G.ConfigError, match="no wings"):
        G.Config.from_env(env)


@pytest.mark.parametrize(
    "endpoint, allow, ok_",
    [
        ("https://gw.invalid:4000", "0", True),
        ("http://127.0.0.1:4000", "0", True),
        ("http://localhost:4000", "0", True),
        ("http://10.0.0.5:4000", "0", False),
        ("http://gw.invalid:4000", "0", False),
        ("http://gw.invalid:4000", "1", True),
        ("ftp://gw.invalid", "1", False),
        ("gw.invalid:4000", "1", False),
    ],
)
def test_the_key_goes_only_over_https_or_loopback(tmp_path, endpoint, allow, ok_):
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_ENDPOINT"] = endpoint
    env["MEMPALACE_KG_GW_ALLOW_PLAINTEXT"] = allow
    if ok_:
        G.Config.from_env(env)
    else:
        with pytest.raises(G.ConfigError):
            G.Config.from_env(env)


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": [{"message": "invalid"}]},
        {"choices": [{"message": {"content": ["not", "text"]}}]},
        {"choices": ["x"]},
        {"choices": None},
        ["not a dict"],
    ],
)
def test_a_malformed_reply_takes_the_parse_retry_not_a_crash(tmp_path, payload):
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, payload), FakeResp(200, payload)])
    assert h.run() == 0
    assert len(h.http.calls) == 2 and h.store.done["d0001"] == (0, "gw:parse_failed")
    assert h.store.writes == []


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": None, "completion_tokens": None},
        {"prompt_tokens": -500, "completion_tokens": 10},
        {"prompt_tokens": "500", "completion_tokens": 10},
        {"prompt_tokens": 1.5, "completion_tokens": 10},
        {"prompt_tokens": True, "completion_tokens": 10},
        {"completion_tokens": 10},
    ],
)
def test_invalid_usage_keeps_the_reservation(tmp_path, usage):
    p = {"choices": [{"message": {"content": GOOD}}], "usage": usage}
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, p)])
    assert h.run() == 0
    reserved, cost = h.ledger.db.execute("SELECT reserved, cost FROM calls").fetchone()
    assert cost == reserved > 0


@pytest.mark.parametrize(
    "usage",
    [
        # a total the two counts do not add up to: some billed tokens are not in them
        {"prompt_tokens": 500, "completion_tokens": 10, "total_tokens": 900},
        # reasoning tokens larger than the completion count that should include them
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "completion_tokens_details": {"reasoning_tokens": 300},
        },
        # prompt details larger than the prompt count (cache tokens left out of it)
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 800},
        },
        # a total or a detail that is not a count at all
        {"prompt_tokens": 500, "completion_tokens": 10, "total_tokens": "510"},
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "completion_tokens_details": {"reasoning_tokens": -1},
        },
    ],
)
def test_incomplete_usage_keeps_the_reservation(tmp_path, usage):
    """xreview r1 #1: valid counts that leave billed tokens out must not release the hold."""
    p = {"choices": [{"message": {"content": GOOD}}], "usage": usage}
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, p)])
    assert h.run() == 0
    reserved, cost = h.ledger.db.execute("SELECT reserved, cost FROM calls").fetchone()
    assert cost == reserved > 0


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 500, "completion_tokens": 10, "total_tokens": 510},
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "total_tokens": 510,
            "completion_tokens_details": {"reasoning_tokens": 0},
            "prompt_tokens_details": {"cached_tokens": 0},
        },
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "completion_tokens_details": {"reasoning_tokens": 10},
            "prompt_tokens_details": {"cached_tokens": 500},
        },
        {"prompt_tokens": 500, "completion_tokens": 10, "completion_tokens_details": None},
    ],
)
def test_consistent_usage_settles_on_the_counts(tmp_path, usage):
    p = {"choices": [{"message": {"content": GOOD}}], "usage": usage}
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, p)])
    assert h.run() == 0
    reserved, cost = h.ledger.db.execute("SELECT reserved, cost FROM calls").fetchone()
    assert cost == pytest.approx(
        (500 * h.cfg.price_in_per_mtok + 10 * h.cfg.price_out_per_mtok) / 1e6
    )
    assert cost < reserved


def test_zero_usage_is_valid(tmp_path):
    h = Harness(tmp_path, [drawer(1)], script=[ok(pin=0, pout=0)])
    assert h.run() == 0
    assert h.ledger.db.execute("SELECT cost FROM calls").fetchone()[0] == 0


def test_remote_error_text_never_reaches_the_ledger_or_logs(tmp_path, caplog):
    junk = "SECRET-REMOTE-TEXT drawer says hello"
    h = Harness(
        tmp_path, [drawer(1)], script=[FakeResp(401, {"error": {"type": junk, "code": junk}})]
    )
    with caplog.at_level(logging.DEBUG):
        assert h.run(until_empty=False) == 3
    assert h.ledger.get_meta("stop_reason") == "http_401"
    dump = "\n".join(h.ledger.db.iterdump())
    assert "SECRET-REMOTE-TEXT" not in dump and "SECRET-REMOTE-TEXT" not in caplog.text


def test_a_budget_code_is_still_fatal(tmp_path):
    h = Harness(
        tmp_path, [drawer(1)], script=[FakeResp(400, {"error": {"code": "BudgetExceeded"}})]
    )
    assert h.run(until_empty=False) == 3
    assert h.ledger.get_meta("stop_reason") == "http_400 budget"


def test_a_claim_lost_during_the_call_writes_nothing(tmp_path):
    h = Harness(tmp_path, [drawer(1)])
    h.store.lost_before_write.add("d0001")
    assert h.run() == 0
    # the stale claim wrote nothing; the re-queued row was claimed again and extracted once
    assert len(h.http.calls) == 2 and len(h.store.writes) == 1
    assert h.store.done["d0001"] == (1, None)
    drawers = h.ledger.summary(h.clock.t)["drawers"]
    assert drawers["claim_lost"] == 1 and drawers["ok"] == 1


def test_a_claim_lost_before_the_mark_is_not_remembered(tmp_path):
    h = Harness(tmp_path, [drawer(1)])
    h.store = FlakyStore(h.store.drawers)
    h.runner.store = h.store
    h.store.lost_before_mark.add("d0001")
    assert h.run() == 0
    # CodeRabbit 4953576008: the completion is conditional on the claim and shares the writes'
    # transaction, so a claim lost before it rolls the attempt's edge back with it; nothing was
    # remembered, so the re-queued row was extracted again and its edge is the one that stands
    assert len(h.http.calls) == 2 and len(h.store.writes) == 1
    drawers = h.ledger.summary(h.clock.t)["drawers"]
    assert drawers["claim_lost"] == 1 and drawers["ok"] == 1
    assert h.store.done["d0001"] == (1, None)


def test_seen_records_are_scoped_to_the_tag_and_cleared_by_a_rollback(tmp_path):
    h = Harness(tmp_path, [drawer(1), drawer(2)], script=[ok(), ok("[]")], concurrency=1)
    assert h.run() == 0
    tag = h.runner.tag
    ids = {d: hashlib.sha256(d.encode()).hexdigest() for d in ("d0001", "d0002")}
    texts = {d: hashlib.sha256(h.store.drawers[d][0].encode()).hexdigest() for d in ids}
    assert h.ledger.seen_unchanged(ids["d0001"], texts["d0001"], tag) == (1, "after 1 writes")
    assert h.ledger.seen_unchanged(ids["d0001"], texts["d0001"], "other-model/vocab-x") is None
    # a committed rollback forgets every record under the tag, zero-triple ones too
    assert h.ledger.forget_written(tag) == 2
    assert h.ledger.seen_unchanged(ids["d0001"], texts["d0001"], tag) is None
    assert h.ledger.seen_unchanged(ids["d0002"], texts["d0002"], tag) is None


def test_a_restart_clears_the_last_stop_reason(tmp_path):
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(401, {})])
    assert h.run(until_empty=False) == 3
    assert h.ledger.get_meta("stop_reason") == "http_401"
    seen = []
    orig = h.store.claim

    async def claim(limit):
        seen.append(h.ledger.get_meta("stop_reason"))
        return await orig(limit)

    h.store.claim = claim
    h.http.default = lambda: ok()
    assert h.run() == 0
    assert seen[0] == "running" and h.ledger.get_meta("last_stop_reason") == "http_401"
    line, code = G.check_line(dict(h.ledger.summary(h.clock.t), stop_reason="running"), 0, h.cfg)
    assert code == 0


def test_one_writer_per_ledger(tmp_path):
    a = G.LedgerLock(tmp_path / "state").acquire()
    try:
        with pytest.raises(G.LedgerBusy):
            G.LedgerLock(tmp_path / "state").acquire()
        assert G.LedgerLock(tmp_path / "state").held_elsewhere()
    finally:
        a.release()
    assert not G.LedgerLock(tmp_path / "state").held_elsewhere()


def _cli_env(tmp_path, monkeypatch):
    for k, v in full_env(tmp_path).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("MEMPALACE_POSTGRES_DSN", "postgresql://u@127.0.0.1:1/none")
    return G.state_paths()[0]


def test_cli_refuses_a_second_runner_and_a_rollback_commit_while_one_holds_the_ledger(
    tmp_path, monkeypatch, capsys
):
    sd = _cli_env(tmp_path, monkeypatch)
    called = []
    monkeypatch.setattr(G, "rollback", lambda *a: called.append(a) or {"edges": 0})
    lock = G.LedgerLock(sd).acquire()
    try:
        assert G.cli_main(["--rollback-edges", "--commit"]) == G.EXIT_CONFIG
        assert called == []
        key = tmp_path / "key"
        key.write_text("k")
        key.chmod(0o600)
        assert G.cli_main([]) == G.EXIT_CONFIG
        assert "holds this ledger" in capsys.readouterr().err
    finally:
        lock.release()
    assert G.cli_main(["--rollback-edges", "--commit"]) == 0 and len(called) == 1


def test_check_reports_a_runner_that_died_mid_run(tmp_path, monkeypatch, capsys):
    sd = _cli_env(tmp_path, monkeypatch)
    led = G.Ledger(sd / "ledger.sqlite3", "UTC")
    led.set_meta("stop_reason", "running")
    assert G.cli_main(["--check"]) == 2
    assert "stop died" in capsys.readouterr().out
    lock = G.LedgerLock(sd).acquire()
    try:
        assert G.cli_main(["--check"]) == 0  # a live runner holds it
    finally:
        lock.release()


@pytest.mark.parametrize(
    "env, where",
    [
        ({}, "xdg/mempalace/kg-gateway/STOP"),
        ({"MEMPALACE_KG_GW_STATE_DIR": "{t}/sd"}, "sd/STOP"),
        ({"MEMPALACE_KG_GW_STATE_DIR": "{t}/sd", "MEMPALACE_KG_GW_STOP_FILE": "{t}/kill"}, "kill"),
    ],
)
def test_may_start_checks_the_same_stop_file_as_the_runner(tmp_path, monkeypatch, env, where):
    monkeypatch.delenv("MEMPALACE_KG_GW_STATE_DIR", raising=False)
    monkeypatch.delenv("MEMPALACE_KG_GW_STOP_FILE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    for k, v in env.items():
        monkeypatch.setenv(k, v.format(t=tmp_path))
    assert G.cli_main(["--may-start"]) == 0
    stop = tmp_path / where
    assert G.state_paths()[1] == stop
    full = full_env(tmp_path)
    full.update({k: v.format(t=tmp_path) for k, v in env.items()})
    assert G.Config.from_env(full).stop_file == stop
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.touch()
    assert G.cli_main(["--may-start"]) == 1


def test_a_parse_failure_on_a_lost_claim_is_not_remembered(tmp_path):
    # re-queued during the call, and both replies are garbage: the failure must not be remembered,
    # or the re-queued row would be skipped as unchanged without a call
    h = Harness(tmp_path, [drawer(1)], script=[ok("x"), ok("x"), ok("y"), ok("y")])
    h.store.lost_before_mark.add("d0001")
    assert h.run() == 0
    assert len(h.http.calls) == 4  # the re-queued row was called again, not skipped
    assert h.store.done["d0001"] == (0, "gw:parse_failed")
    drawers = h.ledger.summary(h.clock.t)["drawers"]
    assert drawers["claim_lost"] == 1 and drawers["parse_failed"] == 1


# ── review round 3 ────────────────────────────────────────────────────


def test_a_single_object_reply_keeps_its_valid_from():
    parsed, triples = G.parse_reply(
        '{"subject": "Alice", "predicate": "uses", "object": "Tool", "valid_from": "2026-04-02"}'
    )
    assert parsed and len(triples) == 1 and triples[0].valid_from == "2026-04-02"


@pytest.mark.parametrize("form", ["symlink", "dotdot"])
def test_a_symlinked_or_dotted_private_prefix_still_matches_resolved_paths(tmp_path, form):
    real = tmp_path / "real" / "private"
    real.mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    prefix = {
        "symlink": str(tmp_path / "link" / "private"),
        "dotdot": str(tmp_path / "real" / "x" / ".." / "private"),
    }[form]
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_PRIVATE_PATH_PREFIXES"] = prefix
    cfg = G.Config.from_env(env)
    stored = str(real / "notes.md")  # the miner stores resolved paths
    assert G.exclusion("t", {"source_file": stored}, "work", cfg) == "private_path"
    assert (
        G.exclusion("t", {"source_file": str(tmp_path / "real" / "public.md")}, "work", cfg) is None
    )


def _check_writer_logs(caplog, error_cls):
    """Safe mode logs a fingerprint and the class; the default logs main's exact lines."""
    name = error_cls.__name__

    class Conn:
        def cursor(self):
            raise error_cls("SECRET-SQL-TEXT Alice uses Tool")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Pool:
        def conn(self):
            return Conn()

    async def go(safe):
        with pytest.raises(error_cls):
            await kw._execute_with_retry(
                Pool(),
                "SELECT 1",
                drawer_hint="drawer:d-secret-id",
                log_safe=safe,
                max_attempts=2,
                backoffs_s=(0,),
            )

    with caplog.at_level(logging.WARNING, logger=kw.logger.name):
        asyncio.run(go(True))
    assert "SECRET-SQL-TEXT" not in caplog.text and "d-secret-id" not in caplog.text
    fp = "fp:" + hashlib.sha256(b"d-secret-id").hexdigest()[:12]
    assert [r.getMessage() for r in caplog.records if r.name == kw.logger.name] == [
        f"add_triple transient failure (attempt 1/2) drawer={fp}, retrying in 0.0s: {name}",
        f"add_triple transient failure (final attempt 2/2) drawer={fp}: {name}",
    ]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=kw.logger.name):
        asyncio.run(go(False))
    # the default (the local worker's) lines are exactly main's format, raw hint and message included
    assert [r.getMessage() for r in caplog.records if r.name == kw.logger.name] == [
        "add_triple transient failure (attempt 1/2) drawer=drawer:d-secret-id, retrying in 0.0s: "
        "SECRET-SQL-TEXT Alice uses Tool",
        "add_triple transient failure (final attempt 2/2) drawer=drawer:d-secret-id: "
        "SECRET-SQL-TEXT Alice uses Tool",
    ]


@pytest.mark.parametrize("name", ["OperationalError", "InterfaceError"])
def test_the_shared_writer_logs_only_a_fingerprint_and_a_class_in_safe_mode(
    caplog, monkeypatch, name
):
    # no driver needed: stand-in error classes through the writer's own loader hook
    class _Driver:
        OperationalError = type("OperationalError", (Exception,), {})
        InterfaceError = type("InterfaceError", (Exception,), {})

    monkeypatch.setattr(kw, "_load_psycopg2", lambda: _Driver)
    _check_writer_logs(caplog, getattr(_Driver, name))


@pytest.mark.parametrize("name", ["OperationalError", "InterfaceError"])
def test_the_shared_writer_safe_mode_with_the_real_driver(caplog, name):
    # the same check with the classes the writer really catches, wherever the driver is installed,
    # so the stand-ins above cannot drift from them
    psycopg = pytest.importorskip("psycopg")
    _check_writer_logs(caplog, getattr(psycopg, name))


def test_the_runner_writes_through_the_log_safe_writer(tmp_path):
    store = G.PgStore("postgresql://u@127.0.0.1:1/none", make_cfg(tmp_path), "gw:t", pool=object())
    assert store.kg.log_safe is True


# ── xreview r2 on #722 ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "usage",
    [
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "total_tokens": 510,
            "completion_tokens_details": {"reasoning_tokens": None},
        },
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "total_tokens": 510,
            "prompt_tokens_details": {"cached_tokens": None},
        },
    ],
)
def test_a_null_token_detail_keeps_the_reservation(tmp_path, usage):
    """r2 #1: a detail present but null is not a count, so the hold stays."""
    p = {"choices": [{"message": {"content": GOOD}}], "usage": usage}
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, p)])
    assert h.run() == 0
    reserved, cost = h.ledger.db.execute("SELECT reserved, cost FROM calls").fetchone()
    assert cost == reserved > 0


@pytest.mark.parametrize(
    "usage",
    [
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "total_tokens": 510,
            "cache_creation_input_tokens": 400,
        },
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "total_tokens": 510,
            "prompt_tokens_details": {"cached_tokens": 0, "cache_creation_tokens": 400},
        },
        {
            "prompt_tokens": 500,
            "completion_tokens": 10,
            "total_tokens": 510,
            "cache_creation_input_tokens": "400",
        },
    ],
)
def test_usage_with_cache_writes_keeps_the_reservation(tmp_path, usage):
    """r2 #2: cache writes are billed above the input price, so the two counts at that price undercount."""
    p = {"choices": [{"message": {"content": GOOD}}], "usage": usage}
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, p)])
    assert h.run() == 0
    reserved, cost = h.ledger.db.execute("SELECT reserved, cost FROM calls").fetchone()
    assert cost == reserved > 0


def test_zero_cache_writes_settle_on_the_counts(tmp_path):
    usage = {
        "prompt_tokens": 500,
        "completion_tokens": 10,
        "total_tokens": 510,
        "cache_creation_input_tokens": 0,
        "prompt_tokens_details": {"cache_creation_tokens": 0},
    }
    p = {"choices": [{"message": {"content": GOOD}}], "usage": usage}
    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(200, p)])
    assert h.run() == 0
    reserved, cost = h.ledger.db.execute("SELECT reserved, cost FROM calls").fetchone()
    assert 0 < cost < reserved


def _slow_recheck(h, drawer_id, on_recheck):
    """The second fetch of ``drawer_id`` (the recheck right before the send) runs ``on_recheck`` first."""
    real = h.store.fetch
    seen = {"n": 0}

    async def fetch(d):
        if d == drawer_id:
            seen["n"] += 1
            if seen["n"] == 2:
                await on_recheck()
        return await real(d)

    h.store.fetch = fetch


class SchedClock(G.Clock):
    """Virtual time in which sleeps overlap: each sleeper wakes at its own deadline, earliest first, once
    every runnable task has had its turn (FakeClock adds sleeps end to end, so two tasks never wait at once)."""

    def __init__(self, t: float = T0):
        self.t = t
        self._heap: list = []
        self._seq = 0
        self._driver = None
        super().__init__(now=lambda: self.t, sleep=self._sleep)

    async def _sleep(self, s: float) -> None:
        import heapq

        fut = asyncio.get_running_loop().create_future()
        self._seq += 1
        heapq.heappush(self._heap, (self.t + max(s, 0.0), self._seq, fut))
        if self._driver is None or self._driver.done():
            self._driver = asyncio.ensure_future(self._drive())
        await fut

    async def _drive(self) -> None:
        import heapq

        while True:
            for _ in range(200):  # let every runnable task reach its next sleep
                await asyncio.sleep(0)
            if not self._heap:
                return
            target, _, fut = heapq.heappop(self._heap)
            self.t = max(self.t, target)
            if not fut.done():
                fut.set_result(None)


def test_two_persistently_slow_rechecks_both_send(tmp_path):
    """r3 #1: confirmation counted the other call's unsent reservation as a start, so two calls whose every
    recheck takes 69 s at 1/min dropped each other in turn and neither was ever sent (a livelock until the
    deadline). Only confirmed sends count at confirmation."""
    clock = SchedClock()
    h = Harness(tmp_path, [drawer(1), drawer(2)], rate_per_min=1, concurrency=2, clock=clock)
    real = h.store.fetch
    seen = {}

    async def fetch(d):
        seen[d] = seen.get(d, 0) + 1
        if seen[d] >= 2:  # every recheck, not only the first
            await clock.sleep(69)
        return await real(d)

    h.store.fetch = fetch
    assert h.run() == 0
    starts = sorted(c["t"] for c in h.http.calls)
    assert len(starts) == 2, (starts, seen)
    assert starts[1] - starts[0] >= 60, starts
    assert max(seen.values()) <= 3, seen  # at most one lost confirmation each, no alternating drops


def test_two_sends_never_share_a_pacer_window_when_a_recheck_is_slow(tmp_path):
    """r2 #3: the pacer counted admissions, not sends; a recheck that outlasts the window let a later
    admission and this send land in one window."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], rate_per_min=1, concurrency=2)
    _slow_recheck(h, "d0001", lambda: h.clock.sleep(61))
    assert h.run() == 0
    starts = sorted(c["t"] for c in h.http.calls)
    assert len(starts) == 2
    assert starts[1] - starts[0] >= 60, starts


def test_a_stop_set_during_the_recheck_sends_nothing(tmp_path):
    """r2 #3: the kill switch is checked again after the recheck, right before the send."""
    h = Harness(tmp_path, [drawer(1)], concurrency=1)

    async def stop():
        h.cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
        h.cfg.stop_file.touch()

    _slow_recheck(h, "d0001", stop)
    assert h.run() == 0
    assert h.http.calls == []
    assert h.ledger.spent_total() == 0.0


def test_the_pacer_counts_a_slow_recheck_from_the_send(tmp_path):
    """r2 #3: one call at a time; a recheck of 30 s moves the send, and the next admission is counted from
    the send, not from the earlier admission."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], rate_per_min=1, concurrency=1)
    h.store.queue = ["d0001", "d0002"]
    _slow_recheck(h, "d0001", lambda: h.clock.sleep(30))
    assert h.run() == 0
    starts = sorted(c["t"] for c in h.http.calls)
    assert len(starts) == 2
    assert starts[1] - starts[0] >= 60, starts


def test_a_ledger_from_before_the_sent_flag_counts_its_rows_as_sends(tmp_path):
    """r3 #1 migration: a ledger written by the earlier runner has no ``sent`` column. Its rows were sent
    or settled, so they count at confirmation, and a new reservation is not counted until it is sent."""
    import sqlite3

    path = tmp_path / "ledger.sqlite3"
    old = sqlite3.connect(str(path))
    old.executescript(
        "CREATE TABLE calls (id INTEGER PRIMARY KEY, started_at REAL NOT NULL, day TEXT NOT NULL,"
        " reserved REAL NOT NULL, cost REAL, outcome TEXT, prompt_tokens INTEGER,"
        " completion_tokens INTEGER, drawer_fp TEXT);"
    )
    old.execute(
        "INSERT INTO calls (started_at, day, reserved) VALUES (?, '2026-12-24', 0.01)", (T0,)
    )
    old.commit()
    old.close()
    led = G.Ledger(path, "UTC")
    assert led.starts_since(T0 - 1, sent_only=True) == [T0]
    cid = led.reserve(T0 + 1, 0.01, "fp")
    assert led.starts_since(T0 - 1, sent_only=True) == [T0]
    assert sorted(led.starts_since(T0 - 1)) == [T0, T0 + 1]
    led.mark_sent(cid, T0 + 2)
    assert sorted(led.starts_since(T0 - 1, sent_only=True)) == [T0, T0 + 2]


def test_a_record_from_before_the_edges_mark_is_extracted_again(tmp_path):
    """A ledger written by the earlier runner cannot say which edges a text left behind, so nothing shows that
    they are still there: the text is sent once more, and its new record is trusted."""
    import sqlite3

    h = Harness(tmp_path, [drawer(1)])
    text_sha = hashlib.sha256(h.store.drawers["d0001"][0].encode()).hexdigest()
    path = tmp_path / "old" / "ledger.sqlite3"
    path.parent.mkdir()
    old = sqlite3.connect(str(path))
    old.executescript(
        "CREATE TABLE seen (id_sha TEXT PRIMARY KEY, text_sha TEXT NOT NULL, triples INTEGER NOT NULL,"
        " at REAL NOT NULL, tag TEXT NOT NULL DEFAULT '');"
    )
    id_sha = hashlib.sha256(b"d0001").hexdigest()
    old.execute("INSERT INTO seen VALUES (?, ?, 1, ?, ?)", (id_sha, text_sha, T0, h.runner.tag))
    old.commit()
    old.close()
    h.ledger = h.runner.ledger = h.runner.gate.ledger = G.Ledger(path, h.cfg.day_tz)
    assert h.ledger.seen_unchanged(id_sha, text_sha, h.runner.tag) is None
    assert h.run() == 0 and len(h.http.calls) == 1 and h.store.done["d0001"] == (1, None)
    _requeue(h)
    assert h.run() == 0 and len(h.http.calls) == 1
    assert h.store.done["d0001"] == (1, G.ERROR_PREFIX + "skipped_unchanged")


def test_a_send_confirmed_after_midnight_is_counted_against_the_new_day(tmp_path):
    """r4 #1: a call admitted at 23:59:59 against yesterday's day cap and confirmed after midnight went out
    with its reservation booked on yesterday, so today's cap never saw it. Confirmation on another day
    removes the unsent call so it is admitted again, against today's cap."""
    cfg = make_cfg(tmp_path, day_cap_usd=0.05)
    led = G.Ledger(cfg.state_dir / "ledger.sqlite3", cfg.day_tz)
    midnight = led.next_day_start(T0).timestamp()
    clock = FakeClock(midnight - 1)
    gate = G.Gate(cfg, led, clock)
    call_id, _, wait = gate.try_admit("prompt", "fp")
    assert call_id is not None and wait == 0.0
    today = led.day_of(midnight)
    full = led.reserve(midnight, 0.05, "other")  # today's cap is already spent
    led.mark_sent(full, midnight)
    led.settle(full, 0.05, "ok")
    clock.t = midnight + 1
    assert gate.confirm_start(call_id) is False
    assert led.db.execute("SELECT COUNT(*) FROM calls WHERE id = ?", (call_id,)).fetchone()[0] == 0
    with pytest.raises(G.DayCapped):
        gate.try_admit("prompt", "fp")
    assert led.spent_day(today) <= 0.05 + 1e-12


def test_a_send_confirmed_the_same_day_is_sent(tmp_path):
    cfg = make_cfg(tmp_path)
    led = G.Ledger(cfg.state_dir / "ledger.sqlite3", cfg.day_tz)
    clock = FakeClock()
    gate = G.Gate(cfg, led, clock)
    call_id, _, _ = gate.try_admit("prompt", "fp")
    clock.t += 5
    assert gate.confirm_start(call_id) is True
    assert led.starts_since(T0, sent_only=True) == [T0 + 5]


def test_a_second_first_open_that_loses_the_migration_race_opens(tmp_path, monkeypatch):
    """r4: two first opens of an old ledger can both see no ``sent`` column; the second ALTER then fails
    with a duplicate column, and the open goes on with the column the first one added."""
    import sqlite3

    path = tmp_path / "ledger.sqlite3"
    G.Ledger(path, "UTC")  # the winner: the column is there now
    real_connect = sqlite3.connect

    class Stale:
        def __init__(self, conn):
            self._c = conn

        def execute(self, q, *a):
            if q.startswith("PRAGMA table_info(calls)"):
                return [r for r in self._c.execute(q, *a) if r[1] != "sent"]
            return self._c.execute(q, *a)

        def __getattr__(self, name):
            return getattr(self._c, name)

    monkeypatch.setattr(G.sqlite3, "connect", lambda *a, **k: Stale(real_connect(*a, **k)))
    led = G.Ledger(path, "UTC")
    monkeypatch.setattr(G.sqlite3, "connect", real_connect)
    cid = led.reserve(T0, 0.01, "fp")
    led.mark_sent(cid, T0)
    assert led.starts_since(T0 - 1, sent_only=True) == [T0]


# ── CodeRabbit reviews 6474942941 / 6499874668 (unanswered findings) ──


@pytest.mark.parametrize("name", ["RATE_PER_MIN", "CONCURRENCY"])
@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "1e400"])
def test_a_non_finite_rate_or_concurrency_is_a_config_error(tmp_path, name, value):
    """CodeRabbit 5029100065: int(float('inf')) raises OverflowError and int(nan) ValueError, outside num()."""
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_" + name] = value
    with pytest.raises(G.ConfigError):
        G.Config.from_env(env)


def test_a_private_prefix_through_a_symlink_then_dotdot_resolves_the_link_first(tmp_path):
    """CodeRabbit 5029100075: normpath dropped "link/.." before realpath saw the link, so the prefix named a
    directory the link does not lead to and the real private tree was sent."""
    target = tmp_path / "target" / "sub"
    target.mkdir(parents=True)
    (tmp_path / "target" / "private").mkdir()
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf" / "link").symlink_to(target)
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_PRIVATE_PATH_PREFIXES"] = str(
        tmp_path / "conf" / "link" / ".." / "private"
    )
    cfg = G.Config.from_env(env)
    stored = str(tmp_path / "target" / "private" / "notes.md")  # where the link's ".." really leads
    assert G.exclusion("t", {"source_file": stored}, "work", cfg) == "private_path"


def test_a_source_path_through_a_symlink_then_dotdot_resolves_the_link_first(tmp_path):
    target = tmp_path / "target" / "sub"
    target.mkdir(parents=True)
    (tmp_path / "target" / "private").mkdir()
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf" / "link").symlink_to(target)
    env = full_env(tmp_path)
    env["MEMPALACE_KG_GW_PRIVATE_PATH_PREFIXES"] = str(tmp_path / "target" / "private")
    cfg = G.Config.from_env(env)
    src = str(tmp_path / "conf" / "link" / ".." / "private" / "notes.md")
    assert G.exclusion("t", {"source_file": src}, "work", cfg) == "private_path"


# ── xreview r6 on #722: a failed triple write is retried, never marked done ──

TWO = (
    '[{"subject": "Alice", "predicate": "works_on", "object": "Palace"},'
    ' {"subject": "Bob", "predicate": "works_on", "object": "Gateway"}]'
)


class FlakyStore(FakeStore):
    """Writes that fail on demand, and the hold the runner answers them with. A held row keeps its
    claim until the lease runs out; ``lease_out`` lets the lease run out that many times (the next
    claim retries the row), after which the row stays held."""

    def __init__(self, drawers, fail=None, refuse=(), lease_out=5):
        super().__init__(drawers)
        self.fail = dict(fail or {})  # subject -> failures left (-1: always)
        self.refuse = set(refuse)  # subjects the validator refuses (ValueError, before any write)
        self.lease_out = lease_out
        self.held: List[tuple] = []
        self.writes_at_hold: List[int] = []  # the graph's edge count each time a row was held
        self.errors: dict = {}  # drawer_id -> the queue row's error (a re-queue clears it)

    def plan(self, t, drawer_id, valid_from, tag):
        if t.subject in self.refuse:
            raise ValueError("refused value")
        return super().plan(t, drawer_id, valid_from, tag)

    async def stage(self, item):
        left = self.fail.get(item[1], 0)
        if left:
            if left > 0:
                self.fail[item[1]] = left - 1
            raise ConnectionError("the database went away")
        return item

    async def claim(self, limit):
        rows = await super().claim(limit)
        for r in rows:
            r.error = self.errors.get(r.drawer_id)  # the queue row's error column, as claimed
        return rows

    async def hold_for_retry(self, drawer_id, error):
        self.errors[drawer_id] = error
        self.held.append((drawer_id, error))
        self.writes_at_hold.append(len(self.writes))
        if self.lease_out > 0:
            self.lease_out -= 1
            self.claimed.discard(drawer_id)
        return True


def flaky(tmp_path, **kw_store):
    h = Harness(tmp_path, [drawer(1)], default=lambda: ok(TWO))
    h.store = FlakyStore(h.store.drawers, **kw_store)
    h.runner.store = h.store
    return h


def _seen(h, drawer_id="d0001"):
    id_sha = hashlib.sha256(drawer_id.encode()).hexdigest()
    return h.ledger.db.execute("SELECT triples FROM seen WHERE id_sha = ?", (id_sha,)).fetchone()


def test_a_failed_write_rolls_the_attempt_back_holds_the_row_and_the_retry_completes(tmp_path):
    """r6: one failed write marked the row done, so the failed triple was never retried. Now the
    failed write rolls back the whole attempt (Alice's edge with it: nothing stands), the row is
    held (not done), and the retry writes both once."""
    h = flaky(tmp_path, fail={"Bob": 1})
    assert h.run() == 0
    assert h.store.held == [("d0001", G.ERROR_PREFIX + "write_retry:1")]
    assert h.store.writes_at_hold == [0]
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]  # net: each edge once
    assert h.store.done["d0001"] == (2, None)
    assert len(h.http.calls) == 2
    assert _seen(h) == (2,)


def test_a_write_that_keeps_failing_ends_as_write_failed_and_is_not_remembered(tmp_path):
    h = flaky(tmp_path, fail={"Bob": -1}, lease_out=10)
    assert h.run() == 0
    assert len(h.http.calls) == G.MAX_WRITE_ATTEMPTS
    assert len(h.store.held) == G.MAX_WRITE_ATTEMPTS - 1
    assert h.store.done["d0001"] == (0, G.ERROR_PREFIX + "write_failed")
    assert h.store.writes == [] and h.store.writes_at_hold == [0] * (G.MAX_WRITE_ATTEMPTS - 1)
    assert _seen(h) is None  # a re-queue extracts again
    assert h.runner.stats.drawers.get("write_failed") == 1


def test_a_value_the_validator_refuses_is_dropped_and_the_row_completes(tmp_path):
    """A ValueError comes from the literal check before anything is sent: retrying cannot help."""
    h = flaky(tmp_path, refuse={"Bob"})
    assert h.run() == 0
    assert h.store.held == []
    assert h.store.done["d0001"] == (1, None)
    assert h.ledger.get_meta("dropped_invalid") == "1"
    assert _seen(h) == (1,)


class _NoDriver:
    """CI's ".[dev]" install has no psycopg; the store's retry needs only its two error classes."""

    class OperationalError(Exception):
        pass

    class InterfaceError(Exception):
        pass


class _TxPool:
    """A pool whose connections record each statement, commit and rollback in ``events``.
    ``fail_at`` raises the given exception on that statement (counted over the pool's life);
    ``commit_raises`` raises from the first commit; ``row`` is what each fetchone returns, unless
    ``answer(sql)`` (the rollback fence's queries by default) gives a row for that statement."""

    def __init__(self, row=("d0001",), fail_at=None, commit_raises=None, answer=None):
        self.events: List[tuple] = []
        self.row = row
        self.answer = answer or _fence_ok
        self.last = None
        self.fail_at = dict(fail_at or {})  # statement number (from 1) -> exception
        self.commit_raises = commit_raises
        self.n = 0
        pool = self

        class Cur:
            async def execute(self, sql, params=None):
                pool.n += 1
                if pool.n in pool.fail_at:
                    raise pool.fail_at.pop(pool.n)
                pool.events.append(("sql", sql, params))
                pool.last = sql
                pool.edges = "to_regclass" in sql and "RELATION" in params[0]

            async def fetchone(self):
                if pool.edges:
                    return (True,)  # the graph has edges: a drawer's old ones are deleted
                got = pool.answer(pool.last)
                return pool.row if got is _ROW else got

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        class Conn:
            def cursor(self):
                return Cur()

            async def commit(self):
                if pool.commit_raises is not None:
                    e, pool.commit_raises = pool.commit_raises, None
                    raise e
                pool.events.append(("commit",))

            async def rollback(self):
                pool.events.append(("rollback",))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        self._conn = Conn

    def conn(self):
        return self._conn()

    def kinds(self):
        def kind(sql, params):
            if "to_regclass" in sql and "RELATION" in params[0]:
                return "edges"
            if sql.startswith("DELETE FROM"):
                return "delete"
            if "string_agg" in sql:
                return "mark"
            if "advisory_xact_lock_shared" in sql:
                return "lock"
            if "to_regclass" in sql:
                return "regclass"
            if "rolled_back_at" in sql:
                return "stamp"
            return "update" if "UPDATE" in sql else "write"

        return [e[0] if e[0] != "sql" else kind(e[1], e[2]) for e in self.events]


_ROW = object()  # answer(): no special row, fetchone returns the pool's row


def _fence_ok(sql):
    """The fence's queries as a database where no rollback ever ran: the tag's lock is free (shared)
    and the stamps table is absent."""
    if sql and "advisory_xact_lock_shared" in sql:
        return (True,)
    if sql and "to_regclass" in sql:
        return (False,)
    return _ROW


def _fence_stamp(lock=True, stamp_matches=True):
    """A database whose stamps table exists, its row for the tag equal (or not) to the run's."""

    def answer(sql):
        if sql and "advisory_xact_lock_shared" in sql:
            return (lock,)
        if sql and "to_regclass" in sql:
            return (True,)
        if sql and "rolled_back_at" in sql:
            return None if stamp_matches is _ROW else (stamp_matches,)
        return _ROW

    return answer


_NO_FENCE = object()


def _pg(tmp_path, monkeypatch, pool, fence=None):
    from mempalace import kg_triple_worker as KW

    monkeypatch.setattr(KW, "_load_psycopg2", lambda: _NoDriver)
    monkeypatch.setattr(KW, "_ADD_TRIPLE_RETRY_BACKOFFS_S", (0.0,))
    store = G.PgStore("postgresql://u@127.0.0.1:1/none", make_cfg(tmp_path), "gw:w1", pool=pool)
    if fence is not _NO_FENCE:
        store.set_fence("test-model@abc", fence)
    return store


def test_pgstore_hold_keeps_the_claim(tmp_path, monkeypatch):
    pool = _TxPool()
    store = _pg(tmp_path, monkeypatch, pool)
    assert asyncio.run(store.hold_for_retry("d0001", G.ERROR_PREFIX + "write_retry:1")) is True
    _k, sql, params = pool.events[0]
    assert sql.lstrip().startswith("UPDATE mempalace_kg_extraction_queue SET error = %s")
    assert "completed_at = NOW()" not in sql and "started_at = NULL" not in sql
    assert "worker_id = %s AND completed_at IS NULL" in sql
    assert params == (G.ERROR_PREFIX + "write_retry:1", "d0001", "gw:w1")


def _two_writes(store):
    items = []
    for t in (G.Triple("Alice", "works_on", "Palace"), G.Triple("Bob", "works_on", "Gateway")):
        outcome, item = store.plan(t, "d0001", None, "test-model@abc")
        assert outcome == "write"
        items.append(item)
    return items


def test_pgstore_commits_every_write_and_the_claimed_completion_in_one_transaction(
    tmp_path, monkeypatch
):
    """CR 5053066552 / 5053459768 / 5053459762: the edges and the completion commit together, the
    completion only while the claim is this worker's."""
    pool = _TxPool()
    store = _pg(tmp_path, monkeypatch, pool)
    items = _two_writes(store)
    assert all("cypher(" in i and "CREATE (s)-[r:RELATION" in i for i in items)
    assert asyncio.run(store.commit_attempt("d0001", items, 2)) == "d0001"  # the pool's one answer
    assert pool.kinds() == [
        "lock",
        "regclass",
        "edges",
        "delete",
        "write",
        "write",
        "update",
        "edges",
        "mark",
        "commit",
    ]
    _k, sql, params = pool.events[6]
    assert "completed_at = NOW()" in sql and "RETURNING drawer_id" in sql
    assert "worker_id = %s AND completed_at IS NULL" in sql
    assert params == (2, None, "d0001", "gw:w1")
    # the edges of the drawer's earlier text go first, in the same transaction (Flow 1b5c1cec)
    assert pool.events[3][2] == ('"drawer:d0001"', '"drawer:d0001"')


def test_pgstore_a_lost_claim_rolls_the_writes_back(tmp_path, monkeypatch):
    pool = _TxPool(row=None)
    store = _pg(tmp_path, monkeypatch, pool)
    assert asyncio.run(store.commit_attempt("d0001", _two_writes(store), 2)) is None
    assert pool.kinds() == [
        "lock",
        "regclass",
        "edges",
        "delete",
        "write",
        "write",
        "update",
        "rollback",
    ]


def test_pgstore_a_failed_write_rolls_the_attempt_back_and_never_completes(tmp_path, monkeypatch):
    pool = _TxPool(fail_at={6: RuntimeError("syntax")})
    store = _pg(tmp_path, monkeypatch, pool)
    with pytest.raises(G.WriteFailed):
        asyncio.run(store.commit_attempt("d0001", _two_writes(store), 2))
    assert pool.kinds() == ["lock", "regclass", "edges", "delete", "write", "rollback"]


def test_pgstore_a_transient_failure_retries_the_whole_transaction(tmp_path, monkeypatch):
    pool = _TxPool(fail_at={6: _NoDriver.OperationalError("server closed the connection")})
    store = _pg(tmp_path, monkeypatch, pool)
    assert asyncio.run(store.commit_attempt("d0001", _two_writes(store), 2)) == "d0001"
    assert pool.kinds() == [
        "lock",
        "regclass",
        "edges",
        "delete",
        "write",
        "rollback",
        "lock",
        "regclass",
        "edges",
        "delete",
        "write",
        "write",
        "update",
        "edges",
        "mark",
        "commit",
    ]


def test_pgstore_a_failed_commit_is_an_unknown_outcome_not_a_write_failure(tmp_path, monkeypatch):
    """The commit may have landed: the runner must read the row, never retry as if nothing did."""
    pool = _TxPool(commit_raises=_NoDriver.OperationalError("connection lost during COMMIT"))
    store = _pg(tmp_path, monkeypatch, pool)
    with pytest.raises(Exception) as e:
        asyncio.run(store.commit_attempt("d0001", _two_writes(store), 2))
    assert not isinstance(e.value, G.WriteFailed)
    assert e.value.edges == "d0001", "what it leaves if it landed"
    assert pool.kinds()[-3:] == ["update", "edges", "mark"], "no commit, and no rollback either"


def test_pgstore_plan_refuses_a_value_carrying_the_quote_tag_before_any_statement(
    tmp_path, monkeypatch
):
    pool = _TxPool()
    store = _pg(tmp_path, monkeypatch, pool)
    with pytest.raises(ValueError):
        store.plan(G.Triple("x $mp_age_q$ y", "works_on", "Palace"), "d0001", None, "t")
    assert pool.events == []
    _o, item = store.plan(G.Triple("Alice", "works_on", "Palace"), "d0001", None, "t")
    assert "extractor:" in item and "attempt" not in item


def test_the_worker_sends_the_sql_its_builder_renders(monkeypatch):
    """add_triple and add_triple_sql render one statement: the runner's transaction sends the same
    write the local worker does."""
    from mempalace import kg_triple_worker as KW

    sent = []

    async def capture(pool, sql, **kw):
        sent.append(sql)

    monkeypatch.setattr(KW, "_execute_with_retry", capture)
    h = KW._KGHandle(pool=object())
    kw_ = dict(source="drawer:d1", valid_from="2026-12-16", context="drawer:d1", extractor="m@v")
    asyncio.run(h.add_triple("Alice", "works_on", "Palace", **kw_))
    assert sent == [h.add_triple_sql("Alice", "works_on", "Palace", **kw_)]


def test_an_interrupted_rollback_commit_blocks_the_runner_until_it_is_run_again(
    tmp_path, monkeypatch, capsys
):
    """CodeRabbit 5029100100: the edge delete commits before the ledger forgets the skip records; a
    stop between the two left records that made a later re-mine of unchanged text write nothing.
    The commit now marks the ledger first, and a runner refuses to start while the mark stands."""
    sd = _cli_env(tmp_path, monkeypatch)
    key = tmp_path / "key"
    key.write_text("k")
    key.chmod(0o600)

    def killed(*a):
        raise RuntimeError("stopped between the two commits")

    monkeypatch.setattr(G, "rollback", killed)
    with pytest.raises(RuntimeError):
        G.cli_main(["--rollback-edges", "--commit"])
    assert G.cli_main([]) == G.EXIT_CONFIG
    assert "interrupted rollback" in capsys.readouterr().err
    seen_mark = []

    def done(*a):
        led = G.Ledger(sd / "ledger.sqlite3", "America/Los_Angeles")
        seen_mark.append(led.get_meta("rollback_pending"))
        return {"edges": 0}

    monkeypatch.setattr(G, "rollback", done)
    assert G.cli_main(["--rollback-edges", "--commit"]) == 0
    assert seen_mark and seen_mark[0]  # marked before the graph delete
    led = G.Ledger(sd / "ledger.sqlite3", "America/Los_Angeles")
    assert not led.get_meta("rollback_pending")  # cleared once the records are forgotten


# ── CodeRabbit review of 4f78a0a9 (8 findings), red first ──────────────


@pytest.mark.parametrize("n", ["0", "-1"])
def test_a_non_positive_write_attempt_limit_refuses_the_run_before_any_claim(
    tmp_path, monkeypatch, n
):
    """CR 5053066549: with PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS <= 0 the shared retry helper returns
    without running its SQL, so a write would count as done with nothing written."""
    from mempalace import kg_triple_worker as KW

    monkeypatch.setattr(KW, "_ADD_TRIPLE_MAX_ATTEMPTS", int(n))
    h = Harness(tmp_path, [drawer(1)], default=lambda: ok(TWO))
    assert h.run() == G.EXIT_CONFIG
    assert h.http.calls == [] and h.store.writes == [] and h.store.claimed == set()


class DoneFails(FlakyStore):
    """The attempt's commit raises after it landed (``committed``: the edges and the completion) or
    before (nothing); ``state_fails`` read-backs of the row fail first."""

    def __init__(self, drawers, committed, state_fails=0, **kw):
        super().__init__(drawers, **kw)
        self.committed = committed
        self.raised = 0
        self.state_fails = state_fails

    async def commit_attempt(self, drawer_id, items, triples):
        if not self.raised:
            self.raised += 1
            if self.committed:
                await super().commit_attempt(drawer_id, items, triples)
                self.claimed.add(drawer_id)  # mark_done keeps worker_id; only completed_at moved
            raise ConnectionError("the connection dropped during the commit")
        return await super().commit_attempt(drawer_id, items, triples)

    async def claim_state(self, drawer_id, worker_id=None):
        if self.state_fails:
            self.state_fails -= 1
            raise ConnectionError("still down")
        if drawer_id in self.done:
            return "done"
        return "ours" if drawer_id in self.claimed else "lost"


def _done_fails(tmp_path, **kw):
    h = Harness(tmp_path, [drawer(1)], default=lambda: ok(TWO))
    h.store = DoneFails(h.store.drawers, **kw)
    h.runner.store = h.store
    return h


def test_a_commit_that_landed_before_its_error_keeps_the_edges_and_is_remembered(tmp_path):
    """CR 5053066552: the commit raised after it landed. The row is complete: its edges stay, it is
    remembered, and nothing is extracted again."""
    h = _done_fails(tmp_path, committed=True)
    assert h.run() == 0
    assert len(h.http.calls) == 1
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]
    assert h.store.released == []
    assert _seen(h) == (2,)


def test_a_commit_that_did_not_land_wrote_nothing_and_the_row_is_extracted_again(tmp_path):
    """CR 5053066552: the commit raised before it landed. The edges went with it (one transaction),
    so the next extraction leaves each edge once (the write is a CREATE)."""
    h = _done_fails(tmp_path, committed=False)
    assert h.run() == 0
    assert len(h.http.calls) == 2
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]  # once each
    assert h.store.done["d0001"] == (2, None)


def test_an_unreadable_completion_keeps_the_claim_and_settles_when_the_row_reads_again(tmp_path):
    """CR 5053066552: neither the commit nor the read-back answered. The claim is kept until the row
    reads again; then the attempt is settled (here: it did not land, so the row is released) and
    the row is extracted again."""
    h = _done_fails(tmp_path, committed=False, state_fails=1)
    assert h.run() == 0
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]  # once each
    assert h.store.done["d0001"] == (2, None)
    assert h.store.released == ["d0001"]


def test_write_retries_count_only_the_current_queue_row(tmp_path):
    """CR 5053066554: two write_retry outcomes from an earlier queue generation (a re-queue clears
    the row's error) must not make this row's first failure its last attempt."""
    h = flaky(tmp_path, fail={"Bob": 1})
    fp = G.fingerprint("d0001")
    for _ in range(G.MAX_WRITE_ATTEMPTS - 1):
        h.ledger.record_drawer(T0, fp, "write_retry", 0)
    assert h.run() == 0
    assert len(h.store.held) == 1  # held for a retry, not completed as write_failed
    assert h.store.done["d0001"] == (2, None)


def test_the_retry_count_rides_on_the_queue_row(tmp_path):
    h = flaky(tmp_path, fail={"Bob": -1}, lease_out=10)
    assert h.run() == 0
    errs = [e for _d, e in h.store.held]
    assert errs == [G.ERROR_PREFIX + f"write_retry:{i}" for i in range(1, G.MAX_WRITE_ATTEMPTS)]
    assert h.store.done["d0001"] == (0, G.ERROR_PREFIX + "write_failed")


def test_a_hold_written_with_a_standing_count_still_counts_its_attempts():
    """Rows held by the take-back model carry ``write_retry:<n>:<standing>``; a bare hold counts one."""
    assert G.retry_count(None) == 0
    assert G.retry_count(G.ERROR_PREFIX + "excluded:x") == 0
    assert G.retry_count(G.ERROR_PREFIX + "write_retry") == 1
    assert G.retry_count(G.ERROR_PREFIX + "write_retry:2") == 2
    assert G.retry_count(G.ERROR_PREFIX + "write_retry:2:1") == 2


def test_a_rollback_for_another_tag_is_refused_while_an_earlier_one_is_unfinished(
    tmp_path, monkeypatch, capsys
):
    """CR 5053066558: an interrupted rollback for tag A must not be replaced by tag B's (which
    would clear only B's records and drop the mark, leaving A's skip records for deleted edges)."""
    sd = _cli_env(tmp_path, monkeypatch)
    led = G.Ledger(sd / "ledger.sqlite3", "America/Los_Angeles")
    led.set_meta("rollback_pending", "another-model/vocab-00000000")
    called = []
    monkeypatch.setattr(G, "rollback", lambda *a: called.append(a) or {"edges": 0})
    assert G.cli_main(["--rollback-edges", "--commit"]) == G.EXIT_CONFIG
    assert called == []
    assert led.get_meta("rollback_pending") == "another-model/vocab-00000000"
    assert "another-model/vocab-00000000" in capsys.readouterr().err


def test_the_runner_reads_the_rollback_mark_after_it_holds_the_ledger_lock(
    tmp_path, monkeypatch, capsys
):
    """CR 5053066561: a rollback interrupted between the runner's mark check and its lock left a
    mark the runner never saw. The mark is now read under the lock, and the lock is let go."""
    sd = _cli_env(tmp_path, monkeypatch)
    key = tmp_path / "key"
    key.write_text("k")
    key.chmod(0o600)
    real_acquire = G.LedgerLock.acquire

    def acquire_after_a_rollback(self):
        # a rollback ran, set the mark, and stopped before clearing it; then this lock is free
        G.Ledger(sd / "ledger.sqlite3", "America/Los_Angeles").set_meta("rollback_pending", "t")
        return real_acquire(self)

    monkeypatch.setattr(G.LedgerLock, "acquire", acquire_after_a_rollback)
    started = []
    monkeypatch.setattr(G.Runner, "run", lambda self: started.append(1) or asyncio.sleep(0, 0))
    monkeypatch.setattr(G.PgStore, "open", lambda self: asyncio.sleep(0))
    monkeypatch.setattr(G.PgStore, "close", lambda self: asyncio.sleep(0))
    assert G.cli_main([]) == G.EXIT_CONFIG
    assert started == []
    assert "interrupted rollback" in capsys.readouterr().err
    assert not G.LedgerLock(sd).held_elsewhere()


# ── CodeRabbit on 7b459963: one transaction; an unsettled attempt blocks claims ──


def test_no_claim_is_made_while_an_attempt_is_unsettled(tmp_path):
    """CR 5053459768 / 5053066552: while an attempt's commit is unknown, the loop claims nothing (a
    re-queued copy of the drawer could otherwise start a second attempt); it settles, then claims."""
    h = _done_fails(tmp_path, committed=False, state_fails=2)
    at_claim = []
    orig = h.store.claim

    async def claim(limit):
        at_claim.append(len(h.runner.unsettled))
        return await orig(limit)

    h.store.claim = claim
    assert h.run() == 0
    assert at_claim and max(at_claim) == 0
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]  # once each
    assert h.store.done["d0001"] == (2, None)


@pytest.mark.parametrize("committed", [True, False])
def test_a_restart_after_an_unknown_commit_needs_no_record(tmp_path, committed):
    """CR 5053066552: the run stops while its commit is unknown and unreadable. Nothing is kept on
    disk, and none is needed: the row is either done with its edges (not extracted again) or
    unfinished with none (extracted again once its claim lapses). Each edge stands once."""
    h = _done_fails(tmp_path, committed=committed, state_fails=10**6)
    h.store.claimed.add("d0001")
    asyncio.run(h.runner.process(G.Claimed("d0001", "work")))
    assert len(h.runner.unsettled) == 1
    # a new run: no memory of the attempt; the dead run's claim has lapsed
    h.store.state_fails = 0
    if not committed:
        h.store.claimed.discard("d0001")
    h.runner = G.Runner(h.cfg, h.store, h.client, h.ledger, h.clock)
    assert h.run() == 0
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]  # once each
    assert len(h.http.calls) == (1 if committed else 2)
    assert h.store.done["d0001"] == (2, None)


def test_a_claim_lost_at_the_completion_writes_nothing(tmp_path):
    """CR 5053459768: the completion is conditional on the claim and shares the writes'
    transaction, so a lost claim leaves no edge of the attempt; the re-queued row writes once."""
    h = Harness(tmp_path, [drawer(1)], default=lambda: ok(TWO))
    h.store.lost_before_mark.add("d0001")
    assert h.run() == 0
    assert len(h.http.calls) == 2
    assert sorted(e[1] for e in h.store.writes) == ["Alice", "Bob"]  # once each


# ── xreview r1 on 5b342cc9 (Sen 00:30), red first ──────────────────────


def _requeue(h, d="d0001", error=None):
    """A re-queue as the queue sees it: the row is unfinished again, with ``error`` (a re-mine clears it)."""
    h.cfg.stop_file.unlink(missing_ok=True)
    h.store.done.pop(d, None)
    if error is not None:
        h.store.errors[d] = error


def test_a_rolled_back_row_is_extracted_again_never_skipped(tmp_path):
    """H1: a rollback deletes every edge under the tag, wherever they were written, and re-queues those
    drawers with error gw:rolled_back. A ledger that still remembers the text (another state dir, or
    one whose records a rollback elsewhere never reached) must not skip them as unchanged."""
    h = Harness(tmp_path, [drawer(1)])
    assert h.run() == 0 and len(h.http.calls) == 1
    _requeue(h, error=G.ERROR_PREFIX + "rolled_back")
    assert h.run() == 0
    assert len(h.http.calls) == 2, "a rolled-back drawer was skipped as unchanged"
    assert h.store.done["d0001"] == (1, None)


def test_a_rollback_recorded_in_the_database_clears_this_ledgers_records_at_start(tmp_path):
    """H1: the rollback's time is kept in the database per tag. A runner whose ledger the rollback never
    touched forgets its records under that tag when it starts, so a later re-mine of unchanged text (which
    clears the row's error) is extracted again; the same stamp clears nothing a second time."""
    h = Harness(tmp_path, [drawer(1)])
    assert h.run() == 0 and len(h.http.calls) == 1
    h.store.stamps[h.runner.tag] = "2026-12-25 08:31:00.000001+00"
    _requeue(h)  # a re-mine: the row's error is cleared
    assert h.run() == 0
    assert len(h.http.calls) == 2, "records older than a rollback were trusted"
    _requeue(h)
    assert h.run() == 0
    assert len(h.http.calls) == 2, "the same rollback cleared the new records again"
    assert h.store.done["d0001"] == (1, "gw:skipped_unchanged")


def test_the_tag_lock_key_is_a_stable_signed_64_bit_integer():
    k = G.tag_lock_key("m/vocab-1234abcd")
    assert k == G.tag_lock_key("m/vocab-1234abcd") and k != G.tag_lock_key("m/vocab-1234abce")
    assert -(2**63) <= k < 2**63


def test_a_committed_rollback_returns_the_drawers_it_emptied():
    q = G.rollback_cypher("m/vocab-1234abcd", commit=True)
    assert "DELETE r" in q and "r.source" in q


def test_a_rollback_commit_is_refused_while_a_runner_on_the_tag_runs_anywhere(
    tmp_path, monkeypatch, capsys
):
    """H1: the ledger lock is local to one state dir. A runner holds the tag's advisory lock (shared) in
    the database; a rollback commit takes it exclusive or is refused."""
    _cli_env(tmp_path, monkeypatch)

    def busy(*a):
        raise G.TagBusy("a runner on this extractor tag holds it")

    monkeypatch.setattr(G, "rollback", busy)
    assert G.cli_main(["--rollback-edges", "--commit"]) == G.EXIT_CONFIG
    assert "extractor tag" in capsys.readouterr().err


def test_usage_above_the_reservation_stops_the_runner(tmp_path):
    """H2: the caps hold only while each call costs at most its reservation. A reply whose reported usage
    is above it (a gateway adding its own prompt, or ignoring max_tokens) is recorded at its real cost and
    stops the runner (Fatal), its triples unwritten and the row released."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], script=[ok(TWO, pin=10**6)], concurrency=1)
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")
    assert h.store.writes == []
    assert len(h.http.calls) == 1
    assert h.ledger.spent_total() >= 10**6 * h.cfg.price_in_per_mtok / 1e6


def test_a_lost_claim_after_an_unknown_commit_does_not_say_nothing_was_written(tmp_path, caplog):
    """M3: the commit raised (it may have landed), and before the read-back a re-mine re-queued the row.
    The later queue state is no receipt for this attempt: it is logged as superseded, outcome unknown."""
    h = _done_fails(tmp_path, committed=True)
    orig = h.store.claim_state

    async def requeued(drawer_id, worker_id=None):
        h.store.done.pop(drawer_id, None)
        h.store.claimed.discard(drawer_id)
        return "lost"

    h.store.claim_state = requeued
    h.store.claimed.add("d0001")
    with caplog.at_level("INFO", logger=G.logger.name):
        asyncio.run(h.runner.process(G.Claimed("d0001", "work")))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "superseded" in text and "unknown" in text
    assert "claim lost before the commit; nothing written" not in text
    h.store.claim_state = orig


# ── xreview r2 on 3c6240a6 (Sen 23:50 / 00:30), red first ─────────────


def test_a_rollback_committed_during_the_run_fences_the_skip(tmp_path):
    """H1 r2: the runner's tag lock is on a connection of its own; if only that connection drops, a
    rollback can commit while the runner runs, and a re-mine of unchanged text then clears the row's
    gw:rolled_back. The skip's completion is fenced in the database on the stamp this run read at its
    start: the row is not completed without its edges, and the runner stops (exit 3, stays down)."""
    h = Harness(tmp_path, [drawer(1)])
    assert h.run() == 0 and len(h.http.calls) == 1
    _requeue(h)  # a re-mine of unchanged text: no error on the row
    orig = h.store.claim

    async def claim_after_a_rollback(limit):
        h.store.stamps[h.runner.tag] = "2026-12-25 09:00:00.000001+00"  # committed after the start
        return await orig(limit)

    h.store.claim = claim_after_a_rollback
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "rollback" in (h.ledger.get_meta("stop_reason") or "")
    assert "d0001" not in h.store.done, "a row was completed as skipped after a rollback"
    assert h.store.released == ["d0001"]


def test_a_rollback_committed_during_the_call_writes_nothing_and_stops(tmp_path):
    """H1 r2: the attempt's transaction carries the same fence: edges written after a rollback that
    this run did not see are rolled back with the completion, and the runner stops."""
    h = Harness(tmp_path, [drawer(1)], default=lambda: ok(TWO))
    tag = h.runner.tag
    h.http.hook = lambda n: h.store.stamps.__setitem__(tag, "2026-12-25 09:00:00.000001+00")
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert h.store.writes == []
    assert "d0001" not in h.store.done
    assert h.store.released == ["d0001"]


def test_pgstore_the_skip_is_one_fenced_transaction(tmp_path, monkeypatch):
    """H1 r2 (Sen 00:30): the skip's completion takes the tag's lock shared for its transaction (a
    rollback holds it exclusive), checks the stamp this run read, and completes only an unfinished
    row this worker claims that is not marked rolled back."""
    pool = _TxPool(answer=_fence_stamp())
    store = _pg(tmp_path, monkeypatch, pool, fence="2026-12-25 08:00:00+00")
    assert asyncio.run(store.skip_unchanged("d0001", 3, "d0001")) is True
    assert pool.kinds() == ["lock", "regclass", "stamp", "edges", "mark", "update", "commit"]
    _k, lock_sql, lock_params = pool.events[0]
    assert "pg_try_advisory_xact_lock_shared" in lock_sql
    assert lock_params == (G.tag_lock_key("test-model@abc"),)
    _k, stamp_sql, stamp_params = pool.events[2]
    assert "rolled_back_at = %s::timestamptz" in stamp_sql
    assert stamp_params == ("2026-12-25 08:00:00+00", "test-model@abc")
    _k, sql, params = pool.events[5]
    assert "completed_at = NOW()" in sql and "worker_id = %s AND completed_at IS NULL" in sql
    assert "error IS DISTINCT FROM %s" in sql
    assert params == (3, G.ERROR_PREFIX + "skipped_unchanged", "d0001", "gw:w1", "gw:rolled_back")


@pytest.mark.parametrize(
    "answer, fence",
    [
        (_fence_stamp(stamp_matches=False), "2026-12-25 08:00:00+00"),  # a rollback since the start
        (_fence_stamp(stamp_matches=None), None),  # the first rollback ever, since the start
        (_fence_stamp(lock=False), None),  # a rollback holds the tag's lock now
        (_fence_ok, "2026-12-25 08:00:00+00"),  # the stamps table this run read is gone
        (_fence_stamp(stamp_matches=_ROW), "2026-12-25 08:00:00+00"),  # the tag's stamp row is gone
    ],
)
def test_pgstore_a_rollback_since_the_start_refuses_the_skip_and_the_attempt(
    tmp_path, monkeypatch, answer, fence
):
    for go in ("skip", "attempt"):
        pool = _TxPool(answer=answer)
        store = _pg(tmp_path, monkeypatch, pool, fence=fence)
        with pytest.raises(G.RolledBackDuringRun):
            if go == "skip":
                asyncio.run(store.skip_unchanged("d0001", 3, "d0001"))
            else:
                asyncio.run(store.commit_attempt("d0001", _two_writes(store), 2))
        kinds = pool.kinds()
        assert "update" not in kinds and "write" not in kinds and "commit" not in kinds, (go, kinds)
        assert kinds[-1] == "rollback"


def test_pgstore_refuses_to_complete_without_the_runs_stamp(tmp_path, monkeypatch):
    """No fence set (the run never read its stamp): nothing is completed, nothing is sent."""
    for go in ("skip", "attempt"):
        pool = _TxPool()
        store = _pg(tmp_path, monkeypatch, pool, fence=_NO_FENCE)
        with pytest.raises(G.RolledBackDuringRun):
            if go == "skip":
                asyncio.run(store.skip_unchanged("d0001", 3, "d0001"))
            else:
                asyncio.run(store.commit_attempt("d0001", _two_writes(store), 2))
        assert [e for e in pool.events if e[0] != "rollback"] == []


def test_the_runner_fences_its_store_on_the_stamp_it_read_at_start(tmp_path):
    h = Harness(tmp_path, [drawer(1)])
    h.store.stamps[h.runner.tag] = "2026-12-25 08:31:00.000001+00"
    assert h.run() == 0
    assert h.store.fence == (h.runner.tag, "2026-12-25 08:31:00.000001+00")


def test_a_fatal_stops_another_workers_parse_retry(tmp_path):
    """H2 r2: A's reply is billed above its reservation (Fatal) while B's first reply is unparseable. B's
    parse retry must not be admitted: one latch, shared by the workers, set when a Fatal is raised."""
    h = Harness(
        tmp_path,
        [drawer(1), drawer(2)],
        script=[ok(TWO, pin=10**6), ok("not json")],
        default=lambda: ok("not json"),
        concurrency=2,
    )
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert len(h.http.calls) == 2, "a call was sent after the runner's Fatal"
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")
    unsettled = h.ledger.db.execute("SELECT COUNT(*) FROM calls WHERE outcome IS NULL").fetchone()
    assert unsettled == (0,), "a reservation was left unsettled"


def test_a_fatal_stops_a_send_already_admitted_at_its_confirmation(tmp_path):
    """H2 r2: B was admitted before A's Fatal and is in its recheck when A latches it; B's confirmation,
    right before the send, sees the latch: B is settled unsent and never sent."""
    h = Harness(
        tmp_path,
        [drawer(1), drawer(2)],
        script=[ok(TWO, pin=10**6)],
        concurrency=2,
    )
    orig = h.store.fetch
    seen: dict = {}

    async def fetch(drawer_id):
        seen[drawer_id] = seen.get(drawer_id, 0) + 1
        if drawer_id == "d0002" and seen[drawer_id] == 2:  # its recheck, after the admission
            for _ in range(5):
                await asyncio.sleep(0)
        return await orig(drawer_id)

    h.store.fetch = fetch
    h.store.queue = ["d0001", "d0002"]
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert len(h.http.calls) == 1, "an admitted call was sent after the runner's Fatal"
    outcomes = [r[0] for r in h.ledger.db.execute("SELECT outcome FROM calls ORDER BY id")]
    assert outcomes == ["over_reservation", "not_sent"]


class _FakePsycopg:
    """Just enough of psycopg for ``rollback(commit=True)``: the delete answers ``rows``."""

    def __init__(self, rows):
        import types

        self.rows = rows
        self.sql = types.SimpleNamespace(
            SQL=lambda s: types.SimpleNamespace(format=lambda *a: s),
            Identifier=lambda *a: ".".join(a),
        )
        fake = self

        class Cur:
            rowcount = 0

            def execute(self, sql, params=None):
                self.last = sql
                if sql.startswith("UPDATE"):
                    self.rowcount = len(params[1])

            def fetchone(self):
                if "pg_try_advisory_lock" in self.last:
                    return (True,)
                if "pg_namespace" in self.last:
                    return ("public",)
                return None

            def fetchall(self):
                return list(fake.rows)

        class Conn:
            def cursor(self):
                return Cur()

            def transaction(self, force_rollback=False):
                import contextlib

                return contextlib.nullcontext()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        self._conn = Conn

    def connect(self, dsn, autocommit=False):
        return self._conn()


def test_a_committed_rollback_counts_every_edge_it_deleted(monkeypatch):
    """M6 r2: three edges from one drawer and one from another: the commit reports 4 edges and 2
    drawers, as the read-only count does, never the distinct drawer count as edges."""
    q = G.rollback_cypher("m/vocab-1234abcd", commit=True)
    assert "DISTINCT" not in q and "DELETE r" in q and "RETURN src" in q
    rows = [('"drawer:a"',), ('"drawer:a"',), ('"drawer:a"',), ('"drawer:b"',)]
    fake = _FakePsycopg(rows)
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.sql", fake.sql)
    got = G.rollback("postgresql://u@127.0.0.1:1/none", "m/vocab-1234abcd", commit=True)
    assert got["edges"] == 4 and got["drawers"] == 2 and got["requeued"] == 2


# ── xreview r3 on 1ea9b2f9, red first ─────────────────────────────────


def test_a_fatal_is_not_masked_by_another_workers_stop(tmp_path):
    """r3 #1: A sends; B's admission then finds the total cap reached (StopRun); A's reply is billed
    above its reservation (Fatal). gather returns [Fatal, StopRun]: the run stops on the Fatal (exit 3,
    its reason recorded), never on B's stop (exit 0)."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], script=[ok(TWO, pin=10**6)], concurrency=2)
    doc = h.store.drawers["d0001"][0]
    worst = h.runner.gate.worst_case(G.build_messages(h.runner.template, doc)[0]["content"])
    h.cfg.total_cap_usd = worst * 1.5  # A's reservation fits; B's on top of it does not
    h.store.queue = ["d0001", "d0002"]
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")
    assert len(h.http.calls) == 1


# ── xreview r4 on ef8a0acf, red first ─────────────────────────────────


def test_a_failed_release_neither_masks_the_fatal_nor_skips_the_other_releases(tmp_path):
    """r4 #1: as above ([Fatal, StopRun]), and the first row's release raises (the database went away).
    Every gathered row's release is still tried, and the latched Fatal decides the stop (exit 3, its
    reason), not the release's error (exit 1, which the unit would restart)."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], script=[ok(TWO, pin=10**6)], concurrency=2)
    doc = h.store.drawers["d0001"][0]
    worst = h.runner.gate.worst_case(G.build_messages(h.runner.template, doc)[0]["content"])
    h.cfg.total_cap_usd = worst * 1.5
    h.store.queue = ["d0001", "d0002"]
    tried: List[str] = []
    orig = h.store.release

    async def release(drawer_id, worker_id=None):
        tried.append(drawer_id)
        if len(tried) == 1:
            raise ConnectionError("the database went away")
        return await orig(drawer_id)

    h.store.release = release
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")
    assert tried == ["d0001", "d0002"]


def test_a_failed_release_without_a_fatal_still_stops_the_run_after_every_release(tmp_path):
    """Without a Fatal, a release that raises still ends the run as an error (exit 1, as before), but
    only after every gathered row's release was tried."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], concurrency=2)
    h.store.queue = ["d0001", "d0002"]
    doc = h.store.drawers["d0001"][0]
    worst = h.runner.gate.worst_case(G.build_messages(h.runner.template, doc)[0]["content"])
    h.cfg.total_cap_usd = worst * 0.5  # both admissions stop: [StopRun, StopRun]
    tried: List[str] = []
    orig = h.store.release

    async def release(drawer_id, worker_id=None):
        tried.append(drawer_id)
        if len(tried) == 1:
            raise ConnectionError("the database went away")
        return await orig(drawer_id)

    h.store.release = release
    assert h.run(until_empty=False) == G.EXIT_TRANSIENT
    assert h.ledger.get_meta("stop_reason") == "error:ConnectionError"
    assert tried == ["d0001", "d0002"]


# ── xreview r5 on 62f7fb85, red first: shutdown paths ─────────────────


def _fatal_beside_a_stop(tmp_path):
    """[Fatal, StopRun]: A's reply is billed above its reservation after B's admission hit the cap."""
    h = Harness(tmp_path, [drawer(1), drawer(2)], script=[ok(TWO, pin=10**6)], concurrency=2)
    doc = h.store.drawers["d0001"][0]
    worst = h.runner.gate.worst_case(G.build_messages(h.runner.template, doc)[0]["content"])
    h.cfg.total_cap_usd = worst * 1.5
    h.store.queue = ["d0001", "d0002"]
    return h


def test_an_interrupt_during_cleanup_still_records_the_latched_fatal(tmp_path):
    """r5 #1: the run is cancelled (Ctrl-C) while it releases the batch after a Fatal was latched: the
    recorded stop is the Fatal's, never the default "stopped"."""
    h = _fatal_beside_a_stop(tmp_path)

    async def cancelled(drawer_id, worker_id=None):
        raise asyncio.CancelledError()

    h.store.release = cancelled
    with pytest.raises(asyncio.CancelledError):
        h.run(until_empty=False)
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")


class _CliStore:
    """The CLI's store with no database driver (CI's ".[dev]" install has none): the run is stubbed."""

    closed: List[int] = []

    def __init__(self, dsn, cfg, worker_id):
        pass

    async def open(self):
        return None

    async def hold_tag(self, tag):
        return True

    async def close(self):
        _CliStore.closed.append(1)


def test_an_interrupt_after_a_latched_fatal_exits_with_the_fatals_code(tmp_path, monkeypatch):
    """r5 #1: the CLI's Ctrl-C exit (130) does not replace a latched Fatal's code: the unit stays down."""
    _cli_env(tmp_path, monkeypatch)
    key = tmp_path / "key"
    key.write_text("k")
    key.chmod(0o600)

    async def run(self):
        self.gate.latch(G.Fatal("usage above the reservation"))
        raise KeyboardInterrupt

    monkeypatch.setattr(G.Runner, "run", run)
    monkeypatch.setattr(G, "PgStore", _CliStore)
    assert G.cli_main([]) == G.EXIT_FATAL


def test_a_stop_record_that_cannot_be_written_keeps_the_fatals_exit(tmp_path):
    """r5 #2: the ledger cannot record the stop (disk full): run() still returns the Fatal's code."""
    import sqlite3

    h = Harness(tmp_path, [drawer(1)], script=[ok(TWO, pin=10**6)], concurrency=1)
    orig = h.ledger.set_meta

    def set_meta(k, v):
        if k in ("stop_reason", "stop_at") and v not in ("running", ""):
            raise sqlite3.OperationalError("database or disk is full")
        return orig(k, v)

    h.ledger.set_meta = set_meta
    assert h.run(until_empty=False) == G.EXIT_FATAL


def test_a_failing_close_keeps_the_runs_exit_and_closes_the_store(tmp_path, monkeypatch):
    """r5 #3: the HTTP client's close raises after the run returned exit 3: the CLI still exits 3, and
    the store (its tag lock and pool) is closed too."""
    _cli_env(tmp_path, monkeypatch)
    key = tmp_path / "key"
    key.write_text("k")
    key.chmod(0o600)

    async def run(self):
        return G.EXIT_FATAL

    async def aclose(self):
        raise OSError("stream close failed")

    monkeypatch.setattr(G.Runner, "run", run)
    monkeypatch.setattr(G, "PgStore", _CliStore)
    monkeypatch.setattr(_CliStore, "closed", [])
    monkeypatch.setattr(G.GatewayClient, "aclose", aclose)
    assert G.cli_main([]) == G.EXIT_FATAL
    assert _CliStore.closed == [1]


# ── CodeRabbit on b115a845 (review 6508056446), red first ─────────────


def test_a_restartable_fatal_latched_first_yields_to_one_that_stays_down(tmp_path):
    """CR 5055280018: A's 5xx is the fifth transient in a row (Fatal, exit 1: the unit restarts) and is
    latched first; B's reply, in flight beside it, is billed above its reservation (Fatal, exit 3). The
    run exits 3 with B's reason: a stop that stays down is never masked by a restartable one."""
    h = Harness(
        tmp_path,
        [drawer(1), drawer(2)],
        script=[FakeResp(503, {}), ok(TWO, pin=10**6)],
        concurrency=2,
    )
    h.store.queue = ["d0001", "d0002"]
    h.runner.consecutive_transient = G.MAX_CONSECUTIVE_TRANSIENT - 1
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")


def test_a_fatal_whose_settle_fails_is_still_latched(tmp_path):
    """CR 5055280023: the ledger cannot record the over-reservation (disk full): the stop is latched
    before the settle, so the run still exits 3 with the reservation reason, never 1."""
    import sqlite3

    h = Harness(tmp_path, [drawer(1)], script=[ok(TWO, pin=10**6)], concurrency=1)
    orig = h.ledger.settle

    def settle(call_id, cost, outcome, *a):
        if outcome == "over_reservation":
            raise sqlite3.OperationalError("database or disk is full")
        return orig(call_id, cost, outcome, *a)

    h.ledger.settle = settle
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "reservation" in (h.ledger.get_meta("stop_reason") or "")


def test_an_auth_refusal_whose_settle_fails_is_still_latched(tmp_path):
    import sqlite3

    h = Harness(tmp_path, [drawer(1)], script=[FakeResp(401, {})], concurrency=1)
    orig = h.ledger.settle

    def settle(call_id, cost, outcome, *a):
        if outcome == "http_401":
            raise sqlite3.OperationalError("database is locked")
        return orig(call_id, cost, outcome, *a)

    h.ledger.settle = settle
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert h.ledger.get_meta("stop_reason") == "http_401"


def test_the_claim_and_the_pending_count_leave_rows_another_worker_marked(tmp_path, monkeypatch):
    """CR review 6508056446 (architecture): the local worker's retry sets queued_at = NOW() and its own
    error, which would make a backlog row look new. The gateway claims, and counts as pending, only
    rows with no error or one of its own (gw:)."""
    for sql in (G._CLAIM_SQL, G._PENDING_SQL):
        assert "(error IS NULL OR error LIKE 'gw:%%')" in sql, sql


def test_a_fence_stop_stops_another_workers_parse_retry(tmp_path):
    """The rollback fence's Fatal is latched like any other: A's commit is refused (a rollback committed
    while its call was out) while B's first reply is unparseable; B's parse retry is never sent."""
    h = Harness(
        tmp_path,
        [drawer(1), drawer(2)],
        script=[ok(TWO), ok("not json")],
        default=lambda: ok("not json"),
        concurrency=2,
    )
    h.store.queue = ["d0001", "d0002"]
    tag = h.runner.tag
    h.http.hook = lambda n: h.store.stamps.__setitem__(tag, "2026-12-25 09:00:00.000001+00")
    assert h.run(until_empty=False) == G.EXIT_FATAL
    assert "rollback fence" in (h.ledger.get_meta("stop_reason") or "")
    assert len(h.http.calls) == 2, "a call was sent after the fence stopped the run"
    assert h.store.writes == []
