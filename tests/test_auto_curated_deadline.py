"""``search --mode auto`` never holds a complete fast answer behind a slow hybrid try (#537, review of PR 763).

A full bm25-fast list with nothing curated also tries hybrid. That try was two calls (shallow, then 30 deep), each
under the 120 s daemon timeout. It is now one call, 30 deep, under a short wall-clock deadline.
"""

import argparse
import threading
import time
from unittest.mock import patch

import pytest

from mempalace import cli

ENV = {"PALACE_DAEMON_URL": "http://daemon.example:8085"}


def _args(results=3, budget_ms=None):
    return argparse.Namespace(
        query="q",
        wing="w",
        room=None,
        results=results,
        palace=None,
        mode="auto",
        tags=None,
        budget_ms=budget_ms,
    )


def _hits(n, curated_at=()):
    return [
        {
            "text": f"unique hit number {i} " + chr(96 + i % 26) * 20,
            "source_file": f"/s/{i}.md" if i in curated_at else f"/t/{i}.jsonl",
            "source_kind": "file" if i in curated_at else "transcript",
        }
        for i in range(1, n + 1)
    ]


def _fast(n=3):
    return {"results": _hits(n), "source": "bm25-fast", "curated_first_rank": None}


def _auto(post, *, args=None, fast=None, env=None):
    """Run the auto route with a stand-in for the hybrid POST; ``(result, seconds)``."""
    with (
        patch.dict("os.environ", {**ENV, **(env or {})}, clear=True),
        patch("mempalace.cli._daemon_search_fast", return_value=fast or _fast()),
        patch("mempalace.cli._post_daemon_rest", side_effect=post),
    ):
        t0 = time.monotonic()
        out = cli._daemon_search_auto(args or _args(), (args or _args()).results, None)
        return out, time.monotonic() - t0


class _Recorder:
    def __init__(self, hits):
        self.hits, self.bodies = hits, []

    def __call__(self, path, body):
        self.bodies.append(body)
        return {"results": [dict(h) for h in self.hits[: body["limit"]]]}


def test_a_hanging_hybrid_does_not_hold_the_fast_list():
    release = threading.Event()

    def hang(path, body):
        release.wait(5)
        return {"results": _hits(30, {1})}

    fast = _fast()
    try:
        out, took = _auto(hang, fast=fast)
    finally:
        release.set()
    assert took < 2, f"the fast list waited {took:.1f} s for hybrid"
    assert out is fast and out["source"] == "bm25-fast"
    assert any("hybrid" in w and "0.75 s" in w for w in out["warnings"])


def test_the_try_is_one_call_at_full_depth_with_the_deadline_as_budget():
    post = _Recorder(_hits(30))
    out, _ = _auto(post)
    assert [b["limit"] for b in post.bodies] == [30]
    assert post.bodies[0]["budget_ms"] == 750
    assert out["source"] == "bm25-fast"


def test_a_short_hybrid_answer_is_not_fetched_again():
    post = _Recorder(_hits(8))
    _auto(post)
    assert len(post.bodies) == 1


def test_a_curated_hit_found_deep_takes_the_reserved_slot():
    out, _ = _auto(_Recorder(_hits(30, {14, 25})))
    assert out["source"] == "hybrid (auto-fallback from bm25-fast)"
    assert out["curated_first_rank"] == 14
    assert out["depth_examined"] == 30
    assert len(out["results"]) == 3
    assert "/s/14.md" in [h["source_file"] for h in out["results"]]


@pytest.mark.parametrize("asked, sent", [(200, 200), (60000, 750)])
def test_the_callers_budget_only_lowers_the_deadline_budget(asked, sent):
    post = _Recorder(_hits(30))
    _auto(post, args=_args(budget_ms=asked))
    assert post.bodies[0]["budget_ms"] == sent


@pytest.mark.parametrize("raw", ["0", "-1"])
def test_zero_turns_the_try_off(raw):
    post = _Recorder(_hits(30, {1}))
    out, _ = _auto(post, env={"PALACE_AUTO_CURATED_TIMEOUT": raw})
    assert post.bodies == []
    assert out["source"] == "bm25-fast"


@pytest.mark.parametrize(
    "raw, ms", [("2.5", 2500), ("junk", 750), ("nan", 750), ("inf", 750), ("0.01", 50)]
)
def test_the_deadline_can_be_set_and_junk_is_the_default(raw, ms):
    post = _Recorder(_hits(30))
    _auto(post, env={"PALACE_AUTO_CURATED_TIMEOUT": raw})
    assert post.bodies[0]["budget_ms"] == ms


def test_an_unexpected_error_in_the_try_keeps_the_fast_list():
    def broken(path, body):
        raise ValueError("not json")

    out, _ = _auto(broken)
    assert out["source"] == "bm25-fast"
    assert any("hybrid fallback unavailable" in w for w in out["warnings"])


def test_a_short_fast_list_still_falls_back_as_before():
    """The list is not a complete answer there, so the user's own budget and the daemon timeout apply."""
    post = _Recorder(_hits(3, {2}))
    out, _ = _auto(post, fast=_fast(1), args=_args(budget_ms=9000))
    assert post.bodies[0]["limit"] < 30 and post.bodies[0]["budget_ms"] == 9000
    assert out["source"] == "hybrid (auto-fallback from bm25-fast)"


def test_hybrids_warnings_reach_the_fast_list_that_is_kept():
    """CodeRabbit on #763 (5063740251): with nothing curated on hybrid the fast list was returned without them."""
    fast = _fast()
    fast["warnings"] = ["fast said this"]

    def post(path, body):
        return {"results": _hits(30), "warnings": ["graph arm skipped: over budget"]}

    out, _ = _auto(post, fast=fast)
    assert out is fast and out["source"] == "bm25-fast" and len(out["results"]) == 3
    assert out["warnings"] == ["fast said this", "graph arm skipped: over budget"]


def test_no_warnings_field_is_added_when_hybrid_had_none():
    out, _ = _auto(_Recorder(_hits(30)))
    assert "warnings" not in out


DEGRADED = "hybrid exceeded budget_ms=750; answered from BM25 /search/fast (no vector or graph leg, no rerank)"


@pytest.mark.parametrize("fast_hits, hybrid_hits", [(3, _hits(30, {14})), (1, _hits(3, {2}))])
def test_the_fast_warnings_stay_when_hybrid_wins(fast_hits, hybrid_hits):
    """Review 8141515724, N1: the fast list was replaced whole, its warnings with it. Hybrid's come first."""
    fast = _fast(fast_hits)
    fast["warnings"] = ["fast said this", "both said this"]

    def post(path, body):
        return {
            "results": [dict(h) for h in hybrid_hits[: body["limit"]]],
            "warnings": ["hybrid said this", "both said this"],
        }

    out, _ = _auto(post, fast=fast)
    assert out["source"] == "hybrid (auto-fallback from bm25-fast)"
    said = [w for w in out["warnings"] if "said this" in w]
    assert said == ["hybrid said this", "both said this", "fast said this"]


@pytest.mark.parametrize("fast_hits, hybrid_hits", [(3, 30), (2, 2)])
def test_a_degraded_hybrid_is_named_when_the_fast_list_is_kept(fast_hits, hybrid_hits):
    """Review 8141515724, N2: palace-daemon puts the reason for ``degraded`` in ``warnings`` too
    (search_routes._hybrid_degraded_to_fast), so carrying the warnings carries the marker."""

    def post(path, body):
        hits = _hits(hybrid_hits)[: body["limit"]]
        return {"results": hits, "degraded": "bm25-fast", "warnings": [DEGRADED]}

    fast = _fast(fast_hits)
    out, _ = _auto(post, fast=fast)
    assert out is fast and out["source"] == "bm25-fast"
    assert out["warnings"].count(DEGRADED) == 1
