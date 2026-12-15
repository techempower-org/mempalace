"""A sync peer is trusted for what it relays, not for its shape.

``apply_remote_event`` and ``apply_remote_artifact`` run the same checks on a
peer's data that ``append_event`` and ``put_artifact`` run on a local author,
``sync_with_peer`` refuses a page that does not advance the cursor it asked
from, and ``sync_all`` reports any peer failure instead of letting it stop
the round.
"""

import json
import os

import pytest

from mempalace import logsync
from mempalace.logstream import Logstream

pytestmark = pytest.mark.usefixtures("tokenless_http_hub")


@pytest.fixture
def tokenless_http_hub(monkeypatch):
    """Serve MCP HTTP without a bearer token, as ``mempalace serve --no-token`` does.

    Upstream keeps this fixture in its conftest; the fork's conftest does not
    carry it, so the port defines it here.
    """
    monkeypatch.delenv("MEMPALACE_MCP_HTTP_TOKEN", raising=False)
    monkeypatch.setenv("MEMPALACE_MCP_HTTP_ALLOW_INSECURE_NO_TOKEN", "1")


@pytest.fixture
def ls_a(tmp_dir):
    path = os.path.join(tmp_dir, "palace_a")
    os.makedirs(path)
    ls = Logstream(db_path=os.path.join(path, "logstream.sqlite3"))
    yield ls
    ls.close()


@pytest.fixture
def ls_b(tmp_dir):
    path = os.path.join(tmp_dir, "palace_b")
    os.makedirs(path)
    ls = Logstream(db_path=os.path.join(path, "logstream.sqlite3"))
    yield ls
    ls.close()


def _append(ls, body="x", **overrides):
    fields = dict(
        type="task.request",
        stream="project/mempalace",
        room="delegation",
        from_agent="agent-a",
        body=body,
    )
    fields.update(overrides)
    return ls.append_event(**fields)


def _remote_event(src, **overrides):
    """One of ``src``'s own ops, as /sync/ops would serve it, with edits."""
    _append(src, body="relayed")
    event = dict(src.list_ops(src.replica_id, 0)[-1])
    event.update(overrides)
    return event


class TestRemoteEventValidation:
    def test_a_clean_remote_event_still_applies(self, ls_a, ls_b):
        assert ls_a.apply_remote_event(_remote_event(ls_b), expected_origin=ls_b.replica_id)

    @pytest.mark.parametrize(
        "field, value, match",
        [
            ("id", "evt_x\nid: forged", "control characters"),
            ("id", "x" * 300, "maximum length"),
            ("type", "Task Request", "not a valid event type"),
            ("stream", 7, "must be a non-empty string"),
            ("status", "owned", "status="),
            ("body", ["not", "text"], "body must be a string"),
            ("origin_seq", "10", "origin_seq="),
            ("origin_seq", True, "origin_seq="),
            ("origin_seq", 10**18, "origin_seq="),
            ("origin_seq", -1, "origin_seq="),
            ("hlc", "a\x00b", "control characters"),
            ("artifact_ids", "art_1", "artifact_ids must be a list"),
            ("artifact_ids", ["ok", 3], "artifact_id must be a non-empty string"),
            ("metadata", "nope", "metadata must be an object"),
        ],
    )
    def test_malformed_fields_are_refused(self, ls_a, ls_b, field, value, match):
        event = _remote_event(ls_b, **{field: value})
        with pytest.raises(ValueError, match=match):
            ls_a.apply_remote_event(event)
        assert ls_a.version_vector().get(ls_b.replica_id) is None

    def test_body_over_the_cap_is_refused(self, ls_a, ls_b):
        event = _remote_event(ls_b, body="x" * (ls_a.max_body_bytes + 1))
        with pytest.raises(ValueError, match="maximum is"):
            ls_a.apply_remote_event(event)

    def test_event_for_another_origin_is_refused(self, ls_a, ls_b):
        event = _remote_event(ls_b)
        with pytest.raises(ValueError, match="not the origin"):
            ls_a.apply_remote_event(event, expected_origin="rep_cccccccccccc")
        # The forged cursor never lands in the version vector.
        assert ls_b.replica_id not in ls_a.version_vector()

    def test_a_non_object_is_refused(self, ls_a):
        with pytest.raises(ValueError, match="must be an object"):
            ls_a.apply_remote_event(["not", "an", "event"])


class TestRemoteArtifactValidation:
    @staticmethod
    def _artifact(src, **overrides):
        art = src.put_artifact(kind="note", content="hello", created_by="agent-b")
        record = dict(src.get_artifact(art["id"]))
        record.update(overrides)
        return record

    def test_a_clean_remote_artifact_still_applies(self, ls_a, ls_b):
        assert ls_a.apply_remote_artifact(self._artifact(ls_b))

    @pytest.mark.parametrize(
        "field, value, match",
        [
            ("kind", "exe", "kind="),
            ("sha256", "nothex", "64 lowercase hex"),
            ("sha256", "A" * 64, "64 lowercase hex"),
            ("content", 42, "content must be a non-empty string"),
            ("content", "a\x00b", "null bytes"),
            ("id", "art\n1", "control characters"),
            ("created_by", "x" * 300, "maximum length"),
        ],
    )
    def test_malformed_fields_are_refused(self, ls_a, ls_b, field, value, match):
        with pytest.raises(ValueError, match=match):
            ls_a.apply_remote_artifact(self._artifact(ls_b, **{field: value}))

    def test_oversized_content_is_refused_before_hashing(self, ls_a, ls_b):
        big = "x" * (ls_a.max_artifact_bytes + 1)
        with pytest.raises(ValueError, match="maximum is"):
            ls_a.apply_remote_artifact(self._artifact(ls_b, content=big, sha256="0" * 64))


class _StubTransport:
    def __init__(self, peers):
        self._peers = peers

    def peers(self):
        return list(self._peers)


class TestHostilePeer:
    """The anti-entropy round survives a peer that lies about its ops."""

    @staticmethod
    def _run(dst, fake_get):
        original = logsync._peer_get
        logsync._peer_get = fake_get
        try:
            return logsync.sync_with_peer(dst, "fake://evil")
        finally:
            logsync._peer_get = original

    def test_page_that_does_not_advance_ends_the_round(self, ls_a, ls_b):
        stale = _remote_event(ls_b)
        calls = []

        def fake_get(base_url, token, path, params=None):
            calls.append(path)
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": {ls_b.replica_id: 10**6}}
            if path == "/sync/ops":
                return {"events": [stale]}  # the same op, round after round
            raise AssertionError(path)

        ls_a.apply_remote_event(stale)  # we already hold it: its seq == after
        with pytest.raises(logsync.SyncPeerError, match="served origin_seq"):
            self._run(ls_a, fake_get)
        assert calls.count("/sync/ops") == 1

    @pytest.mark.parametrize("top", ["10", True, -5, 10**18, None])
    def test_version_vector_that_is_not_a_sequence_is_refused(self, ls_a, ls_b, top):
        def fake_get(base_url, token, path, params=None):
            return {"replica_id": "rep_evil", "version_vector": {ls_b.replica_id: top}}

        with pytest.raises(logsync.SyncPeerError, match="not a sequence number"):
            self._run(ls_a, fake_get)

    def test_non_object_answers_are_refused(self, ls_a):
        with pytest.raises(logsync.SyncPeerError, match="did not answer with an object"):
            self._run(ls_a, lambda *a, **k: ["nope"])
        with pytest.raises(logsync.SyncPeerError, match="is not an object"):
            self._run(ls_a, lambda *a, **k: {"version_vector": ["nope"]})

    def test_event_served_under_another_origin_is_refused(self, ls_a, ls_b):
        event = _remote_event(ls_b)

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": {"rep_cccccccccccc": 5}}
            return {"events": [event]}

        with pytest.raises(ValueError, match="not the origin"):
            self._run(ls_a, fake_get)
        assert ls_b.replica_id not in ls_a.version_vector()
        assert "rep_cccccccccccc" not in ls_a.version_vector()

    def test_round_is_bounded_even_when_the_peer_always_has_more(self, ls_a, ls_b, monkeypatch):
        monkeypatch.setattr(logsync, "_MAX_BATCHES_PER_ORIGIN", 3)
        monkeypatch.setattr(logsync, "_PULL_BATCH", 1)
        for _ in range(6):
            _append(ls_b)
        served = []

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": ls_b.replica_id, "version_vector": {ls_b.replica_id: 10**6}}
            page = ls_b.list_ops(params["origin"], after_seq=int(params["after"]), limit=1)
            served.append(len(page))
            return {"events": page}

        stats = self._run(ls_a, fake_get)
        assert stats["pulled_events"] == 3
        assert len(served) == 3
        # The next round carries on from where this one stopped.
        stats = self._run(ls_a, fake_get)
        assert stats["pulled_events"] == 3

    def test_sync_all_reports_any_peer_failure_and_continues(self, ls_a, ls_b, monkeypatch):
        def fake_get(base_url, token, path, params=None):
            if base_url == "fake://evil":
                raise RuntimeError("peer sent garbage")
            if path == "/sync/version_vector":
                return {"replica_id": ls_b.replica_id, "version_vector": ls_b.version_vector()}
            if path == "/sync/ops":
                return {
                    "events": ls_b.list_ops(
                        params["origin"], after_seq=int(params["after"]), limit=int(params["limit"])
                    )
                }
            raise AssertionError(path)

        _append(ls_b)
        monkeypatch.setattr(logsync, "_peer_get", fake_get)
        transport = _StubTransport([{"name": "evil", "url": "fake://evil"}, {"url": "fake://b"}])
        results = logsync.sync_all(ls_a, "unused", transport=transport)
        assert results[0]["error"] == "peer sent garbage"
        assert results[1]["pulled_events"] == 1


# --- Fork additions: upstream 1dc2ce4a's hlc check carries no test upstream ---


class TestRemoteHlcIsAClock:
    """A peer's hlc must parse: ``Logstream()`` seeds its clock from the newest
    stamp in the log, and "not-a-clock" sorts above every real stamp."""

    @pytest.mark.parametrize("value", ["not-a-clock", "9999999999999-zz-replica", ""])
    def test_unparseable_hlc_is_refused(self, ls_a, ls_b, value):
        event = _remote_event(ls_b, hlc=value)
        with pytest.raises(ValueError):
            ls_a.apply_remote_event(event, expected_origin=ls_b.replica_id)

    def test_log_holding_a_bad_stamp_still_opens(self, tmp_dir, caplog):
        import sqlite3

        from mempalace.hlc import parse

        path = os.path.join(tmp_dir, "palace_c")
        os.makedirs(path)
        db = os.path.join(path, "logstream.sqlite3")
        ls = Logstream(db_path=db)
        _append(ls, body="first")
        good = ls.list_ops(ls.replica_id, 0)[-1]["hlc"]
        ls.close()
        # A row written before the check existed: a stamp parse() rejects,
        # which sorts above every well-formed one in TEXT order.
        conn = sqlite3.connect(db)
        assert (
            conn.execute("UPDATE events SET hlc = 'not-a-clock' WHERE hlc = ?", (good,)).rowcount
            == 1
        )
        conn.commit()
        conn.close()
        with caplog.at_level("WARNING"):
            ls = Logstream(db_path=db)
        try:
            _append(ls, body="after reopen")
            parse(ls.list_ops(ls.replica_id, 0)[-1]["hlc"])
        finally:
            ls.close()
        assert "malformed hlc" in caplog.text


# --- xreview round 1 on PR 714 ---------------------------------------------


def _artifact_event(src, **overrides):
    """One of ``src``'s ops that carries an artifact, as /sync/ops serves it."""
    art = src.put_artifact(kind="note", content="artifact body", created_by="agent-a")
    _append(src, body="with artifact", artifact_ids=[art["id"]])
    event = dict(src.list_ops(src.replica_id, 0)[-1])
    event.update(overrides)
    return event, art


class TestHostilePeerShapes:
    """A present value of the wrong type is refused, even when it is falsy."""

    _run = staticmethod(TestHostilePeer._run)

    @pytest.mark.parametrize("vector", [[], 0, "", False])
    def test_falsy_version_vector_of_the_wrong_type(self, ls_a, vector):
        with pytest.raises(logsync.SyncPeerError, match="version_vector is not an object"):
            self._run(ls_a, lambda *a, **k: {"replica_id": "rep_evil", "version_vector": vector})

    @pytest.mark.parametrize("page", [[], {}, {"events": {}}, {"events": False}, {"events": 0}])
    def test_falsy_page_of_the_wrong_shape(self, ls_a, ls_b, page):
        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": {ls_b.replica_id: 5}}
            return page

        with pytest.raises(logsync.SyncPeerError, match="/sync/ops"):
            self._run(ls_a, fake_get)

    @pytest.mark.parametrize("ids", [0, {}, "", False])
    def test_falsy_artifact_ids_of_the_wrong_type(self, ls_a, ls_b, ids):
        event = _remote_event(ls_b, artifact_ids=ids)

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": {ls_b.replica_id: 10}}
            return {"events": [event]}

        with pytest.raises((logsync.SyncPeerError, ValueError), match="artifact_ids"):
            self._run(ls_a, fake_get)

    def test_page_larger_than_asked_is_refused(self, ls_a, ls_b, monkeypatch):
        monkeypatch.setattr(logsync, "_PULL_BATCH", 1)
        _append(ls_b)
        _append(ls_b)

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": ls_b.version_vector()}
            return {"events": ls_b.list_ops(ls_b.replica_id, 0)}

        with pytest.raises(logsync.SyncPeerError, match="more than the 1 asked for"):
            self._run(ls_a, fake_get)
        assert ls_b.replica_id not in ls_a.version_vector()


class TestHostilePeerArtifacts:
    _run = staticmethod(TestHostilePeer._run)

    def test_artifact_answer_for_another_id_is_refused_and_not_stored(self, ls_a, ls_b):
        event, art = _artifact_event(ls_b)
        other = ls_b.put_artifact(kind="note", content="unrelated", created_by="agent-a")

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": ls_b.version_vector()}
            if path == "/sync/ops":
                return {"events": [event]}
            return {"artifact": ls_b.get_artifact(other["id"])}

        with pytest.raises(logsync.SyncPeerError, match="answered for artifact"):
            self._run(ls_a, fake_get)
        assert not ls_a.has_artifact(other["id"])

    def test_event_that_will_be_refused_fetches_no_artifact(self, ls_a, ls_b):
        event, art = _artifact_event(ls_b, type="Not A Type")
        paths = []

        def fake_get(base_url, token, path, params=None):
            paths.append(path)
            if path == "/sync/version_vector":
                return {"replica_id": "rep_evil", "version_vector": ls_b.version_vector()}
            if path == "/sync/ops":
                return {"events": [event]}
            return {"artifact": ls_b.get_artifact(art["id"])}

        with pytest.raises(ValueError, match="not a valid event type"):
            self._run(ls_a, fake_get)
        assert "/sync/artifact" not in paths
        assert not ls_a.has_artifact(art["id"])


class TestHostilePeerBudget:
    _run = staticmethod(TestHostilePeer._run)

    def test_too_many_origins_is_refused(self, ls_a, monkeypatch):
        monkeypatch.setattr(logsync, "_MAX_ORIGINS_PER_ROUND", 3)
        vector = {f"rep_{i:012d}": 1 for i in range(4)}
        with pytest.raises(logsync.SyncPeerError, match="4 origins"):
            self._run(ls_a, lambda *a, **k: {"replica_id": "rep_evil", "version_vector": vector})

    def test_request_budget_ends_the_round_and_the_next_carries_on(self, ls_a, ls_b, monkeypatch):
        monkeypatch.setattr(logsync, "_MAX_REQUESTS_PER_ROUND", 3)
        monkeypatch.setattr(logsync, "_PULL_BATCH", 1)
        for _ in range(4):
            _append(ls_b)
        calls = []

        def fake_get(base_url, token, path, params=None):
            calls.append(path)
            if path == "/sync/version_vector":
                return {"replica_id": ls_b.replica_id, "version_vector": ls_b.version_vector()}
            page = ls_b.list_ops(params["origin"], after_seq=int(params["after"]), limit=1)
            return {"events": page}

        stats = self._run(ls_a, fake_get)
        assert len(calls) == 3  # the vector and two pages
        assert stats["pulled_events"] == 2
        assert stats["budget_exhausted"] is True
        calls.clear()
        stats = self._run(ls_a, fake_get)
        assert stats["pulled_events"] == 2


class TestSseIdFraming:
    def test_nul_in_a_legacy_id_does_not_reach_the_id_field(self):
        from mempalace.mcp_server import _sse_event_id

        assert _sse_event_id("evt_1\r\nid: forged\x00x") == "evt_1  id: forged x"
        assert _sse_event_id("evt_ok") == "evt_ok"


class TestTransportResponseCap:
    def test_a_reply_past_the_cap_is_refused(self, monkeypatch):
        import io

        from mempalace import transport

        class _Resp(io.BytesIO):
            def __init__(self, data=b""):
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(transport, "_MAX_RESPONSE_BYTES", 16)
        monkeypatch.setattr(
            transport,
            "_open_peer",
            lambda request, timeout, deadline: _Resp(b'{"x": "' + b"a" * 64 + b'"}'),
        )
        with pytest.raises(transport.TransportError, match="more than 16 bytes"):
            transport.http_request("http://peer.invalid", "", "/sync/version_vector")
        monkeypatch.setattr(
            transport, "_open_peer", lambda request, timeout, deadline: _Resp(b'{"x": 1}')
        )
        assert transport.http_request("http://peer.invalid", "", "/x") == {"x": 1}


class TestBudgetNeverStallsAnEvent:
    """An event naming more missing artifacts than one round's budget is still
    pulled: the artifacts a round fetches are stored, so each round needs
    fewer, and the event lands once all are there."""

    _run = staticmethod(TestHostilePeer._run)

    def test_event_with_more_artifacts_than_the_budget_lands_over_rounds(
        self, ls_a, ls_b, monkeypatch
    ):
        monkeypatch.setattr(logsync, "_MAX_REQUESTS_PER_ROUND", 4)
        arts = [
            ls_b.put_artifact(kind="note", content=f"part {i}", created_by="agent-a")["id"]
            for i in range(5)
        ]
        _append(ls_b, body="five parts", artifact_ids=arts)

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": ls_b.replica_id, "version_vector": ls_b.version_vector()}
            if path == "/sync/ops":
                page = ls_b.list_ops(
                    params["origin"], after_seq=int(params["after"]), limit=int(params["limit"])
                )
                return {"events": page}
            return {"artifact": ls_b.get_artifact(params["id"])}

        rounds = 0
        while ls_b.replica_id not in ls_a.version_vector():
            rounds += 1
            assert rounds <= 5, "the event never landed"
            stats = self._run(ls_a, fake_get)
        assert stats["pulled_events"] == 1
        assert all(ls_a.has_artifact(a) for a in arts)


# --- xreview round 2 on PR 714 ---------------------------------------------


class _TrickleServer:
    """A real HTTP server that sends its headers at once, then the body a
    byte at a time, each well inside the socket timeout."""

    def __init__(self, body: bytes, gap_s: float):
        import http.server
        import threading

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                import time as _t

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    for i in range(len(body)):
                        if outer.stop.is_set():
                            return
                        self.wfile.write(body[i : i + 1])
                        self.wfile.flush()
                        _t.sleep(gap_s)
                except OSError:
                    return

            def log_message(self, *args):
                pass

        self.stop = threading.Event()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()


class TestTransportBounds:
    def test_a_trickled_body_is_refused_at_the_deadline(self):
        import time

        from mempalace import transport

        server = _TrickleServer(b'{"version_vector": {}}' + b" " * 400, gap_s=0.02)
        try:
            t0 = time.monotonic()
            with pytest.raises(transport.TransportError, match="deadline"):
                transport.http_request(server.url, "", "/sync/version_vector", deadline_s=0.5)
            assert time.monotonic() - t0 < 3.0
        finally:
            server.close()

    def test_a_prompt_reply_is_read_whole(self):
        from mempalace import transport

        server = _TrickleServer(b'{"ok": 1}', gap_s=0.0)
        try:
            assert transport.http_request(server.url, "", "/x", deadline_s=5) == {"ok": 1}
        finally:
            server.close()

    def test_too_many_objects_under_the_byte_cap_is_refused(self, monkeypatch):
        import io

        from mempalace import transport

        class _Resp(io.BytesIO):
            def __init__(self, data=b""):
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        # Objects, arrays and scalars all count; commas inside strings do not.
        for body in (
            b"[" + b",".join([b"{}"] * 50) + b"]",
            b"[" + b",".join([b"[]"] * 50) + b"]",
            b"[" + b",".join([b"0"] * 50) + b"]",
        ):
            monkeypatch.setattr(
                transport, "_open_peer", lambda request, timeout, deadline: _Resp(body)
            )
            with pytest.raises(transport.ReplyTooLarge, match="more than 10 JSON values"):
                transport.http_request("http://peer.invalid", "", "/x", max_values=10)
            # An upper bound: a container after a comma counts twice.
            assert (
                len(transport.http_request("http://peer.invalid", "", "/x", max_values=110)) == 50
            )
        body = b'{"body": "' + b"a, [b], {c}, " * 100 + b'"}'
        monkeypatch.setattr(transport, "_open_peer", lambda request, timeout, deadline: _Resp(body))
        assert transport.http_request("http://peer.invalid", "", "/x", max_values=3)["body"]

    def test_sync_endpoints_get_their_own_limits(self, monkeypatch):
        seen = {}

        def fake_http_request(base_url, token, path, params=None, **kw):
            seen[path] = (kw.get("max_bytes"), kw.get("max_values"))
            return {}

        monkeypatch.setattr(logsync, "http_request", fake_http_request)
        for path in ("/sync/version_vector", "/sync/ops", "/sync/artifact"):
            logsync._peer_get("http://peer.invalid", "", path, {})
        assert seen == {path: logsync._ENDPOINT_LIMITS[path] for path in seen}
        assert all(b <= 32 * 1024 * 1024 for b, _o in seen.values())


class TestSyncRoundBounds:
    _run = staticmethod(TestHostilePeer._run)

    def test_an_oversized_page_is_asked_for_again_smaller(self, ls_a, ls_b):
        from mempalace.transport import ReplyTooLarge

        for _ in range(5):
            _append(ls_b)
        limits = []

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": ls_b.replica_id, "version_vector": ls_b.version_vector()}
            limits.append(int(params["limit"]))
            if int(params["limit"]) > 2:
                raise ReplyTooLarge("too big")
            page = ls_b.list_ops(
                params["origin"], after_seq=int(params["after"]), limit=int(params["limit"])
            )
            return {"events": page}

        stats = self._run(ls_a, fake_get)
        assert stats["pulled_events"] == 5
        assert limits[0] == logsync._PULL_BATCH
        assert all(b < a for a, b in zip(limits, limits[1:]) if a > 2)
        assert all(n <= 2 for n in limits[-3:])

    def test_a_page_too_large_even_at_one_event_fails_the_peer(self, ls_a, ls_b):
        from mempalace.transport import ReplyTooLarge

        _append(ls_b)

        def fake_get(base_url, token, path, params=None):
            if path == "/sync/version_vector":
                return {"replica_id": ls_b.replica_id, "version_vector": ls_b.version_vector()}
            raise ReplyTooLarge("too big")

        with pytest.raises(ReplyTooLarge):
            self._run(ls_a, fake_get)

    def test_the_round_deadline_ends_the_round(self, ls_a, ls_b, monkeypatch):
        _append(ls_b)
        monkeypatch.setattr(logsync, "_MAX_ROUND_SECONDS", -1)
        calls = []

        def fake_get(base_url, token, path, params=None):
            calls.append(path)
            return {"replica_id": ls_b.replica_id, "version_vector": ls_b.version_vector()}

        stats = self._run(ls_a, fake_get)
        # Even the opening vector request needs admission (xreview round 6).
        assert calls == []
        assert stats["budget_exhausted"] is True
        assert stats["pulled_events"] == 0


class TestValueCountIsLinear:
    """The pre-parse count scans each string once: an unterminated string of
    escaped quotes must not restart the scan at every quote (quadratic)."""

    def test_unterminated_escaped_quotes_are_refused_quickly(self, monkeypatch):
        import io
        import time

        from mempalace import transport

        class _Resp(io.BytesIO):
            def __init__(self, data=b""):
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        body = b'["' + b'\\"' * 200_000
        monkeypatch.setattr(transport, "_open_peer", lambda request, timeout, deadline: _Resp(body))
        t0 = time.process_time()
        with pytest.raises(transport.TransportError):
            transport.http_request("http://peer.invalid", "", "/x")
        assert time.process_time() - t0 < 2.0

    def test_an_unterminated_string_is_refused_by_the_count(self):
        from mempalace import transport

        for raw in (b'["abc', b'{"a": "b\\"}', b'["x", "y]'):
            with pytest.raises(ValueError, match="unterminated"):
                transport._json_value_count(raw, 1000)

    def test_counting_stops_once_past_the_cap(self):
        from mempalace import transport

        assert transport._json_value_count(b"[" + b",".join([b'""'] * 1000) + b"]", 10) > 10
        assert transport._json_value_count(b'{"a, [b]": "{c}, d"}', 100) == 2


# --- xreview round 3 on PR 714 ---------------------------------------------


class _ChunkedServer:
    """A real HTTP/1.1 server that answers with a chunked body."""

    def __init__(self, raw_tail: bytes, content_length=None):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Transfer-Encoding", "chunked")
                if content_length is not None:
                    self.send_header("Content-Length", str(content_length))
                self.end_headers()
                try:
                    self.wfile.write(raw_tail)
                    self.wfile.flush()
                    import time as _t

                    _t.sleep(5)
                except OSError:
                    return

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TestTransportFraming:
    def test_a_chunked_reply_is_refused_before_its_body_is_read(self):
        import time

        from mempalace import transport

        # A chunk-size line that never ends: read1 would wait inside framing.
        server = _ChunkedServer(b"7fff")
        try:
            t0 = time.monotonic()
            with pytest.raises(transport.TransportError, match="Content-Length"):
                transport.http_request(server.url, "", "/sync/ops", deadline_s=30)
            assert time.monotonic() - t0 < 3.0
        finally:
            server.close()

    def test_chunked_with_a_content_length_too_is_refused(self):
        import time

        from mempalace import transport

        # Transfer-Encoding wins over Content-Length in http.client, so the
        # length alone would not keep read1 out of the chunk framing.
        server = _ChunkedServer(b"7fff", content_length=4)
        try:
            t0 = time.monotonic()
            with pytest.raises(transport.TransportError, match="chunked"):
                transport.http_request(server.url, "", "/sync/ops", deadline_s=30)
            assert time.monotonic() - t0 < 3.0
        finally:
            server.close()

    def test_a_declared_length_past_the_cap_is_refused_unread(self, monkeypatch):
        import io

        from mempalace import transport

        class _Resp(io.BytesIO):
            headers = {"Content-Length": str(10**9)}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, n=-1):
                raise AssertionError("the body must not be read")

        monkeypatch.setattr(
            transport, "_open_peer", lambda request, timeout, deadline: _Resp(b"{}")
        )
        with pytest.raises(transport.ReplyTooLarge, match="declares"):
            transport.http_request("http://peer.invalid", "", "/x", max_bytes=1024)


class TestValueCountMemory:
    """The count runs in memory proportional to the reply, whatever the
    string contents: no per-escape matcher state."""

    @pytest.mark.parametrize("closed", [True, False])
    def test_escape_heavy_string_stays_within_a_small_multiple(self, closed):
        import tracemalloc

        from mempalace import transport

        raw = b'["' + b'\\"' * 2_000_000 + (b'"]' if closed else b"")
        tracemalloc.start()
        try:
            try:
                transport._json_value_count(raw, 10)
            except ValueError:
                assert not closed
            _cur, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 4 * len(raw)


class TestLegitRecordsFitTheCaps:
    """The worst record a local author may write fits the endpoint caps it
    is served under: an artifact under /sync/artifact, one event under a
    one-event /sync/ops page."""

    @staticmethod
    def _max_metadata():
        from mempalace.logstream import MAX_METADATA_BYTES

        meta, i = {}, 0
        while True:
            meta[str(i)] = 0
            if len(json.dumps(meta, sort_keys=True).encode()) > MAX_METADATA_BYTES:
                del meta[str(i)]
                return meta
            i += 1

    def test_artifact_with_maximal_metadata_fits(self, ls_b):
        from mempalace import transport

        art = ls_b.put_artifact(
            kind="note", content="x", created_by="agent-a", metadata=self._max_metadata()
        )
        raw = json.dumps({"artifact": ls_b.get_artifact(art["id"])}, ensure_ascii=False).encode()
        max_bytes, max_values = logsync._ENDPOINT_LIMITS["/sync/artifact"]
        assert len(raw) <= max_bytes
        assert transport._json_value_count(raw, max_values) <= max_values

    def test_event_with_maximal_metadata_and_artifacts_fits_one_event_page(self, ls_b):
        from mempalace import transport
        from mempalace.logstream import MAX_ARTIFACT_IDS

        arts = [
            ls_b.put_artifact(kind="note", content=str(i), created_by="agent-a")["id"]
            for i in range(MAX_ARTIFACT_IDS)
        ]
        _append(ls_b, body='"' * 200_000, artifact_ids=arts, metadata=self._max_metadata())
        page = ls_b.list_ops(ls_b.replica_id, 0)[-1:]
        raw = json.dumps({"events": page}, ensure_ascii=False).encode()
        max_bytes, max_values = logsync._ENDPOINT_LIMITS["/sync/ops"]
        assert len(raw) <= max_bytes
        assert transport._json_value_count(raw, max_values) <= max_values

    def test_more_artifact_ids_than_the_cap_are_refused_both_ways(self, ls_a, ls_b):
        from mempalace.logstream import MAX_ARTIFACT_IDS

        ids = [f"art_{i}" for i in range(MAX_ARTIFACT_IDS + 1)]
        cap = f"more than {MAX_ARTIFACT_IDS} artifacts"
        with pytest.raises(ValueError, match=cap):
            _append(ls_b, artifact_ids=ids)
        with pytest.raises(ValueError, match=cap):
            ls_a.check_remote_event(_remote_event(ls_b, artifact_ids=ids))


class TestTransportReadsNoMoreThanDeclared:
    def test_only_the_declared_body_is_read(self, monkeypatch):
        import io

        from mempalace import transport

        reads = []

        class _Longer(io.BytesIO):
            headers = {"Content-Length": "8"}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, n=-1):
                reads.append(n)
                return super().read1(n)

        resp = _Longer(b'{"a": 1}' + b"x" * 64)
        monkeypatch.setattr(transport, "_open_peer", lambda request, timeout, deadline: resp)
        assert transport.http_request("http://peer.invalid", "", "/x", max_bytes=1024) == {"a": 1}
        # Never asked for, nor consumed, a byte past the declared length.
        assert resp.tell() == 8
        assert all(0 < n <= 8 for n in reads)

    def test_a_reader_returning_more_than_asked_is_refused(self, monkeypatch):
        import io

        from mempalace import transport

        class _Overflowing(io.BytesIO):
            headers = {"Content-Length": "8"}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, n=-1):
                return super().read1(-1)

        body = b'{"a": 1}' + b" " * 64
        monkeypatch.setattr(
            transport, "_open_peer", lambda request, timeout, deadline: _Overflowing(body)
        )
        with pytest.raises(transport.ReplyTooLarge, match="more than the 8 bytes"):
            transport.http_request("http://peer.invalid", "", "/x", max_bytes=1024)


# --- xreview round 4 on PR 714 ---------------------------------------------


class _ShortServer:
    """A real HTTP/1.1 server that declares more body than it sends, then closes."""

    def __init__(self, body: bytes, declared: int):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(declared))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TestTransportTruncatedReply:
    def test_valid_json_shorter_than_its_declared_length_is_refused(self):
        from mempalace import transport

        server = _ShortServer(b'{"version_vector": {}}', declared=1000)
        try:
            with pytest.raises(transport.TransportError, match="ended after"):
                transport.http_request(server.url, "", "/sync/version_vector", deadline_s=30)
        finally:
            server.close()

    def test_a_reply_of_exactly_its_declared_length_is_read(self):
        from mempalace import transport

        body = b'{"version_vector": {}}'
        server = _ShortServer(body, declared=len(body))
        try:
            got = transport.http_request(server.url, "", "/sync/version_vector", deadline_s=30)
        finally:
            server.close()
        assert got == {"version_vector": {}}


class TestValueCountMemoryManyStrings:
    """Millions of short strings: the count must not build a per-match
    fragment list for the whole reply."""

    def test_many_short_strings_stay_within_a_small_multiple(self):
        import tracemalloc

        from mempalace import transport

        raw = b"[" + b'"", ' * 2_500_000 + b'""]'
        tracemalloc.start()
        try:
            n = transport._json_value_count(raw, 10**9)
            _cur, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert n == 2_500_000 + 2
        assert peak < 4 * len(raw)

    def test_a_string_spanning_the_count_window_is_not_counted(self, monkeypatch):
        from mempalace import transport

        inner = b"a,[{" * 50_000
        raw = b'["' + inner + b'", 1, {"k": "' + inner + b'"}]'
        # Outside the strings: two commas, one bracket, one brace, plus one.
        assert transport._json_value_count(raw, 10**9) == 5

    def test_counting_stops_at_the_first_window_past_the_cap(self, monkeypatch):
        from mempalace import transport

        calls = []
        real = transport._BARE_STRING

        class _Counting:
            def sub(self, repl, data):
                calls.append(len(data))
                return real.sub(repl, data)

        monkeypatch.setattr(transport, "_BARE_STRING", _Counting())
        raw = b"[" + b'"", ' * 1_000_000 + b'""]'
        assert transport._json_value_count(raw, 10) > 10
        assert len(calls) == 1


# --- xreview round 5 on PR 714 ---------------------------------------------


class _Body:
    def __init__(self, n):
        self.headers = {"Content-Length": str(n)}


class TestReadBoundedPerRead:
    def test_one_byte_more_than_asked_is_refused_below_the_declared_length(self):
        from mempalace import transport

        class _OneOver(_Body):
            first = True

            def read1(self, n):
                # One byte over on the first read only: the running total
                # stays below the declared length to the end.
                extra, self.first = (1 if self.first else 0), False
                return b" " * (n + extra)

        with pytest.raises(transport.ReplyTooLarge, match="more than the"):
            transport._read_bounded(_OneOver(200_000), "u", 10**6, deadline=float("inf"))

    def test_a_read_that_finishes_after_the_deadline_is_refused(self, monkeypatch):
        import time

        from mempalace import transport

        now = [100.0]
        monkeypatch.setattr(time, "monotonic", lambda: now[0])

        class _Late(_Body):
            def read1(self, n):
                now[0] = 200.0  # the read returns after the deadline
                return b"{}"

        with pytest.raises(transport.TransportError, match="deadline"):
            transport._read_bounded(_Late(2), "u", 1024, deadline=150.0)

    def test_no_body_is_read_once_the_deadline_has_passed(self):
        import time

        from mempalace import transport

        class _Unread(_Body):
            def read1(self, n):
                raise AssertionError("the body must not be read past the deadline")

        # Headers trickled past the deadline: the body is not started.
        with pytest.raises(transport.TransportError, match="deadline"):
            transport._read_bounded(_Unread(2), "u", 1024, deadline=time.monotonic() - 1)


# --- S2f (Flow 164d75d9): one connection deadline, through _net -------------


class _ContinueServer:
    """A real HTTP server that answers every request with ``100 Continue``
    blocks for ever, each well inside the socket timeout."""

    def __init__(self, gap_s: float = 0.05):
        import http.server
        import threading

        outer = self
        self.paths = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                import time as _t

                outer.paths.append(self.path)
                try:
                    while not outer.stop.is_set():
                        self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                        self.wfile.flush()
                        _t.sleep(gap_s)
                except OSError:
                    return

            def log_message(self, *args):
                pass

        self.stop = threading.Event()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()


class _SyncPeerServer:
    """A real HTTP sync peer serving ``ls``'s vector and ops, precomputed on
    the test's thread (a Logstream connection stays on its own thread)."""

    def __init__(self, ls):
        import http.server
        import threading
        import urllib.parse

        outer = self
        self.paths = []
        vector = {"replica_id": ls.replica_id, "version_vector": ls.version_vector()}
        ops = {
            origin: ls.list_ops(origin, after_seq=0, limit=10_000) for origin in ls.version_vector()
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                outer.paths.append(url.path)
                q = dict(urllib.parse.parse_qsl(url.query))
                if url.path == "/sync/version_vector":
                    reply = vector
                elif url.path == "/sync/ops":
                    after, limit = int(q["after"]), int(q["limit"])
                    page = [e for e in ops.get(q["origin"], []) if e["origin_seq"] > after][:limit]
                    reply = {"events": page}
                else:
                    self.send_error(404)
                    return
                body = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _in_thread(fn, limit_s):
    """Run ``fn`` on a thread so that a hang fails the test instead of the run."""
    import threading
    import time

    box = {}

    def run():
        t0 = time.monotonic()
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            box["error"] = exc
        box["elapsed"] = time.monotonic() - t0

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(limit_s)
    assert not thread.is_alive(), f"still running after {limit_s} s: no deadline landed"
    return box


class TestConnectionDeadline:
    def test_repeated_100_continue_is_refused_at_the_deadline(self):
        from mempalace import transport

        server = _ContinueServer()
        try:
            box = _in_thread(
                lambda: transport.http_request(
                    server.url, "", "/sync/version_vector", deadline_s=0.5
                ),
                15,
            )
            assert isinstance(box.get("error"), transport.TransportError), box
            assert "deadline" in str(box["error"])
            assert box["elapsed"] < 2.0
        finally:
            server.close()

    def test_sync_all_moves_on_to_the_next_peer(self, ls_a, ls_b, monkeypatch):
        # Socket timeout 0.5 s, so the default deadline is 2 s; each 100
        # Continue block comes ten times inside the socket timeout.
        monkeypatch.setenv("MEMPALACE_SYNC_HTTP_TIMEOUT", "0.5")
        _append(ls_b)
        hostile, good = _ContinueServer(), _SyncPeerServer(ls_b)
        try:
            peers = [{"name": "continue", "url": hostile.url}, {"name": "b", "url": good.url}]
            box = _in_thread(
                lambda: logsync.sync_all(ls_a, "unused", transport=_StubTransport(peers)), 30
            )
            results = box.get("value")
            assert results is not None, box
            assert hostile.paths == ["/sync/version_vector"]
            assert "deadline" in results[0]["error"]
            assert "/sync/version_vector" in good.paths
            assert results[1].get("error") is None, results[1]
            assert results[1]["pulled_events"] == 1
            assert box["elapsed"] < 10.0
        finally:
            hostile.close()
            good.close()

    def test_a_body_read_in_progress_ends_at_the_deadline(self, monkeypatch):
        from mempalace import transport

        # A byte every 3 s: inside the 5 s socket timeout, far past the
        # deadline. The read in progress ends at the deadline, not 3 s later.
        monkeypatch.setenv("MEMPALACE_SYNC_HTTP_TIMEOUT", "5")
        server = _TrickleServer(b'{"version_vector": {}}', gap_s=3.0)
        try:
            box = _in_thread(
                lambda: transport.http_request(server.url, "", "/x", deadline_s=0.5), 15
            )
            assert isinstance(box.get("error"), transport.TransportError), box
            assert box["elapsed"] < 2.0
        finally:
            server.close()

    def test_the_deadline_reaches_the_opener(self, monkeypatch):
        import time

        from mempalace import _net, transport

        seen = []

        def fake_urlopen(request, timeout=None, *, deadline=None):
            seen.append((timeout, deadline))
            raise OSError("probe")

        monkeypatch.setattr(_net, "urlopen", fake_urlopen)
        monkeypatch.setenv("MEMPALACE_SYNC_HTTP_TIMEOUT", "7")
        t0 = time.monotonic()
        with pytest.raises(transport.TransportError):
            transport.http_request("http://peer.invalid", "", "/x", deadline_s=3)
        ((timeout, deadline),) = seen
        assert timeout == 7
        assert t0 + 3 <= deadline <= time.monotonic() + 3


class TestHttpErrorIsClosed:
    """xreview round 1 on PR 716: an error reply owns its socket, and the
    TransportError keeps the HTTPError as its __context__."""

    @pytest.mark.parametrize("status", [302, 500])
    def test_the_error_reply_is_closed_before_it_is_translated(self, status):
        import http.server
        import threading
        import urllib.error

        from mempalace import transport

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"error": 1}'
                self.send_response(status)
                self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}"
            with pytest.raises(transport.TransportError) as caught:
                transport.http_request(url, "", "/x", deadline_s=5)
            held = caught.value.__context__
            assert isinstance(held, urllib.error.HTTPError) and held.code == status
            assert held.fp.closed
        finally:
            server.shutdown()
            server.server_close()
