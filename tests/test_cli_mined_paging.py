"""mempalace#620: ``mined --limit 0`` lists every source on the daemon route by paging.

palace-daemon#506 made ``limit: 0`` mean all and added ``page_size``/``after`` keyset pages (in
``(source_file, wing)`` order). A single unpaged aggregation over a large palace passes the daemon's
10 s statement timeout, so the CLI asks for pages and follows ``next_after`` until it is None.
A daemon older than #506 refuses ``limit: 0`` with -32602 before it runs anything; the CLI then says
what it said before (use --limit N, or --palace).
"""

import argparse
import json
from unittest.mock import patch

import pytest


def _args(**overrides):
    defaults = {"palace": None, "wing": None, "limit": 0, "json": False}
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _page(rows, size, *, wing_filter=None):
    """A page-mode answer of palace-daemon#506 for ``rows`` = [(wing, source_file, drawers), ...]."""
    by_wing: dict = {}
    for wing, src, n in rows:
        slot = by_wing.setdefault(
            wing, {"sources": [], "total_sources": 0, "total_drawers": 0, "truncated": False}
        )
        slot["sources"].append({"source_file": src, "drawer_count": n, "max_source_mtime": None})
        slot["total_sources"] += 1
        slot["total_drawers"] += n
    last = rows[-1] if len(rows) == size else None
    return {
        "sources_by_wing": by_wing,
        "wing_filter": wing_filter,
        "total_wings": len(by_wing),
        "total_sources": len(rows),
        "page": {
            "size": size,
            "returned": len(rows),
            "next_after": [last[1], last[0]] if last else None,
        },
    }


class _PagedDaemon:
    """Serves ``rows`` (already in (source_file, wing) order) as #506 does, recording each call."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def __call__(self, name, arguments):
        assert name == "mempalace_mined"
        self.calls.append(dict(arguments))
        size = arguments["page_size"]
        after = arguments.get("after")
        rest = self.rows
        if after is not None:
            rest = [r for r in self.rows if (r[1], r[0]) > (after[0], after[1])]
        return _page(rest[:size], size, wing_filter=arguments.get("wing"))


def _rows(n):
    """n sources, two wings interleaved, sorted by (source_file, wing) as the daemon orders them."""
    rows = [("w1" if i % 2 else "w2", f"/src/{i:04d}.md", i + 1) for i in range(n)]
    return sorted(rows, key=lambda r: (r[1], r[0]))


def _run(args, daemon):
    from mempalace import cli

    with (
        patch("mempalace.cli._daemon_strict", return_value=True),
        patch("mempalace.cli._daemon_url", return_value="http://d"),
        patch("mempalace.cli._call_daemon_tool", side_effect=daemon),
        patch("mempalace.cli.MINED_DAEMON_PAGE_SIZE", 3, create=True),
    ):
        cli.cmd_mined(args)


def test_limit_zero_pages_through_every_source(capsys):
    daemon = _PagedDaemon(_rows(7))
    _run(_args(), daemon)
    out = capsys.readouterr().out
    assert all(f"/src/{i:04d}.md" in out for i in range(7))
    # 3 + 3 + 1: the short third page is the last; no fourth call.
    assert len(daemon.calls) == 3


def test_each_page_asks_limit_zero_and_page_size_and_follows_next_after():
    daemon = _PagedDaemon(_rows(6))
    _run(_args(), daemon)
    rows = _rows(6)
    assert daemon.calls[0] == {"limit": 0, "page_size": 3}
    assert daemon.calls[1] == {"limit": 0, "page_size": 3, "after": [rows[2][1], rows[2][0]]}
    assert daemon.calls[2] == {"limit": 0, "page_size": 3, "after": [rows[5][1], rows[5][0]]}
    # A full last page needs one more (empty) page to know it was the last.
    assert len(daemon.calls) == 3


def test_an_exact_multiple_of_the_page_size_lists_each_source_once(capsys):
    # review 8269499997 on #874 (nit 3): 6 sources in pages of 3. The second page is full, so a third call is made;
    # it returns nothing and next_after None, and merges as nothing.
    daemon = _PagedDaemon(_rows(6))
    _run(_args(json=True), daemon)
    data = json.loads(capsys.readouterr().out)
    assert len(daemon.calls) == 3
    assert data["pages"] == 3
    assert data["total_sources"] == 6
    listed = [
        s["source_file"] for block in data["sources_by_wing"].values() for s in block["sources"]
    ]
    assert sorted(listed) == [f"/src/{i:04d}.md" for i in range(6)]
    assert sum(block["total_drawers"] for block in data["sources_by_wing"].values()) == sum(
        range(1, 7)
    )


def test_wing_is_sent_on_every_page():
    daemon = _PagedDaemon([(w, s, n) for w, s, n in _rows(5)])
    _run(_args(wing="w1"), daemon)
    assert len(daemon.calls) == 2
    assert all(call["wing"] == "w1" for call in daemon.calls)


def test_json_is_the_merged_listing_with_totals_over_every_page(capsys):
    daemon = _PagedDaemon(_rows(7))
    _run(_args(json=True), daemon)
    data = json.loads(capsys.readouterr().out)
    assert data["total_sources"] == 7
    assert data["total_wings"] == 2
    assert data["pages"] == 3
    assert "page" not in data
    w1 = data["sources_by_wing"]["w1"]
    # by drawer count, most first, as the local --limit 0 lists them (not the pages' source_file order)
    expected_w1 = sorted((r for r in _rows(7) if r[0] == "w1"), key=lambda r: -r[2])
    assert [s["source_file"] for s in w1["sources"]] == [r[1] for r in expected_w1]
    assert w1["total_sources"] == len(expected_w1)
    assert w1["total_drawers"] == sum(r[2] for r in expected_w1)
    assert w1["truncated"] is False


def test_text_header_counts_every_page(capsys):
    daemon = _PagedDaemon(_rows(7))
    _run(_args(), daemon)
    out = capsys.readouterr().out
    w1 = [r for r in _rows(7) if r[0] == "w1"]
    assert f"WING: w1  ({len(w1)} sources, {sum(r[2] for r in w1)} drawers)" in out
    assert "more (raise --limit" not in out


# Rows whose source_file order and drawer-count order disagree, in two wings (no ties in a wing: the local
# path's tie order is the collection's read order, which nothing fixes).
_ORDER_ROWS = [("w", "/a", 1), ("v", "/b", 2), ("w", "/b", 9), ("w", "/c", 5), ("v", "/d", 7)]


class _FakeCol:
    """The local route's collection: every drawer's metadata, in one batch."""

    def __init__(self, rows):
        self.metas = [{"wing": w, "source_file": s} for w, s, n in rows for _ in range(n)]

    def get(self, limit, offset, include, where=None):
        return {"metadatas": self.metas[offset : offset + limit]}


def _run_local(args, rows):
    from mempalace import cli

    with (
        patch("mempalace.cli._daemon_strict", return_value=False),
        patch("mempalace.cli._open_drawers_or_refuse", return_value=(_FakeCol(rows), "x", None)),
    ):
        cli.cmd_mined(args)


@pytest.mark.parametrize("want_json", [False, True])
def test_paged_output_orders_like_the_local_limit_zero_output(want_json, capsys):
    # pd#506 review r1 nit a: a page comes in source_file order, not by drawer count as the local --limit 0 does
    # (and as the daemon's unpaged answer does). The CLI holds every page, so it sorts after the last one.
    rows = sorted(_ORDER_ROWS, key=lambda r: (r[1], r[0]))
    _run(_args(json=want_json), _PagedDaemon(rows))
    paged = capsys.readouterr().out
    _run_local(_args(json=want_json, palace="/p"), rows)
    local = capsys.readouterr().out
    if want_json:
        p, q = json.loads(paged), json.loads(local)
        assert list(p["sources_by_wing"]) == list(q["sources_by_wing"]) == ["v", "w"]
        for wing in ("v", "w"):
            assert [
                (s["source_file"], s["drawer_count"]) for s in p["sources_by_wing"][wing]["sources"]
            ] == [
                (s["source_file"], s["drawer_count"]) for s in q["sources_by_wing"][wing]["sources"]
            ]
        assert [s["source_file"] for s in p["sources_by_wing"]["w"]["sources"]] == [
            "/b",
            "/c",
            "/a",
        ]
    else:
        assert _listing(paged) == _listing(local)
        assert _listing(paged)[-3:] == ["        9  /b", "        5  /c", "        1  /a"]


def _listing(out: str) -> list:
    """The wing headers and source lines of a text listing, without the banner (the daemon's names its URL)."""
    return [ln for ln in out.splitlines() if ln.startswith("    ") or ln.startswith("  WING:")]


@pytest.mark.parametrize("want_json", [False, True])
def test_an_older_daemon_refusing_zero_keeps_the_old_message(want_json, capsys):
    from mempalace.cli import DaemonError

    calls = []

    def old_daemon(name, arguments):
        calls.append(arguments)
        raise DaemonError("daemon error -32602 on /mcp mempalace_mined: limit must be positive")

    with pytest.raises(SystemExit) as exc:
        _run(_args(json=want_json), old_daemon)
    assert exc.value.code == 2
    assert len(calls) == 1
    out, err = capsys.readouterr()
    text = out if want_json else err
    assert "--limit 0" in text and "--palace" in text and "palace-daemon#506" in text
    if want_json:
        assert "error" in json.loads(out)


@pytest.mark.parametrize("want_json", [False, True])
def test_a_failure_after_the_first_page_prints_no_partial_listing(want_json, capsys):
    from mempalace.cli import DaemonError

    good = _PagedDaemon(_rows(7))

    def flaky(name, arguments):
        if good.calls:
            good.calls.append(arguments)
            raise DaemonError("daemon error -32000 on /mcp mempalace_mined: statement timeout")
        return good(name, arguments)

    with pytest.raises(SystemExit) as exc:
        _run(_args(json=want_json), flaky)
    assert exc.value.code == 2
    out, err = capsys.readouterr()
    assert "/src/" not in out
    text = out if want_json else err
    assert "statement timeout" in text
    assert "page 2" in text
    if want_json:
        assert "error" in json.loads(out)


def test_a_later_invalid_params_error_is_not_read_as_an_older_daemon(capsys):
    from mempalace.cli import DaemonError

    good = _PagedDaemon(_rows(7))

    def bad_cursor(name, arguments):
        if good.calls:
            raise DaemonError("daemon error -32602 on /mcp mempalace_mined: after must be ...")
        return good(name, arguments)

    with pytest.raises(SystemExit) as exc:
        _run(_args(), bad_cursor)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "palace-daemon#506" not in err
    assert "after must be" in err


def test_a_cursor_that_does_not_move_stops_with_an_error(capsys):
    calls = []

    def stuck(name, arguments):
        calls.append(arguments)
        if len(calls) > 5:  # without the guard the CLI loops: fail here rather than hang
            raise AssertionError("the CLI kept asking for the same page")
        return _page([("w", "/a.md", 1), ("w", "/b.md", 1), ("w", "/c.md", 1)], 3)

    with pytest.raises(SystemExit) as exc:
        _run(_args(), stuck)
    assert exc.value.code == 2
    assert len(calls) == 2
    out, err = capsys.readouterr()
    assert "/a.md" not in out
    assert "next_after" in err


@pytest.mark.parametrize("want_json", [False, True])
def test_a_daemon_whose_cursor_cycles_stops_with_an_error(want_json, capsys):
    # review 8269499997 on #874 (finding 1): a cursor that comes back to one already followed (A -> B -> A) is caught
    # as well as one that repeats at once; without that the CLI pages for ever, holding every page in memory.
    calls = []
    pages = [
        [("w", "/a.md", 1), ("w", "/b.md", 1), ("w", "/c.md", 1)],
        [("w", "/d.md", 1), ("w", "/e.md", 1), ("w", "/f.md", 1)],
    ]

    def cycling(name, arguments):
        calls.append(arguments)
        if len(calls) > 6:  # without the guard the CLI loops: fail here rather than hang
            raise AssertionError("the CLI kept following a cycling cursor")
        return _page(pages[(len(calls) - 1) % 2], 3)

    with pytest.raises(SystemExit) as exc:
        _run(_args(json=want_json), cycling)
    assert exc.value.code == 2
    assert (
        len(calls) == 3
    )  # A, then B, then A again: stopped on the first cursor it had already followed
    out, err = capsys.readouterr()
    assert "/a.md" not in out
    assert "next_after" in (out if want_json else err)


def test_a_daemon_that_answers_without_a_page_block_is_one_whole_listing(capsys):
    calls = []
    whole = _page([("w", "/a.md", 2), ("w", "/b.md", 1)], 99)
    del whole["page"]

    def unpaged(name, arguments):
        calls.append(arguments)
        return whole

    _run(_args(), unpaged)
    assert len(calls) == 1
    out = capsys.readouterr().out
    assert "/a.md" in out and "/b.md" in out


def test_a_positive_limit_still_sends_no_page_size():
    calls = []

    def daemon(name, arguments):
        calls.append(arguments)
        return {"sources_by_wing": {}, "wing_filter": None, "total_wings": 0, "total_sources": 0}

    _run(_args(limit=5), daemon)
    assert calls == [{"limit": 5}]


def test_the_page_size_is_within_the_daemon_cap():
    from mempalace import cli

    # palace-daemon#506 MINED_PAGE_MAX: a page_size above it is refused (-32602).
    assert 1 <= cli.MINED_DAEMON_PAGE_SIZE <= 5000


# review 5112430422 on #874: a reply after a valid first page that is empty ({}: the daemon's content was empty) or an
# error payload ended paging and printed the pages before it as the whole listing, exit 0. Every reply is checked now.
_LATER_BAD = {
    "empty": {},
    "not-an-object": ["x"],
    "error-payload": {"error": "mined failed: statement timeout"},
    "no-listing": {"wing_filter": None, "page": {"size": 3, "returned": 0, "next_after": None}},
    "no-page-block": {"sources_by_wing": {}, "wing_filter": None},
    "page-without-next_after": {"sources_by_wing": {}, "wing_filter": None, "page": {"size": 3}},
    "page-not-a-dict": {"sources_by_wing": {}, "wing_filter": None, "page": [3, 0]},
}


@pytest.mark.parametrize("want_json", [False, True])
@pytest.mark.parametrize("kind", sorted(_LATER_BAD))
def test_a_bad_reply_after_a_valid_first_page_is_an_error_not_the_end(kind, want_json, capsys):
    good = _PagedDaemon(_rows(7))
    calls = []

    def later_bad(name, arguments):
        calls.append(arguments)
        if len(calls) == 1:
            return good(name, arguments)
        return json.loads(json.dumps(_LATER_BAD[kind]))

    with pytest.raises(SystemExit) as exc:
        _run(_args(json=want_json), later_bad)
    assert exc.value.code == 2
    assert len(calls) == 2
    out, err = capsys.readouterr()
    assert "/src/" not in out
    text = out if want_json else err
    assert "page 2" in text
    if kind == "error-payload":
        assert "statement timeout" in text
    if kind == "empty":
        assert "reply was empty" in text
    if kind == "not-an-object":
        assert "not an object" in text
    if want_json:
        doc = json.loads(out)
        assert "error" in doc and "sources_by_wing" not in doc


_FIRST_BAD = {
    "empty": {},
    "not-an-object": ["x"],
    "error-payload": {"error": "mined failed: statement timeout"},
    "no-listing": {"wing_filter": None, "total_sources": 0},
    "page-without-next_after": {"sources_by_wing": {}, "wing_filter": None, "page": {"size": 3}},
}


@pytest.mark.parametrize("want_json", [False, True])
@pytest.mark.parametrize("kind", sorted(_FIRST_BAD))
def test_a_bad_first_reply_is_an_error_not_an_empty_whole_listing(kind, want_json, capsys):
    calls = []

    def first_bad(name, arguments):
        calls.append(arguments)
        return json.loads(json.dumps(_FIRST_BAD[kind]))

    with pytest.raises(SystemExit) as exc:
        _run(_args(json=want_json), first_bad)
    assert exc.value.code == 2
    assert len(calls) == 1
    out, err = capsys.readouterr()
    text = out if want_json else err
    assert "page 1" in text
    if kind == "error-payload":
        assert "statement timeout" in text
    if kind == "empty":
        assert "reply was empty" in text
    if kind == "not-an-object":
        assert "not an object" in text
    if want_json:
        doc = json.loads(out)
        assert "error" in doc and "sources_by_wing" not in doc
    else:
        assert "0 sources" not in out and "Mined sources" not in out


# A wing block, a source entry or a total of a shape the daemon never sends (palace-daemon's mempalace_mined: each
# block a dict whose sources is a list of dicts, with integer totals) is an error with the page named, never a
# traceback (AttributeError/TypeError, exit 1) and never a listing that silently disagrees with its totals.
_GOOD_SOURCE = {"source_file": "/bad/a.md", "drawer_count": 2, "max_source_mtime": None}
_BAD_BLOCKS = {
    "block-not-an-object": (["bad"], "not an object"),
    "block-null": (None, "not an object"),
    "sources-missing": (
        {"total_sources": 3, "total_drawers": 5, "truncated": False},
        "no sources list",
    ),
    "sources-not-a-list": (
        {"sources": "a.md", "total_sources": 1, "total_drawers": 2},
        "no sources list",
    ),
    "source-not-an-object": (
        {"sources": ["a.md"], "total_sources": 1, "total_drawers": 2},
        "not an object",
    ),
    "drawer_count-not-an-integer": (
        {
            "sources": [{**_GOOD_SOURCE, "drawer_count": "2"}],
            "total_sources": 1,
            "total_drawers": 2,
        },
        "drawer_count is not an integer",
    ),
    "drawer_count-a-bool": (
        {
            "sources": [{**_GOOD_SOURCE, "drawer_count": True}],
            "total_sources": 1,
            "total_drawers": 2,
        },
        "drawer_count is not an integer",
    ),
    "total_sources-not-an-integer": (
        {"sources": [_GOOD_SOURCE], "total_sources": "1", "total_drawers": 2},
        "total_sources is not an integer",
    ),
    "total_drawers-not-an-integer": (
        {"sources": [_GOOD_SOURCE], "total_sources": 1, "total_drawers": 2.5},
        "total_drawers is not an integer",
    ),
    "total-a-bool": (
        {"sources": [_GOOD_SOURCE], "total_sources": True, "total_drawers": 2},
        "total_sources is not an integer",
    ),
}


@pytest.mark.parametrize("want_json", [False, True])
@pytest.mark.parametrize("bad_page", [1, 2])
@pytest.mark.parametrize("kind", sorted(_BAD_BLOCKS))
def test_a_wing_block_of_the_wrong_shape_is_an_error_naming_its_page(
    kind, bad_page, want_json, capsys
):
    good = _PagedDaemon(_rows(7))
    block, says = _BAD_BLOCKS[kind]
    calls = []

    def bad_block(name, arguments):
        calls.append(arguments)
        if len(calls) < bad_page:
            return good(name, arguments)
        return {
            # a good wing first, so a check that stops at the first block does not pass
            "sources_by_wing": {
                "w0": {"sources": [_GOOD_SOURCE], "total_sources": 1, "total_drawers": 2},
                "w9": json.loads(json.dumps(block)),
            },
            "wing_filter": None,
            "page": {"size": 3, "returned": 1, "next_after": None},
        }

    with pytest.raises(SystemExit) as exc:
        _run(_args(json=want_json), bad_block)
    assert exc.value.code == 2
    assert len(calls) == bad_page
    out, err = capsys.readouterr()
    assert "/src/" not in out and "/bad/" not in out, "nothing of any page is printed"
    text = out if want_json else err
    assert f"page {bad_page}" in text
    assert "'w9'" in text and says in text, text
    if want_json:
        doc = json.loads(out)
        assert "error" in doc and "sources_by_wing" not in doc


def test_the_fake_pages_have_the_shape_the_checks_accept(capsys):
    """Control: the fake's own pages pass every block check, so a red above is the bad block."""
    _run(_args(json=True), _PagedDaemon(_rows(7)))
    assert json.loads(capsys.readouterr().out)["total_sources"] == 7
