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


def test_a_key_of_exactly_512_characters_is_taken_and_513_refused(
    monkeypatch, config, palace_path, kg
):
    _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    ok = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k" * 512)
    assert ok["success"] is True, ok
    over = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k" * 513)
    assert over["success"] is False and "idempotency_key" in over["error"]


def test_a_padded_key_is_the_same_key_stripped(monkeypatch, config, palace_path, kg):
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    first = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="k-pad")
    second = tool_diary_write(agent_name="a", entry="x", wing="w", idempotency_key="  k-pad \n")
    assert second["success"] is True and second.get("duplicate") is True
    assert second["entry_id"] == first["entry_id"]
    assert _rows_with_key(col, "k-pad") == [first["entry_id"]]
    # 510 characters and padding: the length is the stripped key's
    long = tool_diary_write(
        agent_name="a", entry="y", wing="w", idempotency_key="p" * 510 + "     "
    )
    assert long["success"] is True, long


def test_the_same_key_with_a_different_entry_is_refused_and_files_nothing(
    monkeypatch, config, palace_path, kg
):
    """nebula r1 finding 1 on #843: two agents writing to one explicit wing under one key. The second entry was
    answered ``duplicate: true`` and dropped without a word. A key names ONE entry: a different entry under it is
    refused with a named error, so the caller keeps it (palace-daemon's hook spools a failed write) instead of
    losing it."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    a = tool_diary_write(
        agent_name="a", entry="agent a's entry", wing="w", idempotency_key="k-clash"
    )
    b = tool_diary_write(
        agent_name="b", entry="agent b's entry", wing="w", idempotency_key="k-clash"
    )
    assert a["success"] is True
    assert b["success"] is False, b
    assert not b.get("duplicate")
    assert "idempotency_key" in b["error"] and "different entry" in b["error"]
    assert _rows_with_key(col, "k-clash") == [a["entry_id"]]
    # the first entry is untouched, and its own resend is still a duplicate
    again = tool_diary_write(
        agent_name="a", entry="agent a's entry", wing="w", idempotency_key="k-clash"
    )
    assert again["success"] is True and again.get("duplicate") is True


def test_the_same_key_short_then_chunked_or_chunked_then_short_is_refused(
    monkeypatch, config, palace_path, kg
):
    """nebula r1 finding 2: a short entry files one row under the key's id, a long one ``_chunk_`` rows: under one
    key they did not meet, and both were filed. Either order is now refused."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    short = tool_diary_write(agent_name="a", entry="short", wing="w", idempotency_key="k-shape-1")
    long = tool_diary_write(agent_name="a", entry="Q" * 5000, wing="w", idempotency_key="k-shape-1")
    assert short["success"] is True and long["success"] is False, long
    assert _rows_with_key(col, "k-shape-1") == [short["entry_id"]]

    big = tool_diary_write(agent_name="a", entry="R" * 5000, wing="w", idempotency_key="k-shape-2")
    small = tool_diary_write(agent_name="a", entry="small", wing="w", idempotency_key="k-shape-2")
    assert big["success"] is True and big["chunks"] > 1
    assert small["success"] is False, small
    assert sorted(_rows_with_key(col, "k-shape-2")) == sorted(big["chunk_ids"])


def _racing_collection(monkeypatch):
    """Another process files a different entry under the same key between this write's check and its add, and the
    backend keeps the first row (postgres: ``ON CONFLICT (id) DO NOTHING``): this add files nothing, silently."""
    from mempalace import mcp_server

    real = mcp_server._get_collection

    class _Racer:
        def __init__(self, col):
            self._col = col

        def __getattr__(self, name):
            return getattr(self._col, name)

        def add(self, *a, **kw):
            ids = list(kw.get("ids") or [])
            metas = [dict(m, idempotency_entry_sha256="0" * 64) for m in kw.get("metadatas") or []]
            self._col.add(
                ids=ids, documents=["the other writer's entry"] * len(ids), metadatas=metas
            )
            # ours meets the other's row on the id and is skipped, as postgres' add() does

    def _raced(*a, **kw):
        col = real(*a, **kw)
        return _Racer(col) if col else col

    monkeypatch.setattr(mcp_server, "_get_collection", _raced)


def test_a_different_entry_filed_between_the_check_and_the_add_is_refused(
    monkeypatch, config, palace_path, kg
):
    """CodeRabbit 5081337376 on #843: two writers with different entries under one key both pass the check; the
    backend keeps the first row and skips the second, which was answered success. The stored row is read back."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    _racing_collection(monkeypatch)
    r = tool_diary_write(agent_name="a", entry="my own entry", wing="w", idempotency_key="k-race")
    assert r["success"] is False, r
    assert "idempotency_key" in r["error"] and "different entry" in r["error"], r
    got = col.get(where={"idempotency_key": "k-race"}, include=["documents"])
    docs = got["documents"] if isinstance(got, dict) else got.documents
    assert docs == ["the other writer's entry"]


def _chunk_size(monkeypatch, config, n):
    monkeypatch.setattr(type(config), "chunk_size", property(lambda _s: n))


def test_a_replay_under_another_chunk_layout_is_refused(monkeypatch, config, palace_path, kg):
    """CodeRabbit 5081337382 on #843: a same-key row with the same entry was taken at an id outside the planned
    layout (one row, then chunks after chunk_size 1000 -> 800), so the entry was filed again beside it; a grown
    chunk count added one chunk with another split_total and then answered duplicate. Both refuse, naming the
    layout, and file nothing."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.chunk_split import storage_chunks
    from mempalace.mcp_server import tool_diary_write

    entry = "word " * 180  # 900 characters: one row at 1000, chunks at 800
    _chunk_size(monkeypatch, config, 1000)
    first = tool_diary_write(agent_name="a", entry=entry, wing="w", idempotency_key="k-lay-1")
    assert first["success"] is True and first["chunks"] == 1
    _chunk_size(monkeypatch, config, 800)
    again = tool_diary_write(agent_name="a", entry=entry, wing="w", idempotency_key="k-lay-1")
    assert again["success"] is False and not again.get("duplicate"), again
    assert "layout" in again["error"], again
    assert _rows_with_key(col, "k-lay-1") == [first["entry_id"]]

    big = "word " * 520  # 2600 characters
    assert len(storage_chunks(big, 1000)) != len(
        storage_chunks(big, 800)
    )  # the shape this case needs
    for before, after, key in ((1000, 800, "k-lay-2"), (800, 1000, "k-lay-3")):
        _chunk_size(monkeypatch, config, before)
        one = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key=key)
        assert one["success"] is True and one["chunks"] > 1
        _chunk_size(monkeypatch, config, after)
        two = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key=key)
        assert two["success"] is False and not two.get("duplicate"), (before, after, two)
        assert "layout" in two["error"], two
        assert sorted(_rows_with_key(col, key)) == sorted(one["chunk_ids"]), (before, after)


def test_a_replay_as_one_row_of_an_entry_filed_as_chunks_is_refused(
    monkeypatch, config, palace_path, kg
):
    """The other direction of CodeRabbit 5081337382: chunks at chunk_size 800, the replay at 1000 plans one row.
    Its plan has no split to compare, so the chunk row outside it is what refuses; the row was filed beside them."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    entry = "word " * 180  # 900 characters: chunks at 800, one row at 1000
    _chunk_size(monkeypatch, config, 800)
    first = tool_diary_write(agent_name="a", entry=entry, wing="w", idempotency_key="k-lay-4")
    assert first["success"] is True and first["chunks"] > 1
    _chunk_size(monkeypatch, config, 1000)
    again = tool_diary_write(agent_name="a", entry=entry, wing="w", idempotency_key="k-lay-4")
    assert again["success"] is False and not again.get("duplicate"), again
    assert "layout" in again["error"], again
    assert sorted(_rows_with_key(col, "k-lay-4")) == sorted(first["chunk_ids"])


def test_control_a_replay_in_the_same_layout_is_still_a_duplicate(
    monkeypatch, config, palace_path, kg
):
    _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    _chunk_size(monkeypatch, config, 800)
    big = "word " * 520
    one = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-same")
    two = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-same")
    assert one["success"] is True and two["success"] is True and two.get("duplicate") is True


def test_a_partial_replay_with_the_same_chunk_count_but_other_boundaries_is_refused(
    monkeypatch, config, palace_path, kg
):
    """CodeRabbit 5086662366 on #843: equal split_totals do not make equal layouts. 2600 characters split in three at
    chunk_size 1000 and at 900, on other boundaries. With the last chunk gone, the replay at 900 filled it from its
    own boundaries beside the 1000-split rows (the read-back then raised, but the row stayed, and the next retry
    answered duplicate). The filed rows are compared with this write's chunks before a gap is filled."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.chunk_split import storage_chunks
    from mempalace.mcp_server import tool_diary_write

    big = "word " * 520
    assert len(storage_chunks(big, 1000)) == len(
        storage_chunks(big, 900)
    )  # the shape this case needs
    assert storage_chunks(big, 1000) != storage_chunks(big, 900)
    _chunk_size(monkeypatch, config, 1000)
    first = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-bound")
    assert first["success"] is True and first["chunks"] > 1
    col.delete(ids=[first["chunk_ids"][-1]])
    kept = sorted(first["chunk_ids"][:-1])
    _chunk_size(monkeypatch, config, 900)
    again = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-bound")
    assert again["success"] is False and not again.get("duplicate"), again
    assert "layout" in again["error"], again
    assert sorted(_rows_with_key(col, "k-bound")) == kept, "a row was filed from other boundaries"
    # the same layout still fills its own gap
    _chunk_size(monkeypatch, config, 1000)
    third = tool_diary_write(agent_name="a", entry=big, wing="w", idempotency_key="k-bound")
    assert third["success"] is True and not third.get("duplicate"), third
    assert sorted(_rows_with_key(col, "k-bound")) == sorted(first["chunk_ids"])


def test_a_short_and_a_chunked_write_racing_under_one_key_file_one_entry(
    monkeypatch, config, palace_path, kg
):
    """CodeRabbit 5086662374 on #843: a short write and a chunked one under one key use different ids, so both
    passed the check and both were filed. Keyed writes under one key are serialized from the check to the read-back:
    the second waits, then finds the first and is refused."""
    import threading

    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace import mcp_server
    from mempalace.mcp_server import tool_diary_write

    real = mcp_server._get_collection
    in_add, release = threading.Event(), threading.Event()

    class _Held:
        def __init__(self, c):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def add(self, *a, **kw):
            if threading.current_thread().name == "short-writer":
                in_add.set()
                release.wait(10)
            return self._c.add(*a, **kw)

    def _held(*a, **kw):
        c = real(*a, **kw)
        return _Held(c) if c else c

    monkeypatch.setattr(mcp_server, "_get_collection", _held)
    _chunk_size(monkeypatch, config, 1000)
    out = {}
    long_done = threading.Event()

    def short():
        out["short"] = tool_diary_write(
            agent_name="a", entry="a short entry", wing="w", idempotency_key="k-race2"
        )

    def chunked():
        out["long"] = tool_diary_write(
            agent_name="b", entry="word " * 520, wing="w", idempotency_key="k-race2"
        )
        long_done.set()

    t1 = threading.Thread(target=short, name="short-writer")
    t1.start()
    try:
        assert in_add.wait(10), "the short write never reached its add"
        t2 = threading.Thread(target=chunked, name="chunked-writer")
        t2.start()
        waited = not long_done.wait(1.0)
    finally:
        release.set()
    t1.join(20)
    t2.join(20)
    assert waited, "the chunked write filed while the short one was between its check and its add"
    assert out["short"]["success"] is True, out
    assert out["long"]["success"] is False and "different entry" in out["long"]["error"], out
    assert _rows_with_key(col, "k-race2") == [out["short"]["entry_id"]]


_LOCK_PROBE = """
import sys
from mempalace.palace import MineAlreadyRunning, mine_palace_lock

try:
    with mine_palace_lock(sys.argv[1]):
        print("acquired")
except MineAlreadyRunning:
    print("refused")
"""


def test_another_process_cannot_write_while_a_keyed_write_is_between_its_check_and_its_add(
    monkeypatch, config, palace_path, kg
):
    """nebula on #843 (mutant D2): the key lock serializes this process's threads only. Across processes a keyed
    write holds the palace lock from its check to its read-back, so another process (another MCP server, a mine)
    cannot file under the key meanwhile. col.add takes the palace lock too, but only for the add itself: without the
    outer lock the window between the check and the add was open to another process."""
    import os
    import subprocess
    import sys
    import threading

    import mempalace

    _setup(monkeypatch, config, palace_path, kg)
    from mempalace import mcp_server
    from mempalace.mcp_server import tool_diary_write

    real = mcp_server._get_collection
    in_add, release = threading.Event(), threading.Event()

    class _Held:
        def __init__(self, c):
            self._c = c

        def __getattr__(self, name):
            return getattr(self._c, name)

        def add(self, *a, **kw):
            in_add.set()
            release.wait(30)
            return self._c.add(*a, **kw)

    def _held(*a, **kw):
        c = real(*a, **kw)
        return _Held(c) if c else c

    monkeypatch.setattr(mcp_server, "_get_collection", _held)
    out = {}

    def write():
        out["w"] = tool_diary_write(
            agent_name="a", entry="a short entry", wing="w", idempotency_key="k-proc"
        )

    t = threading.Thread(target=write, name="keyed-writer")
    t.start()
    try:
        assert in_add.wait(10), "the keyed write never reached its add"
        root = os.path.dirname(os.path.dirname(os.path.abspath(mempalace.__file__)))
        probe = subprocess.run(
            [sys.executable, "-c", _LOCK_PROBE, palace_path],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        release.set()
    t.join(20)
    assert probe.returncode == 0, probe.stderr[-2000:]
    assert probe.stdout.strip() == "refused", (
        "another process took the palace lock while a keyed write was between its check and its add"
    )
    assert out["w"]["success"] is True, out


def test_a_name_the_sanitizer_rejects_is_answered_and_files_nothing(
    monkeypatch, config, palace_path, kg
):
    """The input checks moved into _diary_clean_inputs (the C901 split on #843): a rejected name is still the
    answer, with or without a key, and nothing is filed."""
    col = _setup(monkeypatch, config, palace_path, kg)
    from mempalace.mcp_server import tool_diary_write

    for kw, field in (
        ({"agent_name": ""}, "agent_name"),
        ({"agent_name": "a", "topic": ""}, "topic"),
    ):
        for key in ("", "k-bad-name"):
            got = tool_diary_write(entry="an entry", wing="w", idempotency_key=key, **kw)
            assert got["success"] is False and field in got["error"], (kw, key, got)
    assert _rows_with_key(col, "k-bad-name") == []
