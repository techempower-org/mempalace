"""One ``filed_at`` convention, and a window that reads both forms (mempalace#506).

Production held 915,562 naive local ``filed_at`` values and 5,474 UTC ones (``...Z``), plus ``...+00:00`` from
``diary_ingest``. The window dropped the offset and compared the UTC digits as if they were local, so a UTC drawer sat
up to 8 h out of place. The convention is naive local (``filed_at_now`` / ``to_filed_at``); a UTC value already
stored is read as the instant it names. The zone is pinned so the expected values do not depend on the host.
"""

from __future__ import annotations

import ast
import time
from datetime import datetime
from pathlib import Path

import pytest

from mempalace import date_window as dw

PACKAGE = Path(dw.__file__).resolve().parent


@pytest.fixture
def pacific(monkeypatch):
    """The palace host's zone in the issue: PDT (UTC-7) in July, PST (UTC-8) in January."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_utc_row_and_a_local_row_for_the_same_hour_both_fall_in_the_window(pacific):
    since, before = datetime(2026, 7, 7, 15, 0), datetime(2026, 7, 7, 16, 0)
    assert dw.filed_at_in_window("2026-07-07T15:33:54.926000", since, before)  # local
    assert dw.filed_at_in_window("2026-07-07T22:33:54.926Z", since, before)  # 15:33 PDT
    assert dw.filed_at_in_window("2026-07-07T22:33:54.926000+00:00", since, before)


def test_a_utc_row_is_not_matched_on_its_utc_digits(pacific):
    since, before = datetime(2026, 7, 7, 18, 0), datetime(2026, 7, 7, 19, 0)
    assert not dw.filed_at_in_window("2026-07-07T18:21:00Z", since, before), "11:21 PDT"
    assert dw.filed_at_in_window("2026-07-08T01:21:00Z", since, before), (
        "18:21 PDT, the next UTC day"
    )


def test_winter_utc_rows_use_the_winter_offset(pacific):
    since = datetime(2026, 1, 5)
    assert dw.filed_at_in_window("2026-01-05T08:00:00+00:00", since, None), "00:00 PST"
    assert not dw.filed_at_in_window("2026-01-05T07:59:59+00:00", since, None), (
        "23:59:59 PST the day before"
    )


def test_to_filed_at_puts_an_external_time_in_the_convention(pacific):
    assert dw.to_filed_at("2026-07-07T22:33:54.926Z") == "2026-07-07T15:33:54.926000"
    assert dw.to_filed_at("2026-01-05T08:00:00+00:00") == "2026-01-05T00:00:00"
    assert dw.to_filed_at("2026-07-07T15:33:54") == "2026-07-07T15:33:54", (
        "naive is kept as written"
    )
    assert dw.to_filed_at("") == "" and dw.to_filed_at("not-a-time") == "not-a-time"


def test_filed_at_now_is_naive_local():
    value = dw.filed_at_now()
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is None and not value.endswith("Z")
    assert abs((parsed - datetime.now()).total_seconds()) < 60


def test_the_sql_day_narrowing_is_wide_enough_for_a_utc_row(pacific):
    """sqlite_bm25 narrows on the date text before the exact Python check. 2026-07-08T01:21Z is 18:21 on 07-07 PDT:
    a narrowing of [07-07, 07-08) would drop it before the window ever saw it."""
    from mempalace.searcher.sqlite_bm25 import _window_sql_prefilters

    since, before = datetime(2026, 7, 7, 18, 0), datetime(2026, 7, 7, 19, 0)
    bounds = dict((op, b) for op, b in _window_sql_prefilters(since, before))
    for text in ("2026-07-08T01:21:00Z", "2026-07-07T18:21:00"):
        assert text >= bounds[">="] and text < bounds["<"], (text, bounds)
    floor = _window_sql_prefilters(datetime.min, None)
    assert floor == [], "no day before the calendar floor to narrow to"


def test_mine_sessions_stores_the_transcript_time_in_the_convention(tmp_path, monkeypatch, pacific):
    """The session manifest copied the transcript's first timestamp (``...Z``) into ``filed_at``: the 5,474 UTC
    production rows are these drawers (``drawer_<wing>_sessions_...``)."""
    import json

    import mempalace.mcp_server as mcp_server
    from mempalace.convo_miner import mine_sessions

    stored = []

    class _Col:
        def upsert(self, ids, documents, metadatas):
            stored.extend(metadatas)

    monkeypatch.setattr(mcp_server, "_get_collection", lambda create=False: _Col())
    line = {
        "cwd": "/w",
        "timestamp": "2026-07-07T22:33:54.926Z",
        "message": {"role": "user", "content": [{"type": "text", "text": "hello"}]},
    }
    (tmp_path / "s1.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    mine_sessions(str(tmp_path), str(tmp_path / "palace"), wing="w")
    assert [m["filed_at"] for m in stored] == ["2026-07-07T15:33:54.926000"]
    assert stored[0]["started_at"] == "2026-07-07T22:33:54.926Z", (
        "the transcript's own field stays verbatim"
    )


def _utc_filed_at_writers() -> list[str]:
    """``"filed_at": <expr>`` and ``filed_at = <expr>`` sites whose value reads a UTC clock, directly or through a
    name assigned in the same function."""
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                continue
            assigned = {}
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            assigned[t.id] = ast.get_source_segment(src, node.value) or ""
            for node in ast.walk(fn):
                values = []
                if isinstance(node, ast.Dict):
                    values = [
                        v
                        for k, v in zip(node.keys, node.values)
                        if isinstance(k, ast.Constant) and k.value == "filed_at"
                    ]
                elif isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "filed_at" for t in node.targets
                ):
                    values = [node.value]
                for v in values:
                    text = ast.get_source_segment(src, v) or ""
                    if isinstance(v, ast.Name):
                        text += " " + assigned.get(v.id, "")
                    if "utc" in text.lower():
                        found.append(f"{path.relative_to(PACKAGE)}:{v.lineno}")
    return sorted(set(found))


def test_no_writer_stamps_filed_at_from_a_utc_clock():
    assert _utc_filed_at_writers() == []
