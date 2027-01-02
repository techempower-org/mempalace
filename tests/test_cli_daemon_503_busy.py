"""test_cli_daemon_503_busy.py — a 503 with Retry-After is BUSY, not an outage.

palace-daemon answers ``/search/fast`` with **503 and ``Retry-After: 5``** when
postgres cancels the BM25 statement at its time cap (palace-daemon#518): nothing
failed, and the same search answers 200 a few seconds later. The CLI read every
5xx as ``DaemonError`` — ``daemon REST /search/fast failed (503): Service
Unavailable`` — and ``_fail_daemon`` rendered that as ``daemon_unreachable``:
"check the daemon", while the daemon was up and had said "try again in 5 s".

A 503 that carries ``Retry-After`` is the HTTP form of the JSON-RPC ``-32003``
the CLI already knows (#526): the daemon is there and asks for a retry. It now
raises ``DaemonBusyError`` (still a ``DaemonError``, still exit 2) with the
daemon's own words and the wait it named. Every other 5xx is unchanged, and so
is a 503 without ``Retry-After``: without the header the daemon has not said it
will recover, so nothing here guesses that it will.
"""

import argparse
import email.message
import io
import json
import urllib.error
from unittest.mock import patch

import pytest

DETAIL = (
    "GET /search/fast failed: QueryCanceled: the BM25 statement was cancelled "
    "(its time cap, or an operator); try again"
)


def _headers(retry_after):
    msg = email.message.Message()
    if retry_after is not None:
        msg["Retry-After"] = retry_after
    return msg


def _http_error(code, retry_after="5", detail=DETAIL, reason="Service Unavailable"):
    body = json.dumps({"detail": detail}).encode()
    return urllib.error.HTTPError(
        "http://daemon.example:8085/search/fast",
        code,
        reason,
        _headers(retry_after),
        io.BytesIO(body),
    )


def _call(err):
    from mempalace import cli

    env = {"PALACE_DAEMON_URL": "http://daemon.example:8085"}
    with (
        patch.dict("os.environ", env, clear=True),
        patch("mempalace.cli.urlopen_with_wake", side_effect=err),
    ):
        return cli._call_daemon_rest("/search/fast", {"q": "x", "limit": 3})


class TestTransport:
    def test_503_with_retry_after_is_busy(self):
        from mempalace import cli

        with pytest.raises(cli.DaemonBusyError) as ei:
            _call(_http_error(503))
        assert ei.value.route == "/search/fast"
        assert DETAIL in ei.value.detail, "the daemon's own words, verbatim"
        assert ei.value.retry_after == 5

    def test_busy_is_still_a_daemon_error(self):
        from mempalace import cli

        with pytest.raises(cli.DaemonError):
            _call(_http_error(503))

    def test_503_without_retry_after_is_not_busy(self):
        from mempalace import cli

        with pytest.raises(cli.DaemonError) as ei:
            _call(_http_error(503, retry_after=None))
        assert not isinstance(ei.value, cli.DaemonBusyError)

    def test_500_with_retry_after_is_not_busy(self):
        from mempalace import cli

        with pytest.raises(cli.DaemonError) as ei:
            _call(_http_error(500, reason="Internal Server Error"))
        assert not isinstance(ei.value, cli.DaemonBusyError)

    def test_a_date_retry_after_is_busy_with_no_seconds(self):
        from mempalace import cli

        with pytest.raises(cli.DaemonBusyError) as ei:
            _call(_http_error(503, retry_after="Sat, 02 Jan 2027 16:40:00 GMT"))
        assert ei.value.retry_after is None

    def test_an_empty_body_still_names_the_status(self):
        from mempalace import cli

        err = urllib.error.HTTPError(
            "http://daemon.example:8085/search/fast",
            503,
            "Service Unavailable",
            _headers("5"),
            io.BytesIO(b""),
        )
        with pytest.raises(cli.DaemonBusyError) as ei:
            _call(err)
        assert ei.value.detail, "never an empty explanation"


def _args(mode, fmt="json"):
    return argparse.Namespace(
        query="parameter handler",
        wing="2g",
        room=None,
        results=3,
        limit=3,
        palace=None,
        mode=mode,
        tags=None,
        format=fmt,
        json=False,
        quiet=False,
    )


def _search(capsys, mode, answers, fmt="json"):
    from mempalace import cli

    env = {"PALACE_DAEMON_URL": "http://daemon.example:8085"}
    code = None
    with (
        patch.dict("os.environ", env, clear=True),
        patch("mempalace.cli.urlopen_with_wake", side_effect=answers) as m,
    ):
        try:
            cli.cmd_search(_args(mode, fmt))
        except SystemExit as e:
            code = e.code
    out, err = capsys.readouterr()
    return code, out, err, m


class TestSearch:
    def test_fast_json_is_daemon_busy_with_the_wait(self, capsys):
        code, out, _, m = _search(capsys, "fast", [_http_error(503)])
        assert code == 2
        payload = json.loads(out)
        assert payload["code"] == "daemon_busy", "not daemon_unreachable: the daemon answered"
        assert DETAIL in payload["detail"]
        assert payload["retry_after"] == 5
        assert m.call_count == 1, "no retry and no fallback call"

    def test_fast_prose_says_busy_and_names_the_wait(self, capsys):
        code, out, err, _ = _search(capsys, "fast", [_http_error(503)], fmt="table")
        assert code == 2
        assert "busy" in err
        assert "retry in 5 s" in err
        assert "unreachable" not in err
        assert "Results for" not in out

    def test_auto_mode_busy_on_fast_is_busy(self, capsys):
        code, out, _, m = _search(capsys, "auto", [_http_error(503)])
        assert code == 2
        assert json.loads(out)["code"] == "daemon_busy"
        assert m.call_count == 1

    def test_a_503_without_retry_after_is_still_reported_as_before(self, capsys):
        code, out, _, _ = _search(capsys, "fast", [_http_error(503, retry_after=None)])
        assert code == 2
        assert json.loads(out)["code"] == "daemon_unreachable"

    def test_json_rpc_busy_without_a_wait_has_no_retry_after_field(self, capsys):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32003, "message": "daemon busy: 8 MCP tool call(s) in flight"},
        }

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(body).encode()

        code, out, err, _ = _search(capsys, "fast", [_Resp()])
        assert code == 2
        payload = json.loads(out)
        assert payload["code"] == "daemon_busy"
        assert "retry_after" not in payload

    def test_json_rpc_busy_prose_is_unchanged(self, capsys):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32003, "message": "daemon busy: 8 MCP tool call(s) in flight"},
        }

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(body).encode()

        code, _, err, _ = _search(capsys, "fast", [_Resp()], fmt="table")
        assert code == 2
        assert "retry shortly" in err
