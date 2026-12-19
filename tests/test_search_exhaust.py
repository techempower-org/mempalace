"""`mempalace search` leaves exhaust-shaped hits out (#504).

Wake-up L1 and the auto-query hook drop diff fragments, prompt echoes and tool
receipts (#487); the search an agent reads just before touching a live host
did not. These tests pin the three halves of the ask on every route the search
verb has: the diff-marker hit is dropped and the prose hit kept, ``--limit N``
still comes back with N real hits (the freed slots are refilled), and
``--include-exhaust`` keeps the old behaviour for forensics.

Routes: the daemon's REST fast and hybrid paths (which drop before their own
depth decision and curated slot, so the existing one-call deeper fetch does the
refill), the MCP-envelope fallback, a palace hub, and the local JSON, compact
and table renderers on a real temp palace. All text is synthetic.
"""

import argparse
import io
import json
from contextlib import redirect_stdout
from unittest.mock import patch

import pytest


def drop_exhaust_hits(hits, limit):
    # Imported per call so that, against a base without it, each test fails on its own.
    from mempalace.exhaust import drop_exhaust_hits as drop

    return drop(hits, limit)


DIFF = (
    "=== DIFF: scripts/deploy.sh ===\n"
    "@@ -1,3 +1,4 @@\n"
    "-restart the palace daemon on the host\n"
    "+restart the palace daemon on the host after deploy\n"
    " restart palace daemon deploy"
)
PROSE = "To restart the palace daemon after a deploy, run the restart and read the health check."


def _hit(i, text, **extra):
    hit = {
        "id": f"drawer_w_r_{i}",
        "wing": "w",
        "room": "r",
        "snippet": text,
        "source_file": f"/p/notes{i}.md",
        "rank": 1.0 - i * 0.01,
    }
    hit.update(extra)
    return hit


def _ids(results):
    return [h.get("id") or h.get("drawer_id") for h in results]


# ── the predicate on a result list ─────────────────────────────────────


class TestDropExhaustHits:
    def test_diff_marker_hit_dropped_prose_hit_kept(self):
        kept, dropped = drop_exhaust_hits([{"text": DIFF}, {"text": PROSE}], 5)
        assert kept == [{"text": PROSE}]
        assert dropped == 1

    def test_hunk_header_alone_is_dropped(self):
        kept, dropped = drop_exhaust_hits([{"text": "@@ -89,17 +89,27 @@ def f():"}], 5)
        assert (kept, dropped) == ([], 1)

    def test_a_diary_hit_with_a_prose_body_is_kept(self):
        """Search labels diary hits as diary; it does not hide them (#451's correction was one)."""
        diary = {"id": "diary_w_1", "room": "diary", "text": "OVERTURNED: the fault was one cell"}
        assert drop_exhaust_hits([diary], 5) == ([diary], 0)

    def test_cut_to_the_limit_after_dropping(self):
        hits = [{"text": DIFF}, {"text": "a"}, {"text": DIFF}, {"text": "b"}, {"text": "c"}]
        kept, dropped = drop_exhaust_hits(hits, 2)
        assert kept == [{"text": "a"}, {"text": "b"}]
        assert dropped == 2

    def test_non_dict_entries_pass_through(self):
        assert drop_exhaust_hits(["x", None], 5) == (["x", None], 0)


# ── daemon routes ──────────────────────────────────────────────────────


def _daemon_args(mode, limit=3, include_exhaust=False, fmt="json"):
    return argparse.Namespace(
        query="restart palace daemon deploy",
        wing=None,
        room=None,
        results=limit,
        limit=limit,
        palace=None,
        mode=mode,
        tags=None,
        format=fmt,
        json=False,
        quiet=False,
        include_exhaust=include_exhaust,
    )


def _run_daemon(args, capsys, *, rest=None, post=None, tool=None):
    from mempalace import cli

    env = {"PALACE_DAEMON_URL": "http://daemon.example:8085"}
    patches = [patch.dict("os.environ", env, clear=True)]
    if rest is not None:
        patches.append(patch("mempalace.cli._call_daemon_rest", side_effect=rest))
    if post is not None:
        patches.append(patch("mempalace.cli._post_daemon_rest", side_effect=post))
    if tool is not None:
        patches.append(patch("mempalace.cli._call_daemon_tool", side_effect=tool))
    for p in patches:
        p.start()
    try:
        try:
            cli.cmd_search(args)
        except SystemExit:
            pass
    finally:
        for p in reversed(patches):
            p.stop()
    return capsys.readouterr()


def _ranked(limit):
    """The daemon's ranking: two diff fragments on top, then prose."""
    rows = [_hit(1, DIFF + "\n one"), _hit(2, DIFF + "\n two")] + [
        _hit(i, f"{PROSE} ({i})") for i in range(3, 40)
    ]
    return rows[:limit]


class TestDaemonFastRoute:
    def test_freed_slots_are_refilled_from_a_margin_in_the_same_call(self, capsys):
        limits = []

        def rest(path, params):
            assert path == "/search/fast"
            limits.append(params["limit"])
            return {"results": _ranked(params["limit"])}

        out = json.loads(_run_daemon(_daemon_args("fast"), capsys, rest=rest).out)
        assert _ids(out["results"]) == ["drawer_w_r_3", "drawer_w_r_4", "drawer_w_r_5"]
        assert all("=== DIFF:" not in h["text"] for h in out["results"])
        assert out["exhaust_dropped"] == 2
        assert limits == [6], "one call: the limit plus a margin, never a deeper fetch"

    def test_include_exhaust_keeps_them_and_makes_one_call(self, capsys):
        limits = []

        def rest(path, params):
            limits.append(params["limit"])
            return {"results": _ranked(params["limit"])}

        args = _daemon_args("fast", include_exhaust=True)
        out = json.loads(_run_daemon(args, capsys, rest=rest).out)
        assert _ids(out["results"]) == ["drawer_w_r_1", "drawer_w_r_2", "drawer_w_r_3"]
        assert "exhaust_dropped" not in out
        assert limits == [3]

    def test_table_output_names_what_was_left_out(self, capsys):
        def rest(path, params):
            return {"results": _ranked(params["limit"])}

        got = _run_daemon(_daemon_args("fast", fmt="table"), capsys, rest=rest)
        assert "=== DIFF:" not in got.out
        assert "2 exhaust hit(s) left out; --include-exhaust keeps them" in got.err

    def test_a_deeper_fetch_for_its_own_reason_is_filtered_too(self, capsys):
        """Nothing curated in the shallow list fires the deeper fetch (#526); exhaust in it is dropped."""
        limits = []

        def rest(path, params):
            limits.append(params["limit"])
            if params["limit"] <= 6:  # shallow: transcripts only, so nothing curated
                return {
                    "results": [
                        _hit(i, f"{PROSE} ({i})", source_file=f"/s/{i}.jsonl") for i in (1, 2, 3)
                    ]
                }
            return {"results": _ranked(params["limit"])}

        out = json.loads(_run_daemon(_daemon_args("fast"), capsys, rest=rest).out)
        assert limits == [6, 30]
        # Dropped before the truncation, so the freed slots are filled from the deeper list.
        assert _ids(out["results"]) == ["drawer_w_r_3", "drawer_w_r_4", "drawer_w_r_5"]
        assert out["exhaust_dropped"] == 2


class TestNoSecondCallForExhaust:
    """Exhaust never costs a second backend call: the pre-mutation hook has a latency budget."""

    @staticmethod
    def _mostly_exhaust(limit):
        rows = [_hit(i, DIFF + f"\n {i}") for i in range(1, 6)] + [_hit(6, PROSE)]
        return rows[:limit]

    def test_fast_returns_fewer_and_says_so(self, capsys):
        calls = []

        def rest(path, params):
            calls.append((path, params["limit"]))
            return {"results": self._mostly_exhaust(params["limit"])}

        out = json.loads(_run_daemon(_daemon_args("fast"), capsys, rest=rest).out)
        assert calls == [("/search/fast", 6)]
        assert _ids(out["results"]) == ["drawer_w_r_6"]
        assert out["exhaust_dropped"] == 5

    def test_hybrid_returns_fewer_and_says_so(self, capsys):
        calls = []

        def post(path, body):
            calls.append((path, body["limit"]))
            rows = self._mostly_exhaust(body["limit"])
            for row in rows:
                row["text"] = row.pop("snippet")
            return {"results": rows}

        out = json.loads(_run_daemon(_daemon_args("hybrid"), capsys, post=post).out)
        assert calls == [("/search/hybrid", 6)]
        assert out["exhaust_dropped"] == 5

    def test_auto_does_not_fall_back_to_hybrid_for_exhaust(self, capsys):
        calls = []

        def rest(path, params):
            calls.append(path)
            return {"results": self._mostly_exhaust(params["limit"])}

        def post(path, body):
            calls.append(path)
            return {"results": []}

        out = json.loads(_run_daemon(_daemon_args("auto"), capsys, rest=rest, post=post).out)
        assert calls == ["/search/fast"]
        assert out["exhaust_dropped"] == 5


class TestDaemonHybridRoute:
    def test_freed_slots_are_refilled_from_a_margin_in_the_same_call(self, capsys):
        limits = []

        def post(path, body):
            assert path == "/search/hybrid"
            limits.append(body["limit"])
            rows = _ranked(body["limit"])
            for row in rows:
                row["text"] = row.pop("snippet")
            return {"results": rows}

        out = json.loads(_run_daemon(_daemon_args("hybrid"), capsys, post=post).out)
        assert _ids(out["results"]) == ["drawer_w_r_3", "drawer_w_r_4", "drawer_w_r_5"]
        assert out["exhaust_dropped"] == 2
        assert limits == [6]


class TestDaemonMcpEnvelopeRoute:
    def test_wider_limit_then_cut(self, capsys):
        sent = []

        def tool(name, arguments):
            sent.append(dict(arguments))
            rows = _ranked(arguments["limit"])
            for row in rows:
                row["text"] = row.pop("snippet")
            return {"results": rows}

        args = _daemon_args("auto", limit=2)
        args.room = "r"  # the REST routes decline a room filter in auto mode
        out = json.loads(_run_daemon(args, capsys, tool=tool).out)
        assert sent[0]["limit"] == 5
        assert _ids(out["results"]) == ["drawer_w_r_3", "drawer_w_r_4"]
        assert out["exhaust_dropped"] == 2

    def test_include_exhaust_sends_the_limit_as_given(self, capsys):
        sent = []

        def tool(name, arguments):
            sent.append(dict(arguments))
            return {"results": []}

        args = _daemon_args("auto", limit=2, include_exhaust=True)
        args.room = "r"
        _run_daemon(args, capsys, tool=tool)
        assert sent[0]["limit"] == 2


# ── a palace hub ───────────────────────────────────────────────────────


class TestHubRoute:
    @pytest.fixture
    def isolated_home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv("MEMPALACE_HUB_FORWARD", raising=False)
        monkeypatch.delenv("MEMPALACE_MCP_HTTP_TOKEN", raising=False)
        return tmp_path

    def test_asks_for_structured_hits_and_drops_exhaust(self, isolated_home, capsys):
        from test_hub_forward import _FakeHub, _register_hub, _search_args

        from mempalace import cli

        rows = [
            {"text": DIFF, "wing": "w", "room": "r", "source_file": "a.md", "similarity": 0.9},
            {"text": PROSE, "wing": "w", "room": "r", "source_file": "b.md", "similarity": 0.8},
        ]
        hub = _FakeHub(search_result={"query": "needle", "results": rows})
        try:
            palace = str(isolated_home / "palace")
            _register_hub(palace, hub)
            assert cli._forward_search_to_hub(_search_args(results=4), palace) is True
            (request,) = hub.requests
            arguments = request["params"]["arguments"]
            assert "cli_compatible" not in arguments
            assert arguments["limit"] == 7
            got = capsys.readouterr()
            assert "=== DIFF:" not in got.out
            assert PROSE in got.out
            assert "1 exhaust hit(s) left out" in got.err
        finally:
            hub.stop()


# ── local routes on a real temp palace ─────────────────────────────────


@pytest.fixture
def exhaust_palace(collection, palace_path):
    """Two diff fragments that match the query hard, four prose drawers."""
    ids, docs, metas = [], [], []
    for i in range(2):
        ids.append(f"drawer_w_r_diff{i}")
        docs.append(DIFF + f"\n restart palace daemon deploy {i}")
        metas.append({"wing": "w", "room": "r", "source_file": f"deploy{i}.diff", "chunk_index": 0})
    for i in range(4):
        ids.append(f"drawer_w_r_prose{i}")
        docs.append(f"{PROSE} Note {i}.")
        metas.append({"wing": "w", "room": "r", "source_file": f"notes{i}.md", "chunk_index": 0})
    collection.add(ids=ids, documents=docs, metadatas=metas)
    return palace_path


def _local_args(palace, fmt, limit, include_exhaust=False):
    return argparse.Namespace(
        query="restart palace daemon deploy",
        palace=palace,
        wing=None,
        room=None,
        results=limit,
        limit=limit,
        tags=None,
        mode=None,
        format=fmt,
        json=False,
        quiet=False,
        since=None,
        before=None,
        include_exhaust=include_exhaust,
    )


def _run_local(args, monkeypatch):
    from mempalace import cli

    monkeypatch.delenv("PALACE_DAEMON_URL", raising=False)
    monkeypatch.setattr(cli, "_daemon_strict", lambda: False)
    monkeypatch.setattr(cli, "_search_args_forwardable", lambda _a: False)
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            cli.cmd_search(args)
        except SystemExit:
            pass
    return buf.getvalue()


class TestLocalRoutes:
    def test_json_control_shows_the_diffs_rank_in_the_window(self, exhaust_palace, monkeypatch):
        """Positive control: without the filter the diff fragments are in the top 3."""
        out = json.loads(_run_local(_local_args(exhaust_palace, "json", 3, True), monkeypatch))
        assert any("diff" in i for i in _ids(out["results"]))

    def test_json_drops_them_and_still_returns_the_limit(self, exhaust_palace, monkeypatch):
        out = json.loads(_run_local(_local_args(exhaust_palace, "json", 3), monkeypatch))
        ids = _ids(out["results"])
        assert len(ids) == 3
        assert not any("diff" in i for i in ids)
        assert out["exhaust_dropped"] >= 1

    def test_compact_drops_them(self, exhaust_palace, monkeypatch):
        out = _run_local(_local_args(exhaust_palace, "compact", 3), monkeypatch)
        assert "=== DIFF:" not in out
        assert "deploy0.diff" not in out
        assert out.count("notes") == 3, "the three prose drawers fill the limit"

    def test_table_drops_them(self, exhaust_palace, monkeypatch):
        out = _run_local(_local_args(exhaust_palace, "table", 3), monkeypatch)
        assert "=== DIFF:" not in out
        assert out.count(PROSE[:40]) == 3

    def test_table_include_exhaust_shows_them(self, exhaust_palace, monkeypatch):
        out = _run_local(_local_args(exhaust_palace, "table", 3, True), monkeypatch)
        assert "=== DIFF:" in out


@pytest.mark.parametrize(("options", "dropped"), [([], True), (["--include-exhaust"], False)])
def test_the_flag_reaches_the_table_search(monkeypatch, options, dropped):
    """Parser to dispatch: the default asks the table search to drop; the flag stops it."""
    import sys

    from mempalace import cli, searcher

    captured = []
    monkeypatch.setattr(cli, "_reconfigure_stdio_utf8_on_windows", lambda: None)
    monkeypatch.setattr(cli, "_search_args_forwardable", lambda _args: False)
    monkeypatch.setattr(searcher, "search", lambda **kwargs: captured.append(kwargs))
    monkeypatch.setattr(
        sys, "argv", ["mempalace", "--palace", "/disposable/palace", "search", "q", *options]
    )
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("PALACE_DAEMON_URL", raising=False)
    cli.main()
    assert captured[0].get("drop_exhaust", False) is dropped


def test_media_and_query_task_branch_drops_them_too(monkeypatch, tmp_path, capsys):
    """The table search's --include-media / --query-task branch prints its own hits."""
    from mempalace import searcher

    calls = []

    def fake_search_memories(query, palace_path, **kwargs):
        calls.append(kwargs)
        rows = [
            {"text": DIFF, "source_file": "a.diff", "source_path": "/p/a.diff", "similarity": 0.9},
            {"text": PROSE, "source_file": "b.md", "source_path": "/p/b.md", "similarity": 0.8},
        ]
        return {"results": rows}

    monkeypatch.setattr(searcher, "search_memories", fake_search_memories)
    searcher.search(
        query="q", palace_path=str(tmp_path), n_results=2, query_task="code", drop_exhaust=True
    )
    out = capsys.readouterr().out
    assert calls[0]["n_results"] == 5
    assert "=== DIFF:" not in out
    assert PROSE in out
