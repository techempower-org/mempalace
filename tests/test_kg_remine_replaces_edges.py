"""A re-mine with changed text replaces the RELATION edges its drawer had, in both write paths (Flow 1b5c1cec,
open question 4 of docs/specs/kg-triple-extraction.md).

The live part runs on Postgres with AGE: ``TEST_POSTGRES_DSN`` names a server where this file may create a
database. Every test gets its own and drops it; the database the DSN names is only connected to. The model is a
stub: no network calls are made.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from mempalace import kg_triple_worker as kw

SERVER = os.environ.get("TEST_POSTGRES_DSN")
live = pytest.mark.skipif(
    SERVER is None, reason="set TEST_POSTGRES_DSN (a server with the age extension) to run"
)
GRAPH = kw.AGE_GRAPH_NAME


class Palace:
    """One scratch database: drawers, the extraction queue, the graph."""

    def __init__(self, dsn: str, conn):
        from mempalace.kg_writethrough import make_extraction_enqueue_writethrough

        self.dsn, self.conn = dsn, conn
        self.enqueue = make_extraction_enqueue_writethrough(dsn)

    def sql(self, sql, params=None):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else None

    def file(self, drawer_id: str, text: str) -> None:
        """What a mine does: upsert the drawer under its id, then the write-through queues it."""
        self.sql(
            "INSERT INTO public.mempalace_drawers (id, document, metadata, wing) VALUES (%s, %s, '{}', 'work') "
            "ON CONFLICT (id) DO UPDATE SET document = EXCLUDED.document",
            (drawer_id, text),
        )
        self.enqueue(drawer_id=drawer_id, document=text, metadata={"wing": "work"})

    def edges(self, **where) -> list:
        """(subject, object) of every RELATION edge whose properties include ``where``."""
        rows = self.sql(
            f"SELECT s, o, p FROM cypher('{GRAPH}', $$ MATCH (s)-[r:RELATION]->(o) "
            "RETURN s.name, o.name, properties(r) $$) AS (s agtype, o agtype, p agtype)"
        )
        return sorted(
            (json.loads(s), json.loads(o))
            for s, o, p in rows
            if all(json.loads(p).get(k) == v for k, v in where.items())
        )

    def of(self, drawer_id: str) -> list:
        return self.edges(context=f"drawer:{drawer_id}")

    def queue(self, drawer_id: str):
        return self.sql(
            "SELECT completed_at IS NOT NULL, triples_extracted, error "
            "FROM public.mempalace_kg_extraction_queue WHERE drawer_id = %s",
            (drawer_id,),
        )[0]


@pytest.fixture()
def palace(request):
    import psycopg
    from psycopg.conninfo import make_conninfo

    name = f"kg_remine_{uuid.uuid4().hex[:12]}"
    admin = psycopg.connect(SERVER, autocommit=True)
    request.addfinalizer(admin.close)
    admin.execute(f"CREATE DATABASE {name}")
    request.addfinalizer(lambda: admin.execute(f"DROP DATABASE {name} WITH (FORCE)"))
    dsn = make_conninfo(SERVER, dbname=name)
    conn = psycopg.connect(dsn, autocommit=True)
    request.addfinalizer(conn.close)
    conn.execute("CREATE EXTENSION age")
    conn.execute("LOAD 'age'")
    conn.execute('SET search_path = ag_catalog, "$user", public')
    conn.execute(f"SELECT create_graph('{GRAPH}')")
    conn.execute(
        "CREATE TABLE public.mempalace_drawers (id TEXT PRIMARY KEY, document TEXT, metadata JSONB, "
        "wing TEXT, room TEXT)"
    )
    return Palace(dsn, conn)


class Model:
    """The local model's HTTP side. A text of ``facts: A>B, C>D`` answers those triples; ``replies`` maps a
    text to a reply of its own (an exception is raised); ``during`` runs while the call is out."""

    def __init__(self, replies=None, during=None):
        self.replies, self.during = replies or {}, during

    async def post(self, url, *, json: dict, timeout: float = 60.0):
        text = drawer_text(json)
        if self.during:
            during, self.during = self.during, None
            await asyncio.to_thread(during)
        reply = self.replies.get(text)
        if isinstance(reply, Exception):
            raise reply
        return reply if reply is not None else Reply(facts(text))

    async def aclose(self):
        pass


class Reply:
    def __init__(self, content, status_code: int = 200):
        self.content, self.status_code, self.text = content, status_code, ""

    def json(self):
        return {"choices": [{"message": {"content": self.content}}]}


def drawer_text(body: dict) -> str:
    return body["messages"][0]["content"].split("Text:\n", 1)[1].split("\n\nTriples", 1)[0].strip()


def facts(text: str) -> str:
    pairs = [p.strip().split(">") for p in text.split("facts:", 1)[1].split(",") if ">" in p]
    return json.dumps([{"subject": s, "predicate": "works_on", "object": o} for s, o in pairs])


def work(palace: Palace, model: Model = None) -> "kw.WorkerStats":
    async def client():
        return model or Model()

    return asyncio.run(
        kw.run_worker(
            palace.dsn, "http://stub", max_concurrency=1, once=True, http_client_factory=client
        )
    )


# --- the local worker


@live
def test_a_changed_drawer_ends_with_the_edges_of_its_new_text_only(palace):
    palace.file("d1", "facts: Alice>Palace, Bob>Gateway")
    work(palace)
    assert palace.of("d1") == [("Alice", "Palace"), ("Bob", "Gateway")], "the control"
    for text in ("facts: Alice>Palace, Carol>Runner", "facts: Alice>Palace, Dave>Ledger"):
        palace.file("d1", text)
        work(palace)
    assert palace.of("d1") == [("Alice", "Palace"), ("Dave", "Ledger")]
    assert palace.queue("d1") == (True, 2, None)


@live
def test_a_text_with_no_facts_left_clears_the_old_edges(palace):
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: none")
    work(palace)
    assert palace.of("d1") == [] and palace.queue("d1") == (True, 0, None)


@live
@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("connection refused"),
        Reply("", 503),
        Reply("I cannot help with that."),
        Reply('{"error": "busy"}'),
        Reply(None),
        Reply("Temporarily unavailable []"),
        Reply("Service unavailable [503]"),
    ],
    ids=[
        "no-connection",
        "http-503",
        "prose",
        "no-array",
        "no-content",
        "prose-and-an-empty-list",
        "prose-and-a-number",
    ],
)
def test_a_failed_model_call_keeps_the_edges_it_had(palace, reply):
    """The worker completes such a row with 0 triples, as before, but says why: its edges are of the old text."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: Bob>Gateway")
    work(palace, Model({"facts: Bob>Gateway": reply}))
    assert palace.of("d1") == [("Alice", "Palace")]
    assert palace.queue("d1") == (True, 0, kw.NO_ANSWER)
    palace.file("d1", "facts: Bob>Gateway")
    work(palace)
    assert palace.of("d1") == [("Bob", "Gateway")] and palace.queue("d1") == (True, 1, None)


@live
@pytest.mark.parametrize("text", ["", " \n"], ids=["empty", "blank"])
def test_a_text_that_is_gone_clears_the_old_edges(palace, text):
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", text)
    work(palace)
    assert palace.of("d1") == [] and palace.queue("d1") == (True, 0, None)


@live
def test_a_drawer_that_is_gone_keeps_its_edges(palace):
    """Deleting a drawer has its own graph clean-up; an id the read did not find is no news about its text."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: Bob>Gateway")
    palace.sql("DELETE FROM public.mempalace_drawers")
    work(palace)
    assert palace.of("d1") == [("Alice", "Palace")] and palace.queue("d1") == (True, 0, None)


@live
def test_a_re_mine_during_the_call_is_extracted_from_its_new_text(palace):
    """The call's result belongs to the old text: nothing of it is written, and the re-queued row stays open."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: Bob>Gateway")
    work(palace, Model(during=lambda: palace.file("d1", "facts: Carol>Runner")))
    assert palace.of("d1") == [("Alice", "Palace")]
    assert palace.queue("d1")[0] is False
    work(palace)
    assert palace.of("d1") == [("Carol", "Runner")]


@live
def test_a_re_mine_during_the_writes_leaves_the_row_open(palace, monkeypatch):
    """Queued again between the writes and the completion: none of the old text's edges land, and the row stays
    open for the new text."""
    mark, re_mine = kw._mark_completed_async, [lambda: palace.file("d1", "facts: Carol>Runner")]

    async def mark_completed(*args, **kwargs):
        if re_mine:
            await asyncio.to_thread(re_mine.pop())
        return await mark(*args, **kwargs)

    monkeypatch.setattr(kw, "_mark_completed_async", mark_completed)
    palace.file("d1", "facts: Bob>Gateway")
    work(palace)
    assert palace.queue("d1")[0] is False and palace.of("d1") == []
    work(palace)
    assert palace.of("d1") == [("Carol", "Runner")] and palace.queue("d1") == (True, 1, None)


@live
def test_only_the_edges_extracted_from_that_drawer_go(palace):
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    odd = 'd"1\\é $x$'
    for drawer_id in ("d1", "d10", odd):
        palace.file(drawer_id, "facts: Alice>Palace")
    work(palace)
    with KnowledgeGraphAGE(
        palace.dsn
    ) as kg:  # as kg_add writes them: one of the two marks, or neither
        kg.add_triple("Erin", "uses", "Tool", source="d1")
        kg.add_triple("Erin", "uses", "Source", source="drawer:d1")
        kg.add_triple("Erin", "uses", "Context", context="drawer:d1", source="d1")
        kg.add_triple("Erin", "uses", "Nothing")
    by_hand = [("Erin", o) for o in ("Context", "Nothing", "Source", "Tool")]
    for drawer_id in ("d1", odd):
        palace.file(drawer_id, "facts: Bob>Gateway")
    work(palace)
    assert palace.edges() == sorted(
        [("Alice", "Palace"), ("Bob", "Gateway"), ("Bob", "Gateway"), *by_hand]
    )
    assert palace.of("d10") == [("Alice", "Palace")] and palace.of(odd) == [("Bob", "Gateway")]


def refuse(monkeypatch, name: str, statement: str, times: int = 99):
    """The database gets ``statement`` in place of the write of any triple whose object is ``name``."""
    render, left = kw._KGHandle.add_triple_sql, [times]

    def add_triple_sql(self, subject, predicate, object_, **kwargs):
        if object_ == name and left[0]:
            left[0] -= 1
            return statement
        return render(self, subject, predicate, object_, **kwargs)

    monkeypatch.setattr(kw._KGHandle, "add_triple_sql", add_triple_sql)


@live
def test_a_failed_write_keeps_the_old_edges_and_the_row_open(palace, monkeypatch):
    """One write of two is refused: neither the delete nor the other write stands, and the row is tried again."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: Carol>Runner, Bob>Gateway")
    with monkeypatch.context() as m:
        refuse(m, "Gateway", "SELECT 1/0")
        stats = work(palace)
    assert palace.of("d1") == [("Alice", "Palace")]
    done, _count, error = palace.queue("d1")
    assert done is False and "division by zero" in error and stats.errors == 1
    work(palace)
    assert palace.of("d1") == [("Bob", "Gateway"), ("Carol", "Runner")]
    assert palace.queue("d1") == (True, 2, None)


@live
def test_a_write_that_always_fails_is_given_up(palace, monkeypatch):
    """Each claim of the row costs a model call: after the last attempt it is completed, and says why."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    with monkeypatch.context() as m:
        refuse(m, "Gateway", "SELECT 1/0")
        for text in (
            "facts: Bob>Gateway",
            "facts: Carol>Gateway",
        ):  # a re-mine starts the count again
            palace.file("d1", text)
            for n in range(1, kw.MAX_WRITE_ATTEMPTS + 1):
                assert work(palace).errors == 1
                done, count, error = palace.queue("d1")
                assert done is (n == kw.MAX_WRITE_ATTEMPTS) and "division by zero" in error, n
            assert count == 0 and work(palace).errors == 0
    assert palace.of("d1") == [("Alice", "Palace")]


@live
def test_a_dropped_connection_writes_the_drawer_once(palace, monkeypatch):
    """The whole replacement is retried, so what the lost connection had written is not there twice."""
    import psycopg

    monkeypatch.setattr(kw, "_ADD_TRIPLE_RETRY_BACKOFFS_S", (0.0,))
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: Carol>Runner, Bob>Gateway")
    sent, execute = [], psycopg.AsyncCursor.execute

    async def drop_once(self, query, params=None, **kwargs):
        if "Gateway" in str(query) and not sent:
            sent.append(1)
            await execute(self, "SELECT pg_terminate_backend(pg_backend_pid())")
        return await execute(self, query, params, **kwargs)

    monkeypatch.setattr(psycopg.AsyncCursor, "execute", drop_once)
    work(palace)
    assert sent and palace.of("d1") == [("Bob", "Gateway"), ("Carol", "Runner")]
    assert palace.queue("d1") == (True, 2, None)


@live
@pytest.mark.parametrize("text", ["facts: Bob>Gateway", " "], ids=["facts", "blank"])
def test_a_late_worker_leaves_the_newer_edges_alone(palace, monkeypatch, text):
    """The drawer is queued again and extracted by another worker right before the first one's delete."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    delete, newer = kw.delete_drawer_edges, []

    def overtake():
        palace.file("d1", "facts: Carol>Runner")
        work(palace)
        newer.append(palace.of("d1"))

    async def delete_drawer_edges(cur, drawer_id):
        if not newer:
            newer.append("under way")
            await asyncio.to_thread(overtake)
        await delete(cur, drawer_id)

    monkeypatch.setattr(kw, "delete_drawer_edges", delete_drawer_edges)
    palace.file("d1", text)
    work(palace)
    assert newer[1] == [("Carol", "Runner")], "the control"
    assert palace.of("d1") == [("Carol", "Runner")] and palace.queue("d1") == (True, 1, None)


@live
def test_a_worker_whose_lease_ran_out_leaves_the_finished_row_alone(palace):
    """Another worker took over the same claim (the same ``queued_at``) and finished it during the call: its
    edges and its completion stand."""
    text = "facts: Alice>Palace"
    palace.file("d1", text)
    taken_over = []

    def take_over():
        palace.sql(
            "UPDATE public.mempalace_kg_extraction_queue SET started_at = NOW() - INTERVAL '1 day'"
        )
        work(palace, Model({text: Reply(facts("facts: Bob>Gateway, Carol>Runner"))}))
        taken_over.append((palace.of("d1"), palace.queue("d1")))

    work(palace, Model(during=take_over))
    newer = ([("Bob", "Gateway"), ("Carol", "Runner")], (True, 2, None))
    assert taken_over == [newer], "the control"
    assert (palace.of("d1"), palace.queue("d1")) == newer


@live
@pytest.mark.parametrize("limit", [0, -1])
def test_a_write_limit_below_one_stops_the_worker_before_it_claims(palace, monkeypatch, limit):
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    palace.file("d1", "facts: Bob>Gateway")
    monkeypatch.setattr(kw, "_ADD_TRIPLE_MAX_ATTEMPTS", limit)
    with pytest.raises(ValueError, match="PALACE_KG_ADD_TRIPLE_MAX_ATTEMPTS"):
        work(palace)
    assert palace.of("d1") == [("Alice", "Palace")] and palace.queue("d1")[0] is False
    assert palace.sql("SELECT started_at FROM public.mempalace_kg_extraction_queue") == [(None,)]


# --- the gateway runner


def run_gateway(palace, tmp_path, monkeypatch, replies=None, before_commit=None) -> dict:
    """One run of the runner over what is queued; returns its outcome counts. The ledger outlives the run."""
    from mempalace import kg_canonical_writepass as W
    from mempalace import kg_gateway_runner as G
    from mempalace.kg_canonical_vocab import CanonicalMapper

    from test_kg_gateway_runner import FakeClock, FakeHTTP, make_cfg, ok

    (tmp_path / "home").mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # built-in secret patterns only
    monkeypatch.setenv("PALACE_KG_CANONICAL_MAPPING", "1")
    monkeypatch.setattr(W, "_mapper", CanonicalMapper(use_embeddings=False))
    monkeypatch.setattr(kw, "_ADD_TRIPLE_RETRY_BACKOFFS_S", (0.0,))
    cfg = make_cfg(
        tmp_path, queued_since=datetime.now(timezone.utc) - timedelta(days=1), concurrency=1
    )
    cfg.stop_file.unlink(missing_ok=True)

    class Gateway(FakeHTTP):
        async def post(self, url, json=None, headers=None, timeout=None):
            text = drawer_text(json)
            return ok((replies or {}).get(text) or facts(text))

    ledger = G.Ledger(cfg.state_dir / "ledger.sqlite3", cfg.day_tz)

    async def go():
        store = G.PgStore(palace.dsn, cfg, "gw:test:1")
        await store.open()
        claim, attempt = store.claim, store.commit_attempt

        async def claim_then_stop(limit):
            rows = await claim(limit)
            if not rows:
                cfg.stop_file.parent.mkdir(parents=True, exist_ok=True)
                cfg.stop_file.touch()
            return rows

        async def commit_attempt(*args):
            nonlocal before_commit
            if before_commit:
                run, before_commit = before_commit, None
                await asyncio.to_thread(run)
            return await attempt(*args)

        store.claim, store.commit_attempt = claim_then_stop, commit_attempt
        runner = G.Runner(
            cfg, store, G.GatewayClient(cfg, "sk-stub", http=Gateway()), ledger, FakeClock()
        )
        try:
            assert await runner.run() == 0
        finally:
            await store.close()
        return runner.stats.drawers

    try:
        return asyncio.run(go())
    finally:
        ledger.db.close()


@live
def test_the_runner_replaces_a_changed_drawers_edges(palace, tmp_path, monkeypatch):
    palace.file("d2", "facts: Alice>Palace")
    palace.file("d1", "facts: Alice>Palace, Bob>Gateway")
    work(palace)  # the local worker's edges are replaced too: they came from the old text
    for text in ("facts: Alice>Palace, Carol>Runner", "facts: Dave>Ledger"):
        palace.file("d1", text)
        assert run_gateway(palace, tmp_path, monkeypatch) == {"ok": 1}
    assert palace.of("d1") == [("Dave", "Ledger")] and palace.of("d2") == [("Alice", "Palace")]
    palace.file("d1", "facts: Dave>Ledger")
    assert run_gateway(palace, tmp_path, monkeypatch) == {"skipped_unchanged": 1}
    assert palace.of("d1") == [("Dave", "Ledger")]
    palace.file("d1", "facts: none")
    assert run_gateway(palace, tmp_path, monkeypatch) == {"ok": 1}
    assert palace.of("d1") == []


@live
@pytest.mark.parametrize(
    "reply", ["not json", "Temporarily unavailable []", "Service unavailable [503]"]
)
def test_the_runner_keeps_the_edges_when_it_extracts_nothing_it_can_read(
    palace, tmp_path, monkeypatch, reply
):
    palace.file("d1", "facts: Alice>Palace")
    run_gateway(palace, tmp_path, monkeypatch)
    palace.file("d1", "facts: Bob>Gateway")
    replies = {"facts: Bob>Gateway": reply}
    assert run_gateway(palace, tmp_path, monkeypatch, replies) == {"parse_failed": 1}
    assert palace.of("d1") == [("Alice", "Palace")]


@live
def test_the_runner_clears_the_edges_of_a_text_that_is_gone(palace, tmp_path, monkeypatch):
    palace.file("d1", "facts: Alice>Palace")
    run_gateway(palace, tmp_path, monkeypatch)
    palace.file("d1", " ")
    palace.sql("DELETE FROM public.mempalace_drawers")
    assert run_gateway(palace, tmp_path, monkeypatch) == {"empty": 1}
    assert palace.of("d1") == [("Alice", "Palace")], "the drawer is not there: its edges stay"
    palace.file("d1", " ")
    assert run_gateway(palace, tmp_path, monkeypatch) == {"empty": 1}
    assert palace.of("d1") == []
    assert palace.queue("d1") == (True, 0, "gw:empty_or_missing")


@live
@pytest.mark.parametrize(
    "column, value, why",
    [
        ("wing", "vault_wing", "skip_wing"),
        ("metadata", '{"judged_class": "secret"}', "judged_secret"),
    ],
)
def test_the_runner_keeps_an_excluded_drawers_edges_when_its_text_is_gone(
    palace, tmp_path, monkeypatch, column, value, why
):
    palace.file("d1", "facts: Alice>Palace")
    run_gateway(palace, tmp_path, monkeypatch)
    palace.file("d1", " ")
    palace.sql(f"UPDATE public.mempalace_drawers SET {column} = %s", (value,))
    assert run_gateway(palace, tmp_path, monkeypatch) == {f"excluded:{why}": 1}
    assert palace.of("d1") == [("Alice", "Palace")]
    assert palace.queue("d1") == (True, 0, f"gw:excluded:{why}")


@live
def test_the_runners_clear_is_undone_with_a_lost_claim(palace, tmp_path, monkeypatch):
    from mempalace import kg_gateway_runner as G

    palace.file("d1", "facts: Alice>Palace")
    run_gateway(palace, tmp_path, monkeypatch)
    palace.file("d1", " ")
    seen, clear = [], G.PgStore.mark_empty

    async def mark_empty(self, *args):
        if not seen:
            await asyncio.to_thread(palace.file, "d1", "facts: Alice>Palace, Bob>Gateway")
        got = await clear(self, *args)
        seen.append((got, palace.of("d1")))
        return got

    monkeypatch.setattr(G.PgStore, "mark_empty", mark_empty)
    assert run_gateway(palace, tmp_path, monkeypatch) == {"claim_lost": 1, "ok": 1}
    assert seen == [(False, [("Alice", "Palace")])]
    assert palace.of("d1") == [("Alice", "Palace"), ("Bob", "Gateway")]


@live
def test_the_runners_delete_is_undone_with_a_lost_claim(palace, tmp_path, monkeypatch):
    """Re-queued between the last check and the transaction: the delete rolls back with the writes."""
    palace.file("d1", "facts: Alice>Palace")
    run_gateway(palace, tmp_path, monkeypatch)
    palace.file("d1", "facts: Bob>Gateway")
    seen = []

    def re_mine():
        palace.file("d1", "facts: Carol>Runner")

    attempt = {"claim_lost": 1, "ok": 1}
    from mempalace import kg_gateway_runner as G

    settle = G.Runner._settle

    async def watch(self, u, state, read_back=False):
        seen.append((state, palace.of("d1")))
        return await settle(self, u, state, read_back)

    monkeypatch.setattr(G.Runner, "_settle", watch)
    assert run_gateway(palace, tmp_path, monkeypatch, before_commit=re_mine) == attempt
    assert seen == [("lost", [("Alice", "Palace")]), ("done", [("Carol", "Runner")])]


@live
def test_the_runner_extracts_again_when_another_replaced_the_edges(palace, tmp_path, monkeypatch):
    """Each ledger knows only its own extractions: a text it remembers is skipped only while the edges it wrote
    for it are the drawer's edges."""
    one, two = tmp_path / "one", tmp_path / "two"
    for d in (one, two):
        d.mkdir()
    palace.file("d1", "facts: Alice>Palace")
    assert run_gateway(palace, one, monkeypatch) == {"ok": 1}
    palace.file("d1", "facts: Bob>Gateway")
    assert run_gateway(palace, two, monkeypatch) == {"ok": 1}
    palace.file("d1", "facts: Alice>Palace")
    assert run_gateway(palace, one, monkeypatch) == {"ok": 1}
    assert palace.of("d1") == [("Alice", "Palace")]
    palace.file("d1", "facts: Alice>Palace")
    assert run_gateway(palace, one, monkeypatch) == {"skipped_unchanged": 1}, "the control"


@live
def test_the_runner_extracts_again_after_the_text_was_gone(palace, tmp_path, monkeypatch):
    for text, outcome in (("facts: Alice>Palace", "ok"), (" ", "empty")) * 2:
        palace.file("d1", text)
        assert run_gateway(palace, tmp_path, monkeypatch) == {outcome: 1}
        assert palace.of("d1") == ([("Alice", "Palace")] if outcome == "ok" else [])


@live
def test_a_text_with_no_facts_is_skipped_while_the_drawer_has_no_edges(
    palace, tmp_path, monkeypatch
):
    for outcome in ("ok", "skipped_unchanged"):
        palace.file("d1", "facts: none")
        assert run_gateway(palace, tmp_path, monkeypatch) == {outcome: 1}
    palace.file("d1", "facts: Alice>Palace")
    work(palace)  # the local worker
    palace.file("d1", "facts: none")
    assert run_gateway(palace, tmp_path, monkeypatch) == {"ok": 1}
    assert palace.of("d1") == []


# --- the delete goes through an index


@live
def test_the_worker_installs_the_index_and_the_delete_uses_it(palace):
    """Without it each drawer would scan every RELATION edge in the graph."""
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    # 20,000 edges of other drawers, copied from the one there is (ids from the label's own sequence)
    palace.sql(
        f'INSERT INTO "{GRAPH}"."RELATION" (start_id, end_id, properties) '
        f"SELECT start_id, end_id, agtype_build_map('context', 'drawer:x' || n, 'source', 'drawer:x' || n) "
        f'FROM "{GRAPH}"."RELATION", generate_series(1, 20000) n'
    )
    palace.sql(f'ANALYZE "{GRAPH}"."RELATION"')
    plan = "\n".join(
        r[0]
        for r in palace.sql("EXPLAIN " + kw.DELETE_DRAWER_EDGES_SQL, kw.drawer_edge_params("d1"))
    )
    assert kw.CONTEXT_INDEX in plan and "Seq Scan" not in plan, plan
    palace.file("d1", "facts: Bob>Gateway")
    work(palace)
    assert palace.of("d1") == [("Bob", "Gateway")]
    assert palace.sql(f'SELECT count(*) FROM "{GRAPH}"."RELATION"') == [(20001,)]


def install_index(palace) -> bool:
    async def go():
        pool = kw._SyncConnPool(palace.dsn, min_size=1, max_size=1)
        try:
            return await kw.ensure_context_index(pool)
        finally:
            await pool.aclose()

    return asyncio.run(go())


def index_valid(palace):
    """Whether the index is there and usable; None: no such index."""
    rows = palace.sql(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
        (f'"{GRAPH}"."{kw.CONTEXT_INDEX}"',),
    )
    return rows[0][0] if rows else None


@live
def test_the_index_is_built_over_the_edges_a_graph_already_has(palace):
    from mempalace.knowledge_graph_age import KnowledgeGraphAGE

    with KnowledgeGraphAGE(palace.dsn) as kg:
        kg.add_triple("Alice", "uses", "Tool", source="drawer:d1", context="drawer:d1")
        kg.add_triple("Erin", "uses", "Tool")
        assert install_index(palace) and index_valid(palace)
        assert install_index(palace), "a second start finds it there"
        # an edge closed after the build is still found: the update keeps the index right
        kg.invalidate("Alice", "uses", "Tool", ended="2026-12-28")
    palace.file("d1", "facts: Bob>Gateway")
    work(palace)
    assert palace.edges() == [("Bob", "Gateway"), ("Erin", "Tool")]


@live
def test_a_busy_table_costs_the_index_not_the_run(palace, monkeypatch, caplog):
    """A writer holds the table: the start gives up after the lock timeout, says so, and works without it."""
    import psycopg

    palace.sql("SELECT create_elabel(%s, 'RELATION')", (GRAPH,))
    monkeypatch.setattr(kw, "_INDEX_LOCK_TIMEOUT", "100ms")
    with psycopg.connect(palace.dsn) as writer:
        writer.execute(f'LOCK TABLE "{GRAPH}"."RELATION" IN ROW EXCLUSIVE MODE')
        for text in ("facts: Alice>Palace", "facts: Bob>Gateway"):
            palace.file("d1", text)
            work(palace)
    assert not index_valid(palace) and "LockNotAvailable" in caplog.text
    assert palace.of("d1") == [("Bob", "Gateway")]


@live
def test_edges_are_written_while_the_index_is_built(palace):
    """A build waits for the transactions open at its start. A plain CREATE INDEX queues every later write of an
    edge behind itself then, and blocks them all until it is done."""
    import psycopg

    palace.sql("SELECT create_elabel(%s, 'RELATION')", (GRAPH,))
    table = f'"{GRAPH}"."RELATION"'
    with (
        psycopg.connect(palace.dsn) as holder,
        psycopg.connect(palace.dsn, autocommit=True) as writer,
        ThreadPoolExecutor(1) as pool,
    ):
        holder.execute(f"LOCK TABLE {table} IN ROW EXCLUSIVE MODE")
        build = pool.submit(install_index, palace)
        try:
            waits = (
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND query ILIKE '%CREATE INDEX%'"
            )
            until = time.monotonic() + 20
            while palace.sql(waits) != [(1,)]:
                assert time.monotonic() < until and not build.done(), "the build never waited"
                time.sleep(0.02)
            writer.execute("SET lock_timeout = '300ms'")
            writer.execute(f"DELETE FROM {table}")
            assert not build.done(), "the control: the write ran during the build"
        finally:
            holder.rollback()
        assert build.result(timeout=30) is True
    assert index_valid(palace)


def spoil_index(palace):
    """What a CONCURRENTLY build that was cut off leaves."""
    palace.sql(
        "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)",
        (f'"{GRAPH}"."{kw.CONTEXT_INDEX}"',),
    )
    assert index_valid(palace) is False


@live
def test_an_invalid_leftover_is_built_again(palace):
    assert install_index(palace)
    spoil_index(palace)
    assert install_index(palace) and index_valid(palace)


@live
def test_a_build_under_way_elsewhere_is_left_alone(palace, caplog):
    """Its index is invalid until it is done: a second start must not take it for a leftover and drop it."""
    import psycopg

    assert install_index(palace)
    spoil_index(palace)
    with psycopg.connect(palace.dsn, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (kw.CONTEXT_INDEX_LOCK,))
        assert install_index(palace) is False
        assert index_valid(palace) is False
    assert "another process is building it" in caplog.text
    assert install_index(palace) and index_valid(palace)


@live
def test_the_build_leaves_nothing_on_the_pools_connection(palace):
    """The lock, the timeouts and autocommit are the build's own: the next user of the pool sees none of them."""

    async def go():
        pool = kw._SyncConnPool(palace.dsn, min_size=1, max_size=1)
        ask = (
            "SELECT current_setting('lock_timeout'), current_setting('statement_timeout'), "
            "(SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
            "WHERE l.locktype = 'advisory' AND d.datname = current_database())"
        )

        async def state():
            async with pool.conn() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(ask)
                    return conn.autocommit, *(await cur.fetchone())

        try:
            before = await state()
            assert await kw.ensure_context_index(pool)
            return before, await state()
        finally:
            await pool.aclose()

    before, after = asyncio.run(go())
    assert before == after == (False, "0", "0", 0)


@live
def test_the_runner_installs_the_index_too(palace, tmp_path, monkeypatch):
    palace.file("d1", "facts: Alice>Palace")
    run_gateway(palace, tmp_path, monkeypatch)
    assert index_valid(palace)


@live
def test_a_graph_with_no_edge_table_yet_has_nothing_to_delete(palace, monkeypatch):
    """The start could not make the table (no rights, or busy): the first drawer's write makes it."""

    async def not_installed(pool):
        return False

    monkeypatch.setattr(kw, "ensure_context_index", not_installed)
    palace.file("d1", "facts: Alice>Palace")
    work(palace)
    assert palace.of("d1") == [("Alice", "Palace")] and palace.queue("d1") == (True, 1, None)
