"""diary_write files an ``idempotency_key`` once (palace-daemon Flow 60c93fdc).

The entry id is made here from the server's clock, so a client whose write timed out cannot look its write up by id and
a resend files the entry a second time. palace-daemon's hook now names each write with a key of its own (session,
trigger, its own timestamp) and replays a failed or timed-out write under the same key. The tool derives the entry's id
from the key and keeps the key in the drawer's metadata; a write whose rows are all filed answers success with that id
and writes nothing, and one with a row missing files only that row.
"""

from _mcp_server_helpers import (
    _get_collection,
    _patch_mcp_server,
)


def _rows_with_key(col, key):
    got = col.get(where={"idempotency_key": key}, include=["metadatas"])
    ids = got["ids"] if isinstance(got, dict) else got.ids
    return list(ids)


def _spy_collection(monkeypatch):
    """Record the tool's own collection calls: ``calls`` gets ``("get", where)`` and ``("add", ids)`` entries."""
    from mempalace import mcp_server

    real = mcp_server._get_collection
    calls = []

    class _Spy:
        def __init__(self, col):
            self._col = col

        def __getattr__(self, name):
            return getattr(self._col, name)

        def get(self, *a, **kw):
            calls.append(("get", kw.get("where")))
            return self._col.get(*a, **kw)

        def add(self, *a, **kw):
            calls.append(("add", list(kw.get("ids") or [])))
            return self._col.add(*a, **kw)

    def _spied(*a, **kw):
        col = real(*a, **kw)
        return _Spy(col) if col else col

    monkeypatch.setattr(mcp_server, "_get_collection", _spied)
    return calls


def _setup(monkeypatch, config, palace_path, kg):
    _patch_mcp_server(monkeypatch, config, kg)
    _client, col = _get_collection(palace_path, create=True)
    del _client
    return col


def test_a_second_write_under_the_same_key_files_nothing(monkeypatch, config, palace_path, kg):
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    key = "sess-1|stop|2026-12-27T21:43:00.000001"
    first = tool_diary_write(
        agent_name="claude-code",
        entry="AUTO-SAVE:sess-1|12.msgs",
        topic="checkpoint",
        wing="w",
        idempotency_key=key,
    )
    second = tool_diary_write(
        agent_name="claude-code",
        entry="AUTO-SAVE:sess-1|12.msgs",
        topic="checkpoint",
        wing="w",
        idempotency_key=key,
    )
    assert first["success"] is True and second["success"] is True
    assert second["entry_id"] == first["entry_id"]
    assert second.get("duplicate") is True
    assert not first.get("duplicate")
    assert _rows_with_key(col, key) == [first["entry_id"]]


def test_the_key_is_kept_in_the_drawers_metadata(monkeypatch, config, palace_path, kg):
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    written = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k-meta")
    got = col.get(ids=[written["entry_id"]], include=["metadatas"])
    metas = got["metadatas"] if isinstance(got, dict) else got.metadatas
    assert metas[0]["idempotency_key"] == "k-meta"


def test_a_chunked_entry_replayed_answers_its_logical_id_and_files_no_second_group(
    monkeypatch, config, palace_path, kg
):
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    big = "Z" * 5000
    first = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-big")
    assert first["chunks"] > 1
    second = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-big")
    assert second["success"] is True and second.get("duplicate") is True
    assert second["entry_id"] == first["entry_id"], (
        "a replay answers the logical id, not one chunk's id"
    )
    assert sorted(_rows_with_key(col, "k-big")) == sorted(first["chunk_ids"])


def test_control_different_keys_file_two_entries(monkeypatch, config, palace_path, kg):
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    a = tool_diary_write(agent_name="a", entry="same text", wing="w", idempotency_key="k-1")
    b = tool_diary_write(agent_name="a", entry="same text", wing="w", idempotency_key="k-2")
    assert a["entry_id"] != b["entry_id"]
    assert len(_rows_with_key(col, "k-1")) == 1 and len(_rows_with_key(col, "k-2")) == 1


def test_control_no_key_writes_every_time_as_before(monkeypatch, config, palace_path, kg):
    _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    a = tool_diary_write(agent_name="a", entry="same text", wing="w")
    b = tool_diary_write(agent_name="a", entry="same text", wing="w")
    assert a["success"] is True and b["success"] is True
    assert a["entry_id"] != b["entry_id"]
    assert not a.get("duplicate") and not b.get("duplicate")


def test_an_overlong_key_is_refused(monkeypatch, config, palace_path, kg):
    _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    out = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k" * 513)
    assert out["success"] is False
    assert "idempotency_key" in out["error"]


def test_the_schema_declares_the_key_so_dispatch_does_not_refuse_it():
    from mempalace import mcp_server

    props = mcp_server.TOOLS["mempalace_diary_write"]["input_schema"]["properties"]
    assert props["idempotency_key"]["type"] == "string"


def test_a_keyed_write_finds_its_rows_by_id_never_by_a_metadata_filter(
    monkeypatch, config, palace_path, kg
):
    """On postgres no index serves ``metadata->>'idempotency_key'``: a lookup by that filter would scan the drawers
    table on every keyed write. The key names the entry's id instead, and the check reads by id."""
    _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    calls = _spy_collection(monkeypatch)
    first = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k-pk")
    second = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k-pk")
    assert second.get("duplicate") is True and second["entry_id"] == first["entry_id"]
    wheres = [arg for kind, arg in calls if kind == "get"]
    assert wheres, "the spy saw no read: it is not on the tool's collection"
    assert not [w for w in wheres if w and "idempotency_key" in str(w)], wheres


def test_a_replay_of_a_partly_filed_entry_files_only_the_missing_rows(
    monkeypatch, config, palace_path, kg
):
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    big = "Y" * 5000
    first = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-part")
    assert first["chunks"] > 1
    col.delete(ids=[first["chunk_ids"][-1]])
    calls = _spy_collection(monkeypatch)
    second = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-part")
    assert second["success"] is True and not second.get("duplicate")
    assert [ids for kind, ids in calls if kind == "add"] == [[first["chunk_ids"][-1]]], (
        "filed rows were sent again"
    )
    assert second["entry_id"] == first["entry_id"]
    assert sorted(_rows_with_key(col, "k-part")) == sorted(first["chunk_ids"])
