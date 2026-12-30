"""Live test of the gateway runner's Postgres path against a scratch AGE database.

Gate: ``TEST_POSTGRES_DSN`` must point at a SCRATCH database with the ``age`` extension available.
The test creates its own tables and graph and drops them at the end. The gateway is a stub: no
network calls are made.

It covers claiming (only rows at or after the cutoff, newest first, never a skip wing),
ownership-guarded marks and releases, tagged AGE writes through the worker's write path, and a
rollback that counts and then deletes only the tagged edges.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

# An empty value counts as unset: psycopg.connect("") would fall back to libpq's defaults and PG* variables,
# whatever server those reach, and the fixture creates the age extension before its scratch check.
DSN = os.environ.get("TEST_POSTGRES_DSN") or None

GRAPH = "mempalace_kg"

# CI's test-postgres job sets it to "1": there a missing database, or one these tests cannot use, is a
# failure, not a skip.
REQUIRE_ENV = "MEMPALACE_REQUIRE_GATEWAY_LIVE"


@pytest.fixture(autouse=True)
def _needs_dsn():
    """Skip without TEST_POSTGRES_DSN; fail where the tests are required."""
    if DSN is not None:
        return
    if os.environ.get(REQUIRE_ENV) == "1":
        pytest.fail(f"{REQUIRE_ENV}=1 but TEST_POSTGRES_DSN is not set")
    pytest.skip("set TEST_POSTGRES_DSN (scratch AGE database) to run")


def not_scratch(graph, tables):
    """Skip on a database that is in use; fail where the tests are required."""
    why = f"not a scratch database (graph={bool(graph)}, tables={tables})"
    if os.environ.get(REQUIRE_ENV) == "1":
        pytest.fail(f"{why}: run this file before any that creates palace tables or the graph")
    pytest.skip(why)


def _sql(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        try:
            return cur.fetchall()
        except Exception:  # noqa: BLE001
            return None


@pytest.fixture()
def scratch(tmp_path, request):
    """Creates the graph and both tables, and drops exactly what it created. Refuses a database
    that already has any of them: this fixture never reuses, and so never drops, existing data."""
    import psycopg

    from mempalace.kg_writethrough import _ensure_extraction_queue_table

    conn = psycopg.connect(DSN, autocommit=True)
    request.addfinalizer(conn.close)
    _sql(conn, "CREATE EXTENSION IF NOT EXISTS age")
    _sql(conn, "LOAD 'age'")
    _sql(conn, 'SET search_path = ag_catalog, "$user", public')
    graph = _sql(conn, "SELECT count(*) FROM ag_catalog.ag_graph WHERE name = %s", (GRAPH,))[0][0]
    tables = [
        t
        for t in (
            "mempalace_drawers",
            "mempalace_kg_extraction_queue",
            "mempalace_kg_gateway_rollbacks",
        )
        if _sql(conn, "SELECT to_regclass(%s)", (f"public.{t}",))[0][0] is not None
    ]
    if graph or tables:
        not_scratch(graph, tables)
    # register each drop as its object is created, so a failure part-way still cleans up
    _sql(conn, f"SELECT create_graph('{GRAPH}')")
    request.addfinalizer(lambda: _sql(conn, f"SELECT drop_graph('{GRAPH}', true)"))
    _sql(
        conn,
        "CREATE TABLE public.mempalace_drawers (id TEXT PRIMARY KEY, document TEXT, metadata JSONB, "
        "wing TEXT, room TEXT)",
    )
    request.addfinalizer(lambda: _sql(conn, "DROP TABLE IF EXISTS public.mempalace_drawers"))
    _sql(conn, 'SET search_path = public, ag_catalog, "$user"')  # the queue table lives in public
    request.addfinalizer(
        lambda: _sql(conn, "DROP TABLE IF EXISTS public.mempalace_kg_extraction_queue")
    )
    # a committed rollback creates it (xreview r1 on #813): dropped with the rest
    request.addfinalizer(
        lambda: _sql(conn, "DROP TABLE IF EXISTS public.mempalace_kg_gateway_rollbacks")
    )
    _ensure_extraction_queue_table(conn)
    _sql(conn, 'SET search_path = ag_catalog, "$user", public')
    return conn


def _seed(conn, cutoff: datetime):
    rows = [
        # id, wing, queued_at offset (s) from cutoff, doc, meta
        ("old-1", "work", -3600, "Old backlog drawer about Alice.", {}),
        ("new-1", "work", 60, "Alice works on Palace.", {"filed_at": "2026-12-16T15:01:00-08:00"}),
        ("new-2", "work", 120, "Bob depends on Gateway.", {}),
        ("new-3", "vault_wing", 180, "A private wing drawer.", {}),
        ("new-4", "work", 240, "Carol created Runner.", {"judged_class": "secret"}),
        ("new-5", "work", 300, "Dave uses Ledger.", {}),
    ]
    for did, wing, off, doc, meta in rows:
        _sql(
            conn,
            "INSERT INTO public.mempalace_drawers (id, document, metadata, wing) VALUES (%s, %s, %s, %s)",
            (did, doc, json.dumps(dict(meta, wing=wing)), wing),
        )
        _sql(
            conn,
            "INSERT INTO public.mempalace_kg_extraction_queue (drawer_id, wing, queued_at) VALUES (%s, %s, %s)",
            (did, wing, cutoff + timedelta(seconds=off)),
        )


def test_live_claim_write_and_rollback(scratch, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # built-in secret patterns only
    (tmp_path / "home").mkdir()
    from mempalace import kg_canonical_writepass as W
    from mempalace.kg_canonical_vocab import CanonicalMapper

    monkeypatch.setenv("PALACE_KG_CANONICAL_MAPPING", "1")
    monkeypatch.setattr(W, "_mapper", CanonicalMapper(use_embeddings=False))
    from mempalace import kg_gateway_runner as G
    from mempalace import kg_triple_worker as kw

    from test_kg_gateway_runner import FakeClock, FakeHTTP, make_cfg, ok

    cutoff = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    _seed(scratch, cutoff)
    cfg = make_cfg(tmp_path, queued_since=cutoff, concurrency=1)

    def reply_for(body):
        text = body["messages"][0]["content"]
        if "Bob depends on Gateway." in text:
            return ok("not json")
        for name, obj in (("Alice", "Palace"), ("Dave", "Ledger")):
            if f"{name} " in text.split("Text:\n", 1)[1]:
                return ok(json.dumps([{"subject": name, "predicate": "works_on", "object": obj}]))
        return ok("[]")

    class Stub(FakeHTTP):
        async def post(self, url, json=None, headers=None, timeout=None):
            self.calls.append({"body": json, "t": clock.t})
            return reply_for(json)

    clock = FakeClock()
    ledger = G.Ledger(cfg.state_dir / "ledger.sqlite3", cfg.day_tz)
    client = G.GatewayClient(cfg, "sk-stub", http=Stub())

    async def go():
        store = G.PgStore(DSN, cfg, "gw:test:1")
        await store.open()
        claim = store.claim

        async def claim_then_stop(limit):
            rows = await claim(limit)
            if not rows:
                cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
                cfg.stop_file.touch()
            return rows

        store.claim = claim_then_stop
        try:
            code = await G.Runner(cfg, store, client, ledger, clock).run()
            pending = await store.pending()
        finally:
            await store.close()
        return code, pending

    code, pending = asyncio.run(go())
    assert code == 0

    q = dict(
        (r[0], (r[1], r[2], r[3]))
        for r in _sql(
            scratch,
            "SELECT drawer_id, completed_at IS NOT NULL, triples_extracted, error "
            "FROM public.mempalace_kg_extraction_queue",
        )
    )
    assert q["old-1"] == (False, None, None)  # the backlog is never claimed
    assert q["new-3"] == (False, None, None)  # a skip wing is never claimed
    assert q["new-1"] == (True, 1, None)
    assert q["new-2"] == (True, 0, "gw:parse_failed")
    assert q["new-4"] == (True, 0, "gw:excluded:judged_secret")
    assert q["new-5"] == (True, 1, None)
    assert pending == 0  # what remains is the backlog and the skip wing, outside the count

    # newest first: new-5 is sent before new-1; new-2 twice (retry); new-4 never
    sent = [c["body"]["messages"][0]["content"].split("Text:\n", 1)[1] for c in client._http.calls]
    order = [next(n for n in ("Dave", "Bob", "Alice") if n in s) for s in sent]
    assert order == ["Dave", "Bob", "Bob", "Alice"]

    # an untagged edge from the local worker's path must survive the rollback
    async def local_write():
        pool = kw._SyncConnPool(DSN, min_size=1, max_size=2)
        await pool.open()
        try:
            await kw._KGHandle(pool=pool).add_triple(
                "Erin", "uses", "Tool", source="drawer:x", context="drawer:x"
            )
        finally:
            await pool.aclose()

    asyncio.run(local_write())

    tag = G.extractor_tag(cfg.model, G.vocab_prompt_template())
    assert G.rollback(DSN, tag, commit=False) == {
        "tag": tag,
        "edges": 2,
        "drawers": 2,
        "deleted": False,
    }
    ctx = _sql(
        scratch,
        f"SELECT * FROM cypher('{GRAPH}', $$ MATCH ()-[r:RELATION]->() WHERE r.extractor = '{tag}' "
        "RETURN r.context $$) AS (c agtype)",
    )
    assert sorted(str(c[0]) for c in ctx) == ['"drawer:new-1"', '"drawer:new-5"']

    # xreview r1 on #813 (H1): a runner on the tag holds its advisory lock (shared), on any host and
    # with any state dir; a rollback commit is refused while one does
    async def hold_then_try():
        store = G.PgStore(DSN, cfg, "gw:test:hold")
        await store.open()
        try:
            assert await store.hold_tag(tag)
            with pytest.raises(G.TagBusy):
                G.rollback(DSN, tag, commit=True)
        finally:
            await store.close()

    asyncio.run(hold_then_try())
    done = G.rollback(DSN, tag, commit=True)
    assert (done["edges"], done["drawers"], done["requeued"]) == (2, 2, 2)
    assert G.rollback(DSN, tag, commit=False)["edges"] == 0
    # the drawers it emptied are re-queued, marked so no ledger skips them as unchanged
    rq = dict(
        (r[0], (r[1], r[2], r[3]))
        for r in _sql(
            scratch,
            "SELECT drawer_id, completed_at IS NULL, worker_id IS NULL, error FROM "
            "public.mempalace_kg_extraction_queue WHERE drawer_id IN ('new-1', 'new-5', 'new-2')",
        )
    )
    assert rq["new-1"] == (True, True, "gw:rolled_back") and rq["new-5"] == (
        True,
        True,
        "gw:rolled_back",
    )
    assert rq["new-2"] == (False, False, "gw:parse_failed")  # no edge of its own: untouched

    # and the rollback's time is kept per tag, for runners whose ledgers it never touched
    async def stamp():
        store = G.PgStore(DSN, cfg, "gw:test:stamp")
        await store.open()
        try:
            return await store.rollback_stamp(tag), await store.rollback_stamp("other/vocab-0")
        finally:
            await store.close()

    got, other = asyncio.run(stamp())
    assert got and other is None
    left = _sql(
        scratch,
        f"SELECT * FROM cypher('{GRAPH}', $$ MATCH ()-[r:RELATION]->() RETURN count(r) $$) AS (n agtype)",
    )
    assert int(str(left[0][0])) == 1

    # release only touches rows this worker still owns and has not completed
    async def release_check():
        store = G.PgStore(DSN, cfg, "gw:test:2")
        await store.open()
        try:
            await store.release("new-1")  # re-queued by the rollback, owned by no one: untouched
        finally:
            await store.close()

    asyncio.run(release_check())
    assert (
        _sql(
            scratch,
            "SELECT error FROM public.mempalace_kg_extraction_queue WHERE drawer_id = 'new-1'",
        )[0][0]
        == "gw:rolled_back"
    )

    # A re-mine re-queues a claimed row (the write-through upsert clears worker_id): the claim is
    # lost, so the runner sees it before writing, and a late mark_done reports it was not applied.
    _sql(
        scratch,
        "INSERT INTO public.mempalace_kg_extraction_queue (drawer_id, wing, queued_at, started_at, "
        "worker_id) VALUES ('new-6', 'work', NOW(), NOW(), 'gw:test:3')",
    )

    async def fence_check():
        store = G.PgStore(DSN, cfg, "gw:test:3")
        await store.open()
        try:
            before = await store.still_claimed("new-6")
            # the same upsert as kg_writethrough's enqueue hook
            _sql(
                scratch,
                "INSERT INTO public.mempalace_kg_extraction_queue (drawer_id, wing, room, queued_at) "
                "VALUES ('new-6', 'work', NULL, NOW()) ON CONFLICT (drawer_id) DO UPDATE SET "
                "wing = EXCLUDED.wing, room = EXCLUDED.room, queued_at = NOW(), started_at = NULL, "
                "completed_at = NULL, error = NULL, worker_id = NULL",
            )
            after = await store.still_claimed("new-6")
            marked = await store.mark_done("new-6", 1, None)
            return before, after, marked
        finally:
            await store.close()

    assert asyncio.run(fence_check()) == (True, False, False)
    assert _sql(
        scratch,
        "SELECT completed_at IS NULL, worker_id IS NULL FROM public.mempalace_kg_extraction_queue "
        "WHERE drawer_id = 'new-6'",
    )[0] == (True, True)


def test_live_recheck_reads_the_row_again_before_the_retry(scratch, tmp_path, monkeypatch):
    """Review round 1 (3), against the database: the drawer is judged secret while its first call is
    out; the parse retry checks the row again through PgStore.fetch and is not sent."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    from mempalace import kg_canonical_writepass as W
    from mempalace.kg_canonical_vocab import CanonicalMapper

    monkeypatch.setenv("PALACE_KG_CANONICAL_MAPPING", "1")
    monkeypatch.setattr(W, "_mapper", CanonicalMapper(use_embeddings=False))
    from mempalace import kg_gateway_runner as G

    from test_kg_gateway_runner import FakeClock, FakeHTTP, make_cfg, ok

    cutoff = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    for did, off, doc in (
        ("rc-1", 60, "Bob depends on Gateway."),
        ("rc-2", 120, "Dave uses Ledger."),
    ):
        _sql(
            scratch,
            "INSERT INTO public.mempalace_drawers (id, document, metadata, wing) VALUES (%s, %s, %s, %s)",
            (did, doc, json.dumps({"wing": "work"}), "work"),
        )
        _sql(
            scratch,
            "INSERT INTO public.mempalace_kg_extraction_queue (drawer_id, wing, queued_at) VALUES (%s, %s, %s)",
            (did, "work", cutoff + timedelta(seconds=off)),
        )
    cfg = make_cfg(tmp_path, queued_since=cutoff, concurrency=1)

    class Stub(FakeHTTP):
        async def post(self, url, json=None, headers=None, timeout=None):
            text = json["messages"][0]["content"].split("Text:\n", 1)[1]
            self.calls.append({"text": text})
            if "Bob" in text:  # judged secret while this call is out; the reply does not parse
                _sql(
                    scratch,
                    "UPDATE public.mempalace_drawers SET metadata = metadata || %s WHERE id = 'rc-1'",
                    ('{"judged_class": "secret"}',),
                )
                return ok("not json")
            return ok("[]")

    clock = FakeClock()
    ledger = G.Ledger(cfg.state_dir / "ledger.sqlite3", cfg.day_tz)
    client = G.GatewayClient(cfg, "sk-stub", http=Stub())

    async def go():
        store = G.PgStore(DSN, cfg, "gw:test:rc")
        await store.open()
        claim = store.claim

        async def claim_then_stop(limit):
            rows = await claim(limit)
            if not rows:
                cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
                cfg.stop_file.touch()
            return rows

        store.claim = claim_then_stop
        try:
            return await G.Runner(cfg, store, client, ledger, clock).run()
        finally:
            await store.close()

    assert asyncio.run(go()) == 0
    sent = [("Bob" if "Bob" in c["text"] else "Dave") for c in client._http.calls]
    assert sorted(sent) == ["Bob", "Dave"]  # Bob once: the retry was not sent
    q = dict(
        (r[0], r[1])
        for r in _sql(scratch, "SELECT drawer_id, error FROM public.mempalace_kg_extraction_queue")
    )
    assert q == {"rc-1": "gw:excluded:judged_secret", "rc-2": None}
    outcomes = [r[0] for r in ledger.db.execute("SELECT outcome FROM calls ORDER BY id")]
    assert outcomes.count("excluded_before_send") == 1


def test_live_a_rollback_during_the_run_fences_completions_and_counts_every_edge(
    scratch, tmp_path, monkeypatch
):
    """xreview r2 on #813. M6: a drawer with three edges and one with one: the committed rollback
    reports 4 edges and 2 drawers. H1: a store fenced on the stamp it read before the rollback (none)
    is refused a skip and an attempt afterwards, even after a re-mine cleared gw:rolled_back, and
    writes no edge; fenced on the new stamp, it completes; while a rollback holds the tag's lock, the
    completion is refused."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    from mempalace import kg_canonical_writepass as W
    from mempalace.kg_canonical_vocab import CanonicalMapper

    monkeypatch.setenv("PALACE_KG_CANONICAL_MAPPING", "1")
    monkeypatch.setattr(W, "_mapper", CanonicalMapper(use_embeddings=False))
    from mempalace import kg_gateway_runner as G

    from test_kg_gateway_runner import make_cfg

    cfg = make_cfg(tmp_path)
    tag = G.extractor_tag(cfg.model, G.vocab_prompt_template())
    me = "gw:test:fence"

    def claim(drawer_id):
        _sql(
            scratch,
            "INSERT INTO public.mempalace_kg_extraction_queue (drawer_id, wing, queued_at, started_at, "
            "worker_id) VALUES (%s, 'work', NOW(), NOW(), %s) ON CONFLICT (drawer_id) DO UPDATE SET "
            "started_at = NOW(), worker_id = EXCLUDED.worker_id, completed_at = NULL",
            (drawer_id, me),
        )

    def remine(drawer_id):  # kg_writethrough's upsert: clears the error and the claim
        _sql(
            scratch,
            "UPDATE public.mempalace_kg_extraction_queue SET queued_at = NOW(), started_at = NULL, "
            "completed_at = NULL, error = NULL, worker_id = NULL WHERE drawer_id = %s",
            (drawer_id,),
        )

    def row(drawer_id):
        return _sql(
            scratch,
            "SELECT completed_at IS NOT NULL, error FROM public.mempalace_kg_extraction_queue "
            "WHERE drawer_id = %s",
            (drawer_id,),
        )[0]

    def edges():
        got = _sql(
            scratch,
            f"SELECT * FROM cypher('{GRAPH}', $$ MATCH ()-[r:RELATION]->() WHERE r.extractor = "
            f"'{tag}' RETURN count(r) $$) AS (n agtype)",
        )
        return int(str(got[0][0]))

    triples = {
        "f-1": [("Alice", "Palace"), ("Bob", "Gateway"), ("Carol", "Runner")],
        "f-2": [("Dave", "Ledger")],
    }

    async def go():
        store = G.PgStore(DSN, cfg, me)
        await store.open()
        try:
            store.set_fence(tag, await store.rollback_stamp(tag))  # as a run reads it at its start
            assert store._fence == (tag, None)
            for d, ts in triples.items():
                claim(d)
                items = [store.plan(G.Triple(s, "works_on", o), d, None, tag)[1] for s, o in ts]
                assert await store.commit_attempt(d, items, len(items)) is True
            assert edges() == 4
            assert G.rollback(DSN, tag, commit=False) == {
                "tag": tag,
                "edges": 4,
                "drawers": 2,
                "deleted": False,
            }
            done = G.rollback(DSN, tag, commit=True)
            assert (done["edges"], done["drawers"], done["requeued"]) == (4, 2, 2)
            assert edges() == 0
            # a re-mine of unchanged text clears gw:rolled_back; this run's fence still refuses
            for d in triples:
                remine(d)
                claim(d)
            with pytest.raises(G.RolledBackDuringRun):
                await store.skip_unchanged("f-1", 3)
            assert row("f-1") == (False, None)
            items = [store.plan(G.Triple("Dave", "works_on", "Ledger"), "f-2", None, tag)[1]]
            with pytest.raises(G.RolledBackDuringRun):
                await store.commit_attempt("f-2", items, 1)
            assert row("f-2") == (False, None) and edges() == 0
            # a run that read the new stamp completes
            store.set_fence(tag, await store.rollback_stamp(tag))
            assert await store.skip_unchanged("f-1", 3) is True
            assert row("f-1") == (True, "gw:skipped_unchanged")
            # a rollback holding the tag's lock (exclusive) refuses the completion
            import psycopg

            with psycopg.connect(DSN, autocommit=True) as other:
                assert other.execute(
                    "SELECT pg_try_advisory_lock(%s)", (G.tag_lock_key(tag),)
                ).fetchone()[0]
                with pytest.raises(G.RolledBackDuringRun):
                    await store.commit_attempt("f-2", items, 1)
            assert row("f-2") == (False, None) and edges() == 0
            assert await store.commit_attempt("f-2", items, 1) is True
            assert edges() == 1
        finally:
            await store.close()

    asyncio.run(go())


def test_live_a_rollback_stamp_always_moves_forward(scratch, tmp_path):
    """r3 #3: the fence compares the stamp a run read with the tag's stamp now, so a later rollback must
    never record a stamp equal to an earlier one, even when the database clock reads earlier (stepped
    back): the stamp is strictly increasing per tag."""
    from mempalace import kg_gateway_runner as G

    from test_kg_gateway_runner import make_cfg

    cfg = make_cfg(tmp_path)
    tag = G.extractor_tag(cfg.model, G.vocab_prompt_template())
    G.rollback(DSN, tag, commit=True)  # creates the table and a first stamp
    future = "2099-01-01 00:00:00.000001+00"
    _sql(
        scratch,
        "UPDATE public.mempalace_kg_gateway_rollbacks SET rolled_back_at = %s::timestamptz "
        "WHERE tag = %s",
        (future, tag),
    )
    G.rollback(DSN, tag, commit=True)
    got = _sql(
        scratch,
        "SELECT rolled_back_at > %s::timestamptz FROM public.mempalace_kg_gateway_rollbacks "
        "WHERE tag = %s",
        (future, tag),
    )
    assert got == [(True,)], "a rollback recorded a stamp at or before an earlier one"


def test_live_a_local_retry_never_makes_a_backlog_row_claimable(scratch, tmp_path):
    """CodeRabbit review 6508056446: the local worker's retry (kg_triple_worker._mark_error) sets
    queued_at = NOW() on a backlog row with no triples. The gateway must not claim it (its text
    would be sent): it claims only rows with no error or one of its own."""
    from mempalace import kg_gateway_runner as G
    from mempalace import kg_triple_worker as kw

    from test_kg_gateway_runner import make_cfg

    cutoff = datetime(2026, 12, 16, 23, 0, tzinfo=timezone.utc)
    _seed(scratch, cutoff)
    kw._mark_error(scratch, "old-1", "local extraction failed")  # the local worker's retry
    assert _sql(
        scratch,
        "SELECT queued_at >= %s FROM public.mempalace_kg_extraction_queue WHERE drawer_id = 'old-1'",
        (cutoff,),
    ) == [(True,)]
    cfg = make_cfg(tmp_path, queued_since=cutoff, concurrency=2)

    async def claim_all():
        store = G.PgStore(DSN, cfg, "gw:test:local")
        await store.open()
        try:
            got = []
            while True:
                rows = await store.claim(2)
                if not rows:
                    return got
                got += [r.drawer_id for r in rows]
        finally:
            await store.close()

    claimed = asyncio.run(claim_all())
    assert "old-1" not in claimed
    assert sorted(claimed) == ["new-1", "new-2", "new-4", "new-5"]
